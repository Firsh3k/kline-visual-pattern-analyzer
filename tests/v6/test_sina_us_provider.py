"""
新浪美股 provider + 拆股前复权 — 确定性单元测试（不访问网络，CI 可重复）。

覆盖：
  - 解析：正常记录 / 空数组（BRK_B 同款 []）/ 字段缺失 / 非数值 / 乱序与重复日期；
  - 拆股识别三道护栏：价格主判据（6%）、OHLC 同比例（3%）、量能在场（≥1.15）；
    多 n tie-break；未命中大跳空 WARN 边界（BRK.B 2010-01-21 50:1 已知边界固化）；
  - 前复权：单起 / 多起拆股累计倍数，历史价除以倍数、量乘以倍数，最新价不变；
  - 全历史回归：AAPL 三处 + NVDA 两处实测断点，调整后日环比 |Δ| 落在容差内；
    两处误判（2000-09-29 OHLC 离散暴跌、2001-01-02 缩量单位断点）进 WARN 不调整；
  - 执行器路由：默认 sina，US_MARKET_PROVIDER=eastmoney 保留，非法值 fail-closed。

真实新浪网络取数属外部依赖，不在此硬闸门内（见文件末尾的 skip 守卫）。
"""
import json
import os
import sys
from pathlib import Path

import pytest

APP = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "v6", "app-builder"))
if APP not in sys.path:
    sys.path.insert(0, APP)

from core.market_data import sina_us as SU  # noqa: E402
from core.interfaces import MarketDataError  # noqa: E402


def _record(day, o, h, l, c, v, a="0"):
    return {"d": day, "o": str(o), "h": str(h), "l": str(l), "c": str(c),
            "v": str(v), "a": str(a)}


def _bars_from_rows(rows):
    """把纯 dict 行转成 detect_splits 可消费的形态；缺省 OHLC 取收盘价。"""
    out = []
    for r in rows:
        close = r["close"]
        out.append({
            "date": r["date"],
            "open": r.get("open", close),
            "high": r.get("high", r.get("open", close)),
            "low": r.get("low", close),
            "close": close,
            "volume": r["volume"],
        })
    return out


