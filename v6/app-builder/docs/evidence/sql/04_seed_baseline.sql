-- 演练种子：贴近生产的旧数据（8 active A 股 + 2 墓碑 + 2 active 板块 + 1 板块墓碑）。
BEGIN;

INSERT INTO kline_watchlist (code, state, added_at, deleted_at, updated_at, rev) VALUES
('000001','active','2026-01-05 09:00:00+08',NULL,'2026-01-05 09:00:00+08',1),
('600519','active','2026-01-05 09:01:00+08',NULL,'2026-01-05 09:01:00+08',1),
('000002','active','2026-01-06 10:00:00+08',NULL,'2026-01-06 10:00:00+08',2),
('600036','active','2026-01-06 10:05:00+08',NULL,'2026-01-06 10:05:00+08',2),
('601318','active','2026-01-07 14:30:00+08',NULL,'2026-01-07 14:30:00+08',3),
('000651','active','2026-01-07 14:31:00+08',NULL,'2026-01-07 14:31:00+08',3),
('600900','active','2026-01-08 08:45:00+08',NULL,'2026-01-08 08:45:00+08',4),
('601899','active','2026-01-08 08:46:00+08',NULL,'2026-01-08 08:46:00+08',4),
('600000','deleted','2026-01-04 09:00:00+08','2026-01-10 11:00:00+08','2026-01-10 11:00:00+08',5),
('002594','deleted','2026-01-04 09:05:00+08','2026-01-11 15:20:00+08','2026-01-11 15:20:00+08',6);

INSERT INTO kline_watchlist_meta (id, rev) VALUES (1, 6)
ON CONFLICT (id) DO UPDATE SET rev = GREATEST(kline_watchlist_meta.rev, EXCLUDED.rev);

INSERT INTO kline_custom_sectors (name, codes_json, state, created_at, updated_at, deleted_at, rev) VALUES
('蓝筹白马','["600519","600036","601318","600900"]','active','2026-01-06 09:00:00+08','2026-01-06 09:00:00+08',NULL,2),
('深市龙头','["000001","000002","000651"]','active','2026-01-07 09:00:00+08','2026-01-07 09:00:00+08',NULL,3),
('旧科技观察','["000001","600036"]','deleted','2026-01-05 09:00:00+08','2026-01-12 10:00:00+08','2026-01-12 10:00:00+08',1);

INSERT INTO kline_custom_sectors_meta (id, rev) VALUES (1, 3)
ON CONFLICT (id) DO UPDATE SET rev = GREATEST(kline_custom_sectors_meta.rev, EXCLUDED.rev);

COMMIT;
