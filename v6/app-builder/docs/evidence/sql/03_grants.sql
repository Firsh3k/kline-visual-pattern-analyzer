-- 应用运行账号 kline_app：与生产基线一致——仅 SELECT / INSERT / UPDATE，
-- 无 DELETE / CREATE / DDL。回退 / 恢复脚本由 migration 高权限账号执行。
GRANT USAGE ON SCHEMA public TO kline_app;
GRANT SELECT, INSERT, UPDATE ON TABLE
  kline_watchlist,
  kline_watchlist_meta,
  kline_custom_sectors,
  kline_custom_sectors_meta
TO kline_app;