# ---------------------------------------------------------------- 识别规则
class TestDetectSplits:
    def test_plain_uptrend_no_event_no_warn(self):
        rows = [{"date": f"2026-01-{i+1:02d}", "close": 100.0 + i, "volume": 1_000_000}
                for i in range(10)]
        events, warns = SU.detect_splits(rows)
        assert events == [] and warns == []

    def test_4to1_nvda_style_passes_volume_gate(self):
        # NVDA 2021-07-20 实测：r=0.2478，量比 2.32 ≥ 1.15 量能门槛，确认拆股。
        rows = [
            {"date": "2021-07-19", "open": 716.61, "high": 761.68, "low": 714.62,
             "close": 751.19, "volume": 18_726_469},
            {"date": "2021-07-20", "open": 187.30, "high": 188.38, "low": 181.64,
             "close": 186.12, "volume": 43_468_654},
        ]
        events, warns = SU.detect_splits(rows)
        assert len(events) == 1
        ev = events[0]
        assert ev.n == 4
        assert abs(ev.price_ratio - 0.2478) < 1e-4
        assert abs(ev.volume_ratio - 2.3212) < 1e-3
        assert ev.volume_corroborated is True  # 2.32 ≥ 1.15
        assert warns == []

    def test_exact_half_but_low_volume_warns_without_adjustment(self):
        # 2001-01-02 实测：比值精确 0.5、OHLC 同比例，但量比 0.72 < 1.15：
        # 旧数据 2 倍单位断点，不识别、不调整，进 low_volume_unconfirmed WARN。
        rows = [
            {"date": "2001-01-01", "open": 14.69, "high": 15.00, "low": 14.50,
             "close": 14.88, "volume": 10_000_000},
            {"date": "2001-01-02", "open": 7.44, "high": 7.62, "low": 7.28,
             "close": 7.44, "volume": 7_200_000},
        ]
        events, warns = SU.detect_splits(rows)
        assert events == []
        assert len(warns) == 1
        w = warns[0]
        assert w["date"] == "2001-01-02"
        assert w["reason"] == "low_volume_unconfirmed"
        assert w["candidate_n"] == 2
        assert abs(w["price_ratio"] - 0.5) < 1e-4
        assert abs(w["open_ratio"] - 0.5065) < 1e-3
        assert abs(w["high_ratio"] - 0.5080) < 1e-3
        assert abs(w["low_ratio"] - 0.5021) < 1e-3
        assert abs(w["volume_ratio"] - 0.72) < 1e-3

    def test_crash_day_open_close_divergence_warns_without_adjustment(self):
        # 2000-09-29 实测：开盘只跌 43%、收盘跌 52%，OHLC 比值离散 15.8%（>3%）：
        # 纯暴跌，不识别、不调整，进 ohlc_proportionality_failed WARN。
        rows = [
            {"date": "2000-09-28", "open": 49.31, "high": 53.81, "low": 48.13,
             "close": 53.50, "volume": 10_000_000},
            {"date": "2000-09-29", "open": 28.19, "high": 29.00, "low": 25.37,
             "close": 25.75, "volume": 75_800_000},
        ]
        events, warns = SU.detect_splits(rows)
        assert events == []
        assert len(warns) == 1
        w = warns[0]
        assert w["date"] == "2000-09-29"
        assert w["reason"] == "ohlc_proportionality_failed"
        assert abs(w["open_ratio"] - 0.5717) < 1e-3
        assert abs(w["high_ratio"] - 0.5389) < 1e-3
        assert abs(w["low_ratio"] - 0.5271) < 1e-3
        assert abs(w["price_ratio"] - 0.4813) < 1e-3
        assert abs(w["volume_ratio"] - 7.58) < 1e-2

    @pytest.mark.parametrize("prev,cur,n,vr", [
        (645.57, 93.70, 7, 6.01),    # AAPL 2014-06-09 7:1
        (499.23, 129.04, 4, 4.81),   # AAPL 2020-08-31 4:1
        (1208.88, 121.79, 10, 7.62), # NVDA 2024-06-10 10:1
    ])
    def test_registered_ratios_detected(self, prev, cur, n, vr):
        rows = [
            {"date": "2024-06-07", "close": prev, "volume": 10_000_000},
            {"date": "2024-06-10", "close": cur, "volume": 10_000_000 * vr},
        ]
        events, _ = SU.detect_splits(rows)
        assert len(events) == 1
        assert events[0].n == n

    def test_tie_break_picks_minimum_deviation(self):
        # 构造一个更靠近 1/4 而非 1/5 的比值
        rows = [
            {"date": "d1", "close": 100.0, "volume": 1_000_000},
            {"date": "d2", "close": 25.5, "volume": 4_000_000},  # r=0.255，距 1/4 = 2%
        ]
        events, _ = SU.detect_splits(rows)
        assert events[0].n == 4

    def test_price_tolerance_boundary(self):
        inside = [
            {"date": "d1", "close": 100.0, "volume": 1_000_000},
            {"date": "d2", "close": 52.9, "volume": 2_000_000},  # r=0.529，距 0.5 5.8% ≤6%
        ]
        events, _ = SU.detect_splits(inside)
        assert len(events) == 1 and events[0].n == 2

        outside = [
            {"date": "d1", "close": 100.0, "volume": 1_000_000},
            {"date": "d2", "close": 53.6, "volume": 2_000_000},  # r=0.536，距 0.5 7.2% >6%
        ]
        events2, warns2 = SU.detect_splits(outside)
        assert events2 == []
        # r=0.536 跌幅 46.4%，未达 WARN 跌幅阈值 60%，也不告警
        assert warns2 == []

    def test_unmatched_large_gap_warns_but_does_not_adjust(self):
        # BRK.B 2010-01-21 实测 50:1：r=0.0209，量比 5.79；n=50 不在已登记集合 → WARN
        rows = [
            {"date": "2010-01-20", "close": 3472.00, "volume": 2_378_000},
            {"date": "2010-01-21", "close": 72.65, "volume": 13_780_000},
        ]
        events, warns = SU.detect_splits(rows)
        assert events == []
        assert len(warns) == 1
        w = warns[0]
        assert w["date"] == "2010-01-21"
        assert abs(w["price_ratio"] - 0.020925) < 1e-4
        assert abs(w["volume_ratio"] - 5.7948) < 1e-3
        assert w["reason"] == "large_drop_unmatched_split_ratio"

    def test_warn_requires_volume_corroboration(self):
        # 大跌幅但缩量：既不识别也不 WARN（避免把普通暴跌误报成拆股）。
        # r=0.08 不命中任何已登记 1/n；vr=0.5 <1.3 不满足 WARN 佐证。
        rows = [
            {"date": "d1", "close": 100.0, "volume": 10_000_000},
            {"date": "d2", "close": 8.0, "volume": 5_000_000},
        ]
        events, warns = SU.detect_splits(rows)
        assert events == [] and warns == []


