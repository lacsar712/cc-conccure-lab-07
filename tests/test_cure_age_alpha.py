# -*- coding: utf-8 -*-
"""conccure-07 · 甲路径（ALPHA）：龄期冲正三腿同事务。

业务铁律（任务书）：
  冲正落账必须在同一事务里 ①改现行 age_ledger.days ②开冲正凭证 age_correction_voucher
  ③回写原日边 age_day_edge；缺凭证或缺回写，冲正整体不成立、未齐部分一并回滚。
  台账列表、详情、凭证附页、原日明细同拒同码；拒因必须写明缺凭证或缺回写。
  半修（只开凭证不回写原日）时，ages/reports/cure_gate 三处红必须同时还在，
  禁止单点救齐三红。

本文件在冲正模块与路由落地之前运行应当全红（见 RED 记录）。
"""
from __future__ import annotations

import pytest

from services import age_corr, ages_svc, reports_svc, cure_gate
from _curekit import add_user, http_json, login_token, make_age, scalar

A = age_corr.CODE_OK
NO_VOUCHER = age_corr.CODE_NO_VOUCHER
NO_EDGE = age_corr.CODE_NO_DAY_EDGE
CONTENDED = age_corr.CODE_CONTENDED


def _alpha_body(age_no: str, new_days: float = 28.0, expect: float = 35.0, reason: str | None = None):
    return {
        "age_no": age_no,
        "new_days": new_days,
        "expect_days": expect,
        "reason": reason or "台账员直改现行致班后虚高，凭原日边冲正回真（甲路径）",
    }


# ---------------------------------------------------------------------------
# 1. 甲路径正常收口：三腿齐 + 归档 + 对账平衡
# ---------------------------------------------------------------------------
def test_alpha_full_correction_writes_current_voucher_and_day_edge(cc_db):
    age_id = make_age("AGE-ALPHA-OK", 35.0, 28.0)

    res = age_corr.post_formal_correction(_alpha_body("AGE-ALPHA-OK"), actor="dispatcher")

    assert res["code"] == A
    # 腿一：现行已改
    age = ages_svc.get_item(age_id)
    assert age is not None and float(age["days"]) == 28.0
    # 腿二：冲正凭证已开，记载 old->new
    v = res["voucher"]
    assert v["voucher_no"] and v["age_no"] == "AGE-ALPHA-OK"
    assert float(v["old_days"]) == 35.0 and float(v["new_days"]) == 28.0
    assert v["path"] == "ALPHA" and v["status"] == "正式"
    assert v["actor"] == "dispatcher"
    # 腿三：原日边已回写并与凭证号联上
    edge = res["edge"]
    assert edge["correction_no"] == v["voucher_no"]
    assert float(edge["current_days"]) == 28.0 and edge["status"] == "已回写"
    # 虚高现行沉只读归档
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-ALPHA-OK",)) == 1
    assert scalar(
        "age_current_archive", "age_no=? AND days=35.0", ("AGE-ALPHA-OK",)
    ) == 1
    # 跨表联查双写对账平衡
    rep = age_corr.reconcile()
    assert rep["balanced"] is True, rep.get("mismatches")
    # 收口后裁决为 OK
    verdict = age_corr.verdict_for_age("AGE-ALPHA-OK")
    assert verdict["code"] == A and verdict["state"] == "OK"


# ---------------------------------------------------------------------------
# 2. 失败测甲：现行已改而凭证空 -> 整笔回滚，现行复原，拒因写明缺凭证
# ---------------------------------------------------------------------------
def test_alpha_missing_voucher_rolls_back_current_and_names_reason(cc_db, monkeypatch):
    age_id = make_age("AGE-ALPHA-NOV", 35.0, 28.0)

    def _fake_insert_voucher(*args, **kwargs):
        # 模拟“凭证腿缺失/凭证空”：现行 UPDATE 已在事务内执行，但凭证根本没开
        return None

    monkeypatch.setattr(age_corr, "_leg_insert_voucher", _fake_insert_voucher)

    with pytest.raises(age_corr.CorrectionError) as ei:
        age_corr.post_formal_correction(_alpha_body("AGE-ALPHA-NOV"), actor="dispatcher")

    err = ei.value
    assert err.code == NO_VOUCHER
    assert "凭证" in err.reason  # 拒因必须写明缺凭证
    # 未齐部分一并回滚：现行仍是虚高值，凭证/归档/回写全部不留
    assert float(ages_svc.get_item(age_id)["days"]) == 35.0
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-ALPHA-NOV",)) == 0
    assert scalar("age_current_archive", "age_no=?", ("AGE-ALPHA-NOV",)) == 0
    edge = age_corr.list_day_edges("AGE-ALPHA-NOV")[0]
    assert edge["correction_no"] is None


