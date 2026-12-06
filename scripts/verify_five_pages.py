#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""conccure-07 · 五页顺序核验 + 主链造数 + 甲/乙冲正端到端联验。

严格按任务指定的五页顺序请求并断言：
    ① 龄期台账 /ages.html
    ② 报告签发 /reports.html
    ③ 同条件养护 /fields.html
    ④ 强度评定 /grades.html
    ⑤ 试块浇筑 /casts.html
随后经真实 HTTP API 走通主链造数（浇筑→拆模→入池→同条件→破型→评定→龄期→报告），
并核验：
  甲路径：35(虚高) → 正式三腿冲正 28 → 报告 correction-read 读正式集合 → 签发成功
          → gate correction_gate 红 0 / reconcile 平衡；
  乙路径：影子双写后正式账零改、报告读空且签发 409 AGE_CORR_SHADOW_PENDING（假绿拦截）
          → 升正后报告改读 28 并签发成功 → 重复升正 409；
  权限：observer 会话发起冲正 → 403 FORBIDDEN_ROLE。

纯 stdlib；退出码 0 全通过，1 有失败，2 无法连接/登录。结果写 scripts/five_pages_result.json。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
RESULT_JSON = SCRIPT_DIR / "five_pages_result.json"

PAGES_IN_ORDER = [
    ("/ages.html", "龄期台账", "btn-alpha", "shadow-table", "btn-reconcile"),
    ("/reports.html", "报告签发", "btn-sign", "btn-corr-read", "btn-corr-gate"),
    ("/fields.html", "同条件养护", None, None, None),
    ("/grades.html", "强度评定", None, None, None),
    ("/casts.html", "试块浇筑", None, None, None),
]


