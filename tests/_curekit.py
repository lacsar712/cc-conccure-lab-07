# -*- coding: utf-8 -*-
"""冲正三红测试共用夹具与 HTTP 小工具。

注意：所有用例都通过 cc_db 夹具把 db.DB_PATH 指到 tmp_path 下的独立 sqlite，
绝不碰 /data 或真实运行库。
"""
from __future__ import annotations

import json
from typing import Any


def add_user(username: str, role: str = "dispatcher", password: str = "conccure") -> None:
    import db

    with db.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users(username, password, role) VALUES (?, ?, ?)",
            (username, password, role),
        )
        conn.commit()


def login_token(username: str = "dispatcher", password: str = "conccure") -> str:
    from auth import login

    token = login(username, password)
    assert token, f"登录失败: {username}"
    return token


def make_age(
    age_no: str,
    current_days: float,
    edge_days: float | None = None,
    *,
    status: str = "正式",
    grade_no: str | None = None,
    actor: str = "clerk",
    note: str = "冲正测试夹具",
) -> int:
    """造一条龄期现行行 + 一条原日边。

    current_days 是 age_ledger.days（台账现行值）；
    edge_days 是 age_day_edge.days（原日边记载的原始值），默认与现行相同。
    """
    import db

    if edge_days is None:
        edge_days = current_days
    now = db.now_iso()
    grade_no = grade_no or f"GRAD-{age_no}"
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO age_ledger(age_no, grade_no, days, status, note, actor, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (age_no, grade_no, float(current_days), status, note, actor, now, now),
        )
        age_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO age_day_edge(edge_no, age_no, age_ledger_id, seq, days, current_days,"
            " correction_no, status, note, actor, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, '原边', ?, ?, ?, ?)",
            (
                f"EDGE-{age_no}-{age_id}",
                age_no,
                age_id,
                1,
                float(edge_days),
                float(edge_days),
                "原日边",
                actor,
                now,
                now,
            ),
        )
        conn.commit()
    return age_id


def scalar(table: str, where: str = "1=1", args: tuple = ()) -> Any:
    import db

    with db.connect() as conn:
        return conn.execute(f"SELECT COUNT(*) AS c FROM {table} WHERE {where}", args).fetchone()["c"]


def fetch_one(sql: str, args: tuple = ()) -> dict | None:
    import db

    with db.connect() as conn:
        r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def http_json(method: str, path: str, body: dict | None = None, token: str | None = None):
    """直接走框架无关的 http_core.handle，返回 (status, json_dict)。"""
    from http_core import handle

    headers = {"X-Conccure-Token": token} if token else {}
    st, b, _ct, _set_c, _del_c, _redir = handle(method, path, body or {}, {}, headers)
    try:
        data = json.loads(b.decode("utf-8"))
    except Exception:
        data = {"_raw": b.decode("utf-8", "replace")}
    return st, data
