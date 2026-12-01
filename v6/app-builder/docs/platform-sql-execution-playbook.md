# 平台 SQL 执行器操作手册（妙搭 / App Builder 数据库通道）

> 适用对象：需要在生产库上做表结构（DDL）或数据订正（DML）的迁移/运维人员。
> 本文结论分两类标注：**【平台实测 2026-11-30】** 表示在生产库 `app_17fr2txmwp3` 的 `kline_watchlist` 上真实执行并留有返回；**【本地 PG 16.2 实测】** 表示在本地临时实例上跑过；**【未验证】** 表示本次没有实测，执行前必须先在临时表/低风险语句上确认。
> 本次 web-recovery 发布生产迁移的实际留痕见同目录 [`migration-production-run.md`](./migration-production-run.md)。

## 1. 通道与账号

| 项 | 说明 |
|----|------|
| 执行通道 | 平台数据库执行器（等价于 `lark-cli apps +db-execute` 的应用内 DDL/DML 通道）。DDL 属 high-risk，需显式确认后执行。 |
| 高权限账号 | migration 账号，凭据由平台自动注入；只有它能跑 DDL / `DELETE`。 |
| 应用账号 | 运行时连接串 `SUDA_DATABASE_URL` 对应的账号，只有 `SELECT / INSERT / UPDATE`，**无 DDL 权限、无 DELETE 权限**。**MUST NOT** 用应用账号跑迁移；预期报错 SQLSTATE `42501`（insufficient privilege）。 |

## 2. 能力边界（2026-11-30 平台实测结论）

### 2.1 最终口径

| 能力 | 结论 | 依据 |
|------|------|------|
| 一次提交多条语句 | **支持**。分号分隔的多条语句一次提交，逐条解析执行，返回结果数组。 | 【平台实测 2026-11-30】`SELECT 1; SELECT 2;` 返回两个 SELECT 结果对象，非解析错误。 |
| 同一连接同一事务 | **支持**。一次提交的多条语句跑在同一个会话、同一个事务里。 | 【平台实测 2026-11-30】`BEGIN; SET LOCAL application_name='fir49_probe'; SELECT current_setting('application_name'); COMMIT;` 成功并读回 `fir49_probe`；`SET LOCAL` 只在事务内有效，可据此证明同会话同事务。 |
| `BEGIN; ... COMMIT;` 显式事务 | **支持**。 | 【平台实测 2026-11-30】`BEGIN; SELECT 1 AS a; COMMIT;` 成功，返回 3 个语句结果（BEGIN → SELECT `a=1` → COMMIT）。 |
| `LOCK TABLE ... IN ... MODE` | **事务内可用**。 | 【平台实测 2026-11-30】`BEGIN; LOCK TABLE kline_watchlist IN ACCESS SHARE MODE; SELECT count(*) FROM kline_watchlist; COMMIT;` 成功，4 个语句全部执行，`count=18`。 |
| `SET LOCAL` / 会话级 GUC | **事务内生效**。 | 【平台实测 2026-11-30】见上同一会话证据。 |
| plpgsql `DO $$ ... $$` 匿名块 | **唯一硬限制：不支持**。解析守卫整条拒绝，整次提交零生效、不部分应用。 | 【平台实测 2026-11-30】报错原文见 2.2。 |
| psql 原生通道 / `--file` 整份执行 .sql | **没有**。平台无 psql 入口，也没有整份文件直跑通道。 | 平台通道实测结论。 |

### 2.2 `DO` 块被拒绝的报错原文（平台实测 2026-11-30）

```text
type: api, subtype: server_error, code: 2
message: "暂未支持的 SQL 类型: *pg_query.Node_DoStmt (at statement 1 of 1)"
hint: "No statements were applied; fix the SQL and re-run."
```

观察：`No statements were applied` 暗示一次提交是**原子校验后再生效**——任一句子被守卫拒绝，整次提交不落库。这是一种安全的失败方式，但不要把它等同于完整的数据库事务语义；事务边界、锁与 GUC 的行为以 2.1 所列实测语句为准。

### 2.3 仍需注意 / 未验证项

- 多语句提交里若混入 `DO` 块，按 2.2 的原子拒绝行为，**整次提交零生效**；改写时先把所有 `DO` 块替换为普通 SQL 再提交。
- 长事务持锁时长、并发写入阻塞行为未在平台侧压测；备份/删除这类需要持锁的操作仍应安排低峰窗口。
- 除 `DO` 之外的其它 plpgsql 结构（存储过程、函数调用 `CALL` 等）本次未测，不要默认支持。

