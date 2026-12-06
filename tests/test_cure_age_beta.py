# -*- coding: utf-8 -*-
"""conccure-07 · 乙路径（BETA）：旁路账册双写两轨影子冲正票 + 升正。

铁律（任务书）：
  乙路径把冲正意图写进旁路账册，双写两轨影子冲正票；正式 ages 与原日边零改。
  升正之前，reports 不得把影子冲正当成可签的已冲正集合（失败测乙：假绿）；
  cure_gate 同样必须判红。升正后报告改读已冲正集合，虚高现行沉只读归档。
  禁止先改现行再补凭证——影子阶段任何正式表写入都算违规。
"""
from __future__ import annotations

import json

import pytest

from services import age_corr, reports_svc, cure_gate
from _curekit import http_json, login_token, make_age, scalar


def _shadow_body(age_no: str, new_days: float = 28.0, reason: str = "乙路径：先挂影子冲正票，待升正"):
    return {"age_no": age_no, "new_days": new_days, "reason": reason}


# ---------------------------------------------------------------------------
# 1. 影子冲正：双写两轨，正式 ages / 原日边 / 凭证 零改
# ---------------------------------------------------------------------------
def test_beta_shadow_dual_write_leaves_formal_books_untouched(cc_db):
    age_id = make_age("AGE-BETA-01", 35.0, 28.0)

    res = age_corr.request_shadow(_shadow_body("AGE-BETA-01"), actor="dispatcher")
    assert res["code"] == age_corr.CODE_OK
    shadow = res["shadow"]
    track = res["track"]
    assert shadow["shadow_no"] and shadow["track_no"] == track["track_no"]
    assert shadow["status"] == "影子待升正"
    assert float(shadow["old_days"]) == 35.0 and float(shadow["new_days"]) == 28.0
    # 两轨内容一致（双写对账）
    assert track["rail"] == "账轨"
    payload = json.loads(track["payload"])
    assert payload["new_days"] == 28.0 and payload["age_no"] == "AGE-BETA-01"

    # 正式账册零改
    import db

    age = db.connect().execute("SELECT days FROM age_ledger WHERE id=?", (age_id,)).fetchone()
    assert float(age["days"]) == 35.0  # 现行仍虚高
    edge = age_corr.list_day_edges("AGE-BETA-01")[0]
    assert edge["correction_no"] is None and edge["status"] == "原边"
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-BETA-01",)) == 0
    assert scalar("age_current_archive", "age_no=?", ("AGE-BETA-01",)) == 0
    # 旁路两轨各一票
    assert scalar("age_shadow_correction", "age_no=?", ("AGE-BETA-01",)) == 1
    assert scalar("age_shadow_track", "shadow_no=?", (shadow["shadow_no"],)) == 1

    # 裁决：影子未升正
    verdict = age_corr.verdict_for_age("AGE-BETA-01")
    assert verdict["code"] == age_corr.CODE_SHADOW_PENDING


# ---------------------------------------------------------------------------
# 2. 失败测乙：reports 把影子冲正当可签假绿 —— 必须拒签、门闩判红
# ---------------------------------------------------------------------------
def test_beta_reports_must_not_treat_shadow_as_signable_green(cc_db):
    make_age("AGE-BETA-GREEN", 35.0, 28.0)
    shadow = age_corr.request_shadow(_shadow_body("AGE-BETA-GREEN"), actor="dispatcher")["shadow"]

    rep = reports_svc.create_item(
        {
            "report_no": "REPO-BETA-GREEN",
            "age_no": "AGE-BETA-GREEN",
            "doc_code": "DOC-BETA-GREEN",
            "status": "草稿",
            "note": "试图凭影子票签发",
        },
        "dispatcher",
    )

    # 报告读到的“冲正集合”必须是空的（影子不算正式冲正）
    read = reports_svc.correction_read("AGE-BETA-GREEN")
    assert read["formal"] is False
    assert read["days"] is None
    assert read["code"] == age_corr.CODE_SHADOW_PENDING

    # 签发必须被拒，且拒码与门闩一致
    with pytest.raises(age_corr.CorrectionError) as ei:
        reports_svc.sign_report(rep["id"], "dispatcher")
    assert ei.value.code == age_corr.CODE_SHADOW_PENDING
    assert reports_svc.get_item(rep["id"])["status"] == "草稿"

    token = login_token("dispatcher")
    st, data = http_json("POST", f"/api/reports/{rep['id']}/sign", {}, token=token)
    assert st == 409 and data["code"] == age_corr.CODE_SHADOW_PENDING
    assert reports_svc.get_item(rep["id"])["status"] == "草稿"

    # 走通用 status 口把状态硬改成“已签发”也必须被同一门闩拦住
    st, data = http_json(
        "POST", f"/api/reports/{rep['id']}/status", {"status": "已签发"}, token=token
    )
    assert st == 400 or st == 409
    assert reports_svc.get_item(rep["id"])["status"] == "草稿"

    # cure_gate 不得假绿
    checks = cure_gate.correction_checks()
    chk = next(c for c in checks if c["age_no"] == "AGE-BETA-GREEN")
    assert chk["ok"] is False and chk["code"] == age_corr.CODE_SHADOW_PENDING
    snap = cure_gate.snapshot()
    assert any(c.get("code") == age_corr.CODE_SHADOW_PENDING for c in snap["readiness"]["checks"])

    # 报告列表汇总里不得出现已签发
    summary = reports_svc.summarize()
    assert summary["by_status"].get("已签发", 0) == 0

    # 影子票在旁路列表里可见但带“待升正”
    shadows = age_corr.list_shadows()
    assert any(s["shadow_no"] == shadow["shadow_no"] and s["status"] == "影子待升正" for s in shadows)


