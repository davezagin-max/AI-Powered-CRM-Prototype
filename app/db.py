"""SQLite storage (stands in for the Cloud SQL / PostgreSQL store on the architecture slide)."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

# Vercel's filesystem is read-only except /tmp, and /tmp is per-instance and ephemeral (fine for a demo that re-seeds itself).
_default = "/tmp/landen.db" if os.environ.get("VERCEL") else Path(__file__).resolve().parent.parent / "data" / "landen.db"
DB_PATH = Path(os.environ.get("LANDEN_DB", _default))

SCHEMA = """
CREATE TABLE IF NOT EXISTS ventures(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, domain TEXT, cohort TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS submissions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, venture_id TEXT NOT NULL, period TEXT NOT NULL, period_order INTEGER,
  submitted_at TEXT, contact_name TEXT, contact_email TEXT,
  answers TEXT, redacted TEXT, token_map TEXT,
  status TEXT,            -- needs_review | auto_approved | approved
  route_reason TEXT, record_flags TEXT, link_confirmed INTEGER DEFAULT 1,
  extractor TEXT, is_seed INTEGER DEFAULT 0, gold TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS fields(
  id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER NOT NULL, key TEXT NOT NULL,
  value TEXT, confidence REAL, source TEXT, question_id TEXT, note TEXT, flags TEXT,
  flagged INTEGER, state TEXT,   -- pending | confirmed | edited | ok
  final_value TEXT, reviewed_by TEXT, reviewed_at TEXT);
CREATE TABLE IF NOT EXISTS crm_records(
  id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER UNIQUE, venture_id TEXT, period TEXT,
  period_order INTEGER, vals TEXT, posted_by TEXT, posted_at TEXT);
CREATE TABLE IF NOT EXISTS corrections(
  id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER, field_key TEXT, kind TEXT,
  original_text TEXT, landen_value TEXT, fixed_value TEXT, note TEXT, reviewer TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audits(
  id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER, correct INTEGER, auditor TEXT,
  field_errors TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, action TEXT, submission_id INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

DEFAULT_SETTINGS = {"threshold": 0.85, "mode": "live", "manual_minutes": 30, "review_minutes": 15,
                    "audit_minutes": 2, "reviewer": "Program manager"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, json.dumps(v)))


def reset():
    DB_PATH.unlink(missing_ok=True)
    init()


def rows(sql, args=()):
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql, args=()):
    r = rows(sql, args)
    return r[0] if r else None


def run(sql, args=()):
    with conn() as c:
        return c.execute(sql, args).lastrowid


def get_settings() -> dict:
    return {r["key"]: json.loads(r["value"]) for r in rows("SELECT * FROM settings")}


def set_setting(key, value):
    run("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)))


def log(actor, action, submission_id=None, detail=""):
    run("INSERT INTO events(ts,actor,action,submission_id,detail) VALUES(?,?,?,?,?)",
        (now(), actor, action, submission_id, detail))