### 2.4 外部数据源可达性口径（东方财富）

- 2026-12-01 在 VM 实测四个东财行情主机（`48.push2his.eastmoney.com`、`13.push2his.eastmoney.com`、`7.push2his.eastmoney.com`、`push2his.eastmoney.com`）：经代理建立 CONNECT 隧道与 TLS 握手后，GET 请求发出即被对端断连，无任何行情响应（观测为不可达；本次口径记为 502 Bad Gateway / IP-Pool）。
- 口径：**生产与测试环境同时不可达，原因待定**。以上观测只能证明不可达，**未定位到东财侧根因**，不得写成「东财侧故障 / 被封 / 限流」等归因结论；出口 IP、对端 WAF、网络链路等因素需另行排查后再下结论。

## 3. 标准迁移流程：先查 → 后改 → 再验

### 步骤 ① 查：确认当前约束名与定义

```sql
SELECT conname, contype, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid = '<表名>'::regclass
ORDER BY conname;
```

预期：列出主键、各 CHECK 约束及其定义。**先确认旧 CHECK 的真实约束名**，再决定 DROP 写法；不要假设一定是默认名 `<表>_<列>_check`。

### 步骤 ② 改：执行 DDL

首选第 4.1 节的单条多动作 `ALTER TABLE`（一条语句内 `DROP CONSTRAINT IF EXISTS` + `ADD CONSTRAINT`，无约束空窗）。逐条 DROP / ADD 只是 4.2 的兜底历史方案，两段之间存在空窗，**不作为推荐步骤**。

### 步骤 ③ 验：约束口径

重跑步骤 ① 查询，确认：

- `code` 列上**只有一份** CHECK 约束；
- 定义已是新口径（双市场正则）；
- 主键、`state` 等其它约束原样保留。

### 步骤 ④ 验：业务数据未变

```sql
-- 行数 / 墓碑 / 格式分布（按实际表调整谓词）
SELECT
  count(*)                                          AS rows,
  count(*) FILTER (WHERE state = 'deleted')         AS tombstones,
  count(*) FILTER (WHERE code ~ '^[0-9]{6}$')      AS six_digit,
  count(*) FILTER (WHERE code !~ '^[0-9]{6}$')      AS non_six_digit
FROM kline_watchlist;

-- 版本行
SELECT rev FROM kline_watchlist_meta WHERE id = 1;

-- 板块表（如涉及）
SELECT count(*) AS sectors_rows, max(rev) AS sectors_max_rev
FROM kline_custom_sectors;
```

对照迁移前留底：行数、墓碑数、`rev`、板块行数应完全一致；非六位数字代码在迁移前若为 0，迁移后仍应为 0（新口径只是放行合法美股，不会凭空产生行）。

## 4. 迁移写法建议

### 4.1 首选：单条多动作 `ALTER TABLE`（平台实测可行）

PostgreSQL 允许在一条 `ALTER TABLE` 里同时 `DROP CONSTRAINT IF EXISTS` 和 `ADD CONSTRAINT`。**平台执行器已实测接受该语法**，用它可以彻底避开"先删后加"的约束空窗。

```sql
ALTER TABLE kline_watchlist
  DROP CONSTRAINT IF EXISTS kline_watchlist_code_check,
  ADD CONSTRAINT kline_watchlist_code_check
  CHECK (code ~ '^[0-9]{6}$' OR code ~ '^[A-Z]{1,6}(\.[A-Z])?$');
```

**平台实测证据（2026-11-30，生产库 `kline_watchlist` 幂等验证，未改变任何数据与约束语义）**：

- 上述语句在定义与现状完全相同的前提下重跑，返回 `ok: true`、`command: "ALTER_TABLE"`；
- 执行后复查：`code` 列约束仍只有 1 份，`pg_get_constraintdef` 与执行前完全一致；
- 行数 total 18 / active 16 / deleted 2 未变。

**本地 PG 16.2 复测证据【本地 PG 16.2 实测】**（`pgserver` 内置 PostgreSQL 16.2，psycopg 3.3.9，临时表，测试数据全部销毁）：