# ---------------------------------------------------------------- 前复权
def _bar(date, close, volume, open_=None, high=None, low=None):
    from core.types import (MarketDataBar, DataProvenance, DataSourceType,
                            AdjustmentType, DataQualityFlag)
    prov = DataProvenance(source=DataSourceType.SINA, url="x", fetched_at="",
                          raw_payload_hash="", adjustment_applied=AdjustmentType.FORWARD,
                          quality_flag=DataQualityFlag.ADJUSTED)
    return MarketDataBar(date=date, open=open_ or close, high=high or close,
                         low=low or close, close=close, volume=volume, provenance=prov)


class TestForwardAdjustment:
    def test_single_split_halves_history_doubles_volume(self):
        bars = [
            _bar("2020-08-27", 500.0, 10_000_000),
            _bar("2020-08-28", 499.23, 11_000_000),
            _bar("2020-08-31", 129.04, 53_000_000),  # 4:1 生效日
            _bar("2020-09-01", 130.00, 40_000_000),
        ]
        events, _ = SU.detect_splits(_bars_from_rows(
            [{"date": b.date, "close": b.close, "volume": b.volume} for b in bars]))
        adj = SU.apply_split_forward_adjustment(bars, events)
        # 生效日及之后不变；之前价格 /4，量 *4
        assert adj[2].close == pytest.approx(129.04)
        assert adj[3].close == pytest.approx(130.00)
        assert adj[1].close == pytest.approx(499.23 / 4)
        assert adj[1].volume == pytest.approx(11_000_000 * 4)
        assert adj[0].close == pytest.approx(500.0 / 4)

    def test_multiple_splits_cumulative_factor(self):
        bars = [
            _bar("2014-06-06", 645.0, 1_000_000),   # 两次拆股之前：因子 7*4=28
            _bar("2014-06-09", 93.70, 6_000_000),   # 7:1 生效日
            _bar("2020-08-28", 499.23, 11_000_000), # 7:1 之后、4:1 之前：因子 4
            _bar("2020-08-31", 129.04, 53_000_000), # 4:1 生效日
        ]
        rows = [{"date": b.date, "close": b.close, "volume": b.volume} for b in bars]
        events, _ = SU.detect_splits(_bars_from_rows(rows))
        adj = SU.apply_split_forward_adjustment(bars, events)
        assert adj[0].close == pytest.approx(645.0 / 28)
        assert adj[0].volume == pytest.approx(1_000_000 * 28)
        assert adj[2].close == pytest.approx(499.23 / 4)
        assert adj[3].close == pytest.approx(129.04)

    def test_no_split_returns_equivalent_bars(self):
        bars = [_bar("d1", 100.0, 1_000_000), _bar("d2", 101.0, 1_100_000)]
        adj = SU.apply_split_forward_adjustment(bars, [])
        assert [b.close for b in adj] == [100.0, 101.0]


