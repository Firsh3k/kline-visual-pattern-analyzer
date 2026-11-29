-- FIR-48 回退脚本：恢复 v6-web-1.2.0 兼容的「仅 A 股六位数字」状态。
-- 由平台 migration 账号执行；应用账号无 DDL / DELETE 权限。可重复执行（幂等）。
--
-- 设计约束（R84-1，按轮次快照）：
--   * 每一次回退生成一个新的备份轮次（fir48_backup_runs.run_id），本轮把当时的美股自选 /
--     含美股成分的板块 / 对应墓碑整行落一份完整快照，不在历次备份之间去重；
--   * 幂等复用：持锁状态下先算待备份条数；为 0 时不新建空轮——已有回退轮次则复用最近一轮，
--     从未有过轮次也不建空轮（避免空的最新轮把 restore 覆盖成 0 条）；
--   * 备份与谓词级删除在同一事务内，先对两张主表取 EXCLUSIVE 锁（允许读、阻断写），
--     拿锁后再备份、再删除，锁持有到 COMMIT，避免写入落在「已备份未删除」窗口被静默抹掉；
--   * 非破坏：不使用 TRUNCATE、不清空清单；A 股行一行不动；DELETE 全部带明确 WHERE 谓词；
--   * 快照保留行内最新状态（active / deleted 墓碑、deleted_at、rev、时间戳），
--     恢复时只取最新一轮快照，不会复活更早一轮的旧 active 状态；
--   * 表结构演进幂等：CREATE TABLE IF NOT EXISTS + ADD COLUMN IF NOT EXISTS，
--     可在已经跑过旧版备份脚本的环境上继续使用。
--
-- 配套恢复：watchlist-us-codes.restore.sql（只从最新一轮快照逆向回载）。
BEGIN;

-- ---------- 1. 备份表结构（幂等建表 / 补列；旧环境已存在的表补齐 run_id 列） ----------
CREATE TABLE IF NOT EXISTS fir48_backup_runs (
  run_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind        text NOT NULL DEFAULT 'rollback',
  snapshot_at timestamptz NOT NULL DEFAULT now(),
  note        text
);

CREATE TABLE IF NOT EXISTS fir48_backup_watchlist (
  backup_id    bigint GENERATED ALWAYS AS IDENTITY,
  run_id       bigint,
  source       text NOT NULL,              -- 'us' = 美股自选; 'tombstone' = 删除记录
  code         text,
  state        text,
  added_at     timestamptz,
  deleted_at   timestamptz,
  updated_at   timestamptz,
  rev          bigint
);
ALTER TABLE fir48_backup_watchlist ADD COLUMN IF NOT EXISTS run_id bigint;

CREATE TABLE IF NOT EXISTS fir48_backup_sectors (
  backup_id    bigint GENERATED ALWAYS AS IDENTITY,
  run_id       bigint,
  source       text NOT NULL,              -- 'us' = 含美股成分; 'tombstone' = 板块删除记录
  name         text,
  codes_json   text,
  state        text,
  created_at   timestamptz,
  updated_at   timestamptz,
  deleted_at   timestamptz,
  rev          bigint
);
ALTER TABLE fir48_backup_sectors ADD COLUMN IF NOT EXISTS run_id bigint;

-- ---------- 2. 阻断主表并发写入（允许读），锁持有到本事务 COMMIT ----------
LOCK TABLE kline_watchlist IN EXCLUSIVE MODE;
LOCK TABLE kline_custom_sectors IN EXCLUSIVE MODE;

-- ---------- 3. 本轮快照：新 run_id，整行落一份当时状态（含墓碑），不与历次去重 ----------
DO $$
DECLARE
  v_run_id bigint;
  v_existing bigint;
  v_pending bigint;