- 被测前：`rows=5 tombstones=2`，旧约束 `CHECK ((code ~ '^[0-9]{6}$'::text))`。
- 执行多动作语句后：`rows=5 tombstones=2`，新约束 `CHECK (((code ~ '^[0-9]{6}$'::text) OR (code ~ '^[A-Z]{1,6}(\.[A-Z])?$'::text)))`，主键不变；**行数、墓碑数、约束条数均不变**。
- 插入探测（savepoint 包裹，回滚不留痕）：`AAPL` 接受、`BRK.B` 接受、`aapl` 拒绝、`AAPL `（尾部空格）拒绝。
- 幂等：同语句重跑零报错；回退方向（ADD 换回仅 6 位数字正则）单条多动作语句同样成功，行数不变。
- 官方文档依据：<https://www.postgresql.org/docs/current/sql-altertable.html>（"Multiple actions can be specified in a single ALTER TABLE statement"）。

### 4.2 兜底（非推荐）：只能分两条执行时的空窗规避

> 以下两条独立提交的写法是历史兜底方案，**不是推荐复现步骤**；优先用 4.1 单条多动作 `ALTER`。
> 若因脚本历史原因只能先 DROP、再 ADD 两条独立提交，两段之间存在空窗：旧 CHECK 已移除、新 CHECK 尚未建立，期间写入的非法代码不会被 DB 拦截；旧约束还在就直接 `ADD` 同名约束，还会报重名冲突。规避方式：

1. **临时名双约束过渡**（逐条执行、不依赖多动作语法时最稳）：
   1. 先 ADD 新约束到临时名：`ALTER TABLE kline_watchlist ADD CONSTRAINT kline_watchlist_code_check_new CHECK (<新口径>);`
   2. 核对新约束生效后，再 DROP 旧约束：`ALTER TABLE kline_watchlist DROP CONSTRAINT IF EXISTS kline_watchlist_code_check;`
   3. 改名对齐：`ALTER TABLE kline_watchlist RENAME CONSTRAINT kline_watchlist_code_check_new TO kline_watchlist_code_check;`
   过渡期间两份 CHECK 同时存在（最严口径生效），无空窗；每步都是单语句。
2. **低峰窗口 + 应用层暂停写入**：避开自选股/板块写入时段，在应用层临时关闭写入口，逐条紧凑执行，执行前后核对行数与格式分布。

## 5. 意外处置

### 5.1 ADD 校验失败：存量行不满足新 CHECK

现象：`ADD CONSTRAINT ... CHECK (...)` 报 `CheckViolation`，提示已有行不符合新正则。

处置步骤：

1. **不要**反复 DROP/ADD 硬推。先保留旧约束，查明违规行：

```sql
SELECT code, state, added_at, updated_at
FROM kline_watchlist
WHERE code !~ '^[0-9]{6}$'
  AND code !~ '^[A-Z]{1,6}(\.[A-Z])?$';
```

2. 逐条决策：是数据归一化（大小写/空格，由应用层修正后回写）、订正/删除违规行，还是调整正则口径。
3. 若新约束是用临时名加上去的、需要回退：`ALTER TABLE kline_watchlist DROP CONSTRAINT IF EXISTS kline_watchlist_code_check_new;`，旧口径 CHECK 未被破坏即可继续服务。
4. 存量问题解决后，再按第 3 节流程重跑迁移。

### 5.2 约束名不存在时的表现

- `DROP CONSTRAINT IF EXISTS <name>` 在 PostgreSQL 中**约束不存在时为空操作**，不报错。
- 风险：如果旧约束实际叫另一个名字，`DROP IF EXISTS` 静默跳过，旧 CHECK 仍然挂在表上；随后 `ADD` 同名约束会因重名报错，或留下两份 code CHECK。
- 要求：DROP 之后必须重跑步骤 ① 的 `pg_constraint` 查询，确认旧约束确已移除、表上只有预期的 CHECK。

### 5.3 权限不足

- 用应用账号跑 DDL/DELETE：预期 SQLSTATE `42501`（insufficient privilege）。
- 正确做法：切换到平台 migration 高权限执行通道（凭据平台自动注入）；不要在应用连接串上手工提权。

## 6. 回退 / 恢复脚本：平台可执行方案与演练结论

> 范围：仓库定稿脚本 `watchlist-us-codes.rollback.sql` / `watchlist-us-codes.restore.sql`（钉死 SQL，字节未改），以及面向平台执行器的普通 SQL 改写脚本 [`platform-rollback-and-restore.sql`](./platform-rollback-and-restore.sql)。
> **生产侧只执行了迁移；回退 / 恢复未在生产执行。** 改写脚本已在本地真实 PostgreSQL 16.2 演练通过（见 6.2 与 `evidence/drill-report.md`）；生产执行前仍须按 6.6 预案在低峰窗口逐项核对。

