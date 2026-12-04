"""
新浪美股 provider + 拆股「候选 → 注册表核验 → 调整」三段架构 — 确定性单元测试（不联网）。

覆盖：
  - 候选段：价格比接近 1/n / 放量大跌 / 显著跳空只产出候选，不改价格；
  - 核验段：注册表命中 + 源有未调整断点 → confirmed；注册表有但源站已调 → info；
    注册表有但落入缺口 → unverifiable_gap；候选未命中注册表 → unverified_candidate；
  - 调整段：仅 confirmed 事件前复权（历史价除累计倍数、量乘倍数，最新价不变）；
  - provider：解析 / 空数组 fail-closed / end_date 过滤 / none 真不复权 /
    窗口内未核验候选 fail-closed / fetch_range 元信息；
  - 执行器：end_date 透传；provenance 由 source + adjust 单一推导（sina/eastmoney 双模式）。

真实新浪网络取数属外部依赖，见文件末尾的 skip 守卫（SKIP_NETWORK_TESTS=1 跳过）。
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
from core.market_data import us_corporate_actions as CA  # noqa: E402
from core.interfaces import MarketDataError  # noqa: E402


def _record(day, o, h, l, c, v, a="0"):
    return {"d": day, "o": str(o), "h": str(h), "l": str(l), "c": str(c),
            "v": str(v), "a": str(a)}


def _rows(pairs):
    """把 [(date, close, volume, open, high, low), ...] 转成核验段可消费的行。"""
    out = []
    for item in pairs:
        date, close, volume = item[0], item[1], item[2]
        open_ = item[3] if len(item) > 3 else close
        high = item[4] if len(item) > 4 else open_
        low = item[5] if len(item) > 5 else close
        out.append({"date": date, "open": open_, "high": high, "low": low,
                     "close": close, "volume": volume})
    return out


# ---------------------------------------------------------------- 候选段
class TestCandidateSegment:
    def test_plain_uptrend_no_candidate(self):
        rows = [{"date": f"2026-01-{i+1:02d}", "close": 100.0 + i, "volume": 1_000_000}
                for i in range(10)]
        assert SU.detect_split_candidates(rows) == []

    def test_synthetic_half_crash_is_only_a_candidate(self):
        # 合成行情：开盘 / 收盘同时腰斩、量比 1.5，无任何公司行动记录。
        # 旧护栏会直判 2:1；新架构下只能是候选，核验未命中注册表 → 不复权 + 异常提示。
        rows = _rows([
            ("2026-11-24", 100.0, 10_000_000, 100.0, 101.0, 99.0),
            ("2026-11-25", 50.0, 15_000_000, 50.0, 51.0, 49.0),
        ])
        candidates = SU.detect_split_candidates(rows)
        assert len(candidates) == 1
        c = candidates[0]
        assert c["date"] == "2026-11-25"
        assert abs(c["price_ratio"] - 0.5) < 1e-6
        assert abs(c["volume_ratio"] - 1.5) < 1e-3

        events, warns, infos = SU.verify_actions(rows, "AAPL")
        assert events == []                      # 未核验：不产生复权事件
        assert infos == []
        assert len(warns) == 1
        assert warns[0]["reason"] == "unverified_candidate"

    def test_aapl_2000_raw_sample_candidate_registry_confirmed(self):
        # 实测样本：2000-06-20 收 101.25 → 06-21 收 55.63（r=.5494、r_o=.5127、量比 .98）。
        # 量比 0.98 < 1.15、开收差 0.037 > 0.03：旧价格 + 量能护栏会漏掉它；
        # 新架构下注册表命中且源有断点 → confirmed，与量能 / OHLC 护栏解耦。
        rows = _rows([
            ("2000-06-20", 101.25, 17_922_000, 98.50, 103.94, 98.37),
            ("2000-06-21", 55.63, 17_500_000, 50.50, 56.94, 50.31),
        ])
        events, warns, infos = SU.verify_actions(rows, "AAPL")
        assert len(events) == 1
        ev = events[0]
        assert ev.date == "2000-06-21"
        assert ev.n == 2
        assert abs(ev.price_ratio - 0.5494) < 1e-4
        assert abs(ev.volume_ratio - 0.9765) < 1e-3
        assert warns == [] and infos == []

    def test_aapl_20000621_open_and_close_provenance_split(self):
        # 2000-06-21：2:1 拆股当天还有真实暴涨。复权正确性只看开盘口径；收盘口径 >6% 是当日
        # 真实涨幅，不是复权错误。原始样本（新浪核实）：06-20 收 101.25；06-21 开 50.50、收 55.63。
        rows = _rows([
            ("2000-06-20", 101.25, 17_922_000, 98.50, 103.94, 98.37),
            ("2000-06-21", 55.63, 17_500_000, 50.50, 56.94, 50.31),
        ])
        events, warns, infos = SU.verify_actions(rows, "AAPL")
        assert len(events) == 1
        ev = events[0]
        assert ev.n == 2
        # 开盘口径：复权后前收 50.625，open 50.50 → 偏差约 0.25% <2%（复权正确）。
        assert ev.open_based_gap() is not None
        assert ev.open_based_gap() <= 0.02
        # 收盘口径：复权后前收 50.625，收 55.63 → +9.89% >6%（当日真实涨幅，不得据此判复权错误）。
        assert ev.close_based_gap() > 0.06
        # 对照：open→close 当日真实涨幅 +10.16%。
        assert abs(55.63 / 50.50 - 1.1016) < 1e-3


# ---------------------------------------------------------------- 核验段
class TestVerifyActions:
    def test_registry_hit_with_breakpoint_confirmed(self):
        # 注册表命中（AAPL 2014-06-09 7:1）+ 源存在未调整断点 → 完成调整。
        rows = _rows([
            ("2014-06-06", 645.57, 10_000_000),
            ("2014-06-09", 93.70, 60_100_000),
        ])
        events, warns, infos = SU.verify_actions(rows, "AAPL")
        assert len(events) == 1
        assert events[0].n == 7
        assert warns == [] and infos == []

    def test_registry_hit_no_breakpoint_source_pre_adjusted(self):
        # 注册表命中但相邻两日收盘比 ≈1（源站已自行调整）→ 不动价格，记 info。
        rows = _rows([
            ("2024-06-07", 120.0, 10_000_000),
            ("2024-06-10", 121.0, 12_000_000),  # r≈1.008，无断点
        ])
        events, warns, infos = SU.verify_actions(rows, "NVDA")
        assert events == []
        assert warns == []
        assert len(infos) == 1
        assert infos[0]["reason"] == "source_pre_adjusted"
        assert infos[0]["registry"]["ex_date"] == "2024-06-10"

    def test_registry_hit_inside_gap_unverifiable(self):
        # 注册表有 2005-02-28 拆股，但该日不在源数据内（缺口两侧各一根）→ unverifiable_gap。
        rows = _rows([
            ("2004-12-31", 32.20, 9_949_600),
            ("2007-03-19", 91.13, 8_000_000),
        ])
        events, warns, infos = SU.verify_actions(rows, "AAPL")
        assert events == []
        assert infos == []
        assert len(warns) == 1
        w = warns[0]
        assert w["reason"] == "unverifiable_gap"
        assert w["registry"]["ex_date"] == "2005-02-28"
        assert w["gap_prev_date"] == "2004-12-31"
        assert w["gap_next_date"] == "2007-03-19"
        assert w["gap_days"] == 808

    def test_unverified_candidate_outside_registry(self):
        rows = _rows([
            ("2000-09-28", 53.50, 10_000_000, 49.31, 53.81, 48.13),
            ("2000-09-29", 25.75, 75_800_000, 28.19, 29.00, 25.37),
        ])
        events, warns, _ = SU.verify_actions(rows, "AAPL")
        assert events == []
        assert warns[0]["reason"] == "unverified_candidate"
        assert warns[0]["date"] == "2000-09-29"

    def test_nvda_2021_4to1_confirmed(self):
        rows = _rows([
            ("2021-07-19", 751.19, 18_726_469, 716.61, 761.68, 714.62),
            ("2021-07-20", 186.12, 43_468_654, 187.30, 188.38, 181.64),
        ])
        events, warns, _ = SU.verify_actions(rows, "NVDA")
        assert len(events) == 1 and events[0].n == 4
        assert warns == []

    def test_brk_2010_50to1_confirmed_after_registry(self):
        # 50:1 已入注册表：源有断点 → confirmed 并按 /50 调整（旧轮因集合无 50 仅 WARN）。
        rows = _rows([
            ("2010-01-20", 3472.00, 2_378_000, 3376.00, 3502.50, 3340.00),
            ("2010-01-21", 72.65, 13_780_000, 71.13, 73.43, 70.51),
        ])
        events, warns, _ = SU.verify_actions(rows, "BRK.B")
        assert len(events) == 1
        assert events[0].n == 50
        assert warns == []

    def test_registry_covers_required_universe(self):
        # 注册表至少覆盖 AAPL 5 次、NVDA 2 次、BRK.B 1 次，且来源字段齐全。
        for ticker, expected in [("AAPL", 5), ("NVDA", 2), ("BRK.B", 1)]:
            actions = CA.actions_for(ticker)
            assert len(actions) == expected
            for a in actions:
                assert a.source_url.startswith("http")
                assert a.retrieved_at
                assert a.ratio_n > 1


# ---------------------------------------------------------------- 调整段
def _bar(date, close, volume, open_=None, high=None, low=None):
    from core.types import (MarketDataBar, DataProvenance, DataSourceType,
                            AdjustmentType, DataQualityFlag)
    prov = DataProvenance(source=DataSourceType.SINA, url="x", fetched_at="",
                          raw_payload_hash="", adjustment_applied=AdjustmentType.FORWARD,
                          quality_flag=DataQualityFlag.ADJUSTED)
    return MarketDataBar(date=date, open=open_ or close, high=high or close,
                         low=low or close, close=close, volume=volume, provenance=prov)


def _event(date, n, prev_close, close):
    return SU.SplitEvent(
        date=date, prev_close=prev_close, close=close,
        price_ratio=close / prev_close, open_ratio=None, volume_ratio=None,
        n=n, price_deviation=0.0, source_title="test", source_url="https://example.com")


class TestForwardAdjustment:
    def test_single_split_halves_history_doubles_volume(self):
        bars = [
            _bar("2020-08-27", 500.0, 10_000_000),
            _bar("2020-08-28", 499.23, 11_000_000),
            _bar("2020-08-31", 129.04, 53_000_000),
            _bar("2020-09-01", 130.00, 40_000_000),
        ]
        events = [_event("2020-08-31", 4, 499.23, 129.04)]
        adj = SU.apply_split_forward_adjustment(bars, events)
        assert adj[2].close == pytest.approx(129.04)
        assert adj[3].close == pytest.approx(130.00)
        assert adj[1].close == pytest.approx(499.23 / 4)
        assert adj[1].volume == pytest.approx(11_000_000 * 4)
        assert adj[0].close == pytest.approx(500.0 / 4)

    def test_multiple_splits_cumulative_factor(self):
        bars = [
            _bar("2014-06-06", 645.0, 1_000_000),
            _bar("2014-06-09", 93.70, 6_000_000),
            _bar("2020-08-28", 499.23, 11_000_000),
            _bar("2020-08-31", 129.04, 53_000_000),
        ]
        events = [_event("2014-06-09", 7, 645.0, 93.70),
                  _event("2020-08-31", 4, 499.23, 129.04)]
        adj = SU.apply_split_forward_adjustment(bars, events)
        assert adj[0].close == pytest.approx(645.0 / 28)
        assert adj[0].volume == pytest.approx(1_000_000 * 28)
        assert adj[2].close == pytest.approx(499.23 / 4)
        assert adj[3].close == pytest.approx(129.04)

    def test_no_split_returns_equivalent_bars(self):
        bars = [_bar("d1", 100.0, 1_000_000), _bar("d2", 101.0, 1_100_000)]
        adj = SU.apply_split_forward_adjustment(bars, [])
        assert [b.close for b in adj] == [100.0, 101.0]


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
        assert series.fetch_range["first"] == "2026-11-24"
        assert series.fetch_range["last"] == "2026-11-25"

    def test_end_date_filter_excludes_future_bars(self, monkeypatch):
        records = [
            _record("2024-02-28", 100.0, 101.0, 99.0, 100.0, 1_000_000),
            _record("2024-02-29", 101.0, 102.0, 100.0, 101.0, 1_000_000),
            _record("2024-03-01", 102.0, 103.0, 101.0, 102.0, 1_000_000),
            _record("2024-03-04", 103.0, 104.0, 102.0, 103.0, 1_000_000),
        ]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        series = p.fetch_klines("usAAPL", start_date="2024-01-01",
                                end_date="2024-03-01")
        dates = [b.date for b in series.bars]
        assert dates == ["2024-02-28", "2024-02-29", "2024-03-01"]
        assert series.fetch_range["requested_end"] == "2024-03-01"

    def test_end_date_filters_to_empty_fail_closed(self, monkeypatch):
        records = [_record("2026-11-25", 346.0, 352.0, 344.0, 349.0, 60_000_000)]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        with pytest.raises(MarketDataError, match="日期过滤后无 K 线"):
            p.fetch_klines("usAAPL", start_date="2020-01-01", end_date="2000-01-01")

    def test_none_adjustment_keeps_raw_prices(self, monkeypatch):
        records = [
            _record("2020-08-28", 499.23, 500.0, 498.0, 499.23, 11_000_000),
            _record("2020-08-31", 129.04, 130.0, 128.0, 129.04, 53_000_000),
        ]
        from core import AdjustmentType
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        series = p.fetch_klines("usAAPL", adjustment=AdjustmentType.NONE)
        assert series.adjustment_label == "none"
        assert series.adjustment_note == "不复权（原始行情，含拆股跳空与分红）"
        assert series.split_events == []
        # 原始腰斩价格原样保留，不复权。
        assert series.bars[1].close == pytest.approx(129.04)

    def test_empty_array_fail_closed(self, monkeypatch):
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
            _record("2026-11-24", 341.0, 349.0, 339.0, 346.0, 51_000_000),
        ]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        series = p.fetch_klines("usAAPL")
        dates = [b.date for b in series.bars]
        assert dates == sorted(dates)
        assert len(series.bars) == 2
        dup = next(b for b in series.bars if b.date == "2026-11-24")
        assert dup.close == 346.0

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
        from datetime import date, timedelta
        records = []
        for i in range(300):
            d = (date(2025, 1, 1) + timedelta(days=i)).isoformat()
            records.append(_record(d, 100 + i, 101 + i, 99 + i, 100 + i, 1_000_000))
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        series = p.fetch_klines("usAAPL")
        assert len(series.bars) == 250
        assert series.bars[-1].date == records[-1]["d"]
        assert series.bars[0].date == records[50]["d"]

    def test_non_us_symbol_rejected(self, monkeypatch):
        p = _provider(monkeypatch, lambda url, timeout=20: "[]")
        with pytest.raises(MarketDataError, match="仅服务美股"):
            p.fetch_klines("sh600519")

    def test_unverified_in_window_fail_closed(self, monkeypatch):
        # 窗口内（仅两根）未核验候选：fail-closed 抛错，阻断形态结论，不照常出结果。
        records = [
            _record("2026-11-24", 100.0, 101.0, 99.0, 100.0, 10_000_000),
            _record("2026-11-25", 50.0, 51.0, 49.0, 50.0, 15_000_000),
        ]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        with pytest.raises(MarketDataError, match="未核验拆股断点"):
            p.fetch_klines("usAAPL")

    def test_registry_gap_day_inside_window_fail_closed(self, monkeypatch):
        # BUG-1：注册表已核验的拆股日（2020-08-31）源数据缺这天，且落在窗口 [08-28, 09-01] 内
        # → 按日期范围判定阻断，错误信息带该日期；不出形态结论。
        records = [
            _record("2020-08-28", 499.23, 500.0, 498.0, 499.23, 11_000_000),
            _record("2020-09-01", 130.04, 131.0, 129.0, 130.04, 53_000_000),
        ]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        with pytest.raises(MarketDataError, match="2020-08-31") as exc:
            p.fetch_klines("usAAPL", end_date="2020-09-01")
        assert "窗口" in str(exc.value)

    def test_registry_gap_day_outside_window_not_blocked(self, monkeypatch):
        # BUG-1 防误杀：同一缺口日落在尾部 250 根窗口之外 → 正常出结论、250 根、形态不阻断。
        from datetime import date, timedelta
        old = [
            _record("2020-08-28", 499.23, 500.0, 498.0, 499.23, 11_000_000),
            _record("2020-09-01", 130.04, 131.0, 129.0, 130.04, 53_000_000),
        ]
        recent = []
        d = date(2026, 11, 25)
        while len(recent) < 252:
            if d.weekday() < 5:
                recent.append(_record(d.isoformat(), 100.0, 101.0, 99.0, 100.0, 1_000_000))
            d -= timedelta(days=1)
        recent.reverse()
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(old + recent))
        series = p.fetch_klines("usAAPL")
        assert len(series.bars) == 250
        # 缺口日在窗口起点之前，未被阻断。
        assert series.bars[0].date > "2020-09-01"
        gap_warn = next(w for w in series.unresolved_split_warnings if w["date"] == "2020-08-31")
        assert gap_warn["reason"] == "unverifiable_gap"

    def test_window_spans_data_gap_fail_closed(self, monkeypatch):
        # BUG-1：窗口内相邻两根间隔 >20 个自然日（跨过源数据洞）→ 同样 fail-closed。
        records = [
            _record("2026-10-01", 100.0, 101.0, 99.0, 100.0, 1_000_000),
            _record("2026-11-01", 101.0, 102.0, 100.0, 101.0, 1_000_000),
        ]
        p = _provider(monkeypatch, lambda url, timeout=20: _payload(records))
        with pytest.raises(MarketDataError, match="跨源数据缺口"):
            p.fetch_klines("usAAPL")

    def test_future_split_does_not_rewrite_prior_backtest(self, monkeypatch):
        # BUG-2：as_of=2024-06-07 时，2024-06-10 的 10:1 拆股不得进入复权因子。
        # A（数据只到 06-07）与 B（追加 06-10 拆股日）的 K 线 / 末根收盘 / data_hash /
        # result_sha256 / 形态分数必须完全一致。
        from core import analysis as AN
        from core.market_data import us_calendar as uc

        days = uc.get_trading_days("2023-01-01", "2024-06-07")[-250:]
        base = [_record(d, 1200.0, 1201.0, 1199.0, 1200.0, 1_000_000) for d in days]
        extra = _record("2024-06-10", 121.79, 122.0, 120.0, 121.79, 7_620_000)

        pA = _provider(monkeypatch, lambda url, timeout=20: _payload(base))
        sA = pA.fetch_klines("usNVDA", start_date="2023-01-01", end_date="2024-06-07")
        pB = _provider(monkeypatch, lambda url, timeout=20: _payload(base + [extra]))
        sB = pB.fetch_klines("usNVDA", start_date="2023-01-01", end_date="2024-06-07")

        def tuples(s):
            return [(b.date, b.open, b.high, b.low, b.close, b.volume) for b in s.bars]

        assert tuples(sA) == tuples(sB)
        # 历史价没有被未来 10:1 除下去（末根仍是 1200.0，而非 120.0）。
        assert sA.bars[-1].close == pytest.approx(1200.0)
        assert sB.bars[-1].close == pytest.approx(1200.0)

        def rows(s):
            return [{"day": b.date, "open": b.open, "high": b.high, "low": b.low,
                      "close": b.close, "volume": b.volume} for b in s.bars]

        rA, rB = rows(sA), rows(sB)
        assert AN.data_hash(rA) == AN.data_hash(rB)
        dA = AN.analyze("NVDA", rA, adjustment="qfq",
                        provenance={"source": "sina"}, as_of="2024-06-07")
        dB = AN.analyze("NVDA", rB, adjustment="qfq",
                        provenance={"source": "sina"}, as_of="2024-06-07")
        assert dA["core"]["result_sha256"] == dB["core"]["result_sha256"]
        assert dA["signals"]["dominant"] == dB["signals"]["dominant"]
        # 被排除的未来事件记 info（future_action_excluded），不算异常、不阻断。
        excluded = [i for i in sB.corporate_action_infos
                    if i["reason"] == "future_action_excluded"]
        assert len(excluded) == 1 and excluded[0]["date"] == "2024-06-10"

    def test_split_effective_on_or_after_ex_date(self, monkeypatch):
        # BUG-2 反向：as_of=2024-06-10（拆股当天/之后）时，该拆股必须生效——
        # 之前历史除 10，当日价格对齐新份额。
        from core.market_data import us_calendar as uc
        days = uc.get_trading_days("2023-01-01", "2024-06-07")[-250:]
        base = [_record(d, 1200.0, 1201.0, 1199.0, 1200.0, 1_000_000) for d in days]
        extra = _record("2024-06-10", 121.79, 122.0, 120.0, 121.79, 7_620_000)

        p = _provider(monkeypatch, lambda url, timeout=20: _payload(base + [extra]))
        s = p.fetch_klines("usNVDA", start_date="2023-01-01", end_date="2024-06-10")
        assert s.bars[-1].date == "2024-06-10"
        assert s.bars[-1].close == pytest.approx(121.79)
        assert s.bars[0].close == pytest.approx(1200.0 / 10)


# ---------------------------------------------------------------- 执行器路由 / 口径
class TestExecutorRouting:
    def _analyzer(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("app_builder_python_analyzer",
                                                       APP + "/python_analyzer.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_end_date_passed_through_us_sina(self, monkeypatch):
        mod = self._analyzer()
        monkeypatch.delenv("US_MARKET_PROVIDER", raising=False)
        calls = []

        class FakeSina:
            def fetch_klines(self, *a, **k):
                calls.append(k)
                return _stub_series()

        import core.market_data.sina_us as su_mod
        monkeypatch.setattr(su_mod, "SinaUSDataProvider", FakeSina)
        mod._fetch_series_us("usAAPL", "qfq", as_of="2024-03-01")
        assert calls[0]["end_date"] == "2024-03-01"
        assert calls[0]["start_date"]

    def test_end_date_passed_through_eastmoney(self, monkeypatch):
        mod = self._analyzer()
        monkeypatch.setenv("US_MARKET_PROVIDER", "eastmoney")
        calls = []

        class FakeEM:
            def fetch_klines(self, *a, **k):
                calls.append(k)
                return _stub_series(source="eastmoney", adjustment_label=None)

        from core.market_data import eastmoney_provider as em_mod
        monkeypatch.setattr(em_mod, "EastMoneyDataProvider", FakeEM)
        mod._fetch_series_us("usAAPL", "qfq", as_of="2024-03-01")
        assert calls[0]["end_date"] == "2024-03-01"

    def test_end_date_passed_through_cn(self, monkeypatch):
        mod = self._analyzer()
        calls = []

        class FakeTencent:
            def fetch_klines(self, *a, **k):
                calls.append(k)
                return _stub_series(source="tencent", adjustment_label=None)

        import core.market_data.tencent_provider as tp
        monkeypatch.setattr(tp, "TencentDataProvider", FakeTencent)
        mod._fetch_series_cn("sh600519", "qfq", as_of="2024-03-01")
        assert calls[0]["end_date"] == "2024-03-01"

    def test_unknown_provider_fail_closed(self, monkeypatch):
        mod = self._analyzer()
        monkeypatch.setenv("US_MARKET_PROVIDER", "yahoo")
        with pytest.raises(RuntimeError, match="未知美股数据源"):
            mod._fetch_series_us("usAAPL", "qfq")

    @pytest.mark.parametrize("source,adjustment,expected_adjust,split,div", [
        ("sina", "qfq", "split_only", True, False),
        ("sina", "none", "none", False, False),
        ("eastmoney", "qfq", "qfq", True, True),
        ("tencent", "qfq", "qfq", True, True),
    ])
    def test_provenance_derivation(self, source, adjustment, expected_adjust, split, div):
        mod = self._analyzer()
        series = _stub_series(source=source, adjustment_label=None,
                              adj_value=adjustment)
        prov = mod._provenance(series, adjustment)
        assert prov["source"] == source
        assert prov["adjust"] == expected_adjust
        assert prov["split_adjusted"] is split
        assert prov["dividends_adjusted"] is div
        assert prov["adjustment"] == adjustment  # 请求值原样保留
        assert prov["source_label"] == mod._SOURCE_LABELS[source]

    def test_sina_none_prices_remain_raw_flags_false(self, monkeypatch):
        # 请求 none + 新浪：真不复权（split/dividends 均 false），价格保持原始。
        mod = self._analyzer()
        series = _stub_series(source="sina", adjustment_label=None, adj_value="none")
        prov = mod._provenance(series, "none")
        assert prov["adjust"] == "none"
        assert prov["split_adjusted"] is False
        assert prov["dividends_adjusted"] is False


def _stub_series(source="sina", adjustment_label="split_only", adj_value="qfq"):
    from core.types import (MarketDataSeries, DataSourceType, AdjustmentType,
                            FrequencyType, DataProvenance, DataQualityFlag, MarketDataBar)
    src = DataSourceType(source)
    adj = AdjustmentType.FORWARD if adj_value == "qfq" else AdjustmentType.NONE
    prov = DataProvenance(source=src, url="x", fetched_at="",
                          raw_payload_hash="", adjustment_applied=adj,
                          quality_flag=DataQualityFlag.ADJUSTED)
    bars = [MarketDataBar(date="2026-11-25", open=346.0, high=352.0, low=344.0,
                          close=349.0, volume=60_000_000, provenance=prov)]
    series = MarketDataSeries(symbol="usAAPL", name="AAPL", frequency=FrequencyType.DAILY,
                              adjustment=adj, trading_calendar="NASDAQ",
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
    def test_aapl_as_of_2024_03_01_tail_250(self):
        # P1-A 真实新浪解析路径：截止日透传后，末根 ≤ as_of，根数 = 250。
        series = SU.SinaUSDataProvider().fetch_klines(
            "usAAPL", start_date="2023-01-01", end_date="2024-03-01",
            adjustment=__import__("core").AdjustmentType.FORWARD)
        assert len(series.bars) == 250
        assert series.bars[-1].date <= "2024-03-01"
        assert series.fetch_range["requested_end"] == "2024-03-01"

    def test_as_of_weekend_returns_last_trading_day(self):
        # 2024-03-02 是周六：末根为截止日前最后一个交易日，仍 ≤ as_of。
        series = SU.SinaUSDataProvider().fetch_klines(
            "usAAPL", start_date="2024-01-01", end_date="2024-03-02",
            adjustment=__import__("core").AdjustmentType.FORWARD)
        assert series.bars[-1].date <= "2024-03-02"
        assert series.bars[-1].date < "2024-03-02"

    def test_as_of_before_data_start_fail_closed(self):
        # as_of 早于数据起点：过滤后为空，继续 fail-closed，不回退给最近的行情。
        with pytest.raises(MarketDataError, match="日期过滤后无 K 线"):
            SU.SinaUSDataProvider().fetch_klines(
                "usAAPL", start_date="1980-01-01", end_date="1980-06-01")

    def test_aapl_events_registry_and_gap(self):
        series = SU.SinaUSDataProvider().fetch_klines("usAAPL")
        dates = [e["date"] for e in series.split_events]
        assert dates == ["1987-06-16", "2000-06-21", "2014-06-09", "2020-08-31"]
        warn_by_date = {w["date"]: w for w in series.unresolved_split_warnings}
        # 2005-02-28 落入缺口：unverifiable_gap，不补倍数。
        assert "2005-02-28" in warn_by_date
        assert warn_by_date["2005-02-28"]["reason"] == "unverifiable_gap"
        # 两处纯暴跌 / 缩量断点：注册表未命中 → unverified_candidate（窗口外 WARN）。
        assert "2000-09-29" in warn_by_date
        assert warn_by_date["2000-09-29"]["reason"] == "unverified_candidate"
        assert "2001-01-02" in warn_by_date
        assert warn_by_date["2001-01-02"]["reason"] == "unverified_candidate"

    def test_nvda_two_events_live(self):
        series = SU.SinaUSDataProvider().fetch_klines("usNVDA")
        dates = [e["date"] for e in series.split_events]
        assert dates == ["2021-07-20", "2024-06-10"]

    def test_brk_dot_b_confirmed_50to1(self):
        series = SU.SinaUSDataProvider().fetch_klines("usBRK.B")
        assert len(series.bars) == 250
        assert series.symbol == "usBRK.B"
        assert len(series.split_events) == 1
        assert series.split_events[0]["date"] == "2010-01-21"
        assert series.split_events[0]["n"] == 50

    def test_confirmed_breakpoints_open_based_continuity(self):
        # 连续性判据（开盘口径）：复权后前收 = close[t-1]/n，事件日开盘不变，
        # 连续性比值 = n·(open[t]/close[t-1])，绝对偏差 ≤2%。
        # 拆股的签名是“开盘跳到前收的 1/n”；收盘日环比混入当日真实涨跌
        # （如 AAPL 2000-06-21 当日 +10.16%），不能作为复权正确性判据。
        for ticker in ("AAPL", "NVDA", "BRK.B"):
            series = SU.SinaUSDataProvider().fetch_klines(f"us{ticker}")
            for ev in series.split_events:
                assert ev["open_to_prev_close"] is not None, f"{ticker} {ev['date']} 缺开盘口径比值"
                open_gap = abs(ev["n"] * ev["open_to_prev_close"] - 1.0)
                assert open_gap <= 0.02, f"{ticker} {ev['date']} 开盘口径偏差 {open_gap:.4f} >2%"
