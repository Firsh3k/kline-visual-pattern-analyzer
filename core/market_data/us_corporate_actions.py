"""
us_corporate_actions — 美股可核验公司行动注册表（拆股）

用途：拆股核验段的**唯一权威依据**。行情侧只负责产出候选跳空；是否真的是拆股、
倍数是多少，必须在本注册表内按 ``ticker + 除权日`` 命中才算 confirmed。注册表之外的
候选一律不得复权，只能留 WARN / anomaly 交人工复核。

每条记录字段：
  - ``ticker``      归一化大写美股代码（``BRK.B`` 保留点号）；
  - ``ex_date``     拆股后首个按新份额交易的日期（first split-adjusted trading date）；
  - ``ratio_n``      n-for-1，即每股拆成 n 股；
  - ``source_title`` 可查证来源标题（公司 IR / SEC 文件 / 交易所公告）；
  - ``source_url``   来源链接；
  - ``retrieved_at`` 本表检索 / 录入日期（YYYY-MM-DD）；
  - ``note``         核对备注（含与行情源对照时的边界说明）。

来源逐条核对记录见 ``docs/us-corporate-actions.md``。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

from . import market as M

RETRIEVED_AT = "2026-12-03"


@dataclass(frozen=True)
class CorporateAction:
    """一条已核验的美股公司行动（当前仅登记拆股）。"""

    ticker: str
    ex_date: str
    ratio_n: int
    source_title: str
    source_url: str
    retrieved_at: str
    note: str

    def to_dict(self) -> dict:
        return {
            "ticker": self.ticker,
            "ex_date": self.ex_date,
            "ratio_n": self.ratio_n,
            "source_title": self.source_title,
            "source_url": self.source_url,
            "retrieved_at": self.retrieved_at,
            "note": self.note,
        }


_APPLE_IR = "https://investor.apple.com/faq/"
_NVDA_2021_NEWS = (
    "https://nvidianews.nvidia.com/news/"
    "nvidia-announces-four-for-one-stock-split-pending-stockholder-"
    "approval-at-annual-meeting-set-for-june-3"
)
_NVDA_2024_SEC = (
    "https://www.sec.gov/Archives/edgar/data/1045810/"
    "000104581024000144/nvda-20240607.htm"
)
_BRK_SEC = (
    "https://www.sec.gov/Archives/edgar/data/1067983/"
    "000115752310000241/a6150737ex99_1.htm"
)

#: 已核验拆股注册表（按 ticker + ex_date 唯一）。新增条目必须附可查证来源 URL。
REGISTRY: Tuple[CorporateAction, ...] = (
    # --- Apple Inc. (AAPL)：IPO 后共 5 次拆股，Apple IR FAQ 逐条列示 ---
    CorporateAction(
        "AAPL", "1987-06-16", 2,
        "Apple Investor Relations — FAQ (Stock splits)", _APPLE_IR, RETRIEVED_AT,
        "2-for-1；新浪源 1987-06-15 收 78.50 → 06-16 收 41.50，存在未调整断点。",
    ),
    CorporateAction(
        "AAPL", "2000-06-21", 2,
        "Apple Investor Relations — FAQ (Stock splits)", _APPLE_IR, RETRIEVED_AT,
        "2-for-1；新浪源 2000-06-20 收 101.25 → 06-21 收 55.63（收盘比 0.5494、"
        "开盘比 0.5127、量比 0.98），源站未自行调整，核验通过后复权。",
    ),
    CorporateAction(
        "AAPL", "2005-02-28", 2,
        "Apple Investor Relations — FAQ (Stock splits)", _APPLE_IR, RETRIEVED_AT,
        "2-for-1；该日落入新浪历史缺口 2004-12-31 → 2007-03-19（808 天），"
        "源数据无该日行情，判 unverifiable_gap，不补乘倍数。",
    ),
    CorporateAction(
        "AAPL", "2014-06-09", 7,
        "Apple Investor Relations — FAQ (Stock splits)", _APPLE_IR, RETRIEVED_AT,
        "7-for-1；新浪源 2014-06-06 收 645.57 → 06-09 收 93.70，存在未调整断点。",
    ),
    CorporateAction(
        "AAPL", "2020-08-31", 4,
        "Apple Investor Relations — FAQ (Stock splits)", _APPLE_IR, RETRIEVED_AT,
        "4-for-1；拆股调整后交易日为 2020-08-31；新浪源 08-28 收 499.23 → 08-31 收 129.04。",
    ),
    # --- NVIDIA Corp. (NVDA) ---
    CorporateAction(
        "NVDA", "2021-07-20", 4,
        "NVIDIA Newsroom — Announces Four-for-One Stock Split",
        _NVDA_2021_NEWS, RETRIEVED_AT,
        "4-for-1；拆股调整后交易日 2021-07-20；新浪源 07-19 收 751.19 → 07-20 收 186.12。",
    ),
    CorporateAction(
        "NVDA", "2024-06-10", 10,
        "NVIDIA Form 8-K (SEC EDGAR, CIK 1045810, 2024-06-07)",
        _NVDA_2024_SEC, RETRIEVED_AT,
        "10-for-1；拆股调整后交易日 2024-06-10；新浪源 06-07 收 1208.88 → 06-10 收 121.79。",
    ),
    # --- Berkshire Hathaway Class B (BRK.B)：Class A 未拆 ---
    CorporateAction(
        "BRK.B", "2010-01-21", 50,
        "Berkshire Hathaway — Shareholders Approve 50-for-1 Split of Class B (SEC Exhibit 99.1)",
        _BRK_SEC, RETRIEVED_AT,
        "50-for-1 Class B；2010-01-21 新 Class B 开始交易；新浪源 01-20 收 3472.00 → "
        "01-21 收 72.65，存在未调整断点。",
    ),
)


def _norm(ticker: str) -> str:
    return M.normalize_us_ticker(ticker)


def find_action(ticker: str, ex_date: str) -> Optional[CorporateAction]:
    """按 ``ticker + ex_date`` 查注册表；未命中返回 ``None``。"""
    t = _norm(ticker)
    for action in REGISTRY:
        if action.ticker == t and action.ex_date == ex_date:
            return action
    return None


def actions_for(ticker: str) -> Tuple[CorporateAction, ...]:
    """返回某 ticker 的全部已登记行动（按日期升序）。"""
    t = _norm(ticker)
    return tuple(sorted((a for a in REGISTRY if a.ticker == t),
                        key=lambda a: a.ex_date))