# ---------------------------------------------------------------------------
# 3. 失败测甲：只开凭证不回写原日边 -> 整笔回滚，拒因写明缺回写
# ---------------------------------------------------------------------------
def test_alpha_missing_day_edge_writeback_rolls_back_every_leg(cc_db, monkeypatch):
    age_id = make_age("AGE-ALPHA-NOEDGE", 35.0, 28.0)

    def _fake_writeback(*args, **kwargs):
        # 模拟“回写腿缺失”：凭证已插入、现行已 UPDATE，但原日边不回写
        return None

    monkeypatch.setattr(age_corr, "_leg_writeback_edge", _fake_writeback)

    with pytest.raises(age_corr.CorrectionError) as ei:
        age_corr.post_formal_correction(_alpha_body("AGE-ALPHA-NOEDGE"), actor="dispatcher")

    assert ei.value.code == NO_EDGE
    assert "回写" in ei.value.reason or "原日边" in ei.value.reason
    # 关键：同一事务里已插入的凭证也必须随回滚消失（禁止半修落账）
    assert float(ages_svc.get_item(age_id)["days"]) == 35.0
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-ALPHA-NOEDGE",)) == 0
    assert scalar("age_current_archive", "age_no=?", ("AGE-ALPHA-NOEDGE",)) == 0
    edge = age_corr.list_day_edges("AGE-ALPHA-NOEDGE")[0]
    assert edge["correction_no"] is None


# ---------------------------------------------------------------------------
# 4. 半修夹具（凭证已落、原日边未回写）：四表面同拒同码 + gate/reports 第三红
#    这个夹具直接复现“冲正缺回写”挂红；任何单点只补凭证的修法都救不绿本测。
# ---------------------------------------------------------------------------
def test_half_fix_voucher_without_writeback_four_surfaces_same_code(cc_db):
    age_id = make_age("AGE-HALF", 35.0, 28.0)
    vno = "ACV-HALF-0001"
    import db

    now = db.now_iso()
    # 半修状态：现行已被改成 28、凭证已开，但原日边没有 correction_no 回写链
    with db.connect() as conn:
        conn.execute(
            "UPDATE age_ledger SET days=28.0, updated_at=? WHERE id=?", (now, age_id)
        )
        conn.execute(
            "INSERT INTO age_correction_voucher(voucher_no, age_no, age_ledger_id, old_days,"
            " new_days, reason, path, status, expect_days, shadow_no, actor, created_at)"
            " VALUES (?, ?, ?, 35.0, 28.0, '半修：只开凭证不回写原日边', 'ALPHA', '正式',"
            " 35.0, NULL, 'clerk-half', ?)",
            (vno, "AGE-HALF", age_id, now),
        )
        conn.commit()

    code = NO_EDGE
    token = login_token("dispatcher")

    # 表面一：台账列表 —— 行上带同一拒码，且虚高/半修状态可见
    rows = ages_svc.list_items()
    row = next(r for r in rows if r["age_no"] == "AGE-HALF")
    assert row["corr_code"] == code
    assert row["corr_reason"]

    # 表面二：台账详情（HTTP）
    st, data = http_json("GET", f"/api/ages/detail/{age_id}", token=token)
    assert st == 409, data
    assert data["code"] == code

    # 表面三：凭证附页（HTTP）
    st, data = http_json("GET", f"/api/ages/corrections/{vno}", token=token)
    assert st == 409, data
    assert data["code"] == code

    # 表面四：原日明细（HTTP）
    st, data = http_json("GET", "/api/ages/day-edges?age_no=AGE-HALF", token=token)
    assert st == 409, data
    assert data["code"] == code

    # 服务层同一裁决码（四表面共用一个 guard）
    assert age_corr.verdict_for_age("AGE-HALF")["code"] == code
    assert age_corr.case_verdict_for_voucher(vno)["code"] == code

    # 第三红 · cure_gate：联读门闩必须把半修判红，不得假绿
    checks = cure_gate.correction_checks()
    chk = next(c for c in checks if c["age_no"] == "AGE-HALF")
    assert chk["ok"] is False and chk["code"] == code
    snap = cure_gate.snapshot()
    assert any(c.get("code") == code for c in snap["readiness"]["checks"])
    triage = cure_gate.triage()
    assert any(i["kind"] == "冲正阻断" and i["ref"] == "AGE-HALF" for i in triage["items"])

    # 第三红 · reports_svc：报告签发门必须同码拒绝，报告不得变已签发
    rep = reports_svc.create_item(
        {"report_no": "REPO-HALF", "age_no": "AGE-HALF", "doc_code": "DOC-HALF", "status": "草稿"},
        "dispatcher",
    )
    with pytest.raises(age_corr.CorrectionError) as ei:
        reports_svc.sign_report(rep["id"], "dispatcher")
    assert ei.value.code == code
    assert reports_svc.get_item(rep["id"])["status"] == "草稿"

    st, data = http_json("POST", f"/api/reports/{rep['id']}/sign", {}, token=token)
    assert st == 409 and data["code"] == code
    assert reports_svc.get_item(rep["id"])["status"] == "草稿"


