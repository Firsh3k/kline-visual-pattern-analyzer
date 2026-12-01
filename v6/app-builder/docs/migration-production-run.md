# 生产迁移实际执行记录（可复现）

> 留痕对象：`kline_watchlist.code` 列 CHECK 约束从「仅 6 位数字」放开为「6 位数字 或 1-6 位大写字母（可带 `.A` 后缀）」。
> 本文记录的是 **2026-11-29 生产库实际执行过程与前后校验输出**，不是脚本设计说明。同类迁移照本文第 9 节清单逐项执行即可复核。
> 平台操作能力边界、意外处置与回退/恢复拆解见同目录 [`platform-sql-execution-playbook.md`](./platform-sql-execution-playbook.md)。

## 1. 背景与目标

- 旧口径：`code ~ '^[0-9]{6}$'`（A 股 6 位数字，如 `600519`）。
- 新口径：`code ~ '^[0-9]{6}$' OR code ~ '^[A-Z]{1,6}(\.[A-Z])?$'`（A 股 6 位数字；美股 1-6 位大写字母，可带单字母后缀，如 `AAPL`、`BRK.B`）。
- 性质：非破坏迁移。只替换 `code` 列的 CHECK 约束，不改写任何数据行；A 股行、删除记录（墓碑）、行顺序、`rev` 版本号全部原样保留；不新增/删除列，不重写表，不动应用账号权限。
- 口径对齐：DB 层 CHECK 只接受**大写**字母；小写/带空格代码（如 `aapl`、` AAPL `）由 BFF `normalizeCode` 去空格转大写后入库，DB 不负责归一化。格式合法但未登记的美股 DB 层放行，是否可取数由应用层 `US_EXCHANGE_MAP` 拦截。

## 2. 执行通道与账号

| 项 | 结论 |
|----|------|
| 执行通道 | 平台数据库执行器（等价于 `lark-cli apps +db-execute` 的应用内 DDL/DML 通道）。DDL 属 high-risk 操作，需在执行器内显式确认。 |
| 执行账号 | 平台高权限 **migration 账号**，凭据由平台自动注入。 |
| 应用账号 | 只有 `SELECT / INSERT / UPDATE`，**无 DDL 权限**，也无 `DELETE`。**MUST NOT** 用应用账号跑本迁移；用应用账号执行 DDL 会报 SQLSTATE `42501`（insufficient privilege）。 |

## 3. 与仓库 SQL 的偏差（必须明写）

仓库脚本 `server/modules/stock-analysis/watchlist-us-codes.migration.sql` 使用的是 `DO $$ ... $$` 匿名块 + 幂等 DROP/ADD，并包在 `BEGIN; ... COMMIT;` 事务里。**生产上这份 .sql 没有整份执行**，原因是平台执行器的实测限制：

- 平台执行器**不支持 plpgsql `DO $$` 匿名块**：2026-11-30 平台实测，`DO` 块被解析守卫整条拒绝，报错 `暂未支持的 SQL 类型: *pg_query.Node_DoStmt`，且提示 `No statements were applied`（整次提交零生效，不部分应用）；
- 平台执行器**没有 psql 原生通道**，也没有 `--file` 整份执行 .sql 的通道；
- 平台本身支持一次提交多条语句、在同一连接同一事务内逐条执行（`BEGIN/COMMIT`、`LOCK TABLE`、`SET LOCAL` 均已 2026-11-30 实测可用，详见手册）；本次生产改为两条独立语句（显式约束名）逐条提交，是为绕开 `DO` 块，而不是因为执行器只能跑单条语句。该两条路径属 4.2 历史实录，不可照抄为复现步骤。

**语义等价、字节路径不同**：最终约束定义与仓库脚本目标一致；差别只在定位旧约束的方式——仓库脚本在匿名块内按 `pg_constraint` 动态定位 code 列上的旧 CHECK，生产执行时按已知约束名 `kline_watchlist_code_check` 显式 DROP。

> 三份 SQL 文件在本次留痕 PR 中**未做任何修改**，sha256 钉死值见第 8 节。

## 4. 生产实际执行的语句