# ---------------------------------------------------------------- 实测断点回归
class TestRealBreakpointRegression:
    """以实测原始行情片段为输入（不联网），验证全历史调整后断点不再出现拆股式跳空。"""

    def _adjusted_gap(self, prev_day, prev_close, cur_day, cur_close, vol_ratio):
        bars = [
            _bar(prev_day, prev_close, 10_000_000),
            _bar(cur_day, cur_close, 10_000_000 * vol_ratio),
        ]
        rows = [{"date": b.date, "close": b.close, "volume": b.volume} for b in bars]
        events, warns = SU.detect_splits(_bars_from_rows(rows))
        adj = SU.apply_split_forward_adjustment(bars, events)
        gap = abs(adj[1].close - adj[0].close) / adj[0].close
        return events, warns, gap

    def test_aapl_1987_2to1(self):
        events, _, gap = self._adjusted_gap("1987-06-15", 78.50, "1987-06-16", 41.50, 1.32)
        assert events[0].n == 2
        # 该断点原始 r=0.5287 距 1/2 偏差 5.73%（除权日正常波动残留），放宽到识别容差 6%
        assert gap < 0.06

    def test_aapl_2014_7to1(self):
        events, _, gap = self._adjusted_gap("2014-06-06", 645.57, "2014-06-09", 93.70, 6.01)
        assert events[0].n == 7
        assert gap < 0.05

    def test_aapl_2020_4to1(self):
        events, _, gap = self._adjusted_gap("2020-08-28", 499.23, "2020-08-31", 129.04, 4.81)
        assert events[0].n == 4
        assert gap < 0.05

    def test_nvda_2021_4to1(self):
        events, _, gap = self._adjusted_gap("2021-07-19", 751.19, "2021-07-20", 186.12, 2.32)
        assert events[0].n == 4
        assert gap < 0.05

    def test_nvda_2024_10to1(self):
        events, _, gap = self._adjusted_gap("2024-06-07", 1208.88, "2024-06-10", 121.79, 7.62)
        assert events[0].n == 10
        assert gap < 0.05

    def test_brk_2010_50to1_remains_unadjusted_warned(self):
        # n=50 不在已登记集合：不识别、不调整，WARN 留痕（已知边界，交人工复核）。
        events, warns, gap = self._adjusted_gap("2010-01-20", 3472.00,
                                               "2010-01-21", 72.65, 5.79)
        assert events == []
        assert warns and warns[0]["date"] == "2010-01-21"
        assert gap > 0.90  # 未调整，跳空原样保留


# ---------------------------------------------------------------- Provider（mock HTTP）
def _provider(monkeypatch, handler):
    monkeypatch.setattr(SU, "_http_get", handler)
    return SU.SinaUSDataProvider()


def _payload(records):
    return json.dumps(records, ensure_ascii=False)


