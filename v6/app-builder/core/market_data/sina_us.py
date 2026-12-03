"""
SinaUSDataProvider — 新浪美股日线数据源（拆股前复权，分红不调整）

API:
  https://stock.finance.sina.com.cn/usstock/api/json_v2.php/US_MinKService.getDailyK?symbol=<TICKER>

返回 JSON 数组，字段 ``d / o / h / l / c / v / a``，按日期升序，含全历史；
接口无复权参数（``type=qfq`` / ``fq=qfq`` / ``num=260`` 均无效），一律返回不复权原始行情。

口径（MVP，严格限定）：
  - **拆股前复权**：原始行情中的拆股跳空由本模块识别后做前复权——以最新价为基准，
    历史价格除以累计拆股倍数，成交量乘以倍数；**分红不做任何调整**。
  - 识别规则（三道护栏，缺一不可）：
      * **价格主判据**：相邻两日收盘价比值 ``r = c[t] / c[t-1]``，在
        ``n ∈ {2,3,4,5,7,10,15,20,25,30}`` 中取对数空间最近者；相对偏差 ≤
        :data:`PRICE_TOLERANCE`（6%）；
      * **OHLC 同比例**：|收盘比 − 开盘比| ≤ :data:`OHLC_SPREAD_TOLERANCE`（0.03 绝对比值差），
        杀掉开收比值离散的纯暴跌日；
      * **量能在场**：量比 ≥ :data:`SPLIT_MIN_VOLUME_RATIO`（1.15）才确认；缩量的精确 1/n
        属旧数据单位断点，不调整、留 WARN；
      * 同一日期只判定一处拆股；多 n 命中时取偏差最小者；
      * 未确认 / 未命中的疑似跳空（OHLC 离散、缩量断点、集合外倍数）均记 WARN，
        四价比值与量比留痕，交人工复核，不强行套用倍数。
  - 处理顺序：**先全历史识别 + 复权，再切尾部 :data:`TAIL_BARS` 根**；
    交易日历 / 提前收盘 / 美东日期校验沿用 :mod:`core.market_data.us_calendar`，不另造日历。
  - 失败（网络 / 空数组 / 字段缺失 / 非数值 / 解析失败）一律抛 :class:`MarketDataError`，
    fail-closed：不做本地算法兜底，不静默降级。

元信息：``source="sina"``、``adjust="split_only"``；``split_events`` /
``unresolved_split_warnings`` 挂在返回的 :class:`MarketDataSeries` 上供溯源与页面展示。
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..interfaces import DataProvider, MarketDataError
from ..types import (
    MarketDataBar, MarketDataSeries, DataQualityReport,
    DataProvenance, DataQualityFlag, DataSourceType,
    AdjustmentType, FrequencyType, StockData, OHLCV,
)
from . import market as M
from . import us_calendar as uc
from .validation import assess_series_quality, normalize_bars
from .aggregation import aggregate_daily_bars

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- 常量
#: 可识别的拆股倍数集合（用户明确约束，不得擅自扩列；集合外的大跳空走 WARN 边界）
SPLIT_RATIOS: tuple[int, ...] = (2, 3, 4, 5, 7, 10, 15, 20, 25, 30)

#: 价格主判据相对偏差上限：|r / (1/n) - 1| ≤ 6%。
#: 实测 AAPL 1987-06-16 r=0.5287 距 1/2 偏差 5.74%，6% 容差方可覆盖；其余已测断点 ≤3.5%。
PRICE_TOLERANCE = 0.06

#: OHLC 同比例校验上限：|收盘比 − 开盘比| ≤ 0.03（绝对比值差）。拆股当日开/收应同比例下落；
#: 纯暴跌日开盘与收盘比值离散（实测 2000-09-29 差 0.0904）应被拒；
#: 真实拆股开收比值差均 ≤0.014（NVDA 2021 为 0.0136）。
OHLC_SPREAD_TOLERANCE = 0.03

#: 量能确认门槛（硬）：量比 ≥ 1.15 才确认拆股。精确 1/n 但缩量（如 2001-01-02 量比 0.72）
#: 属旧数据单位断点，不调整、留 WARN。1987 量比 1.32、NVDA 2021 量比 2.32 均过线。
SPLIT_MIN_VOLUME_RATIO = 1.15

#: 未命中 n 的大跳空 WARN 辅助量比门槛：单日收盘跌幅 >60%（r < 0.40）且量比 >1.3。
WARN_VOLUME_RATIO = 1.3

#: 未命中 n 的大跳空 WARN 阈值：单日收盘跌幅 >60%（r < 0.40）。
WARN_DROP_RATIO = 0.40

#: 参与分析的尾部根数（与 Core WINDOW 一致）。
TAIL_BARS = 250

_SINA_DAILY_URL = (
    "https://stock.finance.sina.com.cn/usstock/api/json_v2.php/"
    "US_MinKService.getDailyK?symbol={ticker}"
)

_HTTP_TIMEOUT = 20


@dataclass(frozen=True)
class SplitEvent:
    """一处已识别拆股的判定证据（全历史层，供日志 / 溯源 / 回归断言）。"""

    date: str
    prev_close: float
    close: float
    price_ratio: float
    open_ratio: Optional[float]
    volume_ratio: Optional[float]
    n: int
    price_deviation: float
    volume_corroborated: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "date": self.date,
            "prev_close": round(self.prev_close, 4),
            "close": round(self.close, 4),
            "price_ratio": round(self.price_ratio, 6),
            "open_ratio": (round(self.open_ratio, 6)
                           if self.open_ratio is not None else None),
            "volume_ratio": (round(self.volume_ratio, 4)
                              if self.volume_ratio is not None else None),
            "n": self.n,
            "price_deviation": round(self.price_deviation, 6),
            "volume_corroborated": self.volume_corroborated,
        }


# --------------------------------------------------------------------------- 识别 / 复权（纯函数，可单测）
def _ratio_deviation(r: float, n: int) -> float:
    """价格比值 r 相对 1/n 的相对偏差（≥0）。"""
    target = 1.0 / n
    return abs(r / target - 1.0)


def _safe_ratio(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev <= 0:
        return None
    return cur / prev


def _warning(prev: Dict[str, Any], cur: Dict[str, Any],
             r_o: Optional[float], r_h: Optional[float], r_l: Optional[float],
             r_c: float, vr: Optional[float], best_n: int, dev: float,
             reason: str) -> Dict[str, Any]:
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
        "reason": reason,
    }


def detect_splits(rows: List[Dict[str, Any]]) -> tuple[List[SplitEvent], List[Dict[str, Any]]]:
    """在（已升序、去重的）原始 OHLCV 序列上识别拆股大跳空。

    三道护栏（缺一不可，按顺序判定）：
      1. **价格主判据**：收盘比 ``r_c`` 与 1/n 相对偏差 ≤ :data:`PRICE_TOLERANCE`；
      2. **OHLC 同比例**：|收盘比 / 开盘比 − 1| ≤ :data:`OHLC_SPREAD_TOLERANCE`，
         杀掉开收比值离散的纯暴跌日；
      3. **量能在场**：量比 ≥ :data:`SPLIT_MIN_VOLUME_RATIO` 才确认；缩量的精确 1/n
         属旧数据单位断点，不调整、留 ``low_volume_unconfirmed`` WARN。

    Args:
        rows: 每行含 ``date / open / high / low / close / volume``，数值为 float。

    Returns:
        ``(events, warnings)``：``events`` 为确认拆股；``warnings`` 为未确认 / 未命中
        的疑似跳空（均不调整，四价比值留痕供人工复核）。
    """
    events: List[SplitEvent] = []
    warnings: List[Dict[str, Any]] = []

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

        # 多 n 命中：对数空间取最近者（等价于相对偏差最小者）。
        best_n = min(SPLIT_RATIOS, key=lambda n: abs(math.log(r_c * n)))
        dev = _ratio_deviation(r_c, best_n)

        ohlc_ok = True
        if r_o is not None:
            ohlc_ok = abs(r_c - r_o) <= OHLC_SPREAD_TOLERANCE
        vol_ok = vr is not None and vr >= SPLIT_MIN_VOLUME_RATIO

        if dev <= PRICE_TOLERANCE:
            if not ohlc_ok:
                # 开盘 / 收盘比值离散：暴跌而非拆股（实测 2000-09-29）。
                warnings.append(_warning(prev, cur, r_o, r_h, r_l, r_c, vr,
                                         best_n, dev, "ohlc_proportionality_failed"))
            elif not vol_ok:
                # 价格命中但缩量：旧数据单位断点，不调整（实测 2001-01-02）。
                warnings.append(_warning(prev, cur, r_o, r_h, r_l, r_c, vr,
                                         best_n, dev, "low_volume_unconfirmed"))
            else:
                events.append(SplitEvent(
                    date=cur["date"], prev_close=pc, close=cc,
                    price_ratio=r_c, open_ratio=r_o, volume_ratio=vr, n=best_n,
                    price_deviation=dev, volume_corroborated=bool(vol_ok),
                ))
        elif r_c < WARN_DROP_RATIO and vr is not None and vr > WARN_VOLUME_RATIO:
            # 大跳空但倍数不在已登记集合内（如 BRK.B 2010-01-21 50:1）：WARN 留痕，不强行调整。
            warnings.append(_warning(prev, cur, r_o, r_h, r_l, r_c, vr,
                                     best_n, dev, "large_drop_unmatched_split_ratio"))

    return events, warnings


def apply_split_forward_adjustment(
    bars: List[MarketDataBar], events: List[SplitEvent]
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
        raise MarketDataError(f"新浪 {symbol} 条目缺少日期字段 d：{rec!r}")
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
    """新浪美股数据源：拆股前复权，分红未调整。"""

    SOURCE = DataSourceType.SINA
    #: 复权口径标识：只做拆股调整，不做分红 / 股息复权。
    ADJUSTMENT_LABEL = "split_only"

    # -------------------------------------------------- 公共入口
    def fetch_klines(
        self,
        symbol: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        frequency: FrequencyType = FrequencyType.DAILY,
        adjustment: AdjustmentType = AdjustmentType.NONE,
    ) -> MarketDataSeries:
        if not M.is_us_symbol(symbol):
            raise MarketDataError(
                f"SinaUSDataProvider 仅服务美股 us 前缀 symbol，收到 {symbol!r}")
        if frequency in (FrequencyType.WEEKLY, FrequencyType.MONTHLY):
            daily = self._fetch_daily(symbol, start_date, end_date)
            bars = aggregate_daily_bars(daily.bars, frequency)
            series = MarketDataSeries(
                symbol=symbol, name=daily.name, frequency=frequency,
                adjustment=adjustment, trading_calendar=daily.trading_calendar,
                source=self.SOURCE, fetched_at=daily.fetched_at, bars=bars)
            series.quality_report = self.validate_data(series)
            self._copy_meta(daily, series)
            return series
        return self._fetch_daily(symbol, start_date, end_date)

    # -------------------------------------------------- 日线取数
    def _fetch_daily(
        self,
        symbol: str,
        start_date: Optional[str],
        end_date: Optional[str],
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
            adjustment_applied=AdjustmentType.FORWARD,
            quality_flag=DataQualityFlag.ADJUSTED,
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

        # 1) 全历史识别拆股 / 未命中大跳空；2) 全历史前复权；
        # 3) 日期过滤（回测 as_of）；4) 再切尾部 250 根。
        rows_for_detect = [
            {"date": b.date, "open": b.open, "high": b.high, "low": b.low,
             "close": b.close, "volume": b.volume}
            for b in bars
        ]
        events, warnings = detect_splits(rows_for_detect)
        for ev in events:
            logger.info(
                "sina-us split %s %s: close %.2f->%.2f ratio=%.4f n=%d "
                "price_dev=%.4f vol_ratio=%s corroboration=%s",
                symbol, ev.date, ev.prev_close, ev.close, ev.price_ratio, ev.n,
                ev.price_deviation,
                (f"{ev.volume_ratio:.2f}" if ev.volume_ratio is not None else "n/a"),
                ev.volume_corroborated,
            )
        for warn in warnings:
            logger.warning(
                "sina-us unresolved split %s %s: reason=%s close %.2f->%.2f "
                "ratio=%.4f vol_ratio=%s — 未做调整，请人工复核",
                symbol, warn["date"], warn["reason"],
                warn["prev_close"], warn["close"], warn["price_ratio"],
                (f"{warn['volume_ratio']:.2f}" if warn["volume_ratio"] is not None else "n/a"),
            )

        adjusted_bars = apply_split_forward_adjustment(bars, events)
        if start_date:
            adjusted_bars = [b for b in adjusted_bars if b.date >= start_date]
        if end_date:
            adjusted_bars = [b for b in adjusted_bars if b.date <= end_date]
        if not adjusted_bars:
            raise MarketDataError(f"日期过滤后无 K 线：{symbol}")
        adjusted_bars = adjusted_bars[-TAIL_BARS:]

        cal_id = uc.derive_us_calendar_id(ticker)
        series = MarketDataSeries(
            symbol=symbol, name=ticker, frequency=FrequencyType.DAILY,
            adjustment=AdjustmentType.FORWARD, trading_calendar=cal_id,
            source=self.SOURCE, fetched_at=fetched_at, bars=adjusted_bars)
        series.quality_report = self.validate_data(series)

        series.split_events = [e.to_dict() for e in events]
        series.unresolved_split_warnings = warnings
        series.adjustment_label = self.ADJUSTMENT_LABEL
        series.adjustment_note = "拆股已调整、分红未调整"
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
                     "adjustment_label", "adjustment_note"):
            if hasattr(src, attr):
                setattr(dst, attr, getattr(src, attr))