# ---------------------------------------------------------------------------
# 3. 升正：三腿正式落账 + 虚高现行归档 + 报告改读已冲正集合并可签发
# ---------------------------------------------------------------------------
def test_beta_promote_reads_corrected_set_and_archives_inflated(cc_db):
    make_age("AGE-BETA-PROMO", 35.0, 28.0)
    shadow_no = age_corr.request_shadow(_shadow_body("AGE-BETA-PROMO"))["shadow"]["shadow_no"]

    prom = age_corr.promote_shadow(shadow_no, actor="dispatcher")
    assert prom["code"] == age_corr.CODE_OK
    voucher = prom["voucher"]
    assert voucher["path"] == "BETA_PROMOTE" and voucher["status"] == "正式"
    assert voucher["shadow_no"] == shadow_no
    assert float(voucher["old_days"]) == 35.0 and float(voucher["new_days"]) == 28.0

    # 正式现行与原日边
    age_row = age_corr.get_age_by_no("AGE-BETA-PROMO")
    assert float(age_row["days"]) == 28.0
    edge = age_corr.list_day_edges("AGE-BETA-PROMO")[0]
    assert edge["correction_no"] == voucher["voucher_no"]
    assert float(edge["current_days"]) == 28.0 and edge["status"] == "已回写"

    # 虚高现行（35）沉只读归档
    arch = age_corr.list_archive("AGE-BETA-PROMO")
    assert len(arch) == 1 and float(arch[0]["days"]) == 35.0
    assert json.loads(arch[0]["row_json"])["days"] == 35.0
    assert arch[0]["correction_no"] == voucher["voucher_no"]

    # 影子两轨转已升正并挂上正式凭证号
    sh = next(s for s in age_corr.list_shadows() if s["shadow_no"] == shadow_no)
    assert sh["status"] == "已升正" and sh["formal_voucher_no"] == voucher["voucher_no"]
    tracks = age_corr.list_tracks(shadow_no)
    assert len(tracks) == 1 and tracks[0]["status"] == "已升正"

    # 裁决 OK、对账平衡
    assert age_corr.verdict_for_age("AGE-BETA-PROMO")["code"] == age_corr.CODE_OK
    rep = age_corr.reconcile()
    assert rep["balanced"] is True, rep.get("mismatches")

    # 报告改读已冲正集合 -> 可签发（不再假绿，而是真绿）
    read = reports_svc.correction_read("AGE-BETA-PROMO")
    assert read["formal"] is True and float(read["days"]) == 28.0
    report = reports_svc.create_item(
        {"report_no": "REPO-BETA-PROMO", "age_no": "AGE-BETA-PROMO", "doc_code": "DOC-P", "status": "草稿"},
        "dispatcher",
    )
    signed = reports_svc.sign_report(report["id"], "dispatcher")
    assert signed["status"] == "已签发"
    st, data = http_json("POST", f"/api/reports/{report['id']}/sign", {}, token=login_token("dispatcher"))
    assert st == 200 and data["item"]["status"] == "已签发"


# ---------------------------------------------------------------------------
# 4. 重复升正必须拒（至多一路升正成功），正式凭证不增
# ---------------------------------------------------------------------------
def test_beta_promote_twice_rejected(cc_db):
    make_age("AGE-BETA-TWICE", 35.0, 28.0)
    shadow_no = age_corr.request_shadow(_shadow_body("AGE-BETA-TWICE"))["shadow"]["shadow_no"]
    age_corr.promote_shadow(shadow_no, actor="dispatcher")

    with pytest.raises(age_corr.CorrectionError) as ei:
        age_corr.promote_shadow(shadow_no, actor="dispatcher")
    assert ei.value.code == age_corr.CODE_ALREADY_PROMOTED
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-BETA-TWICE",)) == 1
    assert scalar("age_shadow_correction", "age_no=?", ("AGE-BETA-TWICE",)) == 1


# ---------------------------------------------------------------------------
# 5. 两轨不一致（账轨被改）-> 升正拒，正式账零改，对账报不平衡
# ---------------------------------------------------------------------------
def test_beta_rail_mismatch_blocks_promotion(cc_db):
    make_age("AGE-BETA-RAIL", 35.0, 28.0)
    shadow = age_corr.request_shadow(_shadow_body("AGE-BETA-RAIL"))["shadow"]

    import db

    with db.connect() as conn:
        conn.execute(
            "UPDATE age_shadow_track SET payload=?, status='影子待升正' WHERE track_no=?",
            (json.dumps({"age_no": "AGE-BETA-RAIL", "new_days": 99.0}, ensure_ascii=False),
             shadow["track_no"]),
        )
        conn.commit()

    rep = age_corr.reconcile()
    assert rep["balanced"] is False
    assert any(m.get("kind") == "shadow_rail_mismatch" for m in rep["mismatches"])

    with pytest.raises(age_corr.CorrectionError) as ei:
        age_corr.promote_shadow(shadow["shadow_no"], actor="dispatcher")
    assert ei.value.code == age_corr.CODE_RAIL_MISMATCH

    assert age_corr.get_age_by_no("AGE-BETA-RAIL")["days"] == 35.0
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-BETA-RAIL",)) == 0
    assert scalar("age_current_archive", "age_no=?", ("AGE-BETA-RAIL",)) == 0
