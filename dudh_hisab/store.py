"""SQLite store. All queries are parameterised. No string built SQL
with user input anywhere in this file.

BS dates: the operator enters the Bikram Sambat date as printed on
their own calendar (for example 2083-08-15). Dudh Hisab stores it
exactly as entered and never computes a BS date from an AD date,
because a wrong conversion would put the wrong date on a farmer
bill. AD is the canonical date for sorting and billing.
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
CREATE INDEX IF NOT EXISTS idx_collections_farmer_date
  ON collections (farmer_id, date_ad, shift);
CREATE INDEX IF NOT EXISTS idx_collections_centre_date
  ON collections (centre_id, date_ad);
"""


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path):
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def audit(conn, username, action, detail=""):
    conn.execute(
        "INSERT INTO audit (username, action, detail) VALUES (?,?,?)",
        (username, action, detail),
    )