### 6.1 定稿脚本为什么不能整份交给平台执行器

两份定稿脚本结构都是 `BEGIN; … LOCK TABLE … DO $$ … $$ … COMMIT;`。按 2.1 平台实测口径：

- `BEGIN` / `COMMIT`、`LOCK TABLE`、事务内 `SET LOCAL`/GUC：**平台支持**；
- **唯一阻塞点是 `DO $$` 匿名块**：整段被解析守卫拒绝，整次提交零生效；
- 因此**不能**把整份定稿 .sql 原样丢给平台执行器——会在 `DO` 块处被整体拒绝、零生效（这反而是安全的失败方式，不会半改）。

### 6.2 平台普通 SQL 改写脚本（推荐，已在 PG 16.2 演练通过）

同目录 [`platform-rollback-and-restore.sql`](./platform-rollback-and-restore.sql) 把定稿脚本的 `DO $$` 展开为普通 SQL，回退、恢复各一个事务：

- **同事务、持锁到 COMMIT**：备份、谓词删除、约束替换在同一事务内完成，`LOCK TABLE ... EXCLUSIVE MODE` 持锁到 COMMIT，不存在「已备份未删除」窗口；
- **run_id 事务内子查询取轮次**：回退轮次由 `MAX(run_id) ... WHERE kind='rollback'` 在 SQL 内解析，恢复回载同样按子查询取最新一轮，**不依赖人工先读出 run_id 再回填下一条语句**（那种做法天然跨事务、锁已释放，见 6.5）；
- 幂等：`CREATE TABLE` / `ADD COLUMN IF NOT EXISTS`；回载 `ON CONFLICT DO NOTHING`；无待备份数据时不建空轮；
- 非破坏：无 TRUNCATE，DELETE 全部带谓词，A 股行不动。

**演练结论：已在真实 PostgreSQL 16.2 上演练通过（16/16 断言 PASS）**，证据见 [`evidence/drill-report.md`](./evidence/drill-report.md) 与同目录 JSON 快照：

| 阶段 | 关键数字 |
|---|---|
| 基线 | 自选 10 行（8 active + 2 墓碑）、板块 3 行；六位数字 CHECK；meta rev 6 / 3 |
| 上线后状态（应用账号写入） | 自选 12 行（10 active + 2 墓碑，非六位 2）、板块 4 行；AAPL / BRK.B / 混合板块就位 |
| 回退后 | 自选回到 10 行、板块 3 行；备份 1 轮：自选 2 行（AAPL、BRK.B）、板块 1 行（混合板块）；六位 CHECK 恢复；A 股指纹与基线一致；meta rev 6 / 3 不变 |
| 恢复后 | 自选 12 行、板块 4 行；双市场 CHECK 恢复；混合板块回载；备份可查；第二次恢复 0 新插入（幂等） |
| 失败路径 | 注入必失败语句后整事务回滚，备份表无新增、主表指纹与失败前一致，零副作用 |

> 边界：本次是本地 PG 16.2 演练，不是生产执行；平台执行器对该普通 SQL 脚本的最终接纳度，以 2.1 已实测能力边界为准；长事务持锁时长与并发阻塞未压测，生产须走低峰窗口。

### 6.3 定稿 `rollback.sql` 逐条判定