> **【历史实录，不可照抄为复现步骤】** 2026-11-29 生产本次是按两条独立语句逐条提交的（见 4.2「历史实录」）。
> 这是当时为绕开平台执行器不支持 `DO $$` 匿名块所采取的实际路径；**同类迁移的复现 / 推荐形式见 4.1 与手册 4.1，应为单条多动作 `ALTER TABLE`**，不要照抄下面的先 DROP 再 ADD 两条写法。

### 4.1 推荐复现形式：单条多动作 `ALTER TABLE`（2026-11-30 生产库实测）

```sql
ALTER TABLE kline_watchlist DROP CONSTRAINT IF EXISTS kline_watchlist_code_check, ADD CONSTRAINT kline_watchlist_code_check CHECK (code ~ '^[0-9]{6}$' OR code ~ '^[A-Z]{1,6}(\.[A-Z])?$');
```

- 该形式 2026-11-30 在生产库 `kline_watchlist` 上幂等重跑实测：返回 `ok: true`、`command: "ALTER_TABLE"`；执行后约束仍 1 份、定义与执行前一致，行数 total 18 / active 16 / deleted 2 未变 → 不存在约束空窗。

### 4.2 历史实录：2026-11-29 实际提交的两条独立语句（不可照抄）

> 当时未把整份仓库脚本（含 `DO` 块）提交执行；平台事务控制能力已于 2026-11-30 复测可用，口径见手册第 2 节。两条写法之间存在「先删后加」约束空窗，仅作为当时事实留痕。

语句 1（移除旧 CHECK，约束名不存在时为空操作）：

```sql
ALTER TABLE kline_watchlist DROP CONSTRAINT IF EXISTS kline_watchlist_code_check;
```

语句 2（换上双市场 CHECK）：

```sql
ALTER TABLE kline_watchlist
  ADD CONSTRAINT kline_watchlist_code_check
  CHECK (code ~ '^[0-9]{6}$' OR code ~ '^[A-Z]{1,6}(\.[A-Z])?$');
```

## 5. 执行时间

- 迁移完成时间：**2026-11-29 约 23:10（+08）**。
- 部署发布创建时间：**2026-11-29 23:14:56**；迁移在发布创建**之前**完成。
- 平台执行器未返回语句级时间戳，以上时间按执行记录口径表述，不拆到单条语句。

## 6. 执行前后校验清单（可复制）

### 6.1 约束定义与条数

```sql
SELECT conname, contype, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid = 'kline_watchlist'::regclass
ORDER BY conname;
```

### 6.2 行数 / 墓碑 / 代码格式分布

```sql
SELECT
  count(*)                                                          AS rows,
  count(*) FILTER (WHERE state = 'deleted')                        AS tombstones,
  count(*) FILTER (WHERE code ~ '^[0-9]{6}$')                      AS six_digit,
  count(*) FILTER (WHERE code !~ '^[0-9]{6}$')                     AS non_six_digit
FROM kline_watchlist;
```

### 6.3 版本号与板块表

```sql
-- 自选股版本行
SELECT rev FROM kline_watchlist_meta WHERE id = 1;

-- 自定义板块：行数与行内 rev（板块表 code 维度无独立 CHECK，格式校验在 BFF/Python 层）
SELECT count(*) AS sectors_rows, max(rev) AS sectors_max_rev
FROM kline_custom_sectors;
```

### 6.4 语义验证（只读，不落数据）

```sql
SELECT
  ('AAPL'  ~ '^[0-9]{6}$' OR 'AAPL'  ~ '^[A-Z]{1,6}(\.[A-Z])?$') AS aapl,
  ('BRK.B' ~ '^[0-9]{6}$' OR 'BRK.B' ~ '^[A-Z]{1,6}(\.[A-Z])?$') AS brk_b,
  ('aapl'  ~ '^[0-9]{6}$' OR 'aapl'  ~ '^[A-Z]{1,6}(\.[A-Z])?$') AS lower_aapl;
```

## 7. 实际校验输出

### 7.1 迁移前 / 迁移后对照

