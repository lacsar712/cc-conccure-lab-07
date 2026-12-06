# -*- coding: utf-8 -*-
"""pytest 引导：把 backend/ 与 tests/ 放到 sys.path，并提供共用 cc_db 夹具。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 必须在任何测试模块 import db 之前兜底：db.DATA/DB_PATH 在导入时即按
# CONCCURE_DATA 绑定。本地以普通 uid 运行时 /data 不可写，故落到 /tmp；
# 评分容器的 Docker ENV 已显式设置 CONCCURE_DATA=/data，setdefault 不会覆盖。
os.environ.setdefault("CONCCURE_DATA", "/tmp/conccure-pytest-data")

import pytest

BACKEND = Path(__file__).resolve().parent.parent / "backend"
TESTS_DIR = Path(__file__).resolve().parent
for p in (str(BACKEND), str(TESTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


@pytest.fixture()
def cc_db(tmp_path, monkeypatch):
    """把数据库重定向到临时目录并建好全部表与基础用户（用例间完全隔离）。"""
    import db

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "conccure.sqlite3"
    monkeypatch.setenv("CONCCURE_DATA", str(data_dir))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "DB_PATH", db_path)
    db.ensure_db()
    from auth import ensure_users

    ensure_users()
    return db_path
