#!/usr/bin/env python3
"""
python_analyzer.py - K线形态分析本地执行器（App Builder 部署版 · V6 阶段1）

唯一算法 Source of Truth：Python Canonical Core（core.analysis.analyze）。
形态识别、关键点、颈线 / 目标 / 止损、阶段、评分、量价全部由 core 计算；
本脚本只负责：取行情（腾讯前复权）→ 调 core.analysis → 输出 core 原生文档。

口径（与 main 一致）：
    - 个股一律前复权 qfq，固定 250 根窗口；qfq 只走腾讯，失败即报错，绝不静默回退不复权；
    - 每种形态的最新实例、是否确认、主导形态、颈线线段全部由 core 信号层输出（doc.signals，core/signals.py），
      扫描 / 自选股摘要（summary）与个股页共用这一份，Node 与网页只透传；
    - 8 种形态（W底 / 头肩底 / 平台突破 / 均线多头；M头 / 头肩顶 / 平台破位 / 均线空头）全部由 core 输出；
    - 支持 --as-of 回测：core 只使用截至该日的 K 线，不看未来；
    - 不输出任何综合“推荐度/关注分”，也不输出无来源的历史成功率（每个形态的 score 仅为算法信号强度）。

⚠️ fail-closed：行情不可用 / 复权方式不一致 / core 校验失败，一律非零退出 + stderr 错误，
   绝不返回骨架、随机或静默降级结果。

用法:
    python3 python_analyzer.py <6位代码> [--as-of YYYY-MM-DD] [--adjustment qfq|none]
    python3 python_analyzer.py --mode market          # 大盘环境（上证指数，腾讯不复权）
    python3 python_analyzer.py --mode health

输出 (stdout, JSON)：core.analysis 的完整文档 + summary（扫描列表用）。失败写 stderr 并退出码 1。
"""
import argparse
import json
import re
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

# 部署时 python_analyzer.py 与 core/ 同目录（app_builder 的 process.cwd()）。
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

