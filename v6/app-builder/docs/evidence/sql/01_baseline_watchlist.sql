-- 演练基线：迁移前旧口径（仅 A 股六位数字），约束名对齐生产 kline_watchlist_code_check。
CREATE TABLE IF NOT EXISTS kline_watchlist (
  code        text PRIMARY KEY,
  state       text NOT NULL CHECK (state IN ('active', 'deleted')),
  added_at    timestamptz NOT NULL,
  deleted_at  timestamptz,
  updated_at  timestamptz NOT NULL,
  rev         bigint NOT NULL,
  CONSTRAINT kline_watchlist_code_check CHECK (code ~ '^[0-9]{6}$')
);
CREATE TABLE IF NOT EXISTS kline_watchlist_meta (
  id   int PRIMARY KEY CHECK (id = 1),
  rev  bigint NOT NULL
);
INSERT INTO kline_watchlist_meta (id, rev)
SELECT 1, COALESCE(MAX(rev), 0) FROM kline_watchlist
ON CONFLICT (id) DO NOTHING;
