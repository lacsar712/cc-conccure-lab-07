#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""conccure-07 · 凭证与原日边跨表联查双写对账脚本。

两种模式
--------
1. 服务直连模式（默认）：直接 import backend 的 db / services.age_corr，
   对指定 CONCCURE_DATA 下的 sqlite 做跨表 JOIN 对账，并打印原生 SQL 联查结果。
       python3 scripts/reconcile_correction.py [--data-dir /tmp/cc-live-data] [--json]
2. HTTP 模式：对运行中的服务调用 GET /api/ages/corrections/reconcile。
       python3 scripts/reconcile_correction.py --base-url http://127.0.0.1:14200 \
           [--user dispatcher --password conccure] [--json]

对账内容（age_corr.reconcile）：
  * age_correction_voucher LEFT JOIN age_day_edge ON correction_no = voucher_no
    —— 每张正式凭证必须有且仅有回写原日边，且 edge.current_days == voucher.new_days、
       age_ledger.days == voucher.new_days（缺回写 / 值不符 / 现行未改均列差异）；
  * age_shadow_correction（票轨）JOIN age_shadow_track（账轨）—— 双写两轨条数与
    payload 内容必须一致；已升正影子必须能找到正式凭证；
  * age_current_archive 关联凭证必须存在。
退出码：平衡 0；不平/请求失败 1；用法错误 2。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"


def _http_json(method: str, url: str, token: str | None = None, timeout: float = 30.0):
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Conccure-Token"] = token
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return e.code, {"_raw": raw}


def _login(base: str, user: str, password: str) -> str:
    body = json.dumps({"username": user, "password": password}).encode("utf-8")
    req = urllib.request.Request(base + "/api/login", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["token"]


def _print_report(rep: dict, as_json: bool) -> int:
    if as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0 if rep.get("balanced") else 1

    print("=" * 78)
    print("凭证 ↔ 原日边 跨表联查双写对账")
    print("=" * 78)
    c = rep.get("counts", {})
    print(f"计数：正式凭证 {c.get('vouchers', 0)} | 原日边 {c.get('day_edges', 0)} | "
          f"影子票 {c.get('shadows', 0)} | 账轨 {c.get('tracks', 0)} | 只读归档 {c.get('archives', 0)}")

    print("\n[1] 凭证 × 原日边 JOIN 对（voucher LEFT JOIN day_edge ON correction_no）")
    pairs = rep.get("voucher_edge_pairs") or []
    if not pairs:
        print("  （无正式凭证）")
    else:
        print(f"  {'凭证号':<28}{'龄期键':<20}{'路径':<14}{'JOIN':<6}回写边/旧→新")
        for p in pairs:
            join_flag = "OK" if p.get("joined") else "缺"
            edge = p.get("edge_no") or "—"
            print(f"  {str(p.get('voucher_no')):<28}{str(p.get('age_no')):<20}"
                  f"{str(p.get('path')):<14}{join_flag:<6}{edge}  {p.get('old_days')}→{p.get('new_days')}")

    print("\n[2] 影子票轨 × 账轨 双写对账")
    rails = rep.get("shadow_rails") or []
    if not rails:
        print("  （无影子冲正票）")
    for r in rails:
        flag = "两轨一致" if r.get("rails_match") else "两轨不符"
        print(f"  {r.get('shadow_no')} / {r.get('track_no')} · {r.get('age_no')} · "
              f"{r.get('status')} · {flag}")

    mis = rep.get("mismatches") or []
    print(f"\n[3] 差异清单（{len(mis)} 处）")
    if not mis:
        print("  无差异：三腿齐、双轨平、归档可溯。")
    for m in mis:
        print(f"  ✘ [{m.get('code')}] {m.get('kind')} · age={m.get('age_no')} ref={m.get('ref')}")
        print(f"      {m.get('detail')}")

    print("\n" + ("✅ 对账平衡（balanced=true）" if rep.get("balanced")
                  else "❌ 对账不平（balanced=false）—— 冲正整体不成立或双写被破坏"))
    return 0 if rep.get("balanced") else 1


def run_service(data_dir: str | None, as_json: bool) -> int:
    if data_dir:
        os.environ["CONCCURE_DATA"] = data_dir
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    import db  # noqa: E402
    if data_dir:
        from pathlib import Path as _P
        d = _P(data_dir)
        d.mkdir(parents=True, exist_ok=True)
        db.DATA = d
        db.DB_PATH = d / "conccure.sqlite3"
    db.ensure_db()
    from services import age_corr  # noqa: E402

    rep = age_corr.reconcile()
    rc = _print_report(rep, as_json)

    if not as_json:
        # 原生 SQL 跨表联查留痕（显式 JOIN，不经过 Python 拼装）
        print("\n[4] 原生 SQL：凭证 ⋈ 原日边")
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT v.voucher_no, v.age_no, v.path, v.old_days, v.new_days, "
                "       e.edge_no, e.status AS edge_status, e.current_days AS edge_current, "
                "       e.correction_no AS edge_corr "
                "FROM age_correction_voucher v "
                "LEFT JOIN age_day_edge e ON e.correction_no = v.voucher_no "
                "ORDER BY v.id"
            ).fetchall()
            for r in rows:
                print("  " + json.dumps(dict(r), ensure_ascii=False))
            print("\n[5] 原生 SQL：影子票轨 ⋈ 账轨")
            rows = conn.execute(
                "SELECT s.shadow_no, s.track_no AS票轨号, s.age_no, s.status, "
                "       t.track_no AS账轨号, t.rail, t.payload "
                "FROM age_shadow_correction s "
                "LEFT JOIN age_shadow_track t ON t.shadow_no = s.shadow_no "
                "ORDER BY s.id"
            ).fetchall()
            for r in rows:
                print("  " + json.dumps(dict(r), ensure_ascii=False))
    return rc


def run_http(base_url: str, user: str, password: str, as_json: bool) -> int:
    base = base_url.rstrip("/")
    try:
        token = _login(base, user, password)
        st, rep = _http_json("GET", base + "/api/ages/corrections/reconcile", token=token)
    except (urllib.error.URLError, OSError) as e:
        print(f"[FATAL] 无法连接 {base}: {e}", file=sys.stderr)
        return 2
    if st != 200:
        print(f"[FATAL] reconcile HTTP {st}: {json.dumps(rep, ensure_ascii=False)[:300]}", file=sys.stderr)
        return 2
    return _print_report(rep, as_json)


def main() -> int:
    ap = argparse.ArgumentParser(description="凭证与原日边跨表联查双写对账")
    ap.add_argument("--data-dir", default=os.environ.get("CONCCURE_DATA"),
                    help="服务直连模式的数据目录（默认取 CONCCURE_DATA 或 /data）")
    ap.add_argument("--base-url", default=None, help="HTTP 模式：服务地址（给出即走 HTTP）")
    ap.add_argument("--user", default="dispatcher")
    ap.add_argument("--password", default="conccure")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    args = ap.parse_args()
    if args.base_url:
        return run_http(args.base_url, args.user, args.password, args.json)
    return run_service(args.data_dir, args.json)


if __name__ == "__main__":
    sys.exit(main())