| # | 脚本语句（摘要） | 类别 | 平台可执行性 | 说明 / 替代 |
|---|------------------|------|--------------|-------------|
| 1 | `BEGIN;` | 事务起始 | **支持**【平台实测 2026-11-30】 | — |
| 2 | `CREATE TABLE IF NOT EXISTS fir48_backup_runs (...)` | DDL 单语句 | 可执行（需 migration 账号 DDL 权限） | 无匿名块、无跨语句过程逻辑。 |
| 3 | `CREATE TABLE IF NOT EXISTS fir48_backup_watchlist (...)` | DDL 单语句 | 可执行 | — |
| 4 | `ALTER TABLE fir48_backup_watchlist ADD COLUMN IF NOT EXISTS run_id bigint;` | DDL 单语句 | 可执行 | — |
| 5 | `CREATE TABLE IF NOT EXISTS fir48_backup_sectors (...)` | DDL 单语句 | 可执行 | — |
| 6 | `ALTER TABLE fir48_backup_sectors ADD COLUMN IF NOT EXISTS run_id bigint;` | DDL 单语句 | 可执行 | — |
| 7 | `LOCK TABLE kline_watchlist IN EXCLUSIVE MODE;` | 表锁 | **事务内可用**【平台实测 2026-11-30】 | 与 `BEGIN/COMMIT` 同一次提交内持锁到 COMMIT。 |
| 8 | `LOCK TABLE kline_custom_sectors IN EXCLUSIVE MODE;` | 表锁 | 同上 | — |
| 9 | `DO $$ ... $$`：算待备份条数、幂等复用轮次、插备份轮次、两条快照 `INSERT ... SELECT` | 匿名块 | **阻塞：不可执行** | 语义对照见 6.5-A；平台改写已落到 6.2 脚本。 |
| 10 | `DELETE FROM kline_watchlist WHERE code !~ '^[0-9]{6}$';` | DML 单语句 | 可执行（需 DELETE 权限；应用账号无） | — |
| 11 | `DELETE FROM kline_custom_sectors c WHERE EXISTS (...)` | DML 单语句 | 可执行 | — |
| 12 | `DO $$ ... $$`：按 `pg_constraint`/`pg_attribute` 动态定位并 DROP 旧 CHECK | 匿名块 | **阻塞：不可执行** | 语义对照见 6.5-B。 |
| 13 | `ALTER TABLE kline_watchlist ADD CONSTRAINT ... CHECK (code ~ '^[0-9]{6}$');` | DDL 单语句 | 可执行 | 6.2 脚本用单条多动作 ALTER 完成 DROP + ADD，避免同名冲突与空窗。 |
| 14 | `COMMIT;` | 事务结束 | **支持**【平台实测 2026-11-30】 | — |

### 6.4 定稿 `restore.sql` 逐条判定

| # | 脚本语句（摘要） | 类别 | 平台可执行性 | 说明 / 替代 |
|---|------------------|------|--------------|-------------|
| 1 | `BEGIN;` | 事务起始 | **支持**【平台实测 2026-11-30】 | — |
| 2 | `LOCK TABLE kline_watchlist IN EXCLUSIVE MODE;` | 表锁 | 事务内可用 | — |
| 3 | `LOCK TABLE kline_custom_sectors IN EXCLUSIVE MODE;` | 表锁 | 同上 | — |
| 4 | `DO $$ ... $$`：定位并 DROP 旧口径 CHECK | 匿名块 | **阻塞：不可执行** | 语义对照见 6.5-B。 |
| 5 | `ALTER TABLE kline_watchlist ADD CONSTRAINT ... 双市场 CHECK;` | DDL 单语句 | 可执行 | 6.2 脚本用单条多动作 ALTER 完成。 |
| 6 | `DO $$ ... $$`：读 GUC `fir48.restore_run_id` 选轮次，两条 `INSERT ... SELECT ... ON CONFLICT DO NOTHING` | 匿名块 | **阻塞：不可执行**；内含 `current_setting(...)` 读取、`RAISE NOTICE`、`RETURN` 分支控制流 | 语义对照见 6.5-C；平台改写由子查询取轮次，见 6.2 脚本。 |
| 7 | `COMMIT;` | 事务结束 | **支持**【平台实测 2026-11-30】 | — |

### 6.5 旧手工分步方案的矛盾（已弃用，仅作语句级语义对照）

早期手册曾给出一套人工分步改写：先只读算 `pending`、人工插入轮次并读出 `run_id`，再把 `<run_id>` 字面量填进后续两条快照 / 回载语句。这套写法存在自相矛盾：

- 一方面要求「一次提交、持锁到 COMMIT」；
- 另一方面要求「人工先读出 run_id、再填进下一条语句」——人工读与回填之间是两次独立提交，**天然跨事务，EXCLUSIVE 锁已释放**，落入「已备份未删除」或并发写入窗口。

因此该分步方案**不再作为生产回退 / 恢复步骤**；需要在平台执行器跑回退 / 恢复时，直接用 6.2 的普通 SQL 脚本（轮次由事务内子查询解析）。下列 6.5-A / B / C 仅保留为定稿 `DO` 块到普通语句的语义对照，不要照成操作手册。

#### 6.5-A 回退备份块语义对照（rollback #9）

原块做三件事：算待备份条数 → 为 0 时幂等复用最近轮次（不建空轮）→ 否则插入新 `run_id` 并落两张快照表。6.2 脚本的等价普通 SQL：仅当存在非六位自选行 / 含美股成分板块时才 `INSERT` 新轮次；快照 `INSERT ... SELECT` 的 `run_id` 取 `MAX(run_id) WHERE kind='rollback'`，并用 `NOT EXISTS` 守卫避免同轮重复落快照。

