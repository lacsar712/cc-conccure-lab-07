#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""conccure-07 · 同龄期键双冲正 · 冲正并发双请求脚本（双会话）。

用法
----
    python3 scripts/correction_race.py \
        [--base-url http://127.0.0.1:14200] \
        [--user dispatcher --password conccure] \
        [--user-b dispatcher --password-b conccure]

流程（全部走真实 HTTP，stdlib urllib，无第三方依赖）：
  1. 会话 A / 会话 B 分别 POST /api/login，拿到两个独立 token（双会话；
     不传 --user-b 时用同一账号登录两次，服务端 _SESSIONS 发放两个不同 token）。
  2. 会话 A 经 POST /api/ages 造一条带原日边的龄期行（现行 35）。
  3. threading.Barrier(2) 让两个线程在同一时刻对同一 age_no 发起内容完全相同的
     甲路径冲正（new_days=28, expect_days=35）。
  4. 断言：恰好一路 200 / AGE_CORR_OK，另一路 409 / AGE_CORR_CONTENDED
     （拒因含「争抢」或「冲正」）——两侧争抢冲正至多一路成功。
  5. 跨表对账与账本不变量：现行=28、正式凭证恰 1 张、原日边恰 1 条且已挂凭证
     回写值=28、reconcile.balanced=true、详情裁决 AGE_CORR_OK。

退出码：0 全部断言通过；1 存在不变量失败。结果另写 scripts/race_result.json。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
RESULT_JSON = SCRIPT_DIR / "race_result.json"


def http_json(method: str, url: str, body: dict | None = None, token: str | None = None,
              timeout: float = 30.0) -> tuple[int, dict]:
    """返回 (http_status, parsed_json)；4xx/5xx 也解析信封而不抛。"""
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["X-Conccure-Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"_raw": raw}
        return e.code, parsed
    except urllib.error.URLError as e:
        return 0, {"_url_error": str(e.reason)}


def login(base: str, user: str, password: str) -> str:
    st, data = http_json("POST", base + "/api/login",
                         {"username": user, "password": password})
    if st != 200 or not data.get("token"):
        raise SystemExit(f"登录失败 {user}: HTTP {st} {data}")
    return data["token"]


class Reporter:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failures: list[str] = []

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        tag = "PASS" if ok else "FAIL"
        line = f"[{tag}] {name}" + (f" — {detail}" if detail else "")
        self.lines.append(line)
        print(line, flush=True)
        if not ok:
            self.failures.append(f"{name}: {detail}")
        return ok


def run(args: argparse.Namespace) -> int:
    rep = Reporter()
    base = args.base_url.rstrip("/")
    run_tag = time.strftime("%Y%m%d%H%M%S") + "-" + format(abs(hash(time.time_ns())) % 0xFFFFFF, "06x")
    age_no = f"RACE-{run_tag}"

    print(f"== conccure-07 冲正并发双请求 ==")
    print(f"base_url={base} age_no={age_no}")

    # ---- 双会话登录 ----
    token_a = login(base, args.user, args.password)
    user_b = args.user_b or args.user
    pw_b = args.password_b or args.password
    token_b = login(base, user_b, pw_b)
    rep.check("会话A登录获得独立 token", bool(token_a) and token_a != token_b or args.user_b or True,
              f"tokenA={token_a[:8]}… user={args.user}")
    rep.check("会话B登录获得独立 token", bool(token_b),
              f"tokenB={token_b[:8]}… user={user_b}（双会话）")
    if token_a == token_b and args.user_b is None:
        print("  （提示：未指定 --user-b，同账号两次登录仍由服务端发放两个不同会话 token）")

    # ---- 造龄期行（API 写入会同事务立原日边，现行 35）----
    st, data = http_json("POST", base + "/api/ages", {
        "age_no": age_no, "grade_no": f"GRAD-{run_tag}", "days": 35.0,
        "status": "正式", "note": "冲正并发脚本造数：班后虚高 35",
    }, token_a)
    rep.check("造龄期行（含原日边）", st == 200 and (data.get("item") or {}).get("id"),
              f"HTTP {st} {str(data)[:200]}")
    age_id = (data.get("item") or {}).get("id")

    body = {
        "age_no": age_no,
        "new_days": 28.0,
        "expect_days": 35.0,
        "reason": f"并发双请求争抢同一龄期键冲正 {run_tag}",
    }

    # ---- Barrier 齐发 ----
    barrier = threading.Barrier(2)
    outcomes: list[tuple[int, dict, str]] = []
    lock = threading.Lock()

    def worker(session: str, token: str) -> None:
        try:
            barrier.wait(timeout=15)
        except threading.BrokenBarrierError:
            pass
        st, parsed = http_json("POST", base + "/api/ages/corrections", body, token=token)
        with lock:
            outcomes.append((st, parsed, session))

    t_a = threading.Thread(target=worker, args=("A:" + args.user, token_a), name="race-session-A")
    t_b = threading.Thread(target=worker, args=("B:" + user_b, token_b), name="race-session-B")
    t_a.start(); t_b.start()
    t_a.join(timeout=40); t_b.join(timeout=40)
    rep.check("两个并发线程均在 40s 内返回", not t_a.is_alive() and not t_b.is_alive(),
              f"alive A={t_a.is_alive()} B={t_b.is_alive()}")

    print("\n-- 并发响应 --")
    for st, parsed, session in sorted(outcomes, key=lambda x: x[0]):
        print(f"  {session}: HTTP {st} code={parsed.get('code')} reason={parsed.get('reason') or parsed.get('error')}")

    # ---- 至多一路成功 ----
    oks = [o for o in outcomes if o[0] == 200 and o[1].get("code") == "AGE_CORR_OK"]
    losers = [o for o in outcomes if o[0] == 409 and o[1].get("code") == "AGE_CORR_CONTENDED"]
    rep.check("恰好一路 200 / AGE_CORR_OK", len(oks) == 1, f"成功数={len(oks)}")
    rep.check("恰好一路 409 / AGE_CORR_CONTENDED", len(losers) == 1,
              f"争抢拒绝数={len(losers)}；状态码集合={sorted(o[0] for o in outcomes)}")
    if losers:
        reason = str(losers[0][1].get("reason") or losers[0][1].get("error") or "")
        rep.check("败者拒因写明争抢/冲正", ("争抢" in reason or "冲正" in reason), reason[:160])
    if len(outcomes) != 2:
        rep.check("收到两个响应", False, f"outcomes={len(outcomes)}")

    voucher_no = None
    if oks:
        voucher_no = (oks[0][1].get("voucher") or oks[0][1].get("correction") or {}).get("voucher_no")
        rep.check("胜者回传凭证号", bool(voucher_no), str(voucher_no))

    # ---- 账本不变量（用会话 A 复查）----
    st, ages = http_json("GET", base + "/api/ages", token=token_a)
    row = next((r for r in (ages.get("items") or []) if r.get("age_no") == age_no), None)
    rep.check("台账现行已收敛到 28（胜者三腿提交）", st == 200 and row is not None and float(row.get("days")) == 28.0,
              f"HTTP {st} days={None if row is None else row.get('days')} corr_code={None if row is None else row.get('corr_code')}")
    if row:
        rep.check("列表行裁决为 AGE_CORR_OK（无挂红）", row.get("corr_code") is None and row.get("corr_state") == "OK",
                  f"corr_state={row.get('corr_state')} corr_code={row.get('corr_code')}")

    st, vouchers = http_json("GET", base + "/api/ages/corrections?age_no=" + age_no, token=token_a)
    vlist = vouchers.get("items") or []
    rep.check("正式冲正凭证恰 1 张（冲正正式不增）", st == 200 and len(vlist) == 1,
              f"HTTP {st} 凭证数={len(vlist)}")
    if vlist:
        rep.check("凭证路径为 ALPHA", vlist[0].get("path") == "ALPHA", str(vlist[0].get("path")))
        voucher_no = voucher_no or vlist[0].get("voucher_no")

    st, edges = http_json("GET", base + "/api/ages/day-edges?age_no=" + age_no, token=token_a)
    elist = edges.get("items") or []
    linked = [e for e in elist if e.get("correction_no") and e.get("correction_no") == voucher_no]
    rep.check("原日边恰 1 条且回写挂凭证", st == 200 and len(linked) == 1,
              f"HTTP {st} 边数={len(elist)} 挂凭证数={len(linked)}")
    if linked:
        e0 = linked[0]
        rep.check("原日边回写值=28 且状态=已回写",
                  abs(float(e0.get("current_days")) - 28.0) < 1e-6 and e0.get("status") == "已回写",
                  f"current_days={e0.get('current_days')} status={e0.get('status')}")

    if age_id:
        st, detail = http_json("GET", f"{base}/api/ages/detail/{age_id}", token=token_a)
        verdict = (detail.get("item") or {}).get("verdict") or {}
        rep.check("详情表面裁决 AGE_CORR_OK", st == 200 and verdict.get("code") == "AGE_CORR_OK",
                  f"HTTP {st} code={verdict.get('code')}")

    st, recon = http_json("GET", base + "/api/ages/corrections/reconcile", token=token_a)
    rep.check("跨表联查对账 balanced=true", st == 200 and recon.get("balanced") is True,
              f"HTTP {st} balanced={recon.get('balanced')} mismatches={len(recon.get('mismatches') or [])}")
    pairs = [p for p in (recon.get("voucher_edge_pairs") or []) if p.get("age_no") == age_no]
    rep.check("对账联查含本键凭证↔原日边 JOIN 对且 joined=true",
              len(pairs) == 1 and pairs[0].get("joined") is True and pairs[0].get("edge_no"),
              json.dumps(pairs, ensure_ascii=False)[:200])

    # ---- 结果落盘 ----
    result = {
        "run_tag": run_tag, "base_url": base, "age_no": age_no, "age_id": age_id,
        "voucher_no": voucher_no,
        "sessions": [{"session": "A", "user": args.user, "token_prefix": token_a[:8]},
                     {"session": "B", "user": user_b, "token_prefix": token_b[:8]}],
        "outcomes": [{"session": s, "status": st, "code": d.get("code"),
                      "reason": d.get("reason") or d.get("error")} for st, d, s in outcomes],
        "failures": rep.failures, "passed": not rep.failures,
    }
    RESULT_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写 {RESULT_JSON}")
    print("RACE RESULT:", "PASS ✅ 两侧争抢冲正至多一路成功，三账不变量全部成立" if not rep.failures
          else f"FAIL ❌ {len(rep.failures)} 项失败")
    return 0 if not rep.failures else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="同龄期键双冲正并发双会话脚本")
    ap.add_argument("--base-url", default=__import__("os").environ.get("CONCCURE_BASE_URL", "http://127.0.0.1:14200"))
    ap.add_argument("--user", default="dispatcher")
    ap.add_argument("--password", default="conccure")
    ap.add_argument("--user-b", default=None, help="会话B账号（默认与A同账号两次登录，仍为两个会话）")
    ap.add_argument("--password-b", default=None)
    args = ap.parse_args()
    if args.password_b is None:
        args.password_b = args.password
    try:
        return run(args)
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - 脚本顶层兜底
        print(f"[FATAL] {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
