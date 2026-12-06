# -*- coding: utf-8 -*-
"""Framework-agnostic handlers; adapters translate Request/Response."""
from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
import os

from auth import ensure_users, login, user_of
from db import ensure_db
from seed import seed_data
from session_util import COOKIE, TOKEN_HDR, current_user, require_login, require_write
from services.policy import policy_bundle
from services import GATE_MOD, age_corr

FRONTEND = Path(os.environ.get("LAB_FRONTEND") or str(Path(__file__).resolve().parents[1] / "frontend"))


def boot() -> None:
    ensure_users()
    ensure_db()
    seed_data()


def json_bytes(data, status: int = 200):
    return status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"


def html_bytes(name: str):
    path = FRONTEND / name
    if not path.is_file():
        return 404, b"not found", "text/plain"
    return 200, path.read_text(encoding="utf-8").encode("utf-8"), "text/html; charset=utf-8"


def static_bytes(rel: str):
    base = FRONTEND.resolve()
    fp = (FRONTEND / rel).resolve()
    if not str(fp).startswith(str(base)) or not fp.is_file():
        return 404, b"not found", "text/plain"
    ctype = "application/octet-stream"
    if fp.suffix == ".css":
        ctype = "text/css; charset=utf-8"
    elif fp.suffix == ".js":
        ctype = "application/javascript; charset=utf-8"
    return 200, fp.read_bytes(), ctype


def _login_required(req):
    try:
        return require_login(req), None
    except PermissionError:
        return None, json_bytes({"error": "未登录", "code": "AUTH_REQUIRED"}, 401) + (None, None, None)


def _write_session(req):
    u = current_user(req)
    if not u:
        return None, json_bytes({"error": "未登录", "code": "AUTH_REQUIRED"}, 401) + (None, None, None)
    if u.get("role") != "dispatcher":
        return None, json_bytes({"error": "只读账号不可写", "code": "FORBIDDEN_ROLE"}, 403) + (None, None, None)
    return u, None


def _domain_error(e: Exception):
    """冲正域错误 -> 同码信封；普通 ValueError -> 400。返回 handle 的 6 元组。"""
    if isinstance(e, age_corr.CorrectionError):
        return json_bytes(e.envelope(), e.http_status) + (None, None, None)
    if isinstance(e, ValueError):
        return json_bytes({"error": str(e), "code": getattr(e, "code", age_corr.CODE_BAD_REQUEST)}, 400) + (None, None, None)
    raise e


