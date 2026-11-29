-- FIR-48 恢复脚本：watchlist-us-codes.rollback.sql 的逆向（R84-1 按轮次快照语义）。
-- 仅在已重新部署放开双市场的代码路径后执行；由平台 migration 账号执行。可重复执行（幂等）。
--
-- 步骤：先对主表加 EXCLUSIVE 锁阻断并发写 → 重新放开双市场 CHECK →
--       从指定轮次（GUC fir48.restore_run_id）或「最新一轮回退快照」(MAX(run_id) WHERE kind='rollback')
--       回载美股自选行与混合板块；快照里的 active / deleted 墓碑、deleted_at、rev、时间戳按快照值保留，
--       不会把更早一轮的旧 active 状态复活。
-- 墓碑记录本身随快照回载；若最新一轮快照里某美股已是 deleted，恢复后仍是 deleted。
BEGIN;

-- ---------- 1. 阻断主表并发写入（允许读），锁持有到本事务 COMMIT ----------
LOCK TABLE kline_watchlist IN EXCLUSIVE MODE;
LOCK TABLE kline_custom_sectors IN EXCLUSIVE MODE;

-- ---------- 2. 重新放开双市场 CHECK（动态定位 code 列代码格式 CHECK，不依赖默认约束名；多列 / 无关约束保留） ----------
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
  ADD CONSTRAINT kline_watchlist_code_check
  CHECK (code ~ '^[0-9]{6}$' OR code ~ '^[A-Z]{1,6}(\.[A-Z])?$');

-- ---------- 3. 从指定轮次或最新一轮快照回载；已存在则不覆盖（重复执行 0 插入） ----------
-- 可选 GUC：set fir48.restore_run_id = '2'; 显式指定要恢复的备份轮次；
-- 未设置时回落 MAX(run_id) WHERE kind='rollback'（最新一轮回退快照）。
DO $$
DECLARE
  v_run_id bigint;
  v_requested text;
BEGIN
  v_requested := NULLIF(current_setting('fir48.restore_run_id', true), '');
  IF v_requested IS NOT NULL THEN
    v_run_id := v_requested::bigint;
  ELSE
    SELECT MAX(run_id) INTO v_run_id FROM fir48_backup_runs WHERE kind = 'rollback';
  END IF;

  IF v_run_id IS NULL THEN
    RAISE NOTICE '无可恢复的备份轮次，跳过回载';
    RETURN;
  END IF;
  RAISE NOTICE '恢复使用备份轮次 r%', v_run_id;

  -- 3a. 美股自选（含快照中的墓碑，state / deleted_at / rev 按快照值）。
  INSERT INTO kline_watchlist (code, state, added_at, deleted_at, updated_at, rev)
  SELECT b.code, b.state, b.added_at, b.deleted_at, b.updated_at, b.rev
  FROM fir48_backup_watchlist b
  WHERE b.run_id = v_run_id
  ON CONFLICT (code) DO NOTHING;

  -- 3b. 含美股成分板块（含快照中的板块墓碑）。
  INSERT INTO kline_custom_sectors (name, codes_json, state, created_at, updated_at, deleted_at, rev)
  SELECT b.name, b.codes_json, b.state, b.created_at, b.updated_at, b.deleted_at, b.rev
  FROM fir48_backup_sectors b
  WHERE b.run_id = v_run_id
  ON CONFLICT (name) DO NOTHING;
END $$;

COMMIT;