| 指标 | 迁移前 | 迁移后 |
|------|--------|--------|
| `kline_watchlist` 总行数 | 18 | 18 |
| `state='deleted'` 墓碑行数 | 2 | 2 |
| 6 位数字代码行数 | 18 | 18 |
| 非六位数字代码行数 | 0 | 0 |
| `kline_watchlist_meta.rev` | 3 | 3 |
| `kline_custom_sectors` 行数 / 行内 rev | 1 行 / rev 2 | 1 行 / rev 2 |
| `code` 列 CHECK 约束 | 仅 1 份，定义为仅 6 位数字 | 仅 1 份，定义为双市场 |

> 注：后续功能验收曾把 `kline_watchlist_meta.rev` 写到 5、`kline_custom_sectors_meta.rev` 写到 3，验收后已清理；那是迁移之后的独立变更，与本次迁移无关。本表记录的是迁移时点的 rev 3 / rev 2。

### 7.2 语义验证输出

| 输入 | 结果 |
|------|------|
| `'AAPL'` | `true` |
| `'BRK.B'` | `true` |
| `'aapl'` | `false` |

### 7.3 幂等性（历史实录）

4.2 那两条独立语句在生产上重跑一次，**零报错**；重跑后 `code` 列仍只有 1 份双市场 CHECK。推荐的单条多动作 `ALTER` 幂等复测见 7.4。

### 7.4 事后复核（2026-11-30，只读）

复核查询：

```sql
SELECT conname, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid = 'kline_watchlist'::regclass
ORDER BY conname;
```

复核结果：

- `kline_watchlist` 共 **3 条约束**：主键 `kline_watchlist_pkey`、`kline_watchlist_code_check`、`state` 检查约束 `kline_watchlist_state_check`（以库内实际命名为准）。
- `code` CHECK 定义（`pg_get_constraintdef` 原文）：

```text
CHECK (((code ~ '^[0-9]{6}$'::text) OR (code ~ '^[A-Z]{1,6}(\.[A-Z])?$'::text)))
```

- 同日（2026-11-30）在生产库 `kline_watchlist` 上把第 4 节那条单条多动作 `ALTER`（定义与现状完全相同）幂等重跑了一次：返回 `ok: true`、`command: "ALTER_TABLE"`；复查约束仍只有 1 份、定义与执行前完全一致，行数 total 18 / active 16 / deleted 2 未变。该次验证未改变任何数据与约束语义，证据与平台口径详见手册第 4 节。

## 8. 附：仓库 SQL 文件 sha256（本次未改动）

| 文件 | sha256 |
|------|--------|
| `server/modules/stock-analysis/watchlist-us-codes.migration.sql` | `cc7df4738f41ca345a995aba660fd084e600662cb03227e8b863bccbe0e6dc83` |
| `server/modules/stock-analysis/watchlist-us-codes.rollback.sql` | `dc1c8c18df7540715a5a367c541b82b45dee30b89140ad9455b1a6e9efe2cd9b` |
| `server/modules/stock-analysis/watchlist-us-codes.restore.sql` | `3d3b86848ad0961547466c792937b81eb045b34011a8bb0fbe0faaec6a8f4215` |

## 9. 复现步骤（同类迁移照此执行）

1. **执行前**：用 6.1 / 6.2 / 6.3 查询留底，记录约束名、定义、行数、墓碑数、rev、板块行数。
2. **确认通道与账号**：登录平台数据库执行器，确认当前为 migration 高权限账号；不要用应用账号。
3. **执行 DDL**：按 4.1 的单条多动作 `ALTER TABLE`（`DROP CONSTRAINT IF EXISTS` + `ADD CONSTRAINT` 同一条语句）一次提交；确认返回 `ok: true`、`command: ALTER_TABLE`。不要拆成先 DROP 再 ADD 两条独立提交（那是 4.2 的历史实录，存在约束空窗）。
4. **执行后**：重跑 6.1 / 6.2 / 6.3，对照第 7.1 节表格确认行数、墓碑、rev、板块行数不变，`code` CHECK 仅 1 份且为双市场定义。
5. **语义验证**：跑 6.4，确认 `AAPL`、`BRK.B` 为 `true`，`aapl` 为 `false`。
6. **留痕**：把前后查询输出、执行时间、执行账号通道补记到本文档对应小节。
