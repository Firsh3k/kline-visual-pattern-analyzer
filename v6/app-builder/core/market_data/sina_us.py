"""
SinaUSDataProvider — 新浪美股日线数据源（拆股前复权，分红不调整）

API:
  https://stock.finance.sina.com.cn/usstock/api/json_v2.php/US_MinKService.getDailyK?symbol=<TICKER>

返回 JSON 数组，字段 ``d / o / h / l / c / v / a``，按日期升序，含全历史；
接口无复权参数（``type=qfq`` / ``fq=qfq`` / ``num=260`` 均无效），一律返回不复权原始行情。

口径（MVP，严格限定）：
  - **候选 → 核验 → 调整** 三段，三段之间不复用同一判据：
      1. **候选段**（:func:`detect_split_candidates`）：行情侧只产出候选跳空（价格比接近
         已登记倍数，或放量大跌），**不产生任何价格改动**；
      2. **核验段**：只有 ``ticker + 除权日 + 倍数`` 在 :mod:`core.market_data.us_corporate_actions`
         注册表内命中，才算 confirmed；注册表有但源数据无断点 → 记「源站已自行调整」info；
         注册表有但该日落入源数据缺口 → ``unverifiable_gap`` WARN，不补倍数；
      3. **调整段**：仅 confirmed 事件做前复权——以最新价为基准，历史价除以累计拆股倍数，
         成交量乘以倍数；**分红不做任何调整**。
  - 未通过核验的候选：落在分析窗口（尾部 250 根）内一律 fail-closed 抛错，阻断形态结论；
    落在窗口外的进 WARN / anomalies 交人工复核，不调整。
  - 处理顺序：**先全历史候选 + 核验 + 复权，再按回测区间过滤，最后切尾部 :data:`TAIL_BARS` 根**；
    交易日历 / 提前收盘 / 美东日期校验沿用 :mod:`core.market_data.us_calendar`，不另造日历。
  - 失败（网络 / 空数组 / 字段缺失 / 非数值 / 解析失败 / 窗口内未解释断点）一律抛
    :class:`MarketDataError`，fail-closed：不做本地算法兜底，不静默降级。

元信息：``source="sina"``、``adjust``（``split_only`` / ``none``）；``split_events`` /
``unresolved_split_warnings`` / ``corporate_action_infos`` / ``anomalies`` 挂在返回的
:class:`MarketDataSeries` 上供溯源与页面展示。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..interfaces import DataProvider, MarketDataError
from ..types import (
    MarketDataBar, MarketDataSeries, DataQualityReport,
    DataProvenance, DataQualityFlag, DataSourceType,
    AdjustmentType, FrequencyType, StockData, OHLCV,
)
from . import market as M
from . import us_calendar as uc
from . import us_corporate_actions as ca
from .validation import assess_series_quality, normalize_bars
from .aggregation import aggregate_daily_bars

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- 常量
#: 候选段参考倍数集合（仅用于候选 tie-break；确认倍数以注册表为准，不在此扩列）。
SPLIT_RATIOS: tuple[int, ...] = (2, 3, 4, 5, 7, 10, 15, 20, 25, 30)

#: 候选段价格容差：收盘比距最近 1/n 的相对偏差 ≤15% 即入候选（核验段另有注册表把关）。
#: 实测 AAPL 2000-06-21 r=0.5494 距 1/2 偏差 9.94%，放宽候选带以免漏掉真拆股。
CANDIDATE_PRICE_TOLERANCE = 0.15

#: 候选段大跌门槛：收盘比 ≤0.75 视为潜在拆股式跳空候选。
CANDIDATE_DROP_RATIO = 0.75

#: 候选段放量佐证：收盘跌幅 >60% 且量比 >1.3 也入候选（如 BRK.B 50:1 类集合外倍数）。
WARN_VOLUME_RATIO = 1.3
WARN_DROP_RATIO = 0.40

#: 核验段确认容差：源数据断点比与注册表 1/n 的相对偏差 ≤20% 才认定「源站存在未调整断点」。
CONFIRMED_RATIO_TOLERANCE = 0.20

#: 「源站已自行调整」判定区间：相邻两日收盘比落在 [0.85, 1.15] 视为无拆股式断点。
SOURCE_ADJUSTED_RATIO_LO = 0.85
SOURCE_ADJUSTED_RATIO_HI = 1.15

#: 缺口跨度阈值（天）：注册表日期缺失且前后两根间隔 >30 天，记为落入数据缺口。
GAP_DAYS = 30

#: 参与分析的尾部根数（与 Core WINDOW 一致）。
TAIL_BARS = 250

#: 窗口内相邻两根允许的最大自然日间隔；超过即视为跨过源数据洞，fail-closed。
_WINDOW_GAP_MAX_DAYS = 20

_SINA_DAILY_URL = (
    "https://stock.finance.sina.com.cn/usstock/api/json_v2.php/"
    "US_MinKService.getDailyK?symbol={ticker}"
)

_HTTP_TIMEOUT = 20


@dataclass(frozen=True)
class SplitEvent:
    """一处经注册表核验确认的拆股（全历史层，供日志 / 溯源 / 回归断言）。"""

    date: str
    prev_close: float
    close: float
    price_ratio: float
    open_ratio: Optional[float]
    volume_ratio: Optional[float]
    n: int
    price_deviation: float
    source_title: str
    source_url: str
    open_to_prev_close: Optional[float] = None

    def open_based_gap(self) -> Optional[float]:
        """开盘口径连续性偏差（复权后）：拆股后前收 ÷ n，事件日开盘不变，
        连续性比值 = n · (open[t] / close[t-1])，相对 1 的绝对偏差（≥0）。
        拆股的签名是“开盘跳到前收的 1/n”，不能用收盘日环比判连续（收盘混入当日真实涨跌）。"""
        if self.open_to_prev_close is None:
            return None
        return abs(self.n * self.open_to_prev_close - 1.0)

    def close_based_gap(self) -> float:
        """收盘口径偏差（复权后）：n · price_ratio 相对 1 的偏差。仅用于对照当日真实涨幅，
        不得作为复权正确性判据。"""
        return abs(self.n * self.price_ratio - 1.0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "date": self.date,
            "prev_close": round(self.prev_close, 4),
            "close": round(self.close, 4),
            "price_ratio": round(self.price_ratio, 6),
            "open_ratio": (round(self.open_ratio, 6)
                           if self.open_ratio is not None else None),
            "open_to_prev_close": (round(self.open_to_prev_close, 6)
                                   if self.open_to_prev_close is not None else None),
            "volume_ratio": (round(self.volume_ratio, 4)
                              if self.volume_ratio is not None else None),
            "n": self.n,
            "price_deviation": round(self.price_deviation, 6),
            "registry_verified": True,
            "source_title": self.source_title,
            "source_url": self.source_url,
        }


# --------------------------------------------------------------------------- 候选段（纯函数）
def _ratio_deviation(r: float, n: int) -> float:
    """价格比值 r 相对 1/n 的相对偏差（≥0）。"""
    target = 1.0 / n
    return abs(r / target - 1.0)


def _safe_ratio(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev <= 0:
        return None
    return cur / prev


def _candidate(prev: Dict[str, Any], cur: Dict[str, Any],
               r_o: Optional[float], r_h: Optional[float], r_l: Optional[float],
               r_c: float, vr: Optional[float], best_n: int, dev: float) -> Dict[str, Any]:
    return {
        "date": cur["date"],
        "prev_open": round(prev.get("open") or 0.0, 4),
        "prev_high": round(prev.get("high") or 0.0, 4),
        "prev_low": round(prev.get("low") or 0.0, 4),
        "prev_close": round(prev["close"], 4),
        "open": round(cur.get("open") or 0.0, 4),
        "high": round(cur.get("high") or 0.0, 4),
        "low": round(cur.get("low") or 0.0, 4),
        "close": round(cur["close"], 4),
        "open_ratio": round(r_o, 6) if r_o is not None else None,
        "high_ratio": round(r_h, 6) if r_h is not None else None,
        "low_ratio": round(r_l, 6) if r_l is not None else None,
        "price_ratio": round(r_c, 6),
        "volume_ratio": round(vr, 4) if vr is not None else None,
        "candidate_n": best_n,
        "price_deviation": round(dev, 6),
    }


def detect_split_candidates(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """候选段：在（已升序、去重的）原始 OHLCV 序列上找出疑似拆股跳空。

    候选条件（任一满足即入候选，**不做任何价格改动**）：
      - 收盘比距最近 1/n 的相对偏差 ≤ :data:`CANDIDATE_PRICE_TOLERANCE`；
      - 放量大跌：收盘比 < :data:`WARN_DROP_RATIO` 且量比 > :data:`WARN_VOLUME_RATIO`；
      - 收盘比 ≤ :data:`CANDIDATE_DROP_RATIO` 的显著跳空。

    Args:
        rows: 每行含 ``date / open / high / low / close / volume``，数值为 float。

    Returns:
        候选列表（按日期升序），四价比值与量比留痕，供核验段比对注册表。
    """
    candidates: List[Dict[str, Any]] = []

    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        pc, cc = prev["close"], cur["close"]
        if pc is None or pc <= 0 or cc is None or cc <= 0:
            continue
        r_c = cc / pc
        r_o = _safe_ratio(cur.get("open"), prev.get("open"))
        r_h = _safe_ratio(cur.get("high"), prev.get("high"))
        r_l = _safe_ratio(cur.get("low"), prev.get("low"))
        pv, cv = prev["volume"], cur["volume"]
        vr: Optional[float] = (cv / pv) if (pv is not None and pv > 0 and cv is not None) else None

        best_n = min(SPLIT_RATIOS, key=lambda n: abs(math.log(r_c * n)))
        dev = _ratio_deviation(r_c, best_n)

        price_near = dev <= CANDIDATE_PRICE_TOLERANCE
        volume_anomaly = r_c < WARN_DROP_RATIO and vr is not None and vr > WARN_VOLUME_RATIO
        big_drop = r_c <= CANDIDATE_DROP_RATIO
        if not (price_near or volume_anomaly or big_drop):
            continue

        candidates.append(_candidate(prev, cur, r_o, r_h, r_l, r_c, vr, best_n, dev))

    return candidates


# --------------------------------------------------------------------------- 核验段（纯函数）
def verify_actions(
    rows: List[Dict[str, Any]], ticker: str,
) -> Tuple[List[SplitEvent], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """核验段：候选与公司行动注册表逐条比对，产出 confirmed 事件 / WARN / info。

    Returns:
        ``(events, warnings, infos)``：
        - ``events``：注册表命中且源数据存在未调整断点的 confirmed 拆股；
        - ``warnings``：``unverifiable_gap``（注册表有、源数据缺口）、
          ``registry_ratio_mismatch``（注册表有但断点比对不上）、
          ``unverified_candidate``（候选未命中注册表）；
        - ``infos``：``source_pre_adjusted``（注册表有、源站已自行调整，无断点）。
    """
    events: List[SplitEvent] = []
    warnings: List[Dict[str, Any]] = []
    infos: List[Dict[str, Any]] = []

    by_date: Dict[str, Dict[str, Any]] = {r["date"]: r for r in rows}
    prev_by_date: Dict[str, Dict[str, Any]] = {}
    for i, r in enumerate(rows):
        if i > 0:
            prev_by_date[r["date"]] = rows[i - 1]

    candidates = detect_split_candidates(rows)
    candidate_dates = {c["date"] for c in candidates}

    history_first = rows[0]["date"] if rows else None
    history_last = rows[-1]["date"] if rows else None

    for action in ca.actions_for(ticker):
        # 注册表日期早于 / 晚于本次观察区间：不判定为缺口（多为截断窗口外的历史条目）。
        if history_first and (action.ex_date < history_first or action.ex_date > history_last):
            continue
        cur = by_date.get(action.ex_date)
        if cur is None:
            # 注册表日期缺失：判定是否落入源数据缺口。
            prev_row = next((r for r in reversed(rows) if r["date"] < action.ex_date), None)
            next_row = next((r for r in rows if r["date"] > action.ex_date), None)
            gap_days: Optional[int] = None
            if prev_row and next_row:
                gap_days = (datetime.fromisoformat(next_row["date"])
                            - datetime.fromisoformat(prev_row["date"])).days
            warnings.append({
                "date": action.ex_date,
                "reason": "unverifiable_gap",
                "registry": action.to_dict(),
                "gap_prev_date": prev_row["date"] if prev_row else None,
                "gap_next_date": next_row["date"] if next_row else None,
                "gap_days": gap_days,
                "note": "注册表有该拆股但源数据无该日行情（缺口内），不补乘倍数",
            })
            continue

        prev = prev_by_date.get(action.ex_date)
        if prev is None:
            warnings.append({
                "date": action.ex_date, "reason": "unverifiable_gap",
                "registry": action.to_dict(),
                "note": "注册表日期无前一交易日可比对",
            })
            continue

        ratio = cur["close"] / prev["close"]
        if SOURCE_ADJUSTED_RATIO_LO <= ratio <= SOURCE_ADJUSTED_RATIO_HI:
            # 注册表有该拆股，但源数据相邻两日无断点：源站已自行调整，不动价格。
            infos.append({
                "date": action.ex_date,
                "reason": "source_pre_adjusted",
                "registry": action.to_dict(),
                "price_ratio": round(ratio, 6),
                "note": "源站已按该拆股调整，行情连续，未再复权",
            })
            continue

        dev_reg = _ratio_deviation(ratio, action.ratio_n)
        if dev_reg <= CONFIRMED_RATIO_TOLERANCE:
            r_o = _safe_ratio(cur.get("open"), prev.get("open"))
            r_o2pc = _safe_ratio(cur.get("open"), prev.get("close"))
            vr: Optional[float] = None
            if prev.get("volume") and cur.get("volume") is not None:
                vr = cur["volume"] / prev["volume"]
            events.append(SplitEvent(
                date=action.ex_date, prev_close=prev["close"], close=cur["close"],
                price_ratio=ratio, open_ratio=r_o, open_to_prev_close=r_o2pc,
                volume_ratio=vr,
                n=action.ratio_n, price_deviation=dev_reg,
                source_title=action.source_title, source_url=action.source_url,
            ))
        else:
            warnings.append({
                "date": action.ex_date,
                "reason": "registry_ratio_mismatch",
                "registry": action.to_dict(),
                "price_ratio": round(ratio, 6),
                "price_deviation": round(dev_reg, 6),
                "note": "注册表倍数与源数据断点比对不上，未调整",
            })

    # 候选未命中注册表：未解释断点。
    for c in candidates:
        if ca.find_action(ticker, c["date"]) is None:
            warnings.append({**c, "reason": "unverified_candidate"})

    return events, warnings, infos


# --------------------------------------------------------------------------- 调整段
def apply_split_forward_adjustment(
    bars: List[MarketDataBar], events: List[SplitEvent],
) -> List[MarketDataBar]:
    """对全历史日线做拆股前复权（最新价为基准）。

    拆股生效日为事件当日：事件日及之后的价格 / 成交量保持不变；事件日之前的历史
    价格除以累计拆股倍数，成交量乘以累计倍数。多起拆股倍数连乘。

    Returns:
        新的 :class:`MarketDataBar` 列表（不就地修改入参）。
    """
    if not events:
        return list(bars)

    n_by_date: Dict[str, int] = {e.date: e.n for e in events}
    factor = 1.0
    factors: List[float] = [1.0] * len(bars)
    for i in range(len(bars) - 1, -1, -1):
        factors[i] = factor
        n = n_by_date.get(bars[i].date)
        if n is not None:
            factor *= n

    adjusted: List[MarketDataBar] = []
    for bar, f in zip(bars, factors):
        if f == 1.0:
            adjusted.append(bar)
            continue
        adjusted.append(MarketDataBar(
            date=bar.date,
            open=bar.open / f,
            high=bar.high / f,
            low=bar.low / f,
            close=bar.close / f,
            volume=bar.volume * f,
            provenance=bar.provenance,
            amount=(bar.amount * f) if bar.amount is not None else None,
        ))
    return adjusted


def _http_get(url: str, timeout: int = _HTTP_TIMEOUT) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; kline-pattern-analyzer/5.2)",
        "Referer": "https://finance.sina.com.cn/",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001 - 统一包装为 fail-closed MarketDataError
        raise MarketDataError(f"新浪美股请求失败：{exc}") from exc


def _parse_record(rec: Dict[str, Any], symbol: str) -> Dict[str, float]:
    """逐条解析新浪记录；字段缺失 / 非数值一律 fail-closed。"""
    if not isinstance(rec, dict):
        raise MarketDataError(f"新浪 {symbol} 返回条目不是对象：{rec!r}")
    day = rec.get("d")
    if not day or not isinstance(day, str):
        raise MarketDataError(f"新浪 {symbol} 条目缺少字段 d：{rec!r}")
    out: Dict[str, Any] = {"date": day}
    for field_name, key in (("open", "o"), ("high", "h"), ("low", "l"),
                           ("close", "c"), ("volume", "v")):
        raw = rec.get(key)
        if raw is None or raw == "":
            raise MarketDataError(f"新浪 {symbol} {day} 缺少字段 {key}")
        try:
            out[field_name] = float(raw)
        except (TypeError, ValueError) as exc:
            raise MarketDataError(
                f"新浪 {symbol} {day} 字段 {key} 非数值：{raw!r}") from exc
    amount = rec.get("a")
    out["amount"] = float(amount) if amount not in (None, "") else None
    if out["close"] <= 0:
        raise MarketDataError(f"新浪 {symbol} {day} 收盘价非正：{out['close']}")
    if out["volume"] < 0:
        raise MarketDataError(f"新浪 {symbol} {day} 成交量为负：{out['volume']}")
    return out


class SinaUSDataProvider(DataProvider):
    """新浪美股数据源：qfq 时仅拆股前复权，分红未调整；none 时返回原始行情。"""

    SOURCE = DataSourceType.SINA
    #: qfq 口径标识：只做拆股调整，不做分红 / 股息复权。
    ADJUSTMENT_LABEL = "split_only"
    #: none 口径标识：不复权。
    RAW_LABEL = "none"

    # -------------------------------------------------- 公共入口
    def fetch_klines(
        self,
        symbol: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        frequency: FrequencyType = FrequencyType.DAILY,
        adjustment: AdjustmentType = AdjustmentType.FORWARD,
    ) -> MarketDataSeries:
        if not M.is_us_symbol(symbol):
            raise MarketDataError(
                f"SinaUSDataProvider 仅服务美股 us 前缀 symbol，收到 {symbol!r}")
        if frequency in (FrequencyType.WEEKLY, FrequencyType.MONTHLY):
            daily = self._fetch_daily(symbol, start_date, end_date, adjustment)
            bars = aggregate_daily_bars(daily.bars, frequency)
            series = MarketDataSeries(
                symbol=symbol, name=daily.name, frequency=frequency,
                adjustment=adjustment, trading_calendar=daily.trading_calendar,
                source=self.SOURCE, fetched_at=daily.fetched_at, bars=bars)
            series.quality_report = self.validate_data(series)
            self._copy_meta(daily, series)
            return series
        return self._fetch_daily(symbol, start_date, end_date, adjustment)

    # -------------------------------------------------- 日线取数
    def _fetch_daily(
        self,
        symbol: str,
        start_date: Optional[str],
        end_date: Optional[str],
        adjustment: AdjustmentType,
    ) -> MarketDataSeries:
        ticker = M.normalize_us_ticker(symbol[2:])
        url = _SINA_DAILY_URL.format(ticker=ticker)

        raw_text = _http_get(url)
        raw_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        fetched_at = datetime.now(timezone.utc).isoformat()

        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise MarketDataError(f"新浪美股返回非 JSON：{exc}") from exc
        if not isinstance(payload, list):
            raise MarketDataError(f"新浪美股 {ticker} 返回不是 JSON 数组：{str(payload)[:120]}")
        if not payload:
            # 实测 BRK_B（下划线）返回 []；空序列 fail-closed，不兜底。
            raise MarketDataError(f"新浪美股 {ticker} 返回空 K 线数组，fail-closed")

        provenance = DataProvenance(
            source=self.SOURCE, url=url, fetched_at=fetched_at,
            raw_payload_hash=raw_hash,
            adjustment_applied=adjustment,
            quality_flag=(DataQualityFlag.ADJUSTED
                          if adjustment != AdjustmentType.NONE else DataQualityFlag.OK),
        )

        # 先解析全历史（日期过滤放到识别 / 复权之后，避免早期拆股被截掉）。
        parsed: List[Dict[str, Any]] = [_parse_record(rec, symbol) for rec in payload]
        if not parsed:
            raise MarketDataError(f"日期过滤后无 K 线：{symbol}")

        bars: List[MarketDataBar] = [
            MarketDataBar(
                date=row["date"], open=row["open"], close=row["close"],
                high=row["high"], low=row["low"], volume=row["volume"],
                amount=row["amount"], provenance=provenance,
            )
            for row in parsed
        ]
        # 确定性去重 + 强制升序（重复日期保留最后一根）。
        bars, _ = normalize_bars(bars)

        events: List[SplitEvent] = []
        warnings: List[Dict[str, Any]] = []
        infos: List[Dict[str, Any]] = []
        adjusted_bars: List[MarketDataBar]

        if adjustment == AdjustmentType.NONE:
            # 用户显式请求不复权：保留新浪原始行情，不做拆股核验与调整。
            adjusted_bars = list(bars)
            series_label = self.RAW_LABEL
            note = "不复权（原始行情，含拆股跳空与分红）"
        else:
            # 1) 全历史候选 → 注册表核验；2) 仅 confirmed 事件全历史前复权。
            rows_for_detect = [
                {"date": b.date, "open": b.open, "high": b.high, "low": b.low,
                 "close": b.close, "volume": b.volume}
                for b in bars
            ]
            events, warnings, infos = verify_actions(rows_for_detect, ticker)
            for ev in events:
                logger.info(
                    "sina-us verified split %s %s: close %.2f->%.2f ratio=%.4f n=%d "
                    "price_dev=%.4f source=%s",
                    symbol, ev.date, ev.prev_close, ev.close, ev.price_ratio, ev.n,
                    ev.price_deviation, ev.source_title,
                )
            for w in warnings:
                logger.warning(
                    "sina-us unresolved %s %s: reason=%s %s",
                    symbol, w["date"], w["reason"],
                    w.get("note", "未做调整，请人工复核"),
                )
            # BUG-2：复权因子只纳入回测截止日之前（含当日）的 confirmed 事件；
            # 截止日之后的拆股一条都不许进因子，否则旧回测历史会被未来拆股除下去。
            # 检测 / 核验仍在全历史上做（要能看到断点），被排除的未来事件记 info，不阻断。
            effective_end = end_date or bars[-1].date
            adjust_events = [e for e in events if e.date <= effective_end]
            for e in events:
                if e.date > effective_end:
                    infos.append({
                        "date": e.date, "reason": "future_action_excluded",
                        "registry": e.to_dict(),
                        "note": f"回测截止日 {effective_end} 之后的拆股，不进入复权因子",
                    })
            adjusted_bars = apply_split_forward_adjustment(bars, adjust_events)
            series_label = self.ADJUSTMENT_LABEL
            note = "拆股已调整、分红未调整"

        # 3) 回测区间过滤（起点 / 截止日）；4) 再切尾部 250 根。
        if start_date:
            adjusted_bars = [b for b in adjusted_bars if b.date >= start_date]
        if end_date:
            adjusted_bars = [b for b in adjusted_bars if b.date <= end_date]
        if not adjusted_bars:
            raise MarketDataError(f"日期过滤后无 K 线：{symbol}")
        adjusted_bars = adjusted_bars[-TAIL_BARS:]

        # BUG-1：窗口定义必须在「按 end_date 过滤 + 切尾 250」之后，按日期范围判断。
        # 缺的那天本来就不在 final_dates 里，按成员判断恒真；改为落在 [窗口起, 窗口止] 内即阻断。
        ws = adjusted_bars[0].date
        we = adjusted_bars[-1].date
        in_window = [w for w in warnings if ws <= w["date"] <= we]
        if in_window:
            details = "; ".join(
                f"{w['date']}({w['reason']})" for w in in_window)
            raise MarketDataError(
                f"{symbol} 分析窗口[{ws}→{we}]内存在未核验拆股断点：{details}；"
                "fail-closed，不出形态结论")

        # 窗口相邻两根本该连续，却跨度 >20 个自然日（窗口跨过源数据洞）：同样 fail-closed，
        # 避免「缺了一整段还照常出形态」。
        prev_date: Optional[str] = None
        for bar in adjusted_bars:
            if prev_date is not None:
                gap_days = (datetime.strptime(bar.date, "%Y-%m-%d")
                            - datetime.strptime(prev_date, "%Y-%m-%d")).days
                if gap_days > _WINDOW_GAP_MAX_DAYS:
                    raise MarketDataError(
                        f"{symbol} 分析窗口跨源数据缺口：{prev_date} → {bar.date} "
                        f"间隔 {gap_days} 个自然日（>{_WINDOW_GAP_MAX_DAYS}）；"
                        "fail-closed，不出形态结论")
            prev_date = bar.date

        cal_id = uc.derive_us_calendar_id(ticker)
        series = MarketDataSeries(
            symbol=symbol, name=ticker, frequency=FrequencyType.DAILY,
            adjustment=adjustment, trading_calendar=cal_id,
            source=self.SOURCE, fetched_at=fetched_at, bars=adjusted_bars)
        series.quality_report = self.validate_data(series)

        series.split_events = [e.to_dict() for e in events]
        series.unresolved_split_warnings = warnings
        series.corporate_action_infos = infos
        series.anomalies = list(warnings)
        series.adjustment_label = series_label
        series.adjustment_note = note
        series.fetch_range = {
            "first": bars[0].date,
            "last": bars[-1].date,
            "requested_start": start_date,
            "requested_end": end_date,
        }
        return series

    # -------------------------------------------------- 质量 / 兼容接口
    def validate_data(self, series: MarketDataSeries) -> DataQualityReport:
        # 注入美股交易日历，避免误用 A 股日历计算预期交易日。
        return assess_series_quality(series, uc.get_trading_days)

    def get_trading_calendar(self, exchange: str, start_date: str, end_date: str) -> List[str]:
        return uc.get_trading_days(start_date, end_date)

    def get_stock_data(self, code: str, days: int = TAIL_BARS) -> StockData:
        symbol = M.to_internal_symbol(code)
        series = self.fetch_klines(symbol, adjustment=AdjustmentType.FORWARD)
        bars = series.bars[-days:]
        return StockData(
            code=code, name=series.name,
            klines=[OHLCV(date=b.date, open=b.open, high=b.high, low=b.low,
                          close=b.close, volume=b.volume, amount=b.amount) for b in bars],
            market="美股", source="sina", last_updated=series.fetched_at)

    def get_index_data(self, code: str, days: int = TAIL_BARS) -> StockData:
        return self.get_stock_data(code, days)

    def get_sector_constituents(self, sector_code: str) -> List[str]:
        raise NotImplementedError("SinaUSDataProvider 暂不支持板块成分")

    @staticmethod
    def _copy_meta(src: MarketDataSeries, dst: MarketDataSeries) -> None:
        """周 / 月线聚合时把拆股元信息从日线系列拷贝过去。"""
        for attr in ("split_events", "unresolved_split_warnings",
                     "corporate_action_infos", "anomalies",
                     "adjustment_label", "adjustment_note", "fetch_range"):
            if hasattr(src, attr):
                setattr(dst, attr, getattr(src, attr))
