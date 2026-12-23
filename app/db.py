"""SQLite storage. One process, one connection, WAL mode."""
import json
import sqlite3
from pathlib import Path

from . import config
from .dates import iso, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS ndrs (
  awb TEXT, attempt_no INTEGER, ndr_id TEXT, brand TEXT, reason_code TEXT, courier_remark TEXT,
  attempted_at TEXT, cod_amount INTEGER, customer_name TEXT, phone TEXT, preferred_language TEXT,
  line1 TEXT, city TEXT, pincode TEXT, item TEXT, first_seen_at TEXT,
  PRIMARY KEY (awb, attempt_no));
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY, token TEXT UNIQUE, awb TEXT, attempt_no INTEGER,
  channel TEXT,                       -- live | sim (scripted demo customer) | eval (test hooks)
  status TEXT,                        -- active | needs_human | resolved | closed
  mode TEXT DEFAULT 'bot',            -- bot | human (an ops agent has taken over)
  outcome TEXT,                       -- reattempt | rto | opted_out | closed_abusive
  actions TEXT DEFAULT '[]',          -- every TMS write that succeeded, in order
  handoff_reason TEXT, taken_over_by TEXT, lang TEXT,
  awaiting TEXT DEFAULT 'start',      -- start | slot | address | confirm
  draft TEXT DEFAULT '{}', confused INTEGER DEFAULT 0,
  created_at TEXT, last_customer_at TEXT, last_outbound_at TEXT, reminder_at TEXT, resolved_at TEXT,
  handoffs INTEGER DEFAULT 0, updated_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_conversation_per_ndr
  ON conversations (awb, attempt_no) WHERE channel != 'eval';
CREATE INDEX IF NOT EXISTS conversations_status ON conversations (status, updated_at);
CREATE INDEX IF NOT EXISTS conversations_recent ON conversations (updated_at DESC);
CREATE TABLE IF NOT EXISTS calls (
  id INTEGER PRIMARY KEY, conversation_id TEXT, status TEXT, -- ringing | answered | missed | ended
  started_at TEXT, ended_at TEXT);
CREATE INDEX IF NOT EXISTS calls_conv ON calls (conversation_id, id);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, conversation_id TEXT, sender TEXT, text TEXT, at TEXT,
  hide TEXT); -- address text quoted in the message, or * for "never send this to a third party"
CREATE INDEX IF NOT EXISTS messages_conv ON messages (conversation_id, id);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, awb TEXT, conversation_id TEXT, type TEXT, detail TEXT, at TEXT);
CREATE INDEX IF NOT EXISTS events_awb ON events (awb, id);
CREATE TABLE IF NOT EXISTS tms_writes (
  id INTEGER PRIMARY KEY, awb TEXT, conversation_id TEXT, action TEXT, payload TEXT, revision INTEGER,
  idempotency_key TEXT UNIQUE, status TEXT, -- pending | done | rejected
  response TEXT, created_at TEXT, done_at TEXT);
CREATE INDEX IF NOT EXISTS tms_writes_awb ON tms_writes (awb, id);
CREATE TABLE IF NOT EXISTS opt_outs (phone TEXT PRIMARY KEY, awb TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS translations (message_id INTEGER, lang TEXT, text TEXT, PRIMARY KEY (message_id, lang));
CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY, conversation_id TEXT, model TEXT, masked_text TEXT, result TEXT,
  input_tokens INTEGER, output_tokens INTEGER, cost_inr REAL, at TEXT);
"""

_conn: sqlite3.Connection | None = None


def connect(path: str | None = None) -> sqlite3.Connection:
    global _conn
    path = path or config.DB_PATH
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.execute("PRAGMA synchronous=NORMAL")
    _conn.executescript(SCHEMA)
    if "hide" not in {r["name"] for r in _conn.execute("PRAGMA table_info(messages)")}:
        _conn.execute("ALTER TABLE messages ADD COLUMN hide TEXT")
    return _conn


def run(sql: str, *args) -> sqlite3.Cursor:
    assert _conn is not None, "db.connect() first"
    return _conn.execute(sql, args)


def one(sql: str, *args) -> dict | None:
    row = run(sql, *args).fetchone()
    return dict(row) if row else None


def rows(sql: str, *args) -> list[dict]:
    return [dict(r) for r in run(sql, *args).fetchall()]


def insert(table: str, **values) -> int:
    marks = ",".join("?" * len(values))
    return run(f"INSERT INTO {table} ({','.join(values)}) VALUES ({marks})", *values.values()).lastrowid


def update_conversation(conv: dict, **values) -> None:
    """Persist changes and keep the in-memory row in step."""
    values["updated_at"] = iso(utcnow())
    conv.update(values)
    stored = [json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in values.values()]
    run(f"UPDATE conversations SET {','.join(k + '=?' for k in values)} WHERE id=?", *stored, conv["id"])


def get_conversation(conv_id: str) -> dict | None:
    conv = one("SELECT * FROM conversations WHERE id=?", conv_id)
    if conv:
        conv["draft"], conv["actions"] = json.loads(conv["draft"]), json.loads(conv["actions"])
    return conv


def get_ndr(conv: dict) -> dict:
    return one("SELECT * FROM ndrs WHERE awb=? AND attempt_no=?", conv["awb"], conv["attempt_no"])


def event(awb: str, conv_id: str | None, type_: str, **detail) -> None:
    """The per-shipment timeline: everything that happened, in order."""
    insert("events", awb=awb, conversation_id=conv_id, type=type_,
           detail=json.dumps(detail, ensure_ascii=False), at=iso(utcnow()))