def handle(method: str, path: str, body: dict | None, cookies: dict, headers: dict, path_params: dict | None = None):
    """Return (status, body_bytes, content_type, set_cookie|None, del_cookie|None, redirect|None)."""
    class R:
        pass
    req = R()
    req.cookies = cookies or {}
    req.headers = headers or {}
    req.json_body = body or {}
    req.query = {}
    if "?" in path:
        path, qs = path.split("?", 1)
        for part in qs.split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                req.query[k] = v

    path_params = path_params or {}

    def _user():
        return current_user(req)

    if method == "GET" and path == "/login":
        st, b, ct = html_bytes("login.html")
        return st, b, ct, None, None, None
    if method == "GET" and path in ("/", ""):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        # first page
        from services import FIRST_PAGE
        st, b, ct = html_bytes(f"{FIRST_PAGE}.html")
        return st, b, ct, None, None, None
    if method == "GET" and path.endswith(".html"):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        st, b, ct = html_bytes(path.lstrip("/"))
        return st, b, ct, None, None, None
    if method == "GET" and path.startswith("/static/"):
        st, b, ct = static_bytes(path[len("/static/"):])
        return st, b, ct, None, None, None

    if method == "POST" and path == "/api/login":
        token = login(str((body or {}).get("username") or ""), str((body or {}).get("password") or ""))
        if not token:
            return json_bytes({"error": "用户名或密码错误"}, 401) + (None, None, None)
        st, b, ct = json_bytes({"ok": True, "user": user_of(token), "token": token})
        return st, b, ct, (COOKIE, token), None, None
    if method == "POST" and path == "/api/logout":
        st, b, ct = json_bytes({"ok": True})
        return st, b, ct, None, COOKIE, None
    if method == "GET" and path == "/api/me":
        try:
            u = require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes({"user": u}) + (None, None, None)
    if method == "GET" and path == "/api/policy":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(policy_bundle()) + (None, None, None)

    gate = import_module(f"services.{GATE_MOD}")
    if method == "GET" and path.startswith("/api/gate/snapshot"):
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.snapshot(req.query.get("ref") or req.query.get("batch_no") or "")) + (None, None, None)
    if method == "GET" and path == "/api/gate/triage":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.triage()) + (None, None, None)
    if method == "GET" and path == "/api/gate/board":
        try:
            require_login(req)
        except PermissionError:
            return json_bytes({"error": "未登录"}, 401) + (None, None, None)
        return json_bytes(gate.board()) + (None, None, None)

    # ===== conccure-07 · 龄期冲正：甲路径正式 / 乙路径影子双轨 / 升正 / 四表面 / 对账 =====
    if method == "POST" and path == "/api/ages/corrections":
        u, err = _write_session(req)
        if err:
            return err
        try:
            data = age_corr.post_formal_correction(body or {}, u["username"])
        except (age_corr.CorrectionError, ValueError) as e:
            return _domain_error(e)
        return json_bytes(data) + (None, None, None)

    if method == "POST" and path == "/api/ages/shadow-corrections":
        u, err = _write_session(req)
        if err:
            return err
        try:
            data = age_corr.request_shadow(body or {}, u["username"])
        except (age_corr.CorrectionError, ValueError) as e:
            return _domain_error(e)
        return json_bytes(data) + (None, None, None)

    if method == "POST" and path.startswith("/api/ages/shadow-corrections/") and path.endswith("/promote"):
        u, err = _write_session(req)
        if err:
            return err
        parts = path.strip("/").split("/")
        shadow_no = parts[3] if len(parts) >= 5 else ""
        try:
            data = age_corr.promote_shadow(shadow_no, u["username"])
        except (age_corr.CorrectionError, ValueError) as e:
            return _domain_error(e)
        return json_bytes(data) + (None, None, None)

    if method == "GET" and path == "/api/ages/corrections/reconcile":
        _u, err = _login_required(req)
        if err:
            return err
        return json_bytes(age_corr.reconcile()) + (None, None, None)

    if method == "GET" and path == "/api/ages/corrections":
        _u, err = _login_required(req)
        if err:
            return err
        age_no = req.query.get("age_no") or None
        return json_bytes({"items": age_corr.list_vouchers(age_no)}) + (None, None, None)

    if method == "GET" and path.startswith("/api/ages/corrections/"):
        _u, err = _login_required(req)
        if err:
            return err
        vno = path.strip("/").split("/")[3]
        try:
            appx = age_corr.get_voucher_appendix(vno)
        except (age_corr.CorrectionError, ValueError) as e:
            return _domain_error(e)
        return json_bytes({"item": appx["voucher"], "voucher": appx["voucher"],
                           "edge": appx["edge"], "archive": appx["archive"]}) + (None, None, None)

    if method == "GET" and path == "/api/ages/day-edges":
        _u, err = _login_required(req)
        if err:
            return err
        age_no = req.query.get("age_no") or ""
        if age_no:
            try:
                age_corr.guard_age(age_no)
            except age_corr.CorrectionError as e:
                return _domain_error(e)
        return json_bytes({"items": age_corr.list_day_edges(age_no or None)}) + (None, None, None)

    if method == "GET" and path.startswith("/api/ages/detail/"):
        _u, err = _login_required(req)
        if err:
            return err
        try:
            item_id = int(path.strip("/").split("/")[3])
        except (IndexError, ValueError):
            return json_bytes({"error": "bad id", "code": "BAD_ID"}, 400) + (None, None, None)
        ages_mod = import_module("services.ages_svc")
        try:
            item = ages_mod.get_detail(item_id)
        except age_corr.CorrectionError as e:
            return _domain_error(e)
        if not item:
            return json_bytes({"error": "记录不存在", "code": "NOT_FOUND"}, 404) + (None, None, None)
        return json_bytes({"item": item}) + (None, None, None)

    if method == "GET" and path == "/api/ages/shadow-corrections":
        _u, err = _login_required(req)
        if err:
            return err
        age_no = req.query.get("age_no") or None
        return json_bytes({"items": age_corr.list_shadows(age_no)}) + (None, None, None)

    # ===== 报告签发门闩：correction_read 与 sign =====
    if method == "GET" and path == "/api/reports/correction-read":
        _u, err = _login_required(req)
        if err:
            return err
        reports_mod = import_module("services.reports_svc")
        age_no = req.query.get("age_no") or ""
        return json_bytes(reports_mod.correction_read(age_no)) + (None, None, None)

    if method == "POST" and path.startswith("/api/reports/") and path.endswith("/sign"):
        u, err = _write_session(req)
        if err:
            return err
        try:
            report_id = int(path.strip("/").split("/")[2])
        except (IndexError, ValueError):
            return json_bytes({"error": "bad id", "code": "BAD_ID"}, 400) + (None, None, None)
        reports_mod = import_module("services.reports_svc")
        try:
            item = reports_mod.sign_report(report_id, u["username"])
        except (age_corr.CorrectionError, ValueError) as e:
            return _domain_error(e)
        return json_bytes({"item": item}) + (None, None, None)

    from services import API_MAP
    for slug, modname in API_MAP.items():
        base = f"/api/{slug}"
        if path == base and method == "GET":
            try:
                require_login(req)
            except PermissionError:
                return json_bytes({"error": "未登录"}, 401) + (None, None, None)
            svc = import_module(f"services.{modname}")
            return json_bytes({"items": svc.list_items()}) + (None, None, None)
        if path == base + "/summary" and method == "GET":
            try:
                require_login(req)
            except PermissionError:
                return json_bytes({"error": "未登录"}, 401) + (None, None, None)
            svc = import_module(f"services.{modname}")
            return json_bytes(svc.summarize()) + (None, None, None)
        if path == base and method == "POST":
            try:
                u = require_write(req)
            except PermissionError as e:
                return json_bytes({"error": str(e)}, 403) + (None, None, None)
            svc = import_module(f"services.{modname}")
            try:
                item = svc.create_item(body or {}, u["username"])
            except age_corr.CorrectionError as e:
                return _domain_error(e)
            except ValueError as e:
                return json_bytes({"error": str(e)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)
        if path.startswith(base + "/") and path.endswith("/status") and method == "POST":
            try:
                u = require_write(req)
            except PermissionError as e:
                return json_bytes({"error": str(e)}, 403) + (None, None, None)
            parts = path.strip("/").split("/")
            # api/{slug}/{id}/status
            try:
                item_id = int(parts[2])
            except Exception:
                return json_bytes({"error": "bad id"}, 400) + (None, None, None)
            svc = import_module(f"services.{modname}")
            try:
                item = svc.update_status(item_id, str((body or {}).get("status") or ""), u["username"])
            except age_corr.CorrectionError as e:
                return _domain_error(e)
            except ValueError as e:
                return json_bytes({"error": str(e)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)

    return 404, b"not found", "text/plain", None, None, None
