# 美股公司行动（拆股）注册表核对记录

本文件对应代码注册表 `core/market_data/us_corporate_actions.py`。拆股**核验段**只认这份注册表：
行情侧（新浪 / 东方财富）只负责产出候选跳空，是否确认为拆股、倍数是多少，必须在本表按
`ticker + ex_date` 命中才算 confirmed；注册表之外的候选一律不复权，只留 WARN / anomaly。

- 检索日期（retrieved_at）：**2026-12-03**
- 检索口径：公司 IR FAQ / SEC EDGAR 文件 / 交易所公告；行情对照为新浪美股日线直连拉取。
- `ex_date` 定义：拆股后**首个按新份额交易**的日期。

## 一、逐条登记与核对

### AAPL（Apple Inc.）— 官方 FAQ 列示 5 次拆股

来源：Apple Investor Relations FAQ（Stock splits）
<https://investor.apple.com/faq/>

| ex_date | 倍数 | 行情对照（新浪源，2026-12-03 直连） | 核验结论 |
|---|---|---|---|
| 1987-06-16 | 2:1 | 1987-06-15 收 78.50 → 06-16 收 41.50，存在未调整断点 | **confirmed（已复权）** |
| 2000-06-21 | 2:1 | 06-20 收 101.25 / 开 98.50 / 量 17,922,000 → 06-21 收 55.63 / 开 50.50 / 量 17,500,000；收盘比 0.5494、开盘比 0.5127、量比 0.98；调整后前收 50.625，开盘 50.50（开盘口径 −0.25%），当日 open→close +10.16%、收盘对调整后前收 +9.89% | **confirmed（已复权）**。注意量比 0.98 < 1.15、开收差 0.037 > 0.03：旧的「价格 + 量能护栏」会漏掉这根真拆股；价格 + 量能不能作确认依据，只能作候选线索。**口径说明**：调整后开盘 −0.25%、连续性完好；+9.89% 是除权日当天的真实暴涨（open→close +10.16%），收盘日环比混入当日真实波动，**不可作为复权正确性判据**，连续性以开盘口径 `adjusted_open[t]/close[t-1]`（偏差 ≤2%）为准。 |
| 2005-02-28 | 2:1 | 该日**不在**新浪历史内：AAPL 缺口 `2004-12-31 → 2007-03-19`（808 天）；2004-12-31 收 32.20（≈64.40/2，疑似已按 2005 拆股调过），但 2000-06 段又未调，缺口两侧基准不可比 | **`unverifiable_gap`（无法核验）**：不补乘倍数，记 WARN。 |
| 2014-06-09 | 7:1 | 06-06 收 645.57 → 06-09 收 93.70，存在未调整断点 | **confirmed（已复权）** |
| 2020-08-31 | 4:1 | 08-28 收 499.23 → 08-31 收 129.04；拆股调整后交易日为 08-31 | **confirmed（已复权）** |

**AAPL 5 次结论汇总**：2000-06-21 属「需补（源站未调整，核验通过后复权）」；2005-02-28 属「无法核验（落入缺口）」；其余 3 次 confirmed。

### NVDA（NVIDIA Corp.）

| ex_date | 倍数 | 来源 | 行情对照 | 核验结论 |
|---|---|---|---|---|
| 2021-07-20 | 4:1 | NVIDIA Newsroom：*Announces Four-for-One Stock Split* <https://nvidianews.nvidia.com/news/nvidia-announces-four-for-one-stock-split-pending-stockholder-approval-at-annual-meeting-set-for-june-3> | 07-19 收 751.19 / 量 18,726,469 → 07-20 收 186.12 / 开 187.30 / 量 43,468,654；收盘比 0.2478、开盘比 0.2614、量比 2.32 | **confirmed（已复权）** |
| 2024-06-10 | 10:1 | NVIDIA Form 8-K（SEC EDGAR, CIK 1045810, 2024-06-07）<https://www.sec.gov/Archives/edgar/data/1045810/000104581024000144/nvda-20240607.htm>；另见 NVIDIA Newsroom 2024 财年一季报 <https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2025> | 06-07 收 1208.88 → 06-10 收 121.79，量比 7.62 | **confirmed（已复权）** |

**NVDA 2021 之前**：注册表内无更早拆股记录；新浪 NVDA 缺口 `2004-12-31 → 2009-09-16`（1720 天），缺口两侧基准不可比，不做推断性复权。2021-07-20 之前的跳空若进入分析窗口，按未核验候选 fail-closed 或进 anomalies，不补倍数。

