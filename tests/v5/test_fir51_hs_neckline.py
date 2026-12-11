"""FIR-51：头肩底陡斜颈线外推失真的真实数据回归（002959 小熊电器）。"""
import json
from pathlib import Path

from core.signals import build_signals
from core.types import OHLCV
from core.pivot_patterns import HSBottomDetector, HSTopDetector

FIXTURE = Path(__file__).parent / "fixtures" / "002959_hs_bottom_steep_neckline.json"


def _load():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [OHLCV.from_dict(b) for b in raw]


def _bar_rows(klines):
    return [[k.date, k.open, k.high, k.low, k.close, k.volume] for k in klines]


def test_002959_neckline_uses_right_neck_point_not_extrapolation():
    klines = _load()
    result = HSBottomDetector().detect(klines)[0]

    head = next(kp for kp in result.key_points if kp.name == "头")
    right = next(kp for kp in result.key_points if kp.name == "右颈线点")

    assert result.neckline_price == round(right.price, 4) == 34.76
    assert result.neckline_price > head.price
    assert result.target_price == round(right.price + (right.price - head.price), 4) == 37.62
    assert result.target_price > result.neckline_price
    assert result.evidence["breakout_line"] == 32.6331
    assert result.evidence["current_line"] == 26.2701


def test_002959_signal_line_ends_at_breakout_day_and_stays_in_chart():
    klines = _load()
    result = HSBottomDetector().detect(klines)[0].to_dict()
    signals = build_signals({"hs_bottom": [result]}, _bar_rows(klines), ["hs_bottom"])
    line = next(l for l in signals["latest"]["hs_bottom"]["lines"] if l["kind"] == "neckline")

    # 左颈线点 212 / 右颈线点 224 / 突破日 231：线段只延伸到突破日，不再画到最后一根 249。
    assert (line["idx1"], line["price1"]) == (212, 38.96)
    assert (line["idx2"], line["price2"]) == (231, 32.31)

    lo = min(k.low for k in klines)
    hi = max(k.high for k in klines)
    assert lo <= line["price2"] <= hi


def test_002959_breakout_line_is_breakout_day_neckline():
    klines = _load()
    result = HSBottomDetector().detect(klines)[0]
    # 突破日 2026-11-16 的颈线 = 38.96 - 0.35 * (231 - 212) = 32.31；判定线 ×1.01
    assert result.evidence["breakout_line"] == 32.6331
    assert result.evidence["breakout_date"] == "2026-11-16"


def test_002959_hs_top_uses_right_neck_point_and_stays_in_chart():
    klines = _load()
    result = HSTopDetector().detect(klines)[0]
    head = next(kp for kp in result.key_points if kp.name == "头")
    right = next(kp for kp in result.key_points if kp.name == "右颈线点")

    assert result.neckline_price == round(right.price, 4) == 33.8
    assert result.neckline_price < head.price
    assert result.target_price == round(right.price - (head.price - right.price), 4) == 28.4
    assert result.target_price < result.neckline_price
    # 评分必须用今日判定线：39.45 < 39.8795，仍在今日判定线下方 → 100 分。
    assert result.score == 100
    assert result.evidence["breakout_line"] == 34.4753
    assert result.evidence["current_line"] == 39.8795
    assert result.evidence["close_beyond_breakout_line"] is True

    signals = build_signals({"hs_top": [result.to_dict()]}, _bar_rows(klines), ["hs_top"])
    line = next(l for l in signals["latest"]["hs_top"]["lines"] if l["kind"] == "neckline")
    assert (line["idx1"], line["price1"]) == (194, 30.9)
    assert (line["idx2"], line["price2"]) == (217, 34.8235)