CODE_RE = re.compile(r"^\d{6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FETCH_CALENDAR_DAYS = 420          # 约覆盖 250 个交易日，core 固定截取最后 250 根
HTTP_TIMEOUT = 10
# 同一腾讯 K 线 API 的等价子域：web.* 为标准入口，裸 ifzq 在部分出口 IP 被 WAF 拦截时作为传输层兜底。
_TENCENT_KLINE_HOSTS = ["web.ifzq.gtimg.cn", "ifzq.gtimg.cn"]
_TENCENT_QUOTE_HOSTS = ["qt.gtimg.cn", "ifzq.gtimg.cn"]


def _fail(message: str, **extra):
    """统一 fail-closed 错误输出（stderr JSON + 退出码 1）。"""
    payload = {"error": message, "fail_closed": True}
    payload.update(extra)
    print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
    sys.exit(1)


def _fetch_start(as_of: str | None) -> str:
    """取数起点：从【分析截止日】往前推 FETCH_CALENDAR_DAYS，保证回测时截止日前也有满 250 根。
    （若从今天往前推，回测日期越早，截止日前的 K 线越少，窗口会悄悄缩到 250 根以下。）"""
    anchor = datetime.strptime(as_of, "%Y-%m-%d") if as_of else datetime.now(_import_cn_tz()).replace(tzinfo=None)
    return (anchor - timedelta(days=FETCH_CALENDAR_DAYS)).strftime("%Y-%m-%d")


def _read_fixture_bars(path: str, prov: dict, adj) -> list:
    """读取冻结 CSV 为 MarketDataBar 列表（美股 / A 股共用）。"""
    import csv
    from core.types import (DataProvenance, DataQualityFlag, DataSourceType, MarketDataBar)
    bars = []
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            bars.append(MarketDataBar(
                date=row["date"], open=float(row["open"]), high=float(row["high"]),
                low=float(row["low"]), close=float(row["close"]), volume=float(row["volume"]),
                provenance=DataProvenance(
                    source=DataSourceType.TENCENT, url="fixture", fetched_at=prov["fetched_at"],
                    raw_payload_hash=prov["raw_payload_sha256"],
                    adjustment_applied=adj, quality_flag=DataQualityFlag.ADJUSTED)))
    return bars


def _fixture_series(fixdir: str, symbol: str, adjustment: str):
    """测试接缝（仅当 KLINE_FIXTURE_DIR 环境变量设置时启用）：从冻结 CSV 构造 MarketDataSeries，
    供"真实 Nest /api/analyze/:code 端到端"确定性验收使用（不访问网络）。

    生产环境不设此 env，_fetch_series_for 行为与原先完全一致。支持双市场 fixture：
    - 美股：us_{ticker}_qfq_*.csv（symbol=usAAPL）；
    - A 股：cn_{6位代码}_qfq_*.csv（symbol=sh600519 / sz000001）。
    两者均配同名 _provenance.json，provenance 如实记冻结来源。
    """
    import glob
    import os
    import re
    from core import AdjustmentType, FrequencyType
    from core.types import DataSourceType, MarketDataSeries
    adj = AdjustmentType.FORWARD if adjustment == "qfq" else AdjustmentType.NONE

    if symbol.startswith("us"):
        ticker = symbol[2:]
        csvs = sorted(glob.glob(os.path.join(fixdir, f"us_{ticker.lower()}_qfq_*.csv")))
        if not csvs:
            raise RuntimeError(f"缺少 {ticker} 冻结 fixture（目录 {fixdir}）")
        path = csvs[-1]
        with open(path[:-4] + "_provenance.json", encoding="utf-8") as f:
            prov = json.load(f)
        bars = _read_fixture_bars(path, prov, adj)
        if not bars:
            raise RuntimeError(f"{ticker} fixture 为空")
        return MarketDataSeries(
            symbol=symbol, name=prov["name"], frequency=FrequencyType.DAILY, adjustment=adj,
            trading_calendar=prov["trading_calendar"], source=DataSourceType.TENCENT,
            fetched_at=prov["fetched_at"], bars=bars)

    m = re.match(r"^(sh|sz)(\d{6})$", symbol)
    if not m:
        raise RuntimeError(f"KLINE_FIXTURE_DIR 测试接缝不支持符号 {symbol}")
    code = m.group(2)
    csvs = sorted(glob.glob(os.path.join(fixdir, f"cn_{code}_qfq_*.csv")))
    if not csvs:
        raise RuntimeError(f"缺少 {code} 冻结 fixture（目录 {fixdir}）")
    path = csvs[-1]
    with open(path[:-4] + "_provenance.json", encoding="utf-8") as f:
        prov = json.load(f)
    bars = _read_fixture_bars(path, prov, adj)
    if not bars:
        raise RuntimeError(f"{code} fixture 为空")
    return MarketDataSeries(
        symbol=symbol, name=prov["name"], frequency=FrequencyType.DAILY, adjustment=adj,
        trading_calendar=prov.get("trading_calendar", "SSE"), source=DataSourceType.TENCENT,
        fetched_at=prov["fetched_at"], bars=bars)


def _fetch_series_for(code: str, symbol: str, adjustment: str, as_of: str | None = None):
    """统一取数入口：按市场路由。A 股→腾讯（前复权，历史口径不变）；美股→东方财富。"""
    import os
    fixdir = os.environ.get("KLINE_FIXTURE_DIR")
    if fixdir:
        return _fixture_series(fixdir, symbol, adjustment)
    from core.market_data import market as M
    if M.is_us_symbol(symbol):
        return _fetch_series_us(symbol, adjustment, as_of)
    return _fetch_series_cn(symbol, adjustment, as_of)


def _fetch_series_us(symbol: str, adjustment: str, as_of: str | None = None):
    """美股取数路由：默认新浪美股（拆股前复权，分红未调整）；
    ``US_MARKET_PROVIDER=eastmoney`` 切回东方财富（代码保留，默认不调用）。
    两个数据源失败均 fail-closed：不做本地算法兜底，不静默降级。

    ``end_date=as_of`` 必须透传：provider 内部先按 start/end 过滤、再取尾部 250 根；
    若只传起点不传截止日，回测会取到「截至今天」的最后 250 根，执行器再按 as_of 截断即剩 0 根。
    """
    import os
    from core import AdjustmentType, FrequencyType
    adj = AdjustmentType.FORWARD if adjustment == "qfq" else AdjustmentType.NONE
    start = _fetch_start(as_of)
    end = as_of
    provider_name = os.environ.get("US_MARKET_PROVIDER", "sina").strip().lower()

    if provider_name == "sina":
        from core.market_data.sina_us import SinaUSDataProvider
        series = SinaUSDataProvider().fetch_klines(
            symbol, start_date=start, end_date=end,
            frequency=FrequencyType.DAILY, adjustment=adj)
    elif provider_name == "eastmoney":
        from core.market_data.eastmoney_provider import EastMoneyDataProvider
        series = EastMoneyDataProvider().fetch_klines(
            symbol, start_date=start, end_date=end,
            frequency=FrequencyType.DAILY, adjustment=adj)
        if series.adjustment != adj:
            raise RuntimeError(f"复权方式不一致：请求 {adj.value}，返回 {series.adjustment.value}")
    else:
        raise RuntimeError(
            f"未知美股数据源 US_MARKET_PROVIDER={provider_name!r}"
            f"（可选 sina / eastmoney），fail-closed")

    if not series.bars:
        raise RuntimeError(f"{symbol} 行情返回为空")
    return series


def _fetch_series_cn(symbol: str, adjustment: str, as_of: str | None = None):
    """用 core 的 TencentDataProvider 拉日线；qfq 严格只接受 qfqday，失败换等价子域后仍失败即报错。"""
    from core import AdjustmentType, FrequencyType
    import core.market_data.tencent_provider as tp

    adj = AdjustmentType.FORWARD if adjustment == "qfq" else AdjustmentType.NONE
    start = _fetch_start(as_of)
    end = as_of

    template = tp._TENCENT_URL
    last_err = None
    for host in _TENCENT_KLINE_HOSTS:
        tp._TENCENT_URL = template.replace("web.ifzq.gtimg.cn", host)
        try:
            series = tp.TencentDataProvider().fetch_klines(
                symbol, start_date=start, end_date=end,
                frequency=FrequencyType.DAILY, adjustment=adj)
            if not series.bars:
                raise RuntimeError(f"{symbol} 行情返回为空")
            if series.adjustment != adj:
                raise RuntimeError(f"复权方式不一致：请求 {adj.value}，返回 {series.adjustment.value}，拒绝混用")
            return series
        except Exception as exc:  # noqa: BLE001 - 记录后尝试下一 host，全部失败再 fail-closed
            last_err = exc
        finally:
            tp._TENCENT_URL = template
    raise RuntimeError(f"腾讯行情源不可用（{symbol} {adjustment}）：{last_err}")


def _import_cn_tz():
    from core.analysis import CN_TZ
    return CN_TZ


def _now_cn():
    return datetime.now(_import_cn_tz())


def _fetch_name(code: str, symbol: str) -> str:
    """从腾讯实时行情接口取中文名（GBK，字段用 ~ 分隔，[1] 为名称）；失败回退代码，不阻断分析。"""
    for host in _TENCENT_QUOTE_HOSTS:
        try:
            url = f"https://{host}/q={symbol}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=HTTP_TIMEOUT).read().decode("gbk", "ignore")
            m = re.search(r'="([^"]+)"', raw)
            if m:
                fields = m.group(1).split("~")
                if len(fields) > 1 and fields[1].strip():
                    return fields[1].strip()
        except Exception:  # noqa: BLE001
            continue
    return code


def _series_to_bars(series) -> list:
    return [{"day": b.date, "open": float(b.open), "high": float(b.high),
             "low": float(b.low), "close": float(b.close), "volume": float(b.volume)}
            for b in series.bars]


#: provider source → 数据源中文名（页面与 API 共用这一份映射，页面不得再写死字符串）。
_SOURCE_LABELS = {"sina": "新浪美股", "eastmoney": "东方财富", "tencent": "腾讯"}


def _derive_adjustment(source: str, adjustment: str, series) -> dict:
    """单一事实来源：由 provider ``source`` + 请求 ``adjustment`` 推导实际生效口径。

    返回 ``adjust / split_adjusted / dividends_adjusted``：
      - sina + qfq       → split_only（仅拆股调整，分红未调）；sina + none → none（真不复权）；
      - tencent/eastmoney + qfq → qfq（前复权，拆股 + 分红均调）；none → none。
    """
    requested = adjustment
    if source == "sina":
        if requested == "qfq":
            return {"adjust": "split_only", "split_adjusted": True, "dividends_adjusted": False}
        return {"adjust": "none", "split_adjusted": False, "dividends_adjusted": False}
    effective = getattr(series.adjustment, "value", requested)
    return {"adjust": effective, "split_adjusted": effective == "qfq",
            "dividends_adjusted": effective == "qfq"}


def _provenance(series, adjustment: str) -> dict:
    last = series.bars[-1]
    raw_hash = last.provenance.raw_payload_hash if getattr(last, "provenance", None) else None
    qr = None
    if getattr(series, "quality_report", None) is not None:
        try:
            qr = series.quality_report.to_dict()
        except Exception:  # noqa: BLE001
            qr = None
    source = getattr(series.source, "value", "tencent")
    derived = _derive_adjustment(source, adjustment, series)
    prov = {
        "source": source,
        "source_label": _SOURCE_LABELS.get(source, source),
        "mode": "live",
        # adjustment = 用户请求值（qfq / none）；adjust = 实际生效方式（split_only / qfq / none）。
        "adjustment": adjustment,
        **derived,
        "fetched_at": getattr(series, "fetched_at", None),
        "raw_payload_sha256": raw_hash,
        "quality_report": qr,
    }
    # 美股新浪拆股核验口径溯源（A 股腾讯路径无这些属性，保持缺省，不影响既有出参）。
    default_note = None
    if source == "sina":
        default_note = ("拆股已调整、分红未调整" if derived["adjust"] == "split_only"
                        else "不复权（原始行情，含拆股跳空与分红）")
    note = getattr(series, "adjustment_note", None) or default_note
    if note:
        prov["adjustment_note"] = note
    if getattr(series, "split_events", None) is not None:
        prov["split_events"] = series.split_events
    if getattr(series, "unresolved_split_warnings", None) is not None:
        prov["unresolved_split_warnings"] = series.unresolved_split_warnings
    if getattr(series, "corporate_action_infos", None) is not None:
        prov["corporate_action_infos"] = series.corporate_action_infos
    if getattr(series, "anomalies", None) is not None:
        prov["anomalies"] = series.anomalies
    if getattr(series, "fetch_range", None) is not None:
        prov["fetch_range"] = series.fetch_range
    return prov


def analyze_stock(code: str, as_of: str | None = None, adjustment: str = "qfq") -> dict:
    from core import analysis as A
    from core.interfaces import DataProviderError, MarketDataError

    InvalidInputError = A.InvalidInputError
    symbol = A.exchange_symbol(code)
    from core.market_data import market as M
    market = "us" if M.is_us_symbol(symbol) else "cn"
    # R67-3：未来 / 不存在的日期在取行情之前就拒绝；FIR-47：美股按美东日期校验（A 股仍北京时间），
    # 北京已跨日、美东未跨日时不得先调用行情提供方。
    as_of = A.parse_as_of(as_of, market=market)
    try:
        series = _fetch_series_for(code, symbol, adjustment, as_of)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"行情获取失败（fail-closed，未降级）：{exc}") from exc

    bars = _series_to_bars(series)
    # 美股名称直接取东财返回的中文名；A 股沿用腾讯实时行情名称
    from core.market_data import market as M
    if M.is_us_symbol(symbol):
        name = getattr(series, "name", None) or code
    else:
        name = _fetch_name(code, symbol)
    prov = _provenance(series, adjustment)
    try:
        doc = A.analyze(code, bars, adjustment=adjustment, provenance=prov,
                        as_of=as_of, name=name)
    except InvalidInputError as exc:
        raise RuntimeError(f"行情数据未通过 core 严格校验：{exc}") from exc
    except (DataProviderError, MarketDataError) as exc:
        raise RuntimeError(f"行情数据错误：{exc}") from exc

    # 扫描列表 / 自选股摘要：每种形态最近一次，与个股页同源。
    doc["summary"] = A.pattern_summary(doc)
    # 兼容字段：引擎标记（NestJS 生产路径校验）、旧前端 K 线格式。
    doc["engine"]["analyzer"] = "real_core"
    doc["engine"]["data_source"] = prov["source"]
    doc["data_length"] = len(doc["bars"])
    doc["latest_date"] = doc["as_of"]
    doc["latest_close"] = doc["bars"][-1][4]
    doc["klines"] = [
        {"date": b[0], "open": b[1], "high": b[2], "low": b[3], "close": b[4], "volume": b[5]}
        for b in doc["bars"]
    ]
    return doc


