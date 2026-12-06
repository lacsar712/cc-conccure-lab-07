# -*- coding: utf-8 -*-
from __future__ import annotations
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(os.environ.get("CONCCURE_DATA") or "/data")
DB_PATH = DATA / "conccure.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cast_batch(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cast_no TEXT NOT NULL,
  mix TEXT NOT NULL,
  cubes REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS demold_mark(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  demold_no TEXT NOT NULL,
  cast_no TEXT NOT NULL,
  mark_code TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS std_pool(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pool_no TEXT NOT NULL,
  demold_no TEXT NOT NULL,
  pool_c REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS field_cure(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  field_no TEXT NOT NULL,
  pool_no TEXT NOT NULL,
  site_c REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS break_test(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  break_no TEXT NOT NULL,
  field_no TEXT NOT NULL,
  kn REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS strength_grade(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  grade_no TEXT NOT NULL,
  break_no TEXT NOT NULL,
  mpa REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS age_ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  age_no TEXT NOT NULL,
  grade_no TEXT NOT NULL,
  days REAL NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS report_issue(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  report_no TEXT NOT NULL,
  age_no TEXT NOT NULL,
  doc_code TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password TEXT NOT NULL,
  role TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT, row_id INTEGER, action TEXT, detail TEXT, actor TEXT, created_at TEXT
);
-- ===== conccure-07 · 龄期冲正三账 =====
-- 原日边（原日明细）：龄期键的原始日边记载；冲正第三腿必须回写本表并挂上凭证号
CREATE TABLE IF NOT EXISTS age_day_edge(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  edge_no TEXT NOT NULL UNIQUE,
  age_no TEXT NOT NULL,
  age_ledger_id INTEGER,
  seq INTEGER NOT NULL DEFAULT 1,
  days REAL NOT NULL,
  current_days REAL NOT NULL,
  correction_no TEXT,
  status TEXT NOT NULL DEFAULT '原边',
  note TEXT,
  actor TEXT,
  created_at TEXT,
  updated_at TEXT
);
-- 冲正凭证（正式）：甲路径三腿同事务的凭证腿；乙路径升正后也落本表
CREATE TABLE IF NOT EXISTS age_correction_voucher(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  voucher_no TEXT NOT NULL UNIQUE,
  age_no TEXT NOT NULL,
  age_ledger_id INTEGER,
  old_days REAL NOT NULL,
  new_days REAL NOT NULL,
  reason TEXT NOT NULL,
  path TEXT NOT NULL DEFAULT 'ALPHA',
  status TEXT NOT NULL DEFAULT '正式',
  expect_days REAL,
  shadow_no TEXT,
  actor TEXT,
  created_at TEXT
);
-- 旁路账册 · 影子冲正票（票轨）：乙路径意图先双写进旁路，正式账零改
CREATE TABLE IF NOT EXISTS age_shadow_correction(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  shadow_no TEXT NOT NULL UNIQUE,
  track_no TEXT NOT NULL UNIQUE,
  age_no TEXT NOT NULL,
  age_ledger_id INTEGER,
  old_days REAL NOT NULL,
  new_days REAL NOT NULL,
  reason TEXT,
  actor TEXT,
  status TEXT NOT NULL DEFAULT '影子待升正',
  formal_voucher_no TEXT,
  created_at TEXT,
  promoted_at TEXT
);
-- 旁路账册 · 双写第二轨（账轨）：与票轨同内容双写，跨表对账
CREATE TABLE IF NOT EXISTS age_shadow_track(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  track_no TEXT NOT NULL UNIQUE,
  shadow_no TEXT NOT NULL,
  rail TEXT NOT NULL DEFAULT '账轨',
  age_no TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT '影子待升正',
  actor TEXT,
  created_at TEXT
);
-- 虚高现行只读归档：冲正/升正时被替换掉的旧现行行原样沉档，只可读
CREATE TABLE IF NOT EXISTS age_current_archive(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  archive_no TEXT NOT NULL UNIQUE,
  age_no TEXT NOT NULL,
  age_ledger_id INTEGER,
  days REAL NOT NULL,
  row_json TEXT NOT NULL,
  correction_no TEXT,
  reason TEXT,
  actor TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_age_edge_age ON age_day_edge(age_no);
CREATE INDEX IF NOT EXISTS idx_age_edge_corr ON age_day_edge(correction_no);
CREATE INDEX IF NOT EXISTS idx_age_voucher_age ON age_correction_voucher(age_no);
CREATE INDEX IF NOT EXISTS idx_age_shadow_age ON age_shadow_correction(age_no);
CREATE INDEX IF NOT EXISTS idx_age_track_shadow ON age_shadow_track(shadow_no);
CREATE INDEX IF NOT EXISTS idx_age_archive_age ON age_current_archive(age_no);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_db() -> None:
    # 全部 DDL 放进同一个事务一次提交：SQLite 的 DDL 可事务化；
    # 若用 executescript，它会先 COMMIT 且脚本内每条 DDL 各自 autocommit，
    # 在 fsync 较慢的挂载环境下建表会被放大成数十次磁盘等待。
    conn = connect()
    try:
        statements = [s.strip() for s in SCHEMA.split(";") if s.strip()]
        conn.execute("BEGIN")
        for stmt in statements:
            conn.execute(stmt)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def audit(table: str, row_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log(table_name, row_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (table, row_id, action, detail, actor, now_iso()),
        )
        conn.commit()
