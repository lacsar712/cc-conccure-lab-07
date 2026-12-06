# -*- coding: utf-8 -*-
"""联读门闩 · 混凝土试块养护台。"""
from __future__ import annotations
from typing import Any
from db import connect
from services import age_corr


def correction_checks() -> list[dict[str, Any]]:
    """龄期冲正门闩：每个有冲正活动的龄期键一项，半修/影子未升正即红。"""
    return age_corr.gate_checks()


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
        "casts": conn.execute("SELECT * FROM cast_batch ORDER BY id DESC LIMIT 8").fetchall(),
        "demolds": conn.execute("SELECT * FROM demold_mark ORDER BY id DESC LIMIT 8").fetchall(),
        "pools": conn.execute("SELECT * FROM std_pool ORDER BY id DESC LIMIT 8").fetchall(),
        "fields": conn.execute("SELECT * FROM field_cure ORDER BY id DESC LIMIT 8").fetchall(),
        "breaks": conn.execute("SELECT * FROM break_test ORDER BY id DESC LIMIT 8").fetchall(),
        "grades": conn.execute("SELECT * FROM strength_grade ORDER BY id DESC LIMIT 8").fetchall(),
        "ages": conn.execute("SELECT * FROM age_ledger ORDER BY id DESC LIMIT 8").fetchall(),
        "reports": conn.execute("SELECT * FROM report_issue ORDER BY id DESC LIMIT 8").fetchall(),
        }
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        checks.append({
            "title": k,
            "ok": ok,
            "detail": ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else ""),
        })
    # 冲正门闩：四表面同码的裁决进入联读 readiness，红项不得假绿
    corr_gate = age_corr.gate_snapshot()
    out["corrections"] = corr_gate.get("checks", [])
    for c in corr_gate.get("checks", []):
        checks.append({
            "title": f"冲正:{c.get('age_no')}",
            "ok": bool(c.get("ok")),
            "code": c.get("code"),
            "detail": f"{c.get('code') or 'OK'} · {c.get('reason', '')}" + (f" · 引用={ref}" if ref else ""),
        })
    from services.rules import rules_bundle
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "correction_gate": corr_gate,
        "readiness": {
            "summary_zh": "联读齐套概览（龄期冲正三账已纳门闩）",
            "checks": checks,
        },
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            kind = "冲正阻断" if str(c.get("title", "")).startswith("冲正:") else "缺册"
            items.append({"kind": kind, "ref": c["title"].replace("冲正:", "") if kind == "冲正阻断" else c["title"], "text": c["detail"]})
    for c in age_corr.gate_checks():
        if not c["ok"] and not any(i.get("ref") == c["age_no"] and i.get("kind") == "冲正阻断" for i in items):
            items.append({"kind": "冲正阻断", "ref": c["age_no"],
                          "text": f"{c.get('code')} {c.get('reason', '')}"})
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试焙", "试煮", "试凝", "试拆", "试配", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    return {"title": '混凝土试块养护台', "triage": t,
            "correction_gate": age_corr.gate_snapshot(),
            "chain": '试块浇筑 → 拆模编号 → 标养入池 → 同条件养护 → 抗压破型 → 强度评定 → 龄期台账 → 报告签发', "rules": rules_bundle()}
