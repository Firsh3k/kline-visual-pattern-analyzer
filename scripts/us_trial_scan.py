#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美股试用清单连续扫描脚本（每个交易日收盘后跑一次，结果落 `runs/`）。

固定 19 只常用美股，另可通过 `--extra-code` 追加一只（凑满 20 只）。两种模式：

- ``--mode api``：默认打并行应用的 ``POST /api/scan``（浏览器侧口径，需会话 cookie 与 CSRF）；
  批量端点不返回逐只耗时，逐只 ``elapsed_s`` 记 ``null``，仅 ``wall_clock_s`` 为整批真实耗时。
  加 ``--per-code`` 改为逐只打 ``GET /api/analyze/<code>``，取真实逐只耗时::

      # 批量口径（默认）
      python3 scripts/us_trial_scan.py --mode api \
          --base https://<并行应用地址> --cookie "<suda 会话>" --csrf <token>
      # 逐只口径（真实逐只耗时）
      python3 scripts/us_trial_scan.py --mode api --per-code \
          --base https://<并行应用地址> --cookie "<suda 会话>" --csrf <token>

- ``--mode cli``：串行跑本地 Python 分析器（无 SSO 依赖，用于沙箱 / VM 复跑），逐只真实计时::

      python3 scripts/us_trial_scan.py --mode cli \
          --python-analyzer v6/app-builder/python_analyzer.py

每次运行：
- 逐只记录 code、成功 / 失败、耗时（批量 API 口径下为 null）、错误原文、data_hash、as_of，
  写 ``runs/<YYYY-MM-DD>.json``；
- 汇总 append 到 ``runs/ledger.csv``，列：
  ``date,total,success,failed,fail_reasons,wall_clock_s,avg_s,release_id,head_sha,notes``。