def analyze_market(as_of: str | None = None) -> dict:
    from core import analysis as A
    as_of = A.parse_as_of(as_of)  # R67-3：同一口径
    series = _fetch_series_cn("sh000001", "none", as_of)
    last_close = float(series.bars[-1].close)
    if not (500 < last_close < 20000):
        raise RuntimeError(f"上证指数收盘价 {last_close} 量级不合理，疑似取到个股，拒绝使用")
    bars = _series_to_bars(series)
    env = A.analyze_market(bars, as_of=as_of)
    if env is None:
        raise RuntimeError("大盘环境分析为空（数据不足）")
    return {"market_env": env, "provenance": _provenance(series, "none"),
            "calendar": A.calendar_info("sh000001", env["as_of"], _now_cn())}


def analyzer_sha256() -> str:
    """本执行器文件自身的 sha256（线上版本自证，见 scripts/v6_fingerprint.py）"""
    import hashlib
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def health_check() -> dict:
    core_sha = None
    try:
        from core import analysis as A  # noqa: F401
        core_ok = True
        version = A.CORE_VERSION
        core_sha = A.core_content_sha256()
    except Exception as exc:  # noqa: BLE001
        core_ok, version = False, str(exc)
    return {
        "core_sha256": core_sha,
        "analyzer_sha256": analyzer_sha256(),
        "status": "ok" if core_ok else "degraded",
        "python_version": sys.version.split()[0],
        "core_installed": core_ok,
        "core_version": version,
        "analyzer": "real_core" if core_ok else "unavailable",
        "adjustment": "qfq",
        "window": 250,
        "fail_closed": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="K线形态分析 - 本地 Python Canonical Core 执行器")
    parser.add_argument("code", nargs="?", help="6位股票代码")
    parser.add_argument("--as-of", dest="as_of", default=None, help="回测截止日 YYYY-MM-DD（不含未来）")
    parser.add_argument("--adjustment", default="qfq", choices=["qfq", "none"], help="复权方式，默认 qfq")
    parser.add_argument("--mode", default="analyze", choices=["analyze", "health", "market"])
    args = parser.parse_args()

    if args.mode == "health":
        print(json.dumps(health_check(), ensure_ascii=False))
        return 0

    if args.as_of is not None and not DATE_RE.match(args.as_of):
        _fail(f"--as-of 必须为 YYYY-MM-DD：{args.as_of!r}")

    if args.mode == "market":
        try:
            print(json.dumps(analyze_market(args.as_of), ensure_ascii=False))
            return 0
        except Exception as exc:  # noqa: BLE001
            _fail(str(exc))

    if not args.code:
        _fail("缺少股票代码参数")
    try:
        from core.market_data import market as M
        M.detect_market(args.code)
    except M.UnknownCodeError as exc:
        _fail(str(exc))

    try:
        result = analyze_stock(args.code, as_of=args.as_of, adjustment=args.adjustment)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        _fail(str(exc), code=args.code)
        return 1


if __name__ == "__main__":
    sys.exit(main())
