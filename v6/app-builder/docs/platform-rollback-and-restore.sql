-- ============================================================================
-- 平台普通 SQL 版：回退 + 恢复（面向平台数据库执行器的等价改写）
--
-- 适用通道：平台数据库执行器（不支持 plpgsql `DO $$` 匿名块、无 psql `--file`
--           整份文件通道）。本文件两段脚本均为【普通 SQL】：无匿名块、无存储
--           过程调用、无人工回填轮次。
--
-- 事务口径：run_id 在事务内由 SQL 子查询从备份轮次表取最新一轮，不依赖人工先
--           读出 run_id 再填进下一条语句（那种做法天然跨事务、锁已释放）。
--           备份、谓词删除、约束替换在同一个事务内完成，EXCLUSIVE 锁持锁到
--           COMMIT，不存在「已备份未删除」或「先删后加」的约束空窗。
--
-- 与仓库定稿脚本（server/modules/stock-analysis/ 下三份已验收 SQL）语义对齐；
--           定稿脚本字节未改，本文件是面向平台执行器的普通 SQL 改写，演练证据
--           见同目录 evidence/ 子目录。
--
-- 执行账号：migration 高权限账号（应用账号只有 SELECT / INSERT / UPDATE，
--           无 DDL / DELETE 权限，不能跑本脚本）。
-- 幂等：CREATE TABLE / ADD COLUMN IF NOT EXISTS；回载 ON CONFLICT DO NOTHING。
-- 非破坏：无 TRUNCATE；DELETE 全部带明确谓词；A 股行一行不动。
-- ============================================================================

-- ############################################################################
-- 脚本一：回退（恢复「仅 A 股六位数字」旧口径）
-- ############################################################################
BEGIN;

-- ---------- 1. 备份轮次 / 快照表（幂等建表、补列） ----------
CREATE TABLE IF NOT EXISTS fir48_backup_runs (
  run_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind        text NOT NULL DEFAULT 'rollback',
  snapshot_at timestamptz NOT NULL DEFAULT now(),
  note        text
);

CREATE TABLE IF NOT EXISTS fir48_backup_watchlist (
  backup_id   bigint GENERATED ALWAYS AS IDENTITY,
  run_id      bigint,
  source      text NOT NULL,   -- 'us' = 美股自选; 'tombstone' = 删除记录
  code        text,
  state       text,
  added_at    timestamptz,
  deleted_at  timestamptz,
  updated_at  timestamptz,
  rev         bigint
);
ALTER TABLE fir48_backup_watchlist ADD COLUMN IF NOT EXISTS run_id bigint;

CREATE TABLE IF NOT EXISTS fir48_backup_sectors (
  backup_id   bigint GENERATED ALWAYS AS IDENTITY,
  run_id      bigint,
  source      text NOT NULL,   -- 'us' = 含美股成分; 'tombstone' = 板块删除记录
  name        text,
  codes_json  text,
  state       text,
  created_at  timestamptz,
  updated_at  timestamptz,
  deleted_at  timestamptz,
  rev         bigint
);
ALTER TABLE fir48_backup_sectors ADD COLUMN IF NOT EXISTS run_id bigint;

-- ---------- 2. 阻断主表并发写入（允许读），锁持有到本事务 COMMIT ----------
LOCK TABLE kline_watchlist IN EXCLUSIVE MODE;
LOCK TABLE kline_custom_sectors IN EXCLUSIVE MODE;

-- ---------- 3. 仅当确有非六位数字自选行 / 含美股成分板块时才新建备份轮次 ----------
-- 无待备份数据时不插入空 run 行（避免空的最新一轮把恢复覆盖成 0 条）；
-- 同轮次重复执行由第 4 / 5 步的 NOT EXISTS 守卫兜底，不重复落快照。
INSERT INTO fir48_backup_runs (kind, snapshot_at, note)
SELECT 'rollback', now(), '回退前美股自选 / 混合板块 / 墓碑快照（平台普通 SQL 版）'
WHERE EXISTS (
  SELECT 1 FROM kline_watchlist w WHERE w.code !~ '^[0-9]{6}$'
) OR EXISTS (
  SELECT 1 FROM kline_custom_sectors c
  WHERE EXISTS (
    SELECT 1 FROM json_array_elements_text(c.codes_json::json) e
    WHERE e !~ '^[0-9]{6}$'
  )
);

-- ---------- 4. 自选股快照：非六位数字行（active 美股 + 美股墓碑）整行落最新一轮 ----------
INSERT INTO fir48_backup_watchlist
  (run_id, source, code, state, added_at, deleted_at, updated_at, rev)
SELECT r.run_id,
       CASE WHEN w.state = 'deleted' THEN 'tombstone' ELSE 'us' END,
       w.code, w.state, w.added_at, w.deleted_at, w.updated_at, w.rev
FROM kline_watchlist w
CROSS JOIN (
  SELECT MAX(run_id) AS run_id FROM fir48_backup_runs WHERE kind = 'rollback'
) r
WHERE w.code !~ '^[0-9]{6}$'
  AND r.run_id IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM fir48_backup_watchlist b
    WHERE b.run_id = r.run_id AND b.code = w.code
  );