``wall_clock_s`` / ``avg_s`` 必须是真实测量得来（``avg_s = wall_clock_s / total``），
不用常数凑。失败原因必须记原文（如 ``UNSUPPORTED_CODE``、超时、HTTP 5xx），不能只记 0/1。
"""
from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = REPO_ROOT / "runs"
LEDGER = RUNS_DIR / "ledger.csv"

#: 固定常用清单（19 只）；--extra-code 追加第 20 只。
DEFAULT_CODES = [
    "AAPL", "NVDA", "BRK.B", "MSFT", "GOOGL", "AMZN", "META", "TSLA", "AVGO",
    "JPM", "V", "UNH", "XOM", "WMT", "MA", "HD", "PG", "COST", "JNJ",
]

LEDGER_COLUMNS = [
    "date", "total", "success", "failed", "fail_reasons", "wall_clock_s",
    "avg_s", "release_id", "head_sha", "notes",
]


def _http_post(url: str, body: Dict[str, Any], cookie: Optional[str],
               csrf: Optional[str], timeout: int = 30) -> Dict[str, Any]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["x-suda-csrf-token"] = csrf
        headers["Cookie"] = f"suda-csrf-token={csrf}" + (f"; {cookie}" if cookie else "")
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get(url: str, cookie: Optional[str], csrf: Optional[str],
              timeout: int = 30) -> Dict[str, Any]:
    headers = {"Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if csrf:
        headers["x-suda-csrf-token"] = csrf
        headers["Cookie"] = f"suda-csrf-token={csrf}" + (f"; {cookie}" if cookie else "")
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _analyze_doc_fields(doc: Dict[str, Any]) -> Dict[str, Any]:
    """从 /api/analyze 完整返回里取 data_hash / as_of / name / dominant。"""
    data_hash = (doc.get("input") or {}).get("data_hash") \
        or (doc.get("summary") or {}).get("data_hash")
    summary = doc.get("summary") or {}
    return {
        "data_hash": data_hash,
        "as_of": doc.get("as_of") or summary.get("as_of"),
        "name": doc.get("name"),
        "dominant": summary.get("dominant"),
    }


def run_api(codes: List[str], base: str, cookie: Optional[str],
            csrf: Optional[str], timeout: int,
            per_code: bool = False) -> List[Dict[str, Any]]:
    """API 模式。

    - ``per_code=False``：一次 ``POST /api/scan`` 批量请求；服务端不返回逐只耗时，
      逐只 ``elapsed_s`` 为 ``None``（不伪造批量总时长）。
    - ``per_code=True``：逐只 ``GET /api/analyze/<code>``，记录真实逐只耗时。
    """
    base = base.rstrip("/")

    if not per_code:
        try:
            payload = _http_post(f"{base}/api/scan", {"codes": codes}, cookie, csrf, timeout)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
        except Exception as exc:  # noqa: BLE001 - 统一记原文
            raise RuntimeError(f"请求 /api/scan 失败：{exc}") from exc

        items = {str(i.get("code")): i for i in payload.get("items", [])}
        failed = {str(f.get("code")): f.get("reason", "未知错误")
                  for f in payload.get("failed", [])}

        results: List[Dict[str, Any]] = []
        for code in codes:
            if code in items:
                item = items[code]
                results.append({
                    "code": code, "ok": True, "elapsed_s": None,
                    "error": None,
                    "data_hash": item.get("data_hash"),
                    "as_of": item.get("as_of"),
                    "name": item.get("name"),
                    "dominant": item.get("dominant"),
                })
            else:
                results.append({
                    "code": code, "ok": False, "elapsed_s": None,
                    "error": failed.get(code, "未出现在成功或失败清单中"),
                    "data_hash": None, "as_of": None, "name": None, "dominant": None,
                })
        return results

    # 逐只口径：真实逐只计时
    results = []
    for code in codes:
        t0 = time.monotonic()
        try:
            doc = _http_get(f"{base}/api/analyze/{code}", cookie, csrf, timeout)
            elapsed = round(time.monotonic() - t0, 3)
            results.append({
                "code": code, "ok": True, "elapsed_s": elapsed, "error": None,
                **_analyze_doc_fields(doc),
            })
        except urllib.error.HTTPError as exc:
            elapsed = round(time.monotonic() - t0, 3)
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            try:
                body = json.loads(detail)
                reason = body.get("message") or body.get("error") or detail
            except json.JSONDecodeError:
                reason = detail
            results.append({
                "code": code, "ok": False, "elapsed_s": elapsed,
                "error": f"HTTP {exc.code}: {reason}",
                "data_hash": None, "as_of": None, "name": None, "dominant": None,
            })
        except Exception as exc:  # noqa: BLE001 - 记原文
            results.append({
                "code": code, "ok": False,
                "elapsed_s": round(time.monotonic() - t0, 3),
                "error": str(exc), "data_hash": None, "as_of": None,
                "name": None, "dominant": None,
            })
    return results


def run_cli(codes: List[str], analyzer: Path, timeout: int) -> List[Dict[str, Any]]:
    """串行跑本地分析器；逐只记返回码 / 错误原文 / data_hash / as_of。"""
    cwd = analyzer.parent
    results: List[Dict[str, Any]] = []
    for code in codes:
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [sys.executable, str(analyzer), code],
                cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
            )
            elapsed = time.monotonic() - t0
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).strip().splitlines()
                results.append({
                    "code": code, "ok": False, "elapsed_s": round(elapsed, 3),
                    "error": err[-1] if err else f"退出码 {proc.returncode}",
                    "data_hash": None, "as_of": None, "name": None, "dominant": None,
                })
                continue
            doc = json.loads(proc.stdout.strip())
            results.append({
                "code": code, "ok": True, "elapsed_s": round(elapsed, 3), "error": None,
                "data_hash": (doc.get("input") or {}).get("data_hash"),
                "as_of": doc.get("as_of"),
                "name": doc.get("name"),
                "dominant": (doc.get("summary") or {}).get("dominant"),
            })
        except subprocess.TimeoutExpired:
            results.append({
                "code": code, "ok": False, "elapsed_s": round(time.monotonic() - t0, 3),
                "error": f"超时（>{timeout}s）", "data_hash": None, "as_of": None,
                "name": None, "dominant": None,
            })
        except Exception as exc:  # noqa: BLE001 - 记原文
            results.append({
                "code": code, "ok": False, "elapsed_s": round(time.monotonic() - t0, 3),
                "error": str(exc), "data_hash": None, "as_of": None,
                "name": None, "dominant": None,
            })
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="美股试用清单连续扫描")
    ap.add_argument("--mode", choices=["api", "cli"], required=True)
    ap.add_argument("--base", help="API 模式：并行应用地址，如 https://example.com")
    ap.add_argument("--cookie", help="API 模式：suda 会话 Cookie")
    ap.add_argument("--csrf", help="API 模式：CSRF token")
    ap.add_argument("--python-analyzer", help="CLI 模式：python_analyzer.py 路径")
    ap.add_argument("--extra-code", help="在固定清单外追加一只代码")
    ap.add_argument("--per-code", action="store_true",
                    help="API 模式：逐只打 /api/analyze/<code> 取真实逐只耗时（默认批量 /api/scan）")
    ap.add_argument("--timeout", type=int, default=30, help="单只 / 批量超时秒数")
    ap.add_argument("--release-id", default="", help="发布号（记入 ledger）")
    ap.add_argument("--head-sha", default="", help="head SHA（记入 ledger）")
    ap.add_argument("--notes", default="", help="备注（记入 ledger）")
    args = ap.parse_args()

    codes = list(DEFAULT_CODES)
    if args.extra_code:
        codes.append(args.extra_code.upper())

    t0 = time.monotonic()
    timing_note: str
    if args.mode == "api":
        if not args.base:
            ap.error("api 模式需要 --base")
        results = run_api(codes, args.base, args.cookie, args.csrf, args.timeout,
                          per_code=args.per_code)
        if args.per_code:
            timing_note = "逐只打 /api/analyze/<code>，elapsed_s 为真实逐只耗时"
        else:
            timing_note = ("批量端点 /api/scan 不返回逐只耗时，elapsed_s 为 null；"
                           "wall_clock_s 为整批真实耗时，avg_s = wall_clock_s / total")
    else:
        if not args.python_analyzer:
            ap.error("cli 模式需要 --python-analyzer")
        analyzer = Path(args.python_analyzer)
        if not analyzer.is_absolute():
            analyzer = REPO_ROOT / analyzer
        results = run_cli(codes, analyzer, args.timeout)
        timing_note = "串行跑本地分析器，elapsed_s 为真实逐只耗时"

    wall_clock = round(time.monotonic() - t0, 3)
    success = sum(1 for r in results if r["ok"])
    failed = len(results) - success
    fail_reasons = sorted({r["error"] for r in results if not r["ok"] and r["error"]})
    avg_s = round(wall_clock / len(results), 3) if results else 0.0

    today = datetime.now().strftime("%Y-%m-%d")
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    report = {
        "date": today, "mode": args.mode, "base": args.base or None,
        "per_code": bool(args.per_code) if args.mode == "api" else None,
        "release_id": args.release_id, "head_sha": args.head_sha,
        "total": len(results), "success": success, "failed": failed,
        "wall_clock_s": wall_clock, "avg_s": avg_s,
        "timing_note": timing_note,
        "fail_reasons": fail_reasons, "results": results,
    }
    report_path = RUNS_DIR / f"{today}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    row = {
        "date": today, "total": len(results), "success": success, "failed": failed,
        "fail_reasons": "; ".join(fail_reasons), "wall_clock_s": wall_clock,
        "avg_s": avg_s, "release_id": args.release_id, "head_sha": args.head_sha,
        "notes": args.notes,
    }
    write_header = not LEDGER.exists()
    with LEDGER.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerow(row)

    print(f"完成 {success}/{len(results)} 成功，失败 {failed}；报告 {report_path}；台账 {LEDGER}")
    if fail_reasons:
        print("失败原因：" + "；".join(fail_reasons))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
