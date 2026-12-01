# 平台普通 SQL 版回退 / 恢复脚本 —— 真实 PostgreSQL 演练报告

- 结论：**已在真实 PostgreSQL 16.2 上演练通过（16/16 断言 PASS）**。
- 被测脚本：同目录上级 [`../platform-rollback-and-restore.sql`](../platform-rollback-and-restore.sql)（普通 SQL，无 `DO $$` 匿名块；回退、恢复各一个事务，`run_id` 事务内子查询取最新一轮）。
- 演练时间：2026-12-01（Asia/Shanghai）。
- 边界：本次演练**只验证平台普通 SQL 改写脚本**；仓库定稿的三份已验收 SQL（`server/modules/stock-analysis/` 下 migration / rollback / restore）字节未改，sha256 钉死值见迁移留痕文档第 8 节。

## 1. 环境

| 项 | 值 |
|---|---|
| PG 版本 | PostgreSQL 16.2（x86_64-pc-linux-gnu, gcc 10.2.1, 64-bit） |
| 监听 | `127.0.0.1:5548`（pgserver 内置二进制，无 root） |
| 演练库 | `kline_fir49`（独立新建库，未触碰既有 `kline_fir48` 演练证据） |
| 账号 | 超级用户 `postgres`（trust）；应用账号 `kline_app`（仅 SELECT / INSERT / UPDATE，无 DDL / DELETE） |
| 客户端 | psycopg 3.3.9，Python 3.12；单连接、`autocommit=False`，整份脚本一次 `execute` |
| 编排器 | [`drill_runner.py`](./drill_runner.py)；基线 SQL 见 [`sql/`](./sql/) 目录下 `01_baseline_watchlist.sql` / `02_baseline_sectors.sql` / `03_grants.sql` / `04_seed_baseline.sql` |

> 说明：交付脚本文件内保留 `BEGIN; ... COMMIT;`（平台执行器通道用）；演练时编排器按行剔除这两个事务标记，由 psycopg 统一持有单事务，避免脚本内 `COMMIT` 把后续失败语句之前的改动提前落库。

## 2. 演练步骤与关键数字

### 2.1 基线 schema + 生产形态旧数据（快照 `baseline.json`）

- 自选股 **10 行**：8 active A 股 + 2 墓碑；六位数字 CHECK；`watchlist_meta.rev=6`。
- 自定义板块 **3 行**：2 active + 1 板块墓碑；`sectors_meta.rev=3`。
- 基线指纹 `fp=7134014c2c67bd9b038ae21bf397860c`（行数 + 有序行 md5 + 约束 + 授权口径）。

### 2.2 应用账号写入美股行 + 混合板块（快照 `pre_rollback.json`）

- 先以单条多动作 `ALTER` 放开双市场 CHECK，再用应用账号写入 `AAPL`、`BRK.B`（active, rev 7）与混合板块 `美股混合观察`（`["600519","AAPL","BRK.B"]`, active, rev 4）。
- 写入后自选股 **12 行**（10 active + 2 墓碑，非六位 2 行），板块 **4 行**；指纹 `fp=0a53244fa4435c8112f067bc48ae2b40`。

### 2.3 单事务执行新回退脚本（快照 `post_rollback.json`）

- psycopg 单连接、`autocommit=False`，整份回退脚本一次 `execute`；`LOCK TABLE ... EXCLUSIVE MODE` 持锁到 COMMIT。
- 校验结果：

| 断言 | 结果 | 关键数字 |
|---|---|---|
| 谓词删除生效：美股移除、A 股与 A 股墓碑保留 | PASS | 自选股回到 10 行（8 active / 2 墓碑）；`AAPL`/`BRK.B` 不在主表；A 股 code 集合与基线一致 |
| 混合板块未丢（先备份再移出主表） | PASS | 主表 3 板块；`美股混合观察` 落在备份表 |
| 备份表有行、单一轮次 | PASS | `fir48_backup_runs` 1 轮；备份自选 2 行（AAPL、BRK.B）；备份板块 1 行（美股混合观察） |
| 六位数字 CHECK 恢复 | PASS | `CHECK ((code ~ '^[0-9]{6}$'::text))` |
| rev 单调不回退 | PASS | meta rev 仍 6 / 3，与基线一致 |
| 无 TRUNCATE：A 股行 added_at/rev 逐字段保留 | PASS | 回退后指纹 `7134014c…397860c` 与基线一致 |

### 2.4 单事务执行新恢复脚本（快照 `post_restore.json`）

| 断言 | 结果 | 关键数字 |
|---|---|---|
| 旧行为恢复：双市场 CHECK 重新放开 | PASS | `CHECK ((code ~ '^[0-9]{6}$'::text) OR (code ~ '^[A-Z]{1,6}(\.[A-Z])?$'::text))` |
| 备份可查：回载来源最新一轮快照仍在 | PASS | 备份轮次 1、自选 2 行、板块 1 行原样保留 |
| 混合板块未丢 | PASS | `AAPL`、`BRK.B`、`美股混合观察` 全部回载 |
| 行数回到回退前 | PASS | 自选股 12 行、板块 4 行；指纹 `0a53244f…ae2b40` 与回退前一致 |
| 幂等可重跑（`restore_idempotent.json`） | PASS | 第二次恢复执行前后自选 12、板块 4，**0 新插入**（`ON CONFLICT DO NOTHING`） |

### 2.5 失败路径（`failure_path.json`）

- 在同一事务的回退脚本末尾注入一条引用不存在列的必失败语句：`DELETE FROM kline_watchlist WHERE no_such_column = 1;`。
- 结果：`UndefinedColumn: column "no_such_column" does not exist`；整事务回滚，**零副作用**：备份表无新增轮次 / 行（`backup_unchanged=true`），回滚后指纹 `0a53244f…ae2b40` 与失败前一致。

## 3. 断言汇总（`report.json`）

16/16 通过：B1 基线行数 / B2 基线 CHECK / U1 美股写入 / U2 迁移后行数 / R1 谓词删除 / R2 混合板块备份 / R3 备份有行 / R4 六位 CHECK 恢复 / R5 rev 不回退 / R6 无 TRUNCATE / P1 双市场 CHECK 恢复 / P2 备份可查 / P3 混合回载 / P4 行数复原 / P5 恢复幂等 / F1 失败整事务回滚。

## 4. 复现方式

```sh
# 复用既有 PG 16.2 实例（端口 5548），新建独立演练库
createdb -h 127.0.0.1 -p 5548 -U postgres kline_fir49
# .venv 内已装 psycopg[binary] 3.3.9
python drill_runner.py
```

编排器直读仓库交付脚本 `../platform-rollback-and-restore.sql`；改动脚本后重跑本目录编排器即可复核。

## 5. 口径与边界

- 本报告只覆盖**平台普通 SQL 改写脚本**在本地 PG 16.2 的行为；平台执行器对该脚本的最终接纳度，仍以 2026-11-30 已实测的能力边界（多语句同事务、`LOCK TABLE`、`SET LOCAL` 可用；`DO $$` 不可用）为准。
- 长事务持锁时长、并发写入阻塞未在本演练压测；生产回退 / 恢复仍须安排低峰窗口，先在临时表 / 低风险语句上核对。
- 备份表 `fir48_backup_*` 为历史既有命名，与定稿 rollback / restore 脚本产出的备份表结构对齐，恢复时可直接读取既有轮次。