def http_request(method: str, url: str, body: dict | None = None, token: str | None = None,
                 timeout: float = 30.0, raw: bool = False):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    if token:
        headers["X-Conccure-Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content = resp.read().decode("utf-8", "replace")
            if raw:
                return resp.status, content
            return resp.status, json.loads(content) if content else {}
    except urllib.error.HTTPError as e:
        content = e.read().decode("utf-8", "replace")
        if raw:
            return e.code, content
        try:
            return e.code, json.loads(content) if content else {}
        except json.JSONDecodeError:
            return e.code, {"_raw": content}
    except urllib.error.URLError as e:
        return 0, {"_url_error": str(e.reason)}


class Checker:
    def __init__(self) -> None:
        self.results: list[dict] = []

    def check(self, phase: str, name: str, ok: bool, detail: str = "") -> bool:
        self.results.append({"phase": phase, "name": name, "ok": bool(ok), "detail": str(detail)[:500]})
        print(f"[{'PASS' if ok else 'FAIL'}] {phase} · {name}" + (f" — {detail}" if detail and not ok else ""),
              flush=True)
        return bool(ok)

    @property
    def failures(self) -> list[dict]:
        return [r for r in self.results if not r["ok"]]


def wait_ready(base: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        st, _ = http_request("GET", base + "/login", raw=True, timeout=5)
        if st == 200:
            return True
        time.sleep(0.5)
    return False


def login(base: str, user: str, password: str, chk: Checker) -> str | None:
    st, data = http_request("POST", base + "/api/login", {"username": user, "password": password})
    token = data.get("token") if isinstance(data, dict) else None
    chk.check("登录", f"{user} 登录获得 token", st == 200 and bool(token), f"HTTP {st} {str(data)[:200]}")
    return token


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("CONCCURE_BASE_URL", "http://127.0.0.1:14200"))
    ap.add_argument("--user", default="dispatcher")
    ap.add_argument("--password", default="conccure")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    chk = Checker()

    print(f"== conccure-07 五页顺序 + 甲乙冲正端到端 ==")
    print(f"base_url={base}\n")

    if not wait_ready(base):
        print(f"[FATAL] 服务未就绪：{base}/login 30s 内不可达", file=sys.stderr)
        return 2

    token = login(base, args.user, args.password, chk)
    obs_token = login(base, "observer", "conccure", chk)
    if not token:
        return 2

    tag = time.strftime("%Y%m%d%H%M%S") + "-" + format(abs(hash(time.time_ns())) % 0xFFFFFF, "06x")

    # ---------- 阶段一：五页严格按序 ----------
    print("\n-- 阶段一：五页顺序核验（龄期台账→报告签发→同条件养护→强度评定→试块浇筑）--")
    for idx, (path, title, *markers) in enumerate(PAGES_IN_ORDER, start=1):
        st, html = http_request("GET", base + path, token=token, raw=True)
        chk.check("五页顺序", f"{idx}. GET {path} → 200", st == 200, f"HTTP {st}")
        chk.check("五页顺序", f"{path} 含标题「{title}」",
                  (f"· {title}</title>" in html) or (f">{title}<" in html),
                  "标题标记未找到")
        for marker in [m for m in markers if m]:
            chk.check("五页顺序", f"{path} 含冲正/签发接线元素 #{marker}",
                      f'id="{marker}"' in html, f"缺少元素 {marker}")

    # 静态脚本资产可访问且含新接线
    for js, needle in [("/static/js/pages/ages.js", "/api/ages/corrections"),
                       ("/static/js/pages/reports.js", "/api/reports/"),
                       ("/static/js/common.js", "errText")]:
        st, js_text = http_request("GET", base + js, token=token, raw=True)
        chk.check("静态资产", f"GET {js} → 200 且含接线 {needle}",
                  st == 200 and needle in js_text, f"HTTP {st}")

    # ---------- 阶段二：主链造数（与五页一一对应）----------
    print("\n-- 阶段二：主链 API 造数（浇筑→拆模→入池→同条件→破型→评定→龄期→报告）--")
    chain = [
        ("/api/casts", {"cast_no": f"CAST-{tag}", "mix": "MIX-C30", "cubes": 3.0,
                        "status": "已浇筑", "note": "五页联验浇筑"}, "cast_no"),
        ("/api/demolds", {"demold_no": f"DEMO-{tag}", "cast_no": f"CAST-{tag}",
                          "mark_code": f"MARK-{tag}", "status": "已拆模", "note": "拆模编号"}, "demold_no"),
        ("/api/pools", {"pool_no": f"POOL-{tag}", "demold_no": f"DEMO-{tag}",
                        "pool_c": 20.0, "status": "已入池", "note": "标养入池"}, "pool_no"),
        ("/api/fields", {"field_no": f"FIELD-{tag}", "pool_no": f"POOL-{tag}",
                         "site_c": 20.0, "status": "同条件养护中", "note": "同条件养护"}, "field_no"),
        ("/api/breaks", {"break_no": f"BREAK-{tag}", "field_no": f"FIELD-{tag}",
                         "kn": 820.0, "status": "已破型", "note": "抗压破型"}, "break_no"),
        ("/api/grades", {"grade_no": f"GRAD-{tag}", "break_no": f"BREAK-{tag}",
                         "mpa": 35.2, "status": "已评定", "note": "强度评定"}, "grade_no"),
    ]
    for url, payload, key in chain:
        st, data = http_request("POST", base + url, payload, token)
        item = data.get("item") if isinstance(data, dict) else None
        chk.check("主链造数", f"POST {url} {payload[key]}", st == 200 and bool(item),
                  f"HTTP {st} {str(data)[:220]}")

    age_no = f"AGE-{tag}"
    st, data = http_request("POST", base + "/api/ages", {
        "age_no": age_no, "grade_no": f"GRAD-{tag}", "days": 35.0,
        "status": "正式", "note": "五页联验：台账员直改导致班后虚高 35",
    }, token)
    age_id = (data.get("item") or {}).get("id")
    chk.check("主链造数", f"POST /api/ages {age_no}（现行 35 + 自动原日边）",
              st == 200 and bool(age_id), f"HTTP {st} {str(data)[:220]}")

    report_no = f"REPO-{tag}"
    st, data = http_request("POST", base + "/api/reports", {
        "report_no": report_no, "age_no": age_no, "doc_code": f"DOC-{tag}",
        "status": "草稿", "note": "五页联验报告（甲路径）",
    }, token)
    report_id = (data.get("item") or {}).get("id")
    chk.check("主链造数", f"POST /api/reports {report_no}（草稿 id={report_id}）",
              st == 200 and bool(report_id), f"HTTP {st} {str(data)[:220]}")

    # ---------- 阶段三：甲路径正式冲正 + 签发 ----------
    print("\n-- 阶段三：甲路径三腿冲正 35→28 → 报告改读已冲正集合 → 签发 --")
    st, corr = http_request("POST", base + "/api/ages/corrections", {
        "age_no": age_no, "new_days": 28.0, "expect_days": 35.0,
        "reason": f"五页联验甲路径冲正 {tag}：班后虚高纠正",
    }, token)
    voucher = corr.get("voucher") or corr.get("correction") or {}
    chk.check("甲路径", "正式冲正 200 / AGE_CORR_OK",
              st == 200 and corr.get("code") == "AGE_CORR_OK", f"HTTP {st} {str(corr)[:260]}")
    chk.check("甲路径", "三腿之①现行=28", float((corr.get("age") or {}).get("days") or -1) == 28.0,
              f"age={corr.get('age')}")
    chk.check("甲路径", "三腿之②凭证号回传", bool(voucher.get("voucher_no")), str(voucher.get("voucher_no")))
    edge = corr.get("edge") or {}
    chk.check("甲路径", "三腿之③原日边已回写（状态=已回写，值=28，挂凭证）",
              edge.get("status") == "已回写" and abs(float(edge.get("current_days") or -1) - 28.0) < 1e-6
              and edge.get("correction_no") == voucher.get("voucher_no"),
              json.dumps(edge, ensure_ascii=False)[:220])

    st, rd = http_request("GET", base + "/api/reports/correction-read?age_no=" + age_no, token=token)
    chk.check("甲路径", "报告 correction-read 读正式集合 formal=true days=28",
              st == 200 and rd.get("formal") is True and float(rd.get("days") or -1) == 28.0
              and rd.get("voucher_no") == voucher.get("voucher_no"), json.dumps(rd, ensure_ascii=False)[:220])

    st, sign = http_request("POST", f"{base}/api/reports/{report_id}/sign", {}, token)
    chk.check("甲路径", f"报告 {report_id} 签发 200 / 已签发",
              st == 200 and (sign.get("item") or {}).get("status") == "已签发",
              f"HTTP {st} {str(sign)[:220]}")

    st, reps = http_request("GET", base + "/api/reports", token=token)
    rep_row = next((r for r in reps.get("items") or [] if r.get("id") == report_id), None)
    chk.check("甲路径", "列表中报告状态=已签发", bool(rep_row) and rep_row.get("status") == "已签发",
              str(rep_row))
    st, summ = http_request("GET", base + "/api/reports/summary", token=token)
    chk.check("甲路径", "汇总 by_status.已签发 ≥ 1",
              (summ.get("by_status") or {}).get("已签发", 0) >= 1, str(summ.get("by_status")))

    st, snap = http_request("GET", base + "/api/gate/snapshot", token=token)
    gate = snap.get("correction_gate") or {}
    chk.check("甲路径", "gate correction_gate balanced 且 red=0",
              st == 200 and gate.get("balanced") is True and gate.get("red") == 0,
              f"balanced={gate.get('balanced')} red={gate.get('red')}")
    chk.check("甲路径", "readiness 含「冲正:" + age_no + "」且 ok",
              any(c.get("title") == f"冲正:{age_no}" and c.get("ok") for c in (snap.get("readiness") or {}).get("checks") or []),
              "未找到对应 readiness 项")

    st, recon = http_request("GET", base + "/api/ages/corrections/reconcile", token=token)
    chk.check("甲路径", "跨表对账 balanced=true", st == 200 and recon.get("balanced") is True,
              f"mismatches={[m.get('kind') for m in recon.get('mismatches') or []]}")

    # ---------- 阶段四：乙路径影子 → 假绿拦截 → 升正 ----------
    print("\n-- 阶段四：乙路径影子双写 → 报告假绿拦截 → 升正改读 --")
    age_b = f"AGEB-{tag}"
    st, data = http_request("POST", base + "/api/ages", {
        "age_no": age_b, "grade_no": f"GRADB-{tag}", "days": 35.0,
        "status": "正式", "note": "五页联验乙路径影子冲正",
    }, token)
    age_b_id = (data.get("item") or {}).get("id")
    chk.check("乙路径", f"造第二龄期键 {age_b}（现行 35）", st == 200 and bool(age_b_id), f"HTTP {st}")

    report_b = f"REPOB-{tag}"
    st, data = http_request("POST", base + "/api/reports", {
        "report_no": report_b, "age_no": age_b, "doc_code": f"DOCB-{tag}", "status": "草稿",
    }, token)
    report_b_id = (data.get("item") or {}).get("id")
    chk.check("乙路径", f"造报告 {report_b}（草稿 id={report_b_id}）", st == 200 and bool(report_b_id), f"HTTP {st}")

    st, shadow = http_request("POST", base + "/api/ages/shadow-corrections", {
        "age_no": age_b, "new_days": 28.0, "expect_days": 35.0,
        "reason": f"五页联验乙路径影子冲正 {tag}",
    }, token)
    shadow_no = (shadow.get("shadow") or {}).get("shadow_no") or shadow.get("shadow_no")
    track_no = (shadow.get("track") or {}).get("track_no") or shadow.get("track_no")
    chk.check("乙路径", "影子双写 200 / AGE_CORR_OK，票号+轨号齐备",
              st == 200 and shadow.get("code") == "AGE_CORR_OK" and bool(shadow_no) and bool(track_no),
              f"HTTP {st} {str(shadow)[:260]}")

    st, ages = http_request("GET", base + "/api/ages", token=token)
    row_b = next((r for r in ages.get("items") or [] if r.get("age_no") == age_b), None)
    chk.check("乙路径", "影子期间正式 ages 现行零改（仍 35）",
              bool(row_b) and float(row_b.get("days")) == 35.0 and row_b.get("corr_code") == "AGE_CORR_SHADOW_PENDING",
              f"days={None if row_b is None else row_b.get('days')} code={None if row_b is None else row_b.get('corr_code')}")

    # 原日明细表面带 age_no 时会先走 guard：影子待升正属阻断态，应同码 409
    st, edges_guarded = http_request("GET", base + f"/api/ages/day-edges?age_no={age_b}", token=token)
    chk.check("乙路径", "影子期原日明细表面同拒 409 / SHADOW_PENDING（四表面同码）",
              st == 409 and edges_guarded.get("code") == "AGE_CORR_SHADOW_PENDING",
              f"HTTP {st} code={edges_guarded.get('code')}")
    # 不带 age_no 的原日明细全量读不经过单键 guard：据此核对该键原边行确实零改
    st, all_edges = http_request("GET", base + "/api/ages/day-edges", token=token)
    e_b = [e for e in (all_edges.get("items") or []) if e.get("age_no") == age_b]
    chk.check("乙路径", "影子期间原日边零改（无凭证挂接，状态原边，值仍 35）",
              st == 200 and len(e_b) == 1 and not e_b[0].get("correction_no")
              and e_b[0].get("status") == "原边"
              and abs(float(e_b[0].get("current_days")) - 35.0) < 1e-6,
              json.dumps(e_b, ensure_ascii=False)[:220])

    st, rd = http_request("GET", base + "/api/reports/correction-read?age_no=" + age_b, token=token)
    chk.check("乙路径", "影子未升正：报告读冲正为空 formal=false / SHADOW_PENDING（防假绿）",
              st == 200 and rd.get("formal") is False and rd.get("days") is None
              and rd.get("code") == "AGE_CORR_SHADOW_PENDING", json.dumps(rd, ensure_ascii=False)[:220])

    st, sign_b = http_request("POST", f"{base}/api/reports/{report_b_id}/sign", {}, token)
    chk.check("乙路径", "影子期签发报告被拒 409 / AGE_CORR_SHADOW_PENDING",
              st == 409 and sign_b.get("code") == "AGE_CORR_SHADOW_PENDING",
              f"HTTP {st} code={sign_b.get('code')} {str(sign_b)[:180]}")

    st, st_upd = http_request("POST", f"{base}/api/reports/{report_b_id}/status",
                              {"status": "已签发"}, token)
    chk.check("乙路径", "通用状态口直改已签发同样被同码拒绝",
              st == 409 and st_upd.get("code") == "AGE_CORR_SHADOW_PENDING",
              f"HTTP {st} code={st_upd.get('code')}")

    st, reps = http_request("GET", base + "/api/reports", token=token)
    rb_row = next((r for r in reps.get("items") or [] if r.get("id") == report_b_id), None)
    chk.check("乙路径", "被拒后报告保持草稿", bool(rb_row) and rb_row.get("status") == "草稿", str(rb_row))

    st, snap = http_request("GET", base + "/api/gate/snapshot", token=token)
    gate = snap.get("correction_gate") or {}
    red_keys = {c.get("age_no"): c.get("code") for c in gate.get("checks") or [] if not c.get("ok")}
    chk.check("乙路径", "gate 对影子键挂红且码为 SHADOW_PENDING（第三红在 cure_gate）",
              red_keys.get(age_b) == "AGE_CORR_SHADOW_PENDING" and gate.get("red", 0) >= 1,
              f"red_keys={red_keys}")

    # 升正
    st, prom = http_request("POST", f"{base}/api/ages/shadow-corrections/{shadow_no}/promote", {}, token)
    pv = prom.get("voucher") or prom.get("correction") or {}
    chk.check("乙路径", "升正 200 / AGE_CORR_OK，落 BETA_PROMOTE 正式凭证",
              st == 200 and prom.get("code") == "AGE_CORR_OK" and pv.get("path") == "BETA_PROMOTE"
              and pv.get("shadow_no") == shadow_no, f"HTTP {st} {str(prom)[:260]}")

    st, rd = http_request("GET", base + "/api/reports/correction-read?age_no=" + age_b, token=token)
    chk.check("乙路径", "升正后报告改读已冲正集合 formal=true days=28",
              rd.get("formal") is True and float(rd.get("days") or -1) == 28.0
              and rd.get("voucher_no") == pv.get("voucher_no"), json.dumps(rd, ensure_ascii=False)[:220])

    st, sign_b2 = http_request("POST", f"{base}/api/reports/{report_b_id}/sign", {}, token)
    chk.check("乙路径", "升正后报告签发成功 200 / 已签发",
              st == 200 and (sign_b2.get("item") or {}).get("status") == "已签发",
              f"HTTP {st} {str(sign_b2)[:220]}")

    st, prom2 = http_request("POST", f"{base}/api/ages/shadow-corrections/{shadow_no}/promote", {}, token)
    chk.check("乙路径", "重复升正被拒 409 / AGE_CORR_ALREADY_PROMOTED（正式冲正不增）",
              st == 409 and prom2.get("code") == "AGE_CORR_ALREADY_PROMOTED",
              f"HTTP {st} code={prom2.get('code')}")

    st, recon = http_request("GET", base + "/api/ages/corrections/reconcile", token=token)
    chk.check("乙路径", "终态跨表对账 balanced=true（含双轨与升正凭证）",
              st == 200 and recon.get("balanced") is True,
              f"mismatches={json.dumps(recon.get('mismatches') or [], ensure_ascii=False)[:300]}")
    counts = (recon.get("counts") or {})
    chk.check("乙路径", "计数：影子 1 / 账轨 1 / 正式凭证 ≥2（甲1+升正1）/ 归档 ≥2",
              counts.get("shadows") == 1 and counts.get("tracks") == 1 and counts.get("vouchers", 0) >= 2
              and counts.get("archives", 0) >= 2, json.dumps(counts, ensure_ascii=False))

    # ---------- 阶段五：只读角色 ----------
    print("\n-- 阶段五：observer 只读会话不得发起冲正 --")
    if obs_token:
        st, deny = http_request("POST", base + "/api/ages/corrections", {
            "age_no": age_no, "new_days": 27.0, "reason": "观察者尝试",
        }, obs_token)
        chk.check("权限", "observer 冲正 → 403 / FORBIDDEN_ROLE",
                  st == 403 and deny.get("code") == "FORBIDDEN_ROLE", f"HTTP {st} {str(deny)[:180]}")
        st, _ = http_request("GET", base + "/ages.html", token=obs_token, raw=True)
        chk.check("权限", "observer 仍可打开龄期台账页（只读）", st == 200, f"HTTP {st}")

    # ---------- 汇总 ----------
    passed = len(chk.results) - len(chk.failures)
    summary = {"base_url": base, "tag": tag, "total": len(chk.results),
               "passed": passed, "failed": len(chk.failures),
               "failures": chk.failures, "results": chk.results}
    RESULT_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + "=" * 78)
    print(f"FIVE-PAGES RESULT: {'PASS ✅' if not chk.failures else 'FAIL ❌'} "
          f"（{passed}/{len(chk.results)} 项通过；结果写 {RESULT_JSON.name}）")
    if chk.failures:
        for f in chk.failures:
            print(f"  ✘ [{f['phase']}] {f['name']}: {f['detail']}")
    return 0 if not chk.failures else 1


if __name__ == "__main__":
    sys.exit(main())