class TestSinaUSProvider:
    def test_parse_normal_series_meta(self, monkeypatch):
        records = [
            _record("2026-11-24", 340.0, 348.0, 338.0, 345.0, 50_000_000),
            _record("2026-11-25", 346.0, 352.0, 344.0, 349.0, 60_000_000),
        ]
        seen = []

        def handler(url, timeout=20):
            seen.append(url)
            return _payload(records)

        p = _provider(monkeypatch, handler)
        series = p.fetch_klines("usAAPL")
        assert "symbol=AAPL" in seen[0]
        assert series.source == SU.DataSourceType.SINA
        assert series.adjustment_label == "split_only"
        assert series.adjustment_note == "拆股已调整、分红未调整"
        assert series.trading_calendar == "NASDAQ"
        assert len(series.bars) == 2
        b = series.bars[-1]
        assert (b.open, b.close, b.high, b.low) == (346.0, 349.0, 352.0, 344.0)
        assert b.provenance.source == SU.DataSourceType.SINA
        assert b.provenance.quality_flag == SU.DataQualityFlag.ADJUSTED
        assert series.split_events == []
        assert series.unresolved_split_warnings == []

    def test_empty_array_fail_closed(self, monkeypatch):
        # 新浪对无代码返回 []（实测 BRK_B 即空数组）；空序列 fail-closed，不兜底。
        p = _provider(monkeypatch, lambda url, timeout=20: "[]")
        with pytest.raises(MarketDataError, match="空 K 线数组"):
            p.fetch_klines("usAAPL")

    def test_missing_field_fail_closed(self, monkeypatch):
        rec = _record("2026-11-25", 346.0, 352.0, 344.0, 349.0, 60_000_000)
        del rec["c"]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload([rec]))
        with pytest.raises(MarketDataError, match="缺少字段 c"):
            p.fetch_klines("usAAPL")

    def test_non_numeric_fail_closed(self, monkeypatch):
        rec = _record("2026-11-25", 346.0, 352.0, 344.0, "abc", 60_000_000)
        p = _provider(monkeypatch, lambda url, timeout=20: _payload([rec]))
        with pytest.raises(MarketDataError, match="非数值"):
            p.fetch_klines("usAAPL")

    def test_unsorted_and_duplicate_dates_normalized(self, monkeypatch):
        records = [
            _record("2026-11-25", 346.0, 352.0, 344.0, 349.0, 60_000_000),
            _record("2026-11-24", 340.0, 348.0, 338.0, 345.0, 50_000_000),
            _record("2026-11-24", 341.0, 349.0, 339.0, 346.0, 51_000_000),  # 重复：保留最后一根
        ]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        series = p.fetch_klines("usAAPL")
        dates = [b.date for b in series.bars]
        assert dates == sorted(dates)
        assert len(series.bars) == 2
        dup = next(b for b in series.bars if b.date == "2026-11-24")
        assert dup.close == 346.0  # 后出现的覆盖

    def test_dot_ticker_passes_through_to_url(self, monkeypatch):
        records = [_record("2026-11-25", 70.0, 72.0, 69.0, 71.0, 1_000_000)]
        seen = []

        def handler(url, timeout=20):
            seen.append(url)
            return _payload(records)

        p = _provider(monkeypatch, handler)
        series = p.fetch_klines("usBRK.B")
        assert "symbol=BRK.B" in seen[0]
        assert series.symbol == "usBRK.B"
        assert series.trading_calendar == "NYSE"

    def test_tail_250_slice(self, monkeypatch):
        records = [_record(f"2025-{ (i//30)+1:02d}-{(i%30)+1:02d}", 100 + i, 101 + i,
                           99 + i, 100 + i, 1_000_000) for i in range(300)]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        series = p.fetch_klines("usAAPL")
        assert len(series.bars) == 250
        assert series.bars[-1].date == records[-1]["d"]
        assert series.bars[0].date == records[50]["d"]

    def test_non_us_symbol_rejected(self, monkeypatch):
        p = _provider(monkeypatch, lambda url, timeout=20: "[]")
        with pytest.raises(MarketDataError, match="仅服务美股"):
            p.fetch_klines("sh600519")

    def test_unresolved_warning_attached_to_series(self, monkeypatch):
        # 未命中已登记倍数的大跳空（仿 BRK.B 50:1 形态）：不识别、不调整，WARN 挂在 series 上。
        # 日期落在已核实年份内，避免触发美股日历 2010 未核实 fail-closed。
        records = [
            _record("2026-11-24", 100.0, 101.0, 99.0, 100.0, 2_378_000),
            _record("2026-11-25", 2.09, 2.2, 2.0, 2.09, 13_780_000),
        ]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        series = p.fetch_klines("usBRK.B")
        assert series.split_events == []
        assert len(series.unresolved_split_warnings) == 1
        assert series.unresolved_split_warnings[0]["date"] == "2026-11-25"
        assert series.unresolved_split_warnings[0]["reason"] == "large_drop_unmatched_split_ratio"


