每个交易日收盘后跑 `python3 scripts/us_trial_scan.py --mode api …`，结果自动落到 `runs/<日期>.json` 并汇总进 `runs/ledger.csv`。

## 耗时口径

- **批量 API（默认 `--mode api`）**：一次 `POST /api/scan`。批量端点**不返回逐只耗时**，因此逐只 `elapsed_s` 记 `null`（不拿批量总时长伪造）；`wall_clock_s` 是整批真实耗时，`avg_s = wall_clock_s / total` 为整批平均，可作对照，但不能据此判断「慢标的」。
- **逐只 API（`--mode api --per-code`）**：对清单逐只打 `GET /api/analyze/<code>`，`elapsed_s` 为真实逐只耗时，可用于单只均值 / 慢标的判断；`wall_clock_s` 仍记录整批串行总耗时。
- **CLI（`--mode cli`）**：串行跑本地分析器，`elapsed_s` 为真实逐只耗时。

`wall_clock_s` / `avg_s` 一律真实测量，不用常数凑。历史记录里若出现逐只 `elapsed_s` 全部等于 `wall_clock_s` 的情况，属于批量口径下的旧缺陷值，不可作为逐只耗时解读。