# ---------------------------------------------------------------------------
# 5. 叙事现场：台账员直改现行、无凭证无回写 -> 列表仍见虚高并挂缺凭证码
# ---------------------------------------------------------------------------
def test_alpha_clerk_drift_without_voucher_still_shows_inflated(cc_db):
    make_age("AGE-DRIFT", 35.0, 28.0, note="台账员直接改了现行值")

    rows = ages_svc.list_items()
    row = next(r for r in rows if r["age_no"] == "AGE-DRIFT")
    assert float(row["days"]) == 35.0  # 同条件仍见虚高
    assert row["corr_code"] == NO_VOUCHER

    verdict = age_corr.verdict_for_age("AGE-DRIFT")
    assert verdict["code"] == NO_VOUCHER and "凭证" in verdict["reason"]

    token = login_token("dispatcher")
    st, data = http_json("GET", "/api/ages", token=token)
    assert st == 200
    assert any(r["age_no"] == "AGE-DRIFT" and float(r["days"]) == 35.0 for r in data["items"])

    # 补走完整甲路径后正式收口
    res = age_corr.post_formal_correction(_alpha_body("AGE-DRIFT"), actor="dispatcher")
    assert res["code"] == A
    assert age_corr.verdict_for_age("AGE-DRIFT")["code"] == A
    closed = next(r for r in ages_svc.list_items() if r["age_no"] == "AGE-DRIFT")
    assert float(closed["days"]) == 28.0


# ---------------------------------------------------------------------------
# 6. HTTP 写口鉴权：无会话 401、只读账号 403；dispatcher 成功信封
# ---------------------------------------------------------------------------
def test_alpha_http_route_auth_and_success_envelope(cc_db):
    make_age("AGE-HTTP", 35.0, 28.0)

    st, data = http_json("POST", "/api/ages/corrections", _alpha_body("AGE-HTTP"))
    assert st == 401, data

    add_user("clerk-ro", role="observer")
    st, data = http_json(
        "POST", "/api/ages/corrections", _alpha_body("AGE-HTTP"), token=login_token("clerk-ro")
    )
    assert st == 403, data

    token = login_token("dispatcher")
    st, data = http_json("POST", "/api/ages/corrections", _alpha_body("AGE-HTTP"), token=token)
    assert st == 200, data
    assert data["code"] == A
    assert data["correction"]["voucher_no"]
    assert float(data["age"]["days"]) == 28.0

    # 凭证附页列表可联查
    st, data = http_json("GET", "/api/ages/corrections?age_no=AGE-HTTP", token=token)
    assert st == 200 and len(data["items"]) == 1


# ---------------------------------------------------------------------------
# 7. 拒因参数：没有 reason 不得冲正（拒因必须落账可查）
# ---------------------------------------------------------------------------
def test_alpha_reason_required(cc_db):
    make_age("AGE-NOREASON", 35.0, 28.0)
    body = _alpha_body("AGE-NOREASON")
    body["reason"] = "   "
    with pytest.raises(age_corr.CorrectionError) as ei:
        age_corr.post_formal_correction(body, actor="dispatcher")
    assert ei.value.code == age_corr.CODE_BAD_REQUEST
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-NOREASON",)) == 0