#### 6.5-B 约束 DROP 语义对照（rollback #12 / restore #4）

原块按 `pg_constraint` + `pg_attribute` 找出挂在 `code` 列上的单列 CHECK 并按名 DROP。6.2 脚本按生产已知名 `kline_watchlist_code_check` 显式 `DROP CONSTRAINT IF EXISTS` 再 ADD，包在同一条多动作 ALTER 内。执行前仍应先跑第 3 节步骤 ① 查询核对真实约束名；若约束名不同，替换为实际 `conname`，DROP 后复查 `code` 列只剩预期 CHECK。

#### 6.5-C 按轮次恢复块语义对照（restore #6）

原块读 GUC `fir48.restore_run_id`（缺省取最新一轮 `MAX(run_id) WHERE kind='rollback'`），为空则跳过，再两条 `INSERT ... SELECT ON CONFLICT DO NOTHING`。6.2 脚本不读 GUC、不人工回填：回载语句的 `WHERE b.run_id = (SELECT MAX(run_id) FROM fir48_backup_runs WHERE kind='rollback')` 在事务内取最新一轮；无备份轮次时子查询为 `NULL`，回载 0 行；`ON CONFLICT DO NOTHING` 保证重复执行 0 插入，墓碑 `deleted_at` / `rev` 按快照值保留。

### 6.6 生产回退 / 恢复预案（使用 6.2 脚本）

前置：低峰窗口；在应用层暂停自选股 / 板块写入口，或确认无人写入；先按第 3 节步骤 ① 核对 `code` 列约束名。

**回退**：

1. migration 高权限账号整份执行 `platform-rollback-and-restore.sql` 的「脚本一：回退」（单事务、持锁到 COMMIT）。
2. 复核：备份表有行且条数 = 待删除条数；主表行数 = 备份前 A 股行数；墓碑数不变；`pg_get_constraintdef` 为旧六位口径；meta rev 不回退。

**恢复**（前置：应用代码路径已重新部署为双市场口径）：

1. 整份执行同文件「脚本二：恢复」。
2. 复核：双市场 CHECK 放开；美股自选 / 混合板块按最新一轮快照回载；行数、墓碑、约束定义与快照一致；墓碑 `deleted_at` / `rev` 按快照值保留；重复执行 0 插入。

### 6.7 边界声明

生产侧**只做确认与记录，未执行回退 / 恢复**；6.6 为应急预案。6.2 脚本的本地演练通过不代替生产核对，真正执行前需在低峰窗口按清单逐项核对，并保留迁移前快照。

## 7. 平台行为断言可信度一览

| 断言 | 可信度 |
|------|--------|
| 一次提交多条语句、逐条执行并返回结果数组 | 【平台实测 2026-11-30】 |
| 多条语句跑在同一连接、同一事务（`SET LOCAL` 事务内生效） | 【平台实测 2026-11-30】 |
| `BEGIN/COMMIT` 显式事务可用 | 【平台实测 2026-11-30】 |
| 事务内 `LOCK TABLE` 可用 | 【平台实测 2026-11-30】 |
| plpgsql `DO $$` 匿名块被整条拒绝、整次提交零生效 | 【平台实测 2026-11-30】 |
| 无 psql / `--file` 整份文件直跑通道 | 平台通道实测结论 |
| 应用账号无 DDL / DELETE 权限，DDL 必须走 migration 账号 | 【已核实】代码注释 + 仓库 SQL 头注 |
| 单条 `ALTER TABLE` 多动作在平台生产库幂等可行、数据与约束语义不变 | 【平台实测 2026-11-30】 |
| 单条多动作 `ALTER TABLE` 在 PG 16.2 可执行、数据不变、语义正确、幂等 | 【本地 PG 16.2 实测】 |
| 普通 SQL 版回退 / 恢复脚本：单事务备份→谓词删除→约束替换、run_id 子查询取轮次、回载幂等、失败整事务回滚 | 【本地 PG 16.2 演练通过，16/16；生产未执行】证据见 `evidence/drill-report.md` |
| 定稿 `DO $$` 版 rollback / restore 在生产库实际执行 | 【未执行】仅语句拆解与平台能力核对，不构成演练结论 |
| 长事务持锁时长、并发阻塞影响 | 【未验证】需低峰窗口实测评估 |
| 存储过程 / `CALL` / 其它 plpgsql 结构 | 【未验证】不要默认支持 |