# ---------------------------------------------------------------- 执行器路由
class TestExecutorRouting:
    def _analyzer(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("app_builder_python_analyzer",
                                                       APP + "/python_analyzer.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_default_provider_is_sina(self, monkeypatch):
        mod = self._analyzer()
        monkeypatch.delenv("US_MARKET_PROVIDER", raising=False)
        calls = []

        class FakeSina:
            def fetch_klines(self, *a, **k):
                calls.append(("sina", a, k))
                return _stub_series()

        class FakeEM:
            def fetch_klines(self, *a, **k):
                calls.append(("eastmoney", a, k))
                return _stub_series()

        import core.market_data.sina_us as su_mod
        monkeypatch.setattr(su_mod, "SinaUSDataProvider", FakeSina)
        from core.market_data import eastmoney_provider as em_mod
        monkeypatch.setattr(em_mod, "EastMoneyDataProvider", FakeEM)

        series = mod._fetch_series_us("usAAPL", "qfq")
        assert [c[0] for c in calls] == ["sina"]
        assert series.source.value == "sina"

    def test_eastmoney_opt_in_via_env(self, monkeypatch):
        mod = self._analyzer()
        monkeypatch.setenv("US_MARKET_PROVIDER", "eastmoney")
        calls = []

        class FakeEM:
            def fetch_klines(self, *a, **k):
                calls.append(("eastmoney", a, k))
                return _stub_series(adjustment_label=None, source="eastmoney")

        from core.market_data import eastmoney_provider as em_mod
        monkeypatch.setattr(em_mod, "EastMoneyDataProvider", FakeEM)
        series = mod._fetch_series_us("usAAPL", "qfq")
        assert [c[0] for c in calls] == ["eastmoney"]
        assert series.source.value == "eastmoney"

    def test_unknown_provider_fail_closed(self, monkeypatch):
        mod = self._analyzer()
        monkeypatch.setenv("US_MARKET_PROVIDER", "yahoo")
        with pytest.raises(RuntimeError, match="未知美股数据源"):
            mod._fetch_series_us("usAAPL", "qfq")


def _stub_series(adjustment_label="split_only", source="sina"):
    from core.types import (MarketDataSeries, DataSourceType, AdjustmentType,
                            FrequencyType, DataProvenance, DataQualityFlag, MarketDataBar)
    src = DataSourceType(source)
    prov = DataProvenance(source=src, url="x", fetched_at="",
                          raw_payload_hash="", adjustment_applied=AdjustmentType.FORWARD,
                          quality_flag=DataQualityFlag.ADJUSTED)
    bars = [MarketDataBar(date="2026-11-25", open=346.0, high=352.0, low=344.0,
                          close=349.0, volume=60_000_000, provenance=prov)]
    series = MarketDataSeries(symbol="usAAPL", name="AAPL", frequency=FrequencyType.DAILY,
                              adjustment=AdjustmentType.FORWARD, trading_calendar="NASDAQ",
                              source=src, fetched_at="", bars=bars)
    if adjustment_label:
        series.adjustment_label = adjustment_label
        series.split_events = []
        series.unresolved_split_warnings = []
    return series


# ---------------------------------------------------------------- 联网冒烟（非阻塞）
@pytest.mark.skipif(os.environ.get("SKIP_NETWORK_TESTS") == "1",
                     reason="联网冒烟用例，SKIP_NETWORK_TESTS=1 跳过")
class TestSinaUSLiveSmoke:
    def test_aapl_full_history_tail_250(self):
        series = SU.SinaUSDataProvider().fetch_klines("usAAPL")
        assert len(series.bars) == 250
        assert series.bars[0].date < series.bars[-1].date
        assert series.source == SU.DataSourceType.SINA
        assert series.adjustment_label == "split_only"

    def test_aapl_events_exactly_three_false_positives_warned(self):
        # 全历史回归：AAPL 仅 1987 / 2014 / 2020 三起真拆股；两处误判进 WARN。
        series = SU.SinaUSDataProvider().fetch_klines("usAAPL")
        dates = [e["date"] for e in series.split_events]
        assert dates == ["1987-06-16", "2014-06-09", "2020-08-31"]
        warn_by_date = {w["date"]: w for w in series.unresolved_split_warnings}
        assert "2000-09-29" in warn_by_date
        assert warn_by_date["2000-09-29"]["reason"] == "ohlc_proportionality_failed"
        assert "2001-01-02" in warn_by_date
        assert warn_by_date["2001-01-02"]["reason"] == "low_volume_unconfirmed"
        for warn in warn_by_date.values():
            assert warn["price_ratio"] is not None
            assert warn["open_ratio"] is not None
            assert warn["high_ratio"] is not None
            assert warn["low_ratio"] is not None

    def test_nvda_two_events_live(self):
        series = SU.SinaUSDataProvider().fetch_klines("usNVDA")
        dates = [e["date"] for e in series.split_events]
        assert dates == ["2021-07-20", "2024-06-10"]

    def test_brk_dot_b_live(self):
        series = SU.SinaUSDataProvider().fetch_klines("usBRK.B")
        assert len(series.bars) == 250
        assert series.symbol == "usBRK.B"
        assert series.split_events == []
        reasons = [w["reason"] for w in series.unresolved_split_warnings]
        assert reasons == ["large_drop_unmatched_split_ratio"]
