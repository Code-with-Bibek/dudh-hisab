"""SQLite store. All queries are parameterised. No string built SQL
with user input anywhere in this file.

BS dates: v2 auto-fills BS from AD using the verified 2083 lookup
table in dudh_hisab/bs.py (never a formula), and the operator can
still correct it. AD is the canonical date for sorting and billing;
BS is display only. Dates outside 2083 keep operator-entered text.
"""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  salt TEXT NOT NULL, password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','collector')),
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS centres (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, location TEXT, phone TEXT
);
CREATE TABLE IF NOT EXISTS farmers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL REFERENCES centres(id),
  code TEXT NOT NULL, name TEXT NOT NULL, phone TEXT,
  milk_type TEXT NOT NULL CHECK (milk_type IN ('cow','buffalo')),
  active INTEGER NOT NULL DEFAULT 1,
  UNIQUE (centre_id, code)
);
CREATE TABLE IF NOT EXISTS rate_charts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL REFERENCES centres(id),
  milk_type TEXT NOT NULL, method TEXT NOT NULL,
  fat_rate REAL NOT NULL DEFAULT 0, snf_rate REAL NOT NULL DEFAULT 0,
  fixed_rate REAL NOT NULL DEFAULT 0, incentive_per_litre REAL NOT NULL DEFAULT 0,
  effective_from TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL, farmer_id INTEGER NOT NULL REFERENCES farmers(id),
  date_ad TEXT NOT NULL, date_bs TEXT, shift TEXT NOT NULL CHECK (shift IN ('morning','evening')),
  milk_type TEXT NOT NULL, litres REAL NOT NULL,
  fat REAL, snf REAL, clr REAL,
  rate_per_litre REAL NOT NULL, amount REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','reversed')),
  reversal_of INTEGER, created_by TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS deductions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  farmer_id INTEGER NOT NULL REFERENCES farmers(id),
  date_ad TEXT NOT NULL, date_bs TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('feed','advance','loan','other')),
  amount REAL NOT NULL CHECK (amount > 0), note TEXT
);
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  farmer_id INTEGER NOT NULL REFERENCES farmers(id),
  date_ad TEXT NOT NULL, date_bs TEXT,
  amount REAL NOT NULL CHECK (amount > 0),
  method TEXT NOT NULL CHECK (method IN ('cash','bank','esewa','khalti','other')),
  ref TEXT
);
CREATE TABLE IF NOT EXISTS dispatches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL, buyer_name TEXT NOT NULL,
  date_ad TEXT NOT NULL, date_bs TEXT,
  litres REAL NOT NULL CHECK (litres > 0),
  rate_per_litre REAL NOT NULL, amount REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS buyer_payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  buyer_name TEXT NOT NULL, date_ad TEXT NOT NULL, date_bs TEXT,
  amount REAL NOT NULL CHECK (amount > 0),
  method TEXT NOT NULL, ref TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT, action TEXT NOT NULL, detail TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS expenses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL REFERENCES centres(id),
  date_ad TEXT NOT NULL, date_bs TEXT,
  kind TEXT NOT NULL, amount REAL NOT NULL CHECK (amount > 0),
  note TEXT, created_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_collections_farmer_date
  ON collections (farmer_id, date_ad, shift);
CREATE INDEX IF NOT EXISTS idx_collections_centre_date
  ON collections (centre_id, date_ad);
"""


SCHEMA_VERSION = 2

def connect(path):
    conn = sqlite3.connect(path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db(path):
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        migrate(conn)
        conn.commit()
    finally:
        conn.close()


def migrate(conn):
    """Upgrade a v1 database to v2 in place. Safe to run repeatedly.

    v2 changes: meta table with schema_version=2, expenses table,
    centre_id on buyer_payments (v1 had none, so dues leaked across
    centres), and corrected BS dates (v1 seed was off by one day:
    2026-11-25 AD is 2083-08-09, not 2083-08-10). BS is recomputed
    from AD with the verified 2083 table only where the stored BS
    disagrees by exactly the known v1 offset or is invalid; rows
    outside 2083 are left alone.
    """
    from .bs import ad_to_bs
    cols = [r[1] for r in conn.execute("PRAGMA table_info(buyer_payments)")]
    if "centre_id" not in cols:
        conn.execute("ALTER TABLE buyer_payments ADD COLUMN centre_id INTEGER NOT NULL DEFAULT 1")
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                 (str(SCHEMA_VERSION),))
    conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
    for table in ("collections", "deductions", "payments", "dispatches", "buyer_payments"):
        try:
            rows = conn.execute("SELECT id, date_ad, date_bs FROM %s" % table).fetchall()
        except Exception:
            continue
        for row in rows:
            correct = ad_to_bs(row["date_ad"])
            if correct and row["date_bs"] != correct:
                # Only fix rows that look like the v1 off-by-one seed
                # (stored BS one day after the correct one) or are blank.
                stored = row["date_bs"] or ""
                if stored == "" or _bs_plus_one(correct) == stored:
                    conn.execute("UPDATE %s SET date_bs=? WHERE id=?" % table,
                                 (correct, row["id"]))
    conn.execute("DELETE FROM sessions WHERE expires_at < strftime('%s','now')")


def _bs_plus_one(bs):
    from datetime import timedelta
    from .bs import ad_to_bs, bs_to_ad
    ad = bs_to_ad(bs)
    if ad is None:
        return None
    return ad_to_bs(ad + timedelta(days=1))


def audit(conn, username, action, detail=""):
    conn.execute(
        "INSERT INTO audit (username, action, detail) VALUES (?,?,?)",
        (username, action, detail),
    )
