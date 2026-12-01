-- 演练基线：自定义板块表（与生产结构一致；板块 code 维度无独立 CHECK）。
CREATE TABLE IF NOT EXISTS kline_custom_sectors (
  name        text PRIMARY KEY CHECK (char_length(name) BETWEEN 1 AND 30),
  codes_json  text NOT NULL,
  state       text NOT NULL CHECK (state IN ('active', 'deleted')),
  created_at  timestamptz NOT NULL,
  updated_at  timestamptz NOT NULL,
  deleted_at  timestamptz,
  rev         bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS kline_custom_sectors_meta (
  id   int PRIMARY KEY CHECK (id = 1),
  rev  bigint NOT NULL
);
INSERT INTO kline_custom_sectors_meta (id, rev)
SELECT 1, COALESCE(MAX(rev), 0) FROM kline_custom_sectors
ON CONFLICT (id) DO NOTHING;
