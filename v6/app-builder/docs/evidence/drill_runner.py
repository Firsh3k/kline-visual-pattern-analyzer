#!/usr/bin/env python3
"""
fir49-pg-drill: 在真实 PostgreSQL 16.2 上演练 docs/platform-rollback-and-restore.sql
的回退 / 恢复两段普通 SQL。

流程（与任务验收口径一一对应）：
  1) 基线 schema + 生产形态旧数据（8 active A 股 + 2 墓碑 + 3 板块），打快照/指纹；
  2) 应用账号写入美股行（AAPL、BRK.B）与混合板块，模拟上线后真实状态；
  3) psycopg 单连接、autocommit=False，整份回退脚本一次 execute（单事务、持锁到 COMMIT）；
  4) 校验：备份表有行、谓词删除生效、六位 CHECK 恢复、rev 不回退、混合板块未丢、
     无 TRUNCATE、行数符合预期；
  5) 单事务执行恢复脚本，校验四要件：旧行为（双市场 CHECK）恢复、备份可查、
     混合未丢、幂等可重跑；
  6) 失败路径：注入必失败语句，确认整事务回滚、零副作用。

证据写到 ./evidence/，机读 JSON + 文本快照。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone

import psycopg

HERE = os.path.dirname(os.path.abspath(__file__))
EVID = HERE
os.makedirs(EVID, exist_ok=True)

PG = {"host": "127.0.0.1", "port": 5548, "dbname": "kline_fir49", "user": "postgres"}
APP = dict(PG, user="kline_app", password="kline_app_pw")
# 交付脚本在上级 docs 目录；基线 SQL 在本目录 sql/ 下。
DELIVERABLE = os.path.join(os.path.dirname(HERE), "platform-rollback-and-restore.sql")

SECTOR_US_MIXED = "美股混合观察"


def load_scripts() -> tuple[str, str]:
    text = open(DELIVERABLE, encoding="utf-8").read()
    marker = "-- 脚本二：恢复"
    idx = text.index(marker)
    rollback = text[:idx]
    restore = text[idx:]
    return rollback, restore


def strip_tx_markers(sql: str) -> str:
    """演练由 psycopg 统一管理事务：剔除脚本里独立的 BEGIN;/COMMIT; 行。

    交付文件保留 BEGIN/COMMIT（平台执行器通道用）；psycopg 单连接演练时去掉，
    避免脚本内 COMMIT 把后续失败语句之前的改动提前落库。
    """
    return "\n".join(ln for ln in sql.splitlines() if ln.strip() not in ("BEGIN;", "COMMIT;"))


def connect(superuser: bool = True):
    conn = psycopg.connect(**(PG if superuser else APP), autocommit=False)
    conn.row_factory = psycopg.rows.dict_row
    return conn


def snapshot(cur) -> dict:
    cur.execute(
        """
        SELECT count(*) AS rows,
               count(*) FILTER (WHERE state='active') AS active,
               count(*) FILTER (WHERE state='deleted') AS tombstones,
               count(*) FILTER (WHERE code ~ '^[0-9]{6}$') AS six_digit,
               count(*) FILTER (WHERE code !~ '^[0-9]{6}$') AS non_six
        FROM kline_watchlist
        """
    )
    w = dict(cur.fetchone())
    cur.execute(
        """
        SELECT count(*) AS rows,
               count(*) FILTER (WHERE state='active') AS active,
               count(*) FILTER (WHERE state='deleted') AS tombstones
        FROM kline_custom_sectors
        """
    )
    s = dict(cur.fetchone())
    cur.execute("SELECT rev FROM kline_watchlist_meta WHERE id=1")
    w_meta = cur.fetchone()["rev"]
    cur.execute("SELECT rev FROM kline_custom_sectors_meta WHERE id=1")
    s_meta = cur.fetchone()["rev"]
    cur.execute(
        """
        SELECT pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE conrelid='kline_watchlist'::regclass
          AND contype='c' AND conname='kline_watchlist_code_check'
        """
    )
    con = cur.fetchone()
    cur.execute("SELECT code, state, added_at, deleted_at, updated_at, rev FROM kline_watchlist ORDER BY code")  # noqa: E501
    w_rows = [list(r.values()) for r in cur.fetchall()]
    cur.execute("SELECT name, codes_json, state, rev FROM kline_custom_sectors ORDER BY name")
    s_rows = [list(r.values()) for r in cur.fetchall()]
    fp = hashlib.md5(json.dumps({"w": w_rows, "s": s_rows}, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    return {
        "watchlist": w,
        "sectors": s,
        "watchlist_meta_rev": w_meta,
        "sectors_meta_rev": s_meta,
        "code_check": con["pg_get_constraintdef"] if con else None,
        "watchlist_codes": [r[0] for r in w_rows],
        "sector_names": [r[0] for r in s_rows],
        "fingerprint": fp,
    }


def backup_state(cur) -> dict:
    out: dict = {"runs": [], "watchlist": [], "sectors": []}
    cur.execute("SELECT run_id, kind, note FROM fir48_backup_runs ORDER BY run_id")
    out["runs"] = [list(r.values()) for r in cur.fetchall()]
    cur.execute("SELECT run_id, source, code, state, rev FROM fir48_backup_watchlist ORDER BY run_id, code")
    out["watchlist"] = [list(r.values()) for r in cur.fetchall()]
    cur.execute("SELECT run_id, source, name, state, rev FROM fir48_backup_sectors ORDER BY run_id, name")
    out["sectors"] = [list(r.values()) for r in cur.fetchall()]
    return out


def write_json(name: str, obj: dict) -> None:
    with open(os.path.join(EVID, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=str)


def main() -> int:
    checks: list[dict] = []

    def check(cid: str, desc: str, ok: bool, detail: dict | None = None):
        checks.append({"id": cid, "desc": desc, "pass": bool(ok), "detail": detail or {}})
        print(f"[{'PASS' if ok else 'FAIL'}] {cid} {desc} {detail or ''}")

    rollback_sql, restore_sql = load_scripts()
    rollback_sql = strip_tx_markers(rollback_sql)
    restore_sql = strip_tx_markers(restore_sql)

    # ---- 1. 基线 schema + 种子 ----
    with connect() as conn:
        conn.autocommit = True
        cur = conn.cursor()
        for fn in ["01_baseline_watchlist.sql", "02_baseline_sectors.sql", "03_grants.sql", "04_seed_baseline.sql"]:
            cur.execute(open(os.path.join(HERE, "sql", fn), encoding="utf-8").read())
        cur.execute("SELECT version()")
        pg_version = cur.fetchone()["version"]
        base = snapshot(cur)
    write_json("baseline.json", {"pg_version": pg_version, "snapshot": base})
    check("B1", "基线 10 行自选（8 active + 2 墓碑）、3 板块",
          base["watchlist"]["rows"] == 10 and base["watchlist"]["active"] == 8
          and base["watchlist"]["tombstones"] == 2 and base["sectors"]["rows"] == 3,
          {"watchlist": base["watchlist"], "sectors": base["sectors"]})
    check("B2", "基线 CHECK 为仅六位数字",
          base["code_check"] == "CHECK ((code ~ '^[0-9]{6}$'::text))",
          {"code_check": base["code_check"]})

    # ---- 迁移等价：单条多动作 ALTER 放开双市场（平台已实测形式） ----
    with connect() as conn:
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute(
            "ALTER TABLE kline_watchlist "
            "DROP CONSTRAINT IF EXISTS kline_watchlist_code_check, "
            "ADD CONSTRAINT kline_watchlist_code_check "
            "CHECK (code ~ '^[0-9]{6}$' OR code ~ '^[A-Z]{1,6}(\\.[A-Z])?$');"
        )

    # ---- 2. 应用账号写入美股行 + 混合板块 ----
    with connect(superuser=False) as conn:
        cur = conn.cursor()
        ts = datetime(2026, 11, 30, 10, 0, tzinfo=timezone.utc)
        cur.execute(
            "INSERT INTO kline_watchlist (code, state, added_at, deleted_at, updated_at, rev) "
            "VALUES ('AAPL','active',%s,NULL,%s,7),('BRK.B','active',%s,NULL,%s,7)",
            (ts, ts, ts, ts),
        )
        cur.execute(
            "INSERT INTO kline_custom_sectors (name, codes_json, state, created_at, updated_at, deleted_at, rev) "
            "VALUES (%s,'[\"600519\",\"AAPL\",\"BRK.B\"]','active',%s,%s,NULL,4)",
            (SECTOR_US_MIXED, ts, ts),
        )
        conn.commit()
    with connect() as conn:
        pre = snapshot(conn.cursor())
    write_json("pre_rollback.json", {"snapshot": pre})
    check("U1", "应用账号写入 AAPL / BRK.B / 混合板块成功",
          "AAPL" in pre["watchlist_codes"] and "BRK.B" in pre["watchlist_codes"]
          and SECTOR_US_MIXED in pre["sector_names"],
          {"watchlist_codes": pre["watchlist_codes"], "sector_names": pre["sector_names"]})
    check("U2", "迁移后 12 行自选（10 active + 2 墓碑）、4 板块",
          pre["watchlist"]["rows"] == 12 and pre["sectors"]["rows"] == 4,
          {"watchlist": pre["watchlist"], "sectors": pre["sectors"]})

    # ---- 3. 单事务整份回退脚本一次 execute ----
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(rollback_sql)  # 整份脚本（含 BEGIN/COMMIT）一次提交
        conn.commit()
        rb = snapshot(cur)
        backup = backup_state(cur)
    write_json("post_rollback.json", {"snapshot": rb, "backup": backup})

    # ---- 4. 回退校验 ----
    check("R1", "谓词删除生效：美股移除、A 股与 A 股墓碑保留",
          rb["watchlist"]["rows"] == 10 and rb["watchlist"]["active"] == 8
          and rb["watchlist"]["tombstones"] == 2
          and "AAPL" not in rb["watchlist_codes"] and "BRK.B" not in rb["watchlist_codes"]
          and set(base["watchlist_codes"]) == set(rb["watchlist_codes"]),
          {"watchlist": rb["watchlist"], "codes": rb["watchlist_codes"]})
    check("R2", "混合板块移出主表但备份未丢",
          SECTOR_US_MIXED not in rb["sector_names"]
          and any(row[2] == SECTOR_US_MIXED for row in backup["sectors"]),
          {"sector_names": rb["sector_names"], "backup_sectors": backup["sectors"]})
    check("R3", "备份表有行：2 条美股自选 + 1 条混合板块，单一轮次",
          len(backup["watchlist"]) == 2 and len(backup["sectors"]) == 1
          and len(backup["runs"]) == 1,
          {"backup": backup})
    check("R4", "六位数字 CHECK 恢复",
          rb["code_check"] == "CHECK ((code ~ '^[0-9]{6}$'::text))",
          {"code_check": rb["code_check"]})
    check("R5", "rev 单调不回退：A 股 rev 与基线一致、meta rev 不变",
          rb["watchlist_meta_rev"] == base["watchlist_meta_rev"]
          and rb["sectors_meta_rev"] == base["sectors_meta_rev"],
          {"meta": [rb["watchlist_meta_rev"], rb["sectors_meta_rev"]]})
    check("R6", "无 TRUNCATE：A 股行 added_at/rev 指纹与基线一致",
          rb["fingerprint"] == base["fingerprint"],
          {"fp_base": base["fingerprint"], "fp_after_rollback": rb["fingerprint"]})

    # ---- 5. 单事务恢复脚本 + 四要件 + 幂等 ----
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(restore_sql)
        conn.commit()
        rs = snapshot(cur)
        backup2 = backup_state(cur)
    write_json("post_restore.json", {"snapshot": rs, "backup": backup2})
    check("P1", "旧行为恢复：双市场 CHECK 重新放开",
          "OR" in (rs["code_check"] or ""), {"code_check": rs["code_check"]})
    check("P2", "备份可查：回载来源最新一轮快照仍在",
          len(backup2["runs"]) >= 1 and len(backup2["watchlist"]) == 2
          and len(backup2["sectors"]) == 1, {"backup": backup2})
    check("P3", "混合板块未丢：AAPL/BRK.B/混合板块回载",
          "AAPL" in rs["watchlist_codes"] and "BRK.B" in rs["watchlist_codes"]
          and SECTOR_US_MIXED in rs["sector_names"],
          {"codes": rs["watchlist_codes"], "sector_names": rs["sector_names"]})
    check("P4", "恢复后行数回到回退前 12 / 4",
          rs["watchlist"]["rows"] == 12 and rs["sectors"]["rows"] == 4,
          {"watchlist": rs["watchlist"], "sectors": rs["sectors"]})

    # 幂等：第二次恢复 0 插入
    with connect() as conn:
        cur = conn.cursor()
        cur.execute("SELECT count(*) AS c FROM kline_watchlist")
        before_w = cur.fetchone()["c"]
        cur.execute("SELECT count(*) AS c FROM kline_custom_sectors")
        before_s = cur.fetchone()["c"]
        cur.execute(restore_sql)
        conn.commit()
        cur.execute("SELECT count(*) AS c FROM kline_watchlist")
        after_w = cur.fetchone()["c"]
        cur.execute("SELECT count(*) AS c FROM kline_custom_sectors")
        after_s = cur.fetchone()["c"]
    write_json("restore_idempotent.json", {"before": [before_w, before_s], "after": [after_w, after_s]})
    check("P5", "恢复脚本幂等：二次执行 0 新插入",
          before_w == after_w and before_s == after_s,
          {"before": [before_w, before_s], "after": [after_w, after_s]})

    # ---- 6. 失败路径：注入必失败语句，整事务回滚、零副作用 ----
    with connect() as conn:
        cur = conn.cursor()
        fail_pre = snapshot(cur)
        fail_backup_before = backup_state(cur)
    # 回退脚本（已剔除 BEGIN/COMMIT 标记）同一事务内追加一条引用不存在列的必失败语句
    broken = rollback_sql + "\nDELETE FROM kline_watchlist WHERE no_such_column = 1;\n"
    failure: dict = {"error": None, "rolled_back": False}
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(broken)
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - 记录任意 SQL 失败
        failure["error"] = f"{type(exc).__name__}: {exc}"
        conn.rollback()
        failure["rolled_back"] = True
    finally:
        conn.close()
    with connect() as conn:
        after_fail = snapshot(conn.cursor())
        fail_backup_after = backup_state(conn.cursor())
    failure["post_state"] = after_fail
    failure["backup_unchanged"] = fail_backup_before == fail_backup_after
    write_json("failure_path.json", failure)
    check("F1", "失败语句导致整事务回滚（零副作用）",
          failure["rolled_back"] and after_fail["fingerprint"] == fail_pre["fingerprint"]
          and failure["backup_unchanged"],
          {"error": failure["error"], "backup_unchanged": failure["backup_unchanged"]})

    # ---- 汇总 ----
    total = len(checks)
    passed = sum(1 for c in checks if c["pass"])
    report = {"generated_at": datetime.now(timezone.utc).isoformat(),
              "pg_version": pg_version, "checks": checks, "passed": passed, "total": total}
    write_json("report.json", report)
    print(f"\n汇总：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
