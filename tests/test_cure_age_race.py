# -*- coding: utf-8 -*-
"""conccure-07 · 争用失败测（RACE）：同龄期键双冲正，两侧争抢至多一路成功。

两层并发：
  1) HTTP 全栈：两个独立会话（两个写账号各自登录拿到 token）+ Barrier 同时打
     POST /api/ages/corrections（与 scripts/correction_race.py 同一契约）；
  2) 服务层：两线程直接调 age_corr.post_formal_correction。
不变量：恰好一路成功（200 / AGE_CORR_OK），另一路 409 / AGE_CORR_CONTENDED；
正式凭证恰好 1 张、现行只改一次、原日边只回写一条、归档 1 行、对账平衡。
"""
from __future__ import annotations

import threading

import pytest

from services import age_corr
from _curekit import add_user, http_json, login_token, make_age, scalar

AGE_KEY = "AGE-RACE-01"
BODY = {
    "age_no": AGE_KEY,
    "new_days": 28.0,
    "expect_days": 35.0,
    "reason": "并发双请求争抢同一龄期键冲正",
}


def _run_http_dual_sessions():
    """两个写账号 = 双会话，并发打同一冲正口。返回 [(status, code), ...] 与原始结果。"""
    add_user("clerk-race-a", role="dispatcher")
    add_user("clerk-race-b", role="dispatcher")
    tok_a = login_token("clerk-race-a")
    tok_b = login_token("clerk-race-b")

    barrier = threading.Barrier(2)
    outcomes: list[dict] = []
    lock = threading.Lock()

    def worker(token: str, session: str):
        barrier.wait()
        st, data = http_json("POST", "/api/ages/corrections", dict(BODY), token=token)
        with lock:
            outcomes.append({"session": session, "status": st, "data": data})

    t1 = threading.Thread(target=worker, args=(tok_a, "session-A(clerk-race-a)"))
    t2 = threading.Thread(target=worker, args=(tok_b, "session-B(clerk-race-b)"))
    t1.start(); t2.start()
    t1.join(timeout=30); t2.join(timeout=30)
    assert not t1.is_alive() and not t2.is_alive(), "并发请求线程超时"
    return outcomes


def _assert_single_winner(outcomes):
    assert len(outcomes) == 2
    by_status = sorted(o["status"] for o in outcomes)
    assert by_status == [200, 409], [(o["status"], o["data"]) for o in outcomes]
    ok = [o for o in outcomes if o["status"] == 200]
    lose = [o for o in outcomes if o["status"] == 409]
    assert ok[0]["data"]["code"] == age_corr.CODE_OK
    loser_code = lose[0]["data"].get("code")
    assert loser_code == age_corr.CODE_CONTENDED, lose[0]["data"]
    assert "争抢" in lose[0]["data"].get("reason", "") or "冲正" in lose[0]["data"].get("reason", "")
    return ok[0], lose[0]


def _assert_book_invariants():
    import db

    age = age_corr.get_age_by_no(AGE_KEY)
    assert float(age["days"]) == 28.0
    assert scalar("age_correction_voucher", "age_no=?", (AGE_KEY,)) == 1
    assert scalar("age_current_archive", "age_no=?", (AGE_KEY,)) == 1
    edges = age_corr.list_day_edges(AGE_KEY)
    assert len(edges) == 1 and edges[0]["correction_no"]
    vouchers = age_corr.list_vouchers(AGE_KEY)
    assert len(vouchers) == 1
    rep = age_corr.reconcile()
    assert rep["balanced"] is True, rep.get("mismatches")
    # 审计痕迹里两个会话的尝试都可查（成功者落账，失败者留拒因）
    with db.connect() as conn:
        logs = conn.execute(
            "SELECT action, detail FROM audit_log WHERE table_name='age_correction_voucher'"
            " OR detail LIKE ?",
            (f"%{AGE_KEY}%",),
        ).fetchall()
    assert logs  # 至少有冲正审计


def test_race_http_two_sessions_at_most_one_success(cc_db):
    make_age(AGE_KEY, 35.0, 28.0)

    outcomes = _run_http_dual_sessions()
    _assert_single_winner(outcomes)
    _assert_book_invariants()


def test_race_service_layer_two_threads_at_most_one_success(cc_db):
    make_age("AGE-RACE-SVC", 35.0, 28.0)
    body = dict(BODY, age_no="AGE-RACE-SVC")
    barrier = threading.Barrier(2)
    results: list[dict] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def worker(actor: str):
        barrier.wait()
        try:
            res = age_corr.post_formal_correction(body, actor=actor)
            with lock:
                results.append({"actor": actor, "code": res["code"]})
        except Exception as e:  # noqa: BLE001 - 并发两路允许一路被拒
            with lock:
                errors.append(e)

    t1 = threading.Thread(target=worker, args=("clerk-race-svc-a",))
    t2 = threading.Thread(target=worker, args=("clerk-race-svc-b",))
    t1.start(); t2.start()
    t1.join(timeout=30); t2.join(timeout=30)
    assert not t1.is_alive() and not t2.is_alive()

    assert len(results) == 1 and results[0]["code"] == age_corr.CODE_OK
    assert len(errors) == 1
    assert isinstance(errors[0], age_corr.CorrectionError)
    assert errors[0].code == age_corr.CODE_CONTENDED

    age = age_corr.get_age_by_no("AGE-RACE-SVC")
    assert float(age["days"]) == 28.0
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-RACE-SVC",)) == 1
    assert age_corr.reconcile()["balanced"] is True


def test_race_loser_retry_after_winner_is_also_contended(cc_db):
    """赢家落账后，迟到的同键重复冲正（带旧 expect）仍必须被拒。"""
    make_age("AGE-RACE-RETRY", 35.0, 28.0)
    first = age_corr.post_formal_correction(dict(BODY, age_no="AGE-RACE-RETRY"), actor="a")
    assert first["code"] == age_corr.CODE_OK

    with pytest.raises(age_corr.CorrectionError) as ei:
        age_corr.post_formal_correction(dict(BODY, age_no="AGE-RACE-RETRY"), actor="b")
    assert ei.value.code == age_corr.CODE_CONTENDED
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-RACE-RETRY",)) == 1


def test_race_observer_session_cannot_contend(cc_db):
    make_age("AGE-RACE-RO", 35.0, 28.0)
    token = login_token("observer")
    st, data = http_json(
        "POST", "/api/ages/corrections", dict(BODY, age_no="AGE-RACE-RO"), token=token
    )
    assert st == 403
    assert scalar("age_correction_voucher", "age_no=?", ("AGE-RACE-RO",)) == 0
    assert float(age_corr.get_age_by_no("AGE-RACE-RO")["days"]) == 35.0
