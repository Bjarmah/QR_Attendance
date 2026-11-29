"""SQLite helpers and schema (design doc section 6)."""
import sqlite3
from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    index_no        TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    pin_hash        TEXT,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until    REAL NOT NULL DEFAULT 0,
    registered_at   REAL
);

-- One row per student: the phone currently logged in as that student.
CREATE TABLE IF NOT EXISTS logins (
    token_hash TEXT PRIMARY KEY,
    index_no   TEXT NOT NULL UNIQUE REFERENCES students(index_no) ON DELETE CASCADE,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS login_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    index_no TEXT NOT NULL,
    at       REAL NOT NULL,
    kind     TEXT NOT NULL,
    ip       TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    id            TEXT PRIMARY KEY,
    course        TEXT NOT NULL,
    started_at    REAL NOT NULL,
    window_ends_at REAL NOT NULL,
    venue_lat     REAL NOT NULL,
    venue_lon     REAL NOT NULL,
    radius_m      REAL NOT NULL,
    secret        TEXT NOT NULL,
    closed        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS signins (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    index_no     TEXT NOT NULL REFERENCES students(index_no) ON DELETE CASCADE,
    status       TEXT NOT NULL CHECK (status IN ('present','pending','rejected','absent')),
    reason       TEXT NOT NULL DEFAULT '',
    distance_m   REAL,
    accuracy_m   REAL,
    device_id    TEXT NOT NULL DEFAULT '',
    fingerprint  TEXT NOT NULL DEFAULT '',
    ip           TEXT NOT NULL DEFAULT '',
    signed_at    REAL NOT NULL,
    flag_score   INTEGER NOT NULL DEFAULT 0,
    flag_reasons TEXT NOT NULL DEFAULT '',
    UNIQUE (session_id, index_no)
);
CREATE INDEX IF NOT EXISTS idx_signins_session ON signins(session_id);
CREATE INDEX IF NOT EXISTS idx_signins_fp ON signins(fingerprint);
CREATE INDEX IF NOT EXISTS idx_signins_dev ON signins(device_id);

CREATE TABLE IF NOT EXISTS spotchecks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    index_no   TEXT NOT NULL REFERENCES students(index_no) ON DELETE CASCADE,
    result     TEXT CHECK (result IN ('present','absent')),
    checked_at REAL,
    UNIQUE (session_id, index_no)
);

CREATE TABLE IF NOT EXISTS throttle_events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    bucket TEXT NOT NULL,
    at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_throttle_bucket ON throttle_events(bucket, at);
"""


def get_db():
    if "db" not in g:
        conn = sqlite3.connect(current_app.config["DATABASE"], timeout=15,
                               isolation_level=None)  # we manage transactions
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        g.db = conn
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    get_db().executescript(SCHEMA)
