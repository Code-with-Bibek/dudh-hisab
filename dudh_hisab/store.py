"""SQLite store. All queries are parameterised. No string built SQL
with user input anywhere in this file.

BS dates: v2 auto-fills BS from AD using the verified 2083 lookup
table in dudh_hisab/bs.py (never a formula), and the operator can
still correct it. AD is the canonical date for sorting and billing;
BS is display only. Dates outside 2083 keep operator-entered text.

v3 money: every money column is INTEGER paisa (1 NPR = 100 paisa).
See dudh_hisab/money.py. A v2 database is migrated in place by
migrate(): each money column is converted with
CAST(ROUND(amount * 100) AS INTEGER), verified by tests/test_v3.py
against a real v2 seed database, so no paisa is gained or lost.
v3 also adds: payments.status/reversal_of (payment reversals),
users.centre_id (a non-admin user can only see their own centre),
and indexes on the farmer ledger tables.
"""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  salt TEXT NOT NULL, password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','collector')),
  centre_id INTEGER NOT NULL DEFAULT 1 REFERENCES centres(id),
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
  fat_rate INTEGER NOT NULL DEFAULT 0, snf_rate INTEGER NOT NULL DEFAULT 0,
  fixed_rate INTEGER NOT NULL DEFAULT 0, incentive_per_litre INTEGER NOT NULL DEFAULT 0,
  effective_from TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL, farmer_id INTEGER NOT NULL REFERENCES farmers(id),
  date_ad TEXT NOT NULL, date_bs TEXT, shift TEXT NOT NULL CHECK (shift IN ('morning','evening')),
  milk_type TEXT NOT NULL, litres REAL NOT NULL,
  fat REAL, snf REAL, clr REAL,
  rate_per_litre INTEGER NOT NULL, amount INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','reversed')),
  reversal_of INTEGER, created_by TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS deductions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  farmer_id INTEGER NOT NULL REFERENCES farmers(id),
  date_ad TEXT NOT NULL, date_bs TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('feed','advance','loan','other')),
  amount INTEGER NOT NULL CHECK (amount > 0), note TEXT
);
CREATE TABLE IF NOT EXISTS payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  farmer_id INTEGER NOT NULL REFERENCES farmers(id),
  date_ad TEXT NOT NULL, date_bs TEXT,
  amount INTEGER NOT NULL,
  method TEXT NOT NULL CHECK (method IN ('cash','bank','esewa','khalti','other')),
  ref TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','reversed')),
  reversal_of INTEGER
);
CREATE TABLE IF NOT EXISTS dispatches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL, buyer_name TEXT NOT NULL,
  date_ad TEXT NOT NULL, date_bs TEXT,
  litres REAL NOT NULL CHECK (litres > 0),
  rate_per_litre INTEGER NOT NULL, amount INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS buyer_payments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  centre_id INTEGER NOT NULL DEFAULT 1,
  buyer_name TEXT NOT NULL, date_ad TEXT NOT NULL, date_bs TEXT,
  amount INTEGER NOT NULL CHECK (amount > 0),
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
  kind TEXT NOT NULL, amount INTEGER NOT NULL CHECK (amount > 0),
  note TEXT, created_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_collections_farmer_date
  ON collections (farmer_id, date_ad, shift);
CREATE INDEX IF NOT EXISTS idx_collections_centre_date
  ON collections (centre_id, date_ad);
CREATE INDEX IF NOT EXISTS idx_deductions_farmer_date
  ON deductions (farmer_id, date_ad);
CREATE INDEX IF NOT EXISTS idx_payments_farmer_date
  ON payments (farmer_id, date_ad);
CREATE INDEX IF NOT EXISTS idx_buyer_payments_buyer
  ON buyer_payments (buyer_name);
CREATE INDEX IF NOT EXISTS idx_expenses_centre_date
  ON expenses (centre_id, date_ad);
