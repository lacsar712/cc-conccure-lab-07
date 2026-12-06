# -*- coding: utf-8 -*-
"""conccure-07 · 龄期冲正域（甲路径 ALPHA 正式三腿 / 乙路径 BETA 影子双轨 + 升正）。

铁律
----
1. 甲路径 ``post_formal_correction`` 在**同一个 IMMEDIATE 事务**里完成三腿：
   改 ``age_ledger.days``（现行）→ 开 ``age_correction_voucher``（冲正凭证）
   → 回写 ``age_day_edge``（原日边），并把虚高旧现行沉入 ``age_current_archive``。
   提交前再做一次三腿联查自检；缺凭证（``AGE_CORR_NO_VOUCHER``）或缺回写
   （``AGE_CORR_NO_DAY_EDGE``）一律 ROLLBACK，未齐部分不留任何痕迹。
2. 乙路径 ``request_shadow`` 只写旁路账册的票轨 + 账轨两张表（双写两轨），
   正式 ages / 原日边 / 正式凭证零改；``promote_shadow`` 升正时才复用甲路径三腿。
   影子未升正前，``verdict_for_age`` / ``guard_age`` / ``gate_checks`` 一律判
   ``AGE_CORR_SHADOW_PENDING``，reports 不得据此签发（防假绿）。
3. 同龄期键的并发冲正靠 ``BEGIN IMMEDIATE`` + 乐观旧值 ``expect_days`` +
   同值重复冲正拦截 + 唯一约束，保证两侧争抢至多一路成功
   （败者收 ``AGE_CORR_CONTENDED``）。
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime
from typing import Any

import db

_EPS = 1e-6

# ---- 统一拒码（台账列表/详情/凭证附页/原日明细/cure_gate/reports 同码）----
CODE_OK = "AGE_CORR_OK"
CODE_BAD_REQUEST = "AGE_CORR_BAD_REQUEST"
CODE_NOT_FOUND = "AGE_CORR_NOT_FOUND"
CODE_NO_VOUCHER = "AGE_CORR_NO_VOUCHER"
CODE_NO_DAY_EDGE = "AGE_CORR_NO_DAY_EDGE"
CODE_INCOMPLETE = "AGE_CORR_INCOMPLETE"
CODE_CONTENDED = "AGE_CORR_CONTENDED"
CODE_SHADOW_PENDING = "AGE_CORR_SHADOW_PENDING"
CODE_RAIL_MISMATCH = "AGE_CORR_RAIL_MISMATCH"
CODE_ALREADY_PROMOTED = "AGE_CORR_ALREADY_PROMOTED"

_BLOCKING_CODES = {
    CODE_NO_VOUCHER,
    CODE_NO_DAY_EDGE,
    CODE_INCOMPLETE,
    CODE_CONTENDED,
    CODE_SHADOW_PENDING,
    CODE_RAIL_MISMATCH,
    CODE_ALREADY_PROMOTED,
    CODE_NOT_FOUND,
    CODE_BAD_REQUEST,
}


class CorrectionError(ValueError):
    """冲正拒绝：携带跨表面统一的 ``code`` 与中文拒因 ``reason``。"""

    def __init__(self, code: str, reason: str, http_status: int = 409):
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.http_status = http_status

    def envelope(self) -> dict[str, Any]:
        return {"error": self.reason, "code": self.code, "reason": self.reason}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _gen_no(prefix: str) -> str:
    return f"{prefix}-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"


def _open_txn() -> sqlite3.Connection:
    """显式事务连接（autocommit 模式 + 手工 BEGIN/COMMIT/ROLLBACK）。"""
    conn = sqlite3.connect(str(db.DB_PATH), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def _rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _f(v: Any) -> float:
    return float(v)


def _find_age_row(conn: sqlite3.Connection, age_no: str | None, item_id: Any = None):
    if item_id not in (None, ""):
        try:
            row = conn.execute("SELECT * FROM age_ledger WHERE id=?", (int(item_id),)).fetchone()
        except (TypeError, ValueError):
            row = None
        if row is not None:
            return row
    if age_no:
        return conn.execute(
            "SELECT * FROM age_ledger WHERE age_no=? ORDER BY id DESC LIMIT 1", (age_no,)
        ).fetchone()
    return None


def get_age_by_no(age_no: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute(
            "SELECT * FROM age_ledger WHERE age_no=? ORDER BY id DESC LIMIT 1", (age_no,)
        ).fetchone()
    return dict(r) if r else None


def _parse_request(payload: dict[str, Any] | None) -> dict[str, Any]:
    p = dict(payload or {})
    age_no = str(p.get("age_no") or "").strip()
    item_id = p.get("item_id") or p.get("age_id")
    if not age_no and item_id in (None, ""):
        raise CorrectionError(CODE_BAD_REQUEST, "age_no 或 item_id 不能为空", 400)
    raw_new = p.get("new_days", p.get("days"))
    if raw_new in (None, ""):
        raise CorrectionError(CODE_BAD_REQUEST, "new_days（冲正后现行天数）不能为空", 400)
    try:
        new_days = float(raw_new)
    except (TypeError, ValueError):
        raise CorrectionError(CODE_BAD_REQUEST, "new_days 必须是数值", 400)
    reason = str(p.get("reason") or "").strip()
    if not reason:
        raise CorrectionError(CODE_BAD_REQUEST, "冲正事由 reason 不能为空（拒因须落账可查）", 400)
    expect = p.get("expect_days")
    if expect not in (None, ""):
        try:
            expect = float(expect)
        except (TypeError, ValueError):
            raise CorrectionError(CODE_BAD_REQUEST, "expect_days 必须是数值", 400)
    else:
        expect = None
    return {"age_no": age_no, "item_id": item_id, "new_days": new_days,
            "reason": reason, "expect_days": expect}


# ---------------------------------------------------------------------------
# 甲路径三腿（均在调用方事务连接上执行；拆成独立函数以便夹具复现缺腿）
# ---------------------------------------------------------------------------
def _leg_update_current(conn: sqlite3.Connection, row: sqlite3.Row, new_days: float,
                        reason: str, now: str) -> None:
    """腿一：改现行 age_ledger.days（禁止先于凭证/回写独立提交）。"""
    conn.execute(
        "UPDATE age_ledger SET days=?, updated_at=? WHERE id=?",
        (new_days, now, row["id"]),
    )


def _leg_insert_voucher(conn: sqlite3.Connection, *, voucher_no: str, age_no: str,
                        age_ledger_id: int, old_days: float, new_days: float, reason: str,
                        path: str, actor: str, expect_days: float | None,
                        shadow_no: str | None, now: str) -> dict[str, Any]:
    """腿二：开冲正凭证。"""
    cur = conn.execute(
        "INSERT INTO age_correction_voucher("
        "voucher_no, age_no, age_ledger_id, old_days, new_days, reason, path, status,"
        " expect_days, shadow_no, actor, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, '正式', ?, ?, ?, ?)",
        (voucher_no, age_no, age_ledger_id, old_days, new_days, reason, path,
         expect_days, shadow_no, actor or "system", now),
    )
    vid = int(cur.lastrowid)
    return {
        "id": vid, "voucher_no": voucher_no, "age_no": age_no,
        "age_ledger_id": age_ledger_id, "old_days": old_days, "new_days": new_days,
        "reason": reason, "path": path, "status": "正式", "expect_days": expect_days,
        "shadow_no": shadow_no, "actor": actor or "system", "created_at": now,
    }


def _leg_writeback_edge(conn: sqlite3.Connection, *, row: sqlite3.Row, new_days: float,
                        voucher_no: str, now: str) -> dict[str, Any]:
    """腿三：回写原日边（挂上凭证号、写回冲正边值、置已回写）。"""
    edge = conn.execute(
        "SELECT * FROM age_day_edge WHERE age_no=? AND age_ledger_id=? ORDER BY id DESC LIMIT 1",
        (row["age_no"], row["id"]),
    ).fetchone()
    if edge is None:
        edge = conn.execute(
            "SELECT * FROM age_day_edge WHERE age_no=? ORDER BY id DESC LIMIT 1", (row["age_no"],)
        ).fetchone()
    if edge is None:
        raise CorrectionError(
            CODE_NO_DAY_EDGE,
            f"冲正不成立：缺原日边回写（龄期键 {row['age_no']} 无原日明细可回写），整笔回滚",
        )
    conn.execute(
        "UPDATE age_day_edge SET current_days=?, correction_no=?, status='已回写', updated_at=?"
        " WHERE id=?",
        (new_days, voucher_no, now, edge["id"]),
    )
    updated = conn.execute("SELECT * FROM age_day_edge WHERE id=?", (edge["id"],)).fetchone()
    return dict(updated)


def _leg_archive(conn: sqlite3.Connection, *, row: sqlite3.Row, voucher_no: str,
                 reason: str, actor: str, now: str) -> dict[str, Any]:
    """把被替换的虚高旧现行原样沉入只读归档。"""
    archive_no = _gen_no("ARC")
    row_json = json.dumps(dict(row), ensure_ascii=False, default=str)
    cur = conn.execute(
        "INSERT INTO age_current_archive("
        "archive_no, age_no, age_ledger_id, days, row_json, correction_no, reason, actor, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (archive_no, row["age_no"], row["id"], float(row["days"]), row_json,
         voucher_no, reason, actor or "system", now),
    )
    return {
        "id": int(cur.lastrowid), "archive_no": archive_no, "age_no": row["age_no"],
        "age_ledger_id": row["id"], "days": float(row["days"]), "row_json": row_json,
        "correction_no": voucher_no, "reason": reason, "actor": actor or "system",
        "created_at": now,
    }


def _verify_complete(conn: sqlite3.Connection, *, voucher_no: str, age_no: str,
                     new_days: float) -> None:
    """提交前联查三腿；任一不齐即抛对应拒码（调用方负责 ROLLBACK）。"""
    v = conn.execute(
        "SELECT * FROM age_correction_voucher WHERE voucher_no=?", (voucher_no,)
    ).fetchone()
    if v is None:
        raise CorrectionError(
            CODE_NO_VOUCHER,
            f"冲正不成立：缺冲正凭证（龄期键 {age_no} 凭证腿未齐），未齐部分一并回滚",
        )
    edge = conn.execute(
        "SELECT * FROM age_day_edge WHERE correction_no=?", (voucher_no,)
    ).fetchone()
    if edge is None:
        raise CorrectionError(
            CODE_NO_DAY_EDGE,
            f"冲正不成立：缺原日边回写（凭证 {voucher_no} 已开但原日边未回写），整笔回滚",
        )
    if abs(float(edge["current_days"]) - float(new_days)) > _EPS:
        raise CorrectionError(
            CODE_NO_DAY_EDGE,
            f"冲正不成立：原日边回写值 {edge['current_days']} 与冲正后现行 {new_days} 不一致",
        )
    age = conn.execute("SELECT days FROM age_ledger WHERE id=?", (v["age_ledger_id"],)).fetchone()
    if age is None or abs(float(age["days"]) - float(new_days)) > _EPS:
        raise CorrectionError(
            CODE_INCOMPLETE,
            f"冲正不成立：现行值未按凭证改到位（凭证 {voucher_no}），整笔回滚",
        )


def _audit_in_txn(conn: sqlite3.Connection, table_name: str, row_id: int, action: str,
                  detail: str, actor: str, now: str) -> None:
    conn.execute(
        "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (table_name, row_id, action, detail, actor, now),
    )


def _formal_post_in_txn(conn: sqlite3.Connection, *, age_no: str, item_id: Any,
                        new_days: float, reason: str, actor: str, path: str,
                        expect_days: float | None, shadow_no: str | None) -> dict[str, Any]:
    """在已开启的 IMMEDIATE 事务内执行正式三腿（甲路径与乙升正共用）。"""
    row = _find_age_row(conn, age_no, item_id)
    if row is None:
        raise CorrectionError(CODE_NOT_FOUND, f"龄期记录不存在: {age_no or item_id}", 404)
    age_no = row["age_no"]
    if expect_days is not None and abs(float(row["days"]) - expect_days) > _EPS:
        raise CorrectionError(
            CODE_CONTENDED,
            f"同龄期键 {age_no} 现行值已被他路改动（请求期望 {expect_days}，实际 {row['days']}），"
            "两侧争抢冲正至多一路成功，本路拒绝",
        )
    old_days = float(row["days"])
    if abs(old_days - new_days) <= _EPS:
        raise CorrectionError(
            CODE_CONTENDED,
            f"同龄期键 {age_no} 现行已是冲正目标值 {new_days}，重复冲正拒绝（至多一路成功）",
        )

    now = db.now_iso()
    voucher_no = _gen_no("ACV")
    _leg_update_current(conn, row, new_days, reason, now)
    voucher = _leg_insert_voucher(
        conn, voucher_no=voucher_no, age_no=age_no, age_ledger_id=row["id"],
        old_days=old_days, new_days=new_days, reason=reason, path=path, actor=actor,
        expect_days=expect_days, shadow_no=shadow_no, now=now,
    )
    edge = _leg_writeback_edge(
        conn, row=row, new_days=new_days, voucher_no=voucher_no, now=now
    )
    archive = _leg_archive(
        conn, row=row, voucher_no=voucher_no, reason=reason, actor=actor, now=now
    )
    _verify_complete(conn, voucher_no=voucher_no, age_no=age_no, new_days=new_days)
    _audit_in_txn(
        conn, "age_correction_voucher", voucher["id"], "correct",
        f"{path} 冲正 {age_no}: {old_days} -> {new_days} 凭证={voucher_no} 原日边已回写",
        actor or "system", now,
    )
    return {"voucher": voucher, "edge": edge, "archive": archive,
            "age_id": row["id"], "age_no": age_no, "voucher_no": voucher_no}


def _run_txn(action) -> dict[str, Any]:
    """统一事务外壳：IMMEDIATE 抢写锁，异常回滚；IntegrityError 归为争抢。"""
    conn = _open_txn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        out = action(conn)
        conn.execute("COMMIT")
        return out
    except CorrectionError:
        _rollback(conn)
        raise
    except sqlite3.IntegrityError as e:
        _rollback(conn)
        raise CorrectionError(
            CODE_CONTENDED,
            f"同龄期键冲正争抢触发唯一约束，本路拒绝（至多一路成功）：{e}",
        )
    except Exception:
        _rollback(conn)
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 甲路径入口
# ---------------------------------------------------------------------------
def post_formal_correction(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """甲路径：三腿同事务正式冲正。任何一腿不齐都回滚并抛 CorrectionError。"""
    spec = _parse_request(payload)

    def _action(conn: sqlite3.Connection) -> dict[str, Any]:
        return _formal_post_in_txn(
            conn, age_no=spec["age_no"], item_id=spec["item_id"],
            new_days=spec["new_days"], reason=spec["reason"], actor=actor or "system",
            path="ALPHA", expect_days=spec["expect_days"], shadow_no=None,
        )

    out = _run_txn(_action)
    voucher = get_voucher(out["voucher_no"])
    age = get_age_by_no(out["age_no"])
    edge = next((e for e in list_day_edges(out["age_no"])
                 if e.get("correction_no") == out["voucher_no"]), None)
    archive = next((a for a in list_archive(out["age_no"])
                    if a.get("correction_no") == out["voucher_no"]), None)
    return {
        "code": CODE_OK,
        "correction": voucher,
        "voucher": voucher,
        "age": age,
        "edge": edge,
        "archive": archive,
    }


# ---------------------------------------------------------------------------
# 乙路径：影子双写 + 升正
# ---------------------------------------------------------------------------
def request_shadow(payload: dict[str, Any], actor: str = "system") -> dict[str, Any]:
    """乙路径：冲正意图进旁路账册，票轨+账轨双写；正式账零改。"""
    spec = _parse_request(payload)

    def _action(conn: sqlite3.Connection) -> dict[str, Any]:
        row = _find_age_row(conn, spec["age_no"], spec["item_id"])
        if row is None:
            raise CorrectionError(CODE_NOT_FOUND, f"龄期记录不存在: {spec['age_no'] or spec['item_id']}", 404)
        age_no = row["age_no"]
        old_days = float(row["days"])
        if abs(old_days - spec["new_days"]) <= _EPS:
            raise CorrectionError(CODE_BAD_REQUEST, "影子冲正新值与现行值相同，无冲正意义", 400)
        now = db.now_iso()
        shadow_no = _gen_no("SHD")
        track_no = _gen_no("TRK")
        track_payload = json.dumps(
            {"age_no": age_no, "age_ledger_id": row["id"], "old_days": old_days,
             "new_days": spec["new_days"], "reason": spec["reason"], "actor": actor or "system"},
            ensure_ascii=False, default=str,
        )
        cur = conn.execute(
            "INSERT INTO age_shadow_correction("
            "shadow_no, track_no, age_no, age_ledger_id, old_days, new_days, reason, actor,"
            " status, formal_voucher_no, created_at, promoted_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, '影子待升正', NULL, ?, NULL)",
            (shadow_no, track_no, age_no, row["id"], old_days, spec["new_days"],
             spec["reason"], actor or "system", now),
        )
        sid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO age_shadow_track("
            "track_no, shadow_no, rail, age_no, payload, status, actor, created_at)"
            " VALUES (?, ?, '账轨', ?, ?, '影子待升正', ?, ?)",
            (track_no, shadow_no, age_no, track_payload, actor or "system", now),
        )
        _audit_in_txn(conn, "age_shadow_correction", sid, "shadow_request",
                      f"乙路径影子冲正双写 {age_no}: {old_days} -> {spec['new_days']} "
                      f"shadow={shadow_no} track={track_no}（正式账零改）",
                      actor or "system", now)
        return {"shadow_no": shadow_no, "track_no": track_no}

    ids = _run_txn(_action)
    return {
        "code": CODE_OK,
        "shadow": get_shadow(ids["shadow_no"]),
        "track": get_track(ids["track_no"]),
        "shadow_no": ids["shadow_no"],
        "track_no": ids["track_no"],
    }


def promote_shadow(shadow_no: str, actor: str) -> dict[str, Any]:
    """乙路径升正：双轨对账通过后，在同一事务里走正式三腿并把影子两轨置已升正。"""
    shadow_no = str(shadow_no or "").strip()

    def _action(conn: sqlite3.Connection) -> dict[str, Any]:
        sh_row = conn.execute(
            "SELECT * FROM age_shadow_correction WHERE shadow_no=?", (shadow_no,)
        ).fetchone()
        if sh_row is None:
            raise CorrectionError(CODE_NOT_FOUND, f"影子冲正票不存在: {shadow_no}", 404)
        sh = dict(sh_row)
        if sh["status"] == "已升正":
            raise CorrectionError(
                CODE_ALREADY_PROMOTED,
                f"影子票 {shadow_no} 已升正，禁止重复升正（正式冲正不增）",
                409,
            )
        tracks = [dict(r) for r in conn.execute(
            "SELECT * FROM age_shadow_track WHERE shadow_no=?", (shadow_no,)
        ).fetchall()]
        if len(tracks) != 1:
            raise CorrectionError(CODE_RAIL_MISMATCH,
                                  f"影子票 {shadow_no} 双轨不齐（账轨 {len(tracks)} 条），禁止升正")
        track = tracks[0]
        try:
            tp = json.loads(track["payload"])
        except (ValueError, TypeError):
            tp = {}
        rails_ok = (
            track["track_no"] == sh["track_no"]
            and track["age_no"] == sh["age_no"]
            and float(tp.get("new_days", -1)) == float(sh["new_days"])
            and float(tp.get("old_days", -1)) == float(sh["old_days"])
        )
        if not rails_ok:
            raise CorrectionError(
                CODE_RAIL_MISMATCH,
                f"影子票轨与账轨双写内容不一致（{shadow_no}），对账不平，禁止升正",
            )
        out = _formal_post_in_txn(
            conn, age_no=sh["age_no"], item_id=sh.get("age_ledger_id"),
            new_days=float(sh["new_days"]), reason=sh.get("reason") or "影子冲正升正",
            actor=actor or sh.get("actor") or "system", path="BETA_PROMOTE",
            expect_days=float(sh["old_days"]), shadow_no=shadow_no,
        )
        now = db.now_iso()
        conn.execute(
            "UPDATE age_shadow_correction SET status='已升正', formal_voucher_no=?, promoted_at=?"
            " WHERE id=?",
            (out["voucher_no"], now, sh["id"]),
        )
        conn.execute("UPDATE age_shadow_track SET status='已升正' WHERE id=?", (track["id"],))
        return {"shadow_no": shadow_no, "voucher_no": out["voucher_no"], "age_no": sh["age_no"]}

    out = _run_txn(_action)
    return {
        "code": CODE_OK,
        "shadow": get_shadow(out["shadow_no"]),
        "voucher": get_voucher(out["voucher_no"]),
        "correction": get_voucher(out["voucher_no"]),
        "age": get_age_by_no(out["age_no"]),
    }


# ---------------------------------------------------------------------------
# 读取 / 裁决（四表面共用同一 guard）
# ---------------------------------------------------------------------------
def get_voucher(voucher_no: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute(
            "SELECT * FROM age_correction_voucher WHERE voucher_no=?", (voucher_no,)
        ).fetchone()
    return dict(r) if r else None


def get_shadow(shadow_no: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute(
            "SELECT * FROM age_shadow_correction WHERE shadow_no=?", (shadow_no,)
        ).fetchone()
    return dict(r) if r else None


def get_track(track_no: str) -> dict[str, Any] | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM age_shadow_track WHERE track_no=?", (track_no,)).fetchone()
    return dict(r) if r else None


def list_vouchers(age_no: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    with db.connect() as conn:
        if age_no:
            rows = conn.execute(
                "SELECT * FROM age_correction_voucher WHERE age_no=? ORDER BY id DESC LIMIT ?",
                (age_no, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM age_correction_voucher ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(r) for r in rows]


def list_shadows(age_no: str | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        if age_no:
            rows = conn.execute(
                "SELECT * FROM age_shadow_correction WHERE age_no=? ORDER BY id DESC", (age_no,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM age_shadow_correction ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


def list_tracks(shadow_no: str | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        if shadow_no:
            rows = conn.execute(
                "SELECT * FROM age_shadow_track WHERE shadow_no=? ORDER BY id", (shadow_no,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM age_shadow_track ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def list_day_edges(age_no: str | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        if age_no:
            rows = conn.execute(
                "SELECT * FROM age_day_edge WHERE age_no=? ORDER BY id", (age_no,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM age_day_edge ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def list_archive(age_no: str | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        if age_no:
            rows = conn.execute(
                "SELECT * FROM age_current_archive WHERE age_no=? ORDER BY id DESC", (age_no,)
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM age_current_archive ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


def voucher_completeness(voucher: dict[str, Any]) -> tuple[bool, str, str]:
    """返回 (是否三腿齐, 拒码, 中文原因)。"""
    vno = voucher.get("voucher_no")
    with db.connect() as conn:
        edge = conn.execute(
            "SELECT * FROM age_day_edge WHERE correction_no=?", (vno,)
        ).fetchone()
        age = conn.execute(
            "SELECT days FROM age_ledger WHERE id=?", (voucher.get("age_ledger_id"),)
        ).fetchone()
    if edge is None:
        return False, CODE_NO_DAY_EDGE, f"冲正凭证 {vno} 已开，但原日边未回写（缺回写），冲正整体不成立"
    if abs(float(edge["current_days"]) - float(voucher["new_days"])) > _EPS:
        return False, CODE_NO_DAY_EDGE, f"原日边回写值与凭证新值不一致（凭证 {vno}）"
    if age is None or abs(float(age["days"]) - float(voucher["new_days"])) > _EPS:
        return False, CODE_INCOMPLETE, f"台账现行未按凭证 {vno} 改到位"
    return True, CODE_OK, "三腿齐：现行已改、凭证已开、原日边已回写"


def case_verdict_for_voucher(voucher_no: str) -> dict[str, Any]:
    """凭证附页/同案四表面共用裁决（不抛异常，返回 verdict dict）。"""
    v = get_voucher(voucher_no)
    if v is None:
        return {"case_no": voucher_no, "ok": False, "state": "NOT_FOUND",
                "code": CODE_NOT_FOUND, "reason": f"冲正凭证不存在: {voucher_no}"}
    ok, code, reason = voucher_completeness(v)
    return {"case_no": voucher_no, "age_no": v["age_no"], "ok": ok,
            "state": "OK" if ok else code, "code": code if not ok else CODE_OK,
            "reason": reason, "voucher": v}


def get_voucher_appendix(voucher_no: str) -> dict[str, Any]:
    """凭证附页严格读：不齐则抛同一拒码（HTTP 409）。"""
    v = get_voucher(voucher_no)
    if v is None:
        raise CorrectionError(CODE_NOT_FOUND, f"冲正凭证不存在: {voucher_no}", 404)
    ok, code, reason = voucher_completeness(v)
    if not ok:
        raise CorrectionError(code, reason, 409)
    edges = [e for e in list_day_edges(v["age_no"]) if e.get("correction_no") == voucher_no]
    archives = [a for a in list_archive(v["age_no"]) if a.get("correction_no") == voucher_no]
    return {"voucher": v, "edge": edges[0] if edges else None,
            "archive": archives[0] if archives else None}


def verdict_for_age(age_no: str) -> dict[str, Any]:
    """龄期键统一裁决：正式完整 > 半修/缺凭证 > 影子待升正 > 直改漂移 > 无冲正。"""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM age_ledger WHERE age_no=? ORDER BY id DESC LIMIT 1", (age_no,)
        ).fetchone()
        v = conn.execute(
            "SELECT * FROM age_correction_voucher WHERE age_no=? ORDER BY id DESC LIMIT 1",
            (age_no,),
        ).fetchone()
        sh = conn.execute(
            "SELECT * FROM age_shadow_correction WHERE age_no=? ORDER BY id DESC LIMIT 1",
            (age_no,),
        ).fetchone()
        edge = conn.execute(
            "SELECT * FROM age_day_edge WHERE age_no=? ORDER BY id DESC LIMIT 1", (age_no,)
        ).fetchone()

    if row is None:
        return {"age_no": age_no, "state": "NOT_FOUND", "code": CODE_NOT_FOUND,
                "blocking": True, "reason": f"龄期记录不存在: {age_no}"}

    if v is not None:
        vok, vcode, vreason = voucher_completeness(dict(v))
        vd = dict(v)
        if not vok:
            return {"age_no": age_no, "state": vcode, "code": vcode, "blocking": True,
                    "reason": vreason, "formal_voucher": vd}
        return {"age_no": age_no, "state": "OK", "code": CODE_OK, "blocking": False,
                "reason": vreason, "formal_voucher": vd}

    if sh is not None and sh["status"] == "影子待升正":
        return {
            "age_no": age_no, "state": "SHADOW_PENDING", "code": CODE_SHADOW_PENDING,
            "blocking": True,
            "reason": f"龄期键 {age_no} 仅有旁路影子冲正票 {sh['shadow_no']}，尚未升正；"
                      "正式 ages 与原日边零改，报告不得按已冲正集合签发",
            "shadow": dict(sh),
        }

    if edge is not None and abs(float(row["days"]) - float(edge["days"])) > _EPS:
        return {
            "age_no": age_no, "state": "DRIFT_NO_VOUCHER", "code": CODE_NO_VOUCHER,
            "blocking": True,
            "reason": f"龄期键 {age_no} 现行值 {row['days']} 与原日边 {edge['days']} 不一致，"
                      "且无冲正凭证（现行已改而凭证空），冲正不成立",
            "age_row": dict(row), "edge": dict(edge),
        }

    return {"age_no": age_no, "state": "NO_CORRECTION", "code": None, "blocking": False,
            "reason": "无冲正活动，按现行台账读取"}


def guard_age(age_no: str) -> dict[str, Any]:
    """四表面/报告/门闩共用的严格守卫：不成立即抛统一 CorrectionError。"""
    vd = verdict_for_age(age_no)
    if vd.get("blocking"):
        raise CorrectionError(vd["code"] or CODE_INCOMPLETE, vd["reason"], 409)
    return vd


# ---------------------------------------------------------------------------
# cure_gate 门闩检查 + 跨表联查对账
# ---------------------------------------------------------------------------
def gate_checks() -> list[dict[str, Any]]:
    """对所有有冲正活动（正式凭证或影子票）的龄期键输出门闩项。"""
    age_keys: set[str] = set()
    for v in list_vouchers(limit=1000):
        age_keys.add(v["age_no"])
    for s in list_shadows():
        age_keys.add(s["age_no"])
    checks: list[dict[str, Any]] = []
    for age_no in sorted(age_keys):
        vd = verdict_for_age(age_no)
        checks.append({
            "age_no": age_no,
            "ok": not vd.get("blocking", False),
            "code": vd.get("code"),
            "state": vd.get("state"),
            "reason": vd.get("reason", ""),
        })
    return checks


def gate_snapshot() -> dict[str, Any]:
    rep = reconcile()
    checks = gate_checks()
    reds = [c for c in checks if not c["ok"]]
    return {
        "title": "龄期冲正门闩",
        "balanced": rep["balanced"],
        "total": len(checks),
        "red": len(reds),
        "checks": checks,
        "reconcile": {
            "balanced": rep["balanced"],
            "mismatch_count": len(rep["mismatches"]),
            "counts": rep["counts"],
        },
        "summary_zh": (
            "龄期冲正三账联查平衡，全部龄期键冲正状态可签"
            if not reds and rep["balanced"]
            else f"龄期冲正门闩挂红 {len(reds)} 项、对账差异 {len(rep['mismatches'])} 处，禁止假绿"
        ),
    }


def reconcile() -> dict[str, Any]:
    """凭证 ↔ 原日边跨表 JOIN 双写对账；影子票轨 ↔ 账轨双轨对账。"""
    with db.connect() as conn:
        vouchers = [dict(r) for r in conn.execute(
            "SELECT * FROM age_correction_voucher ORDER BY id").fetchall()]
        edges = [dict(r) for r in conn.execute(
            "SELECT * FROM age_day_edge ORDER BY id").fetchall()]
        shadows = [dict(r) for r in conn.execute(
            "SELECT * FROM age_shadow_correction ORDER BY id").fetchall()]
        tracks = [dict(r) for r in conn.execute(
            "SELECT * FROM age_shadow_track ORDER BY id").fetchall()]
        archives = [dict(r) for r in conn.execute(
            "SELECT * FROM age_current_archive ORDER BY id").fetchall()]
        ages = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM age_ledger").fetchall()}

    mismatches: list[dict[str, Any]] = []
    voucher_nos = {v["voucher_no"] for v in vouchers}
    edge_by_corr: dict[str, list[dict[str, Any]]] = {}
    for e in edges:
        if e.get("correction_no"):
            edge_by_corr.setdefault(e["correction_no"], []).append(e)

    pairs: list[dict[str, Any]] = []
    for v in vouchers:
        es = edge_by_corr.get(v["voucher_no"], [])
        edge = es[0] if es else None
        if edge is None:
            mismatches.append({
                "kind": "voucher_without_day_edge", "code": CODE_NO_DAY_EDGE,
                "age_no": v["age_no"], "ref": v["voucher_no"],
                "detail": "冲正凭证存在，但原日边回写缺失（缺回写）",
            })
        elif abs(float(edge["current_days"]) - float(v["new_days"])) > _EPS:
            mismatches.append({
                "kind": "edge_writeback_value_mismatch", "code": CODE_NO_DAY_EDGE,
                "age_no": v["age_no"], "ref": v["voucher_no"],
                "detail": f"原日边 current_days={edge['current_days']} != 凭证 new_days={v['new_days']}",
            })
        age = ages.get(v.get("age_ledger_id"))
        if age is None:
            mismatches.append({
                "kind": "voucher_without_age_row", "code": CODE_NOT_FOUND,
                "age_no": v["age_no"], "ref": v["voucher_no"], "detail": "凭证指向的龄期现行行不存在",
            })
        elif abs(float(age["days"]) - float(v["new_days"])) > _EPS:
            mismatches.append({
                "kind": "current_value_mismatch", "code": CODE_INCOMPLETE,
                "age_no": v["age_no"], "ref": v["voucher_no"],
                "detail": f"age_ledger.days={age['days']} != 凭证 new_days={v['new_days']}",
            })
        pairs.append({
            "voucher_no": v["voucher_no"], "age_no": v["age_no"], "path": v["path"],
            "edge_no": edge["edge_no"] if edge else None,
            "joined": edge is not None,
            "old_days": v["old_days"], "new_days": v["new_days"],
        })

    track_by_shadow: dict[str, list[dict[str, Any]]] = {}
    for t in tracks:
        track_by_shadow.setdefault(t["shadow_no"], []).append(t)
    rail_reports: list[dict[str, Any]] = []
    for s in shadows:
        ts = track_by_shadow.get(s["shadow_no"], [])
        if len(ts) != 1:
            mismatches.append({
                "kind": "shadow_rail_count", "code": CODE_RAIL_MISMATCH,
                "age_no": s["age_no"], "ref": s["shadow_no"],
                "detail": f"影子账轨条数={len(ts)}，双写应为 1",
            })
            continue
        t = ts[0]
        try:
            tp = json.loads(t.get("payload") or "{}")
        except (ValueError, TypeError):
            tp = {}
        same = (
            t["track_no"] == s["track_no"]
            and t["age_no"] == s["age_no"]
            and float(tp.get("new_days", -1)) == float(s["new_days"])
            and float(tp.get("old_days", -1)) == float(s["old_days"])
        )
        if not same:
            mismatches.append({
                "kind": "shadow_rail_mismatch", "code": CODE_RAIL_MISMATCH,
                "age_no": s["age_no"], "ref": s["shadow_no"],
                "detail": "影子票轨与账轨内容不一致（双写对账不平）",
            })
        if s["status"] == "已升正" and s.get("formal_voucher_no") not in voucher_nos:
            mismatches.append({
                "kind": "promoted_shadow_without_formal_voucher", "code": CODE_NO_VOUCHER,
                "age_no": s["age_no"], "ref": s["shadow_no"],
                "detail": f"影子已升正但正式凭证 {s.get('formal_voucher_no')} 不存在",
            })
        rail_reports.append({
            "shadow_no": s["shadow_no"], "track_no": t["track_no"],
            "age_no": s["age_no"], "status": s["status"], "rails_match": same,
        })

    for a in archives:
        if a.get("correction_no") and a["correction_no"] not in voucher_nos:
            mismatches.append({
                "kind": "archive_without_voucher", "code": CODE_NO_VOUCHER,
                "age_no": a["age_no"], "ref": a["archive_no"],
                "detail": f"归档行关联凭证 {a['correction_no']} 不存在",
            })

    return {
        "balanced": not mismatches,
        "mismatches": mismatches,
        "voucher_edge_pairs": pairs,
        "shadow_rails": rail_reports,
        "counts": {
            "vouchers": len(vouchers),
            "day_edges": len(edges),
            "shadows": len(shadows),
            "tracks": len(tracks),
            "archives": len(archives),
        },
    }