### BRK.B（Berkshire Hathaway Class B）

| ex_date | 倍数 | 来源 | 行情对照 | 核验结论 |
|---|---|---|---|---|
| 2010-01-21 | 50:1 | SEC Exhibit 99.1：股东 2010-01-20 批准 Class B 50:1 拆股，次日开盘新 B 股交易 <https://www.sec.gov/Archives/edgar/data/1067983/000115752310000241/a6150737ex99_1.htm> | 01-20 收 3472.00 / 量 2,378,000 → 01-21 收 72.65 / 开 71.13 / 量 13,780,000；收盘比 0.0209、量比 5.79 | **confirmed（已复权）**。Class A 未拆股，本表不登记。 |

## 二、判定规则（与代码一致）

1. **候选段**：价格比接近 1/n、放量大跌或显著跳空，只产出 `candidate_only` 候选，不改价格。
2. **核验段**：
   - 注册表命中 **且** 源数据该日存在未调整断点（比距 1/n 相对偏差 ≤20%）→ confirmed；
   - 注册表命中、源数据相邻两日比在 [0.85, 1.15] → 判「源站已自行调整」，记 info，不动价格；
   - 注册表命中、该日落在源数据缺口 / 无前一交易日 → `unverifiable_gap` WARN，不补倍数；
   - 候选未命中注册表 → `unverified_candidate`：落在分析窗口（尾部 250 根）内 fail-closed 阻断结论，窗口外出 WARN 并进响应 `anomalies`。
3. **调整段**：仅 confirmed 事件做拆股前复权（最新价为基准，历史价除累计倍数、量乘倍数）；分红不调整。

## 三、已知数据缺口（新浪源，2026-12-03 直连实测）

| 标的 | 缺口区间 | 跨度 | 备注 |
|---|---|---|---|
| AAPL | 2004-12-31 → 2007-03-19 | 808 天 | 2004 年末基准与 2000 年代初基准不一致；2005-02-28 落在缺口内 |
| NVDA | 2004-12-31 → 2009-09-16 | 1720 天 | 缺口两侧不可比 |
| BRK.B | 无缺口 | — | 1996-05-09 起连续 |

## 四、回测窗口护栏（第五轮）

- **窗口内缺口 fail-closed**：按 `as_of` 过滤并切尾 250 根之后，取窗口起止 `ws = adjusted_bars[0].date`、`we = adjusted_bars[-1].date`；已核验拆股日若落在 `ws <= date <= we` 内但当日 K 线缺失，抛 `MarketDataError`（错误信息带日期与原因），不出形态结论；窗口外的同类缺口照旧进 `anomalies` / WARN，不误杀。窗口内相邻两根跨度 > 20 个自然日（窗口跨过源数据洞）同样阻断（`window_spans_data_gap`）。范围判断必须在切尾 250 之后做。
- **未来事件不参与旧回测**：先算 `effective_end = end_date or bars[-1].date`；只有 `ex_date <= effective_end` 的 confirmed 事件进入复权因子，复权基准锚定 `effective_end`（该日之后累计倍数为 1），不复齐到"今天"；`effective_end` 之后的拆股记 info `future_action_excluded`，不算异常、不阻断。检测 / 核验仍在全历史上做。
- **试用扫描**：`scripts/us_trial_scan.py` 固定 19 只常用美股 + `--extra-code` 一只，支持 `--mode api`（`/api/scan`）与 `--mode cli`（本地分析器）；逐只记录成功 / 失败、耗时、错误原文、`data_hash`、`as_of`，落 `runs/<YYYY-MM-DD>.json` 并汇总进 `runs/ledger.csv`。

## 五、回滚锚点（本次美股换源）

> **回滚锚点（本次美股换源）**：主应用当前为 `2f14b4c1`（妙搭 release `7713611892250643482`）。若需撤回本次换源，回滚目标即 `2f14b4c1`，并**保留现有数据库**（自选 / 板块数据不回滚）。`v6-web-1.2.0` 是上一发布轮次之前的版本，**不适用于**撤回本次换源。

口径区分：`watchlist-us-codes.migration.sql` / `.rollback.sql` / `.restore.sql` 里出现的 `v6-web-1.2.0` 是**既有自选股约束迁移轮次**的数据库回退口径（恢复"仅 A 股六位数字"状态），与本次美股换源（应用代码 / 取数源）范围不同；这三个 SQL 文件本轮不改动。