"""


SCHEMA_VERSION = 3

# Tables whose money columns move from REAL (NPR) in v2 to INTEGER
# (paisa) in v3, and the columns to convert. rate_charts carries rates,
# the rest carry amounts. payments also loses its CHECK (amount > 0)
# in v3, because a reversal payment is a legitimate negative row.
_MONEY_COLUMNS = {
    "rate_charts": ("fat_rate", "snf_rate", "fixed_rate", "incentive_per_litre"),
    "collections": ("rate_per_litre", "amount"),
    "deductions": ("amount",),
    "payments": ("amount",),
    "dispatches": ("rate_per_litre", "amount"),
    "buyer_payments": ("amount",),
    "expenses": ("amount",),
}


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


def _columns(conn, table):
    return {r[1]: r[2] for r in conn.execute("PRAGMA table_info(%s)" % table)}


def _rebuild_money_table(conn, table):
    """Rebuild one table from the v3 SCHEMA, converting REAL money to paisa.

    Standard SQLite migration dance, with foreign keys off while the
    table is swapped: rename the old table, create the v3 table, copy
    rows back (money columns via CAST(ROUND(x * 100) AS INTEGER), all
    other columns verbatim), drop the old table. New v3-only columns
    (payments.status, payments.reversal_of) take their defaults.
    """
    cols = _columns(conn, table)
    money = _MONEY_COLUMNS[table]
    if all(cols.get(c, "").upper() == "INTEGER" for c in money):
        return False  # already v3
    # Extract this table's CREATE statement from the v3 SCHEMA.
    create = None
    for stmt in SCHEMA.split(";"):
        stripped = stmt.strip()
        if stripped.upper().startswith("CREATE TABLE IF NOT EXISTS %s " % table.upper()):
            create = stripped
            break
    if create is None:
        raise RuntimeError("v3 schema has no CREATE for %s" % table)
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("ALTER TABLE %s RENAME TO %s_v2bak" % (table, table))
        conn.execute(create)
        old_cols = [r[1] for r in conn.execute("PRAGMA table_info(%s_v2bak)" % table)]
        new_cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)]
        select_parts = []
        insert_cols = []
        for col in new_cols:
            if col in old_cols:
                insert_cols.append(col)
                if col in money:
                    select_parts.append("CAST(ROUND(%s * 100) AS INTEGER)" % col)
                else:
                    select_parts.append(col)
        conn.execute(
            "INSERT INTO %s (%s) SELECT %s FROM %s_v2bak"
            % (table, ",".join(insert_cols), ",".join(select_parts), table))
        conn.execute("DROP TABLE %s_v2bak" % table)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    return True


def migrate(conn):
    """Upgrade a v1 or v2 database to v3 in place. Safe to run repeatedly.

    v2 changes (kept): meta table with schema_version, expenses table,
    centre_id on buyer_payments (v1 had none, so dues leaked across
    centres), and corrected BS dates (v1 seed was off by one day:
    2026-11-25 AD is 2083-08-09, not 2083-08-10). BS is recomputed
    from AD with the verified 2083 table only where the stored BS
    disagrees by exactly the known v1 offset or is invalid; rows
    outside 2083 are left alone.

    v3 changes: every money column becomes INTEGER paisa (see
    _rebuild_money_table), payments gains status/reversal_of so a
    wrong payment can be reversed like a collection, users gains
    centre_id so a collector only sees their own centre, and the
    farmer ledger tables gain indexes. A v3 database migrates to
    nothing: every step checks the current shape first.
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
    # v3: users.centre_id (fresh v3 databases already have it).
    user_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)")]
    if "centre_id" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN centre_id INTEGER NOT NULL DEFAULT 1")
    # v3: payments.status / reversal_of (fresh v3 databases have them).
    pay_cols = [r[1] for r in conn.execute("PRAGMA table_info(payments)")]
    if "status" not in pay_cols:
        conn.execute("ALTER TABLE payments ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
    if "reversal_of" not in pay_cols:
        conn.execute("ALTER TABLE payments ADD COLUMN reversal_of INTEGER")
    # v3: money columns to integer paisa, one table at a time.
    for table in _MONEY_COLUMNS:
        try:
            _rebuild_money_table(conn, table)
        except Exception:
            # A table missing entirely (e.g. a partial v1 database) is
            # created by init_db's SCHEMA run; anything else is real.
            if conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?",
                    (table,)).fetchone()[0]:
                raise
    # v3: indexes (fresh databases already have them; IF NOT EXISTS).
    conn.execute("CREATE INDEX IF NOT EXISTS idx_deductions_farmer_date ON deductions (farmer_id, date_ad)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_farmer_date ON payments (farmer_id, date_ad)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_buyer_payments_buyer ON buyer_payments (buyer_name)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_centre_date ON expenses (centre_id, date_ad)")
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