BEGIN
  -- 持锁状态下先算待备份条数：非六位数字自选行 + 含美股成分的板块行。
  SELECT count(*) INTO v_pending FROM (
    SELECT 1 FROM kline_watchlist w WHERE w.code !~ '^[0-9]{6}$'
    UNION ALL
    SELECT 1 FROM kline_custom_sectors c WHERE EXISTS (
      SELECT 1 FROM json_array_elements_text(c.codes_json::json) e WHERE e !~ '^[0-9]{6}$'
    )
  ) t;

  -- 幂等复用：无待备份数据时不新建空轮——已有回退轮次复用最近一轮，从未有过轮次也不建空轮。
  IF v_pending = 0 THEN
    SELECT MAX(run_id) INTO v_existing FROM fir48_backup_runs WHERE kind = 'rollback';
    IF v_existing IS NOT NULL THEN
      RAISE NOTICE '已回退：无待备份美股数据，复用最近备份轮次 r%（不新建空轮次）', v_existing;
    ELSE
      RAISE NOTICE '无待备份美股数据，且历史无备份轮次；未生成空轮次';
    END IF;
    RETURN;
  END IF;

  INSERT INTO fir48_backup_runs (kind, snapshot_at, note)
  VALUES ('rollback', now(), 'FIR-48 回退前美股自选 / 混合板块 / 墓碑快照')
  RETURNING run_id INTO v_run_id;

  -- 3a. 非六位数字自选行（active 美股 + 美股墓碑）整行快照；A 股行不在备份范围。
  INSERT INTO fir48_backup_watchlist
    (run_id, source, code, state, added_at, deleted_at, updated_at, rev)
  SELECT v_run_id,
         CASE WHEN w.state = 'deleted' THEN 'tombstone' ELSE 'us' END,
         w.code, w.state, w.added_at, w.deleted_at, w.updated_at, w.rev
  FROM kline_watchlist w
  WHERE w.code !~ '^[0-9]{6}$';

  -- 3b. 含美股成分的板块（active 混合板块 + 混合板块墓碑）整行快照。
  INSERT INTO fir48_backup_sectors
    (run_id, source, name, codes_json, state, created_at, updated_at, deleted_at, rev)
  SELECT v_run_id,
         CASE WHEN c.state = 'deleted' THEN 'tombstone' ELSE 'us' END,
         c.name, c.codes_json, c.state, c.created_at, c.updated_at, c.deleted_at, c.rev
  FROM kline_custom_sectors c
  WHERE EXISTS (
    SELECT 1 FROM json_array_elements_text(c.codes_json::json) e
    WHERE e !~ '^[0-9]{6}$'
  );
END $$;

-- ---------- 4. 谓词级移除主表美股行（仅非六位数字；A 股不动） ----------
DELETE FROM kline_watchlist WHERE code !~ '^[0-9]{6}$';

DELETE FROM kline_custom_sectors c
WHERE EXISTS (
  SELECT 1 FROM json_array_elements_text(c.codes_json::json) e
  WHERE e !~ '^[0-9]{6}$'
);

-- ---------- 5. 恢复基线六位数字 CHECK（动态定位 code 列代码格式 CHECK，多列 / 无关约束保留） ----------
DO $$
DECLARE
  cname text;
  code_attnum smallint;
BEGIN
  SELECT attnum INTO code_attnum
  FROM pg_attribute
  WHERE attrelid = 'kline_watchlist'::regclass AND attname = 'code';

  FOR cname IN
    SELECT conname FROM pg_constraint
    WHERE conrelid = 'kline_watchlist'::regclass
      AND contype = 'c'
      AND array_length(conkey, 1) = 1
      AND conkey[1] = code_attnum
      AND pg_get_constraintdef(pg_constraint.oid) ~ '\[0-9\]\{6\}'
  LOOP
    EXECUTE format('ALTER TABLE kline_watchlist DROP CONSTRAINT %I', cname);
  END LOOP;
END $$;

ALTER TABLE kline_watchlist
  ADD CONSTRAINT kline_watchlist_code_check CHECK (code ~ '^[0-9]{6}$');

COMMIT;