-- ---------- 5. 板块快照：含美股成分的板块（active 混合板块 + 混合板块墓碑） ----------
INSERT INTO fir48_backup_sectors
  (run_id, source, name, codes_json, state, created_at, updated_at, deleted_at, rev)
SELECT r.run_id,
       CASE WHEN c.state = 'deleted' THEN 'tombstone' ELSE 'us' END,
       c.name, c.codes_json, c.state, c.created_at, c.updated_at, c.deleted_at, c.rev
FROM kline_custom_sectors c
CROSS JOIN (
  SELECT MAX(run_id) AS run_id FROM fir48_backup_runs WHERE kind = 'rollback'
) r
WHERE EXISTS (
  SELECT 1 FROM json_array_elements_text(c.codes_json::json) e
  WHERE e !~ '^[0-9]{6}$'
)
  AND r.run_id IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM fir48_backup_sectors b
    WHERE b.run_id = r.run_id AND b.name = c.name
  );

-- ---------- 6. 谓词级移除美股行（仅非六位数字；A 股 / A 股墓碑不动） ----------
DELETE FROM kline_watchlist WHERE code !~ '^[0-9]{6}$';

DELETE FROM kline_custom_sectors c
WHERE EXISTS (
  SELECT 1 FROM json_array_elements_text(c.codes_json::json) e
  WHERE e !~ '^[0-9]{6}$'
);

-- ---------- 7. 恢复六位数字 CHECK：单条多动作 ALTER ----------
-- 执行前先用 pg_constraint 查询核对 code 列约束名；此处按生产已知名
-- kline_watchlist_code_check 显式 DROP IF EXISTS 再 ADD，无「先删后加」空窗。
ALTER TABLE kline_watchlist
  DROP CONSTRAINT IF EXISTS kline_watchlist_code_check,
  ADD CONSTRAINT kline_watchlist_code_check CHECK (code ~ '^[0-9]{6}$');

COMMIT;

-- ############################################################################
-- 脚本二：恢复（回退逆向；仅在应用代码路径已重新放开双市场后执行）
-- ############################################################################
BEGIN;

-- ---------- 1. 备份表幂等保底（恢复在回退之后执行，表通常已存在；缺建则空回载） ----------
CREATE TABLE IF NOT EXISTS fir48_backup_runs (
  run_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind        text NOT NULL DEFAULT 'rollback',
  snapshot_at timestamptz NOT NULL DEFAULT now(),
  note        text
);
CREATE TABLE IF NOT EXISTS fir48_backup_watchlist (
  backup_id bigint GENERATED ALWAYS AS IDENTITY, run_id bigint, source text NOT NULL,
  code text, state text, added_at timestamptz, deleted_at timestamptz,
  updated_at timestamptz, rev bigint
);
ALTER TABLE fir48_backup_watchlist ADD COLUMN IF NOT EXISTS run_id bigint;
CREATE TABLE IF NOT EXISTS fir48_backup_sectors (
  backup_id bigint GENERATED ALWAYS AS IDENTITY, run_id bigint, source text NOT NULL,
  name text, codes_json text, state text, created_at timestamptz,
  updated_at timestamptz, deleted_at timestamptz, rev bigint
);
ALTER TABLE fir48_backup_sectors ADD COLUMN IF NOT EXISTS run_id bigint;

-- ---------- 2. 阻断并发写入，锁持到 COMMIT ----------
LOCK TABLE kline_watchlist IN EXCLUSIVE MODE;
LOCK TABLE kline_custom_sectors IN EXCLUSIVE MODE;

-- ---------- 3. 重新放开双市场 CHECK（单条多动作 ALTER） ----------
ALTER TABLE kline_watchlist
  DROP CONSTRAINT IF EXISTS kline_watchlist_code_check,
  ADD CONSTRAINT kline_watchlist_code_check
  CHECK (code ~ '^[0-9]{6}$' OR code ~ '^[A-Z]{1,6}(\.[A-Z])?$');

-- ---------- 4. 从最新一轮回退快照回载自选股 ----------
-- 轮次由子查询在事务内取 MAX(run_id) WHERE kind='rollback'；无备份轮次时
-- 子查询为 NULL，回载 0 行；ON CONFLICT (code) DO NOTHING 保证重复执行 0 插入。
INSERT INTO kline_watchlist (code, state, added_at, deleted_at, updated_at, rev)
SELECT b.code, b.state, b.added_at, b.deleted_at, b.updated_at, b.rev
FROM fir48_backup_watchlist b
WHERE b.run_id = (SELECT MAX(run_id) FROM fir48_backup_runs WHERE kind = 'rollback')
ON CONFLICT (code) DO NOTHING;

-- ---------- 5. 回载含美股成分板块（含板块墓碑） ----------
INSERT INTO kline_custom_sectors (name, codes_json, state, created_at, updated_at, deleted_at, rev)
SELECT b.name, b.codes_json, b.state, b.created_at, b.updated_at, b.deleted_at, b.rev
FROM fir48_backup_sectors b
WHERE b.run_id = (SELECT MAX(run_id) FROM fir48_backup_runs WHERE kind = 'rollback')
ON CONFLICT (name) DO NOTHING;

COMMIT;
