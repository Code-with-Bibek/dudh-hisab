"""v3 tests: integer-paisa money, v2 to v3 migration, payment reversals,
net buyer ageing, BS autofill, rate-chart validation, centre scoping,
SQL bills equivalence, SQLite backup, Nepali toggle.

Run: python3 -m unittest discover -s tests -v
The v2 suite (tests/test_v2.py, 41 tests) must still pass unchanged
on v3 code: the HTTP API speaks NPR exactly as before.
"""

import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dudh_hisab.billing import (bill_from_totals, buyer_ageing,
                                buyer_dues, cycle_bill, cycle_bill_paisa)
from dudh_hisab.bs import ad_to_bs
from dudh_hisab.money import amount_paisa, from_paisa, to_paisa
from dudh_hisab.rate import (amount_paisa_for, rate_paisa_per_litre,
                             rate_per_litre)
from dudh_hisab.store import SCHEMA_VERSION, connect, init_db

os.environ["DUDH_ADMIN_PASSWORD"] = "AdminPass123"
os.environ["DUDH_COLLECTOR_PASSWORD"] = "CollectPass123"


class TestMoney(unittest.TestCase):
    def test_to_paisa_half_up(self):
        self.assertEqual(to_paisa(65.0), 6500)
        self.assertEqual(to_paisa(10.005), 1001)  # half up, not float error
        self.assertEqual(to_paisa(0.07), 7)
        self.assertEqual(to_paisa(129600), 12960000)
        self.assertEqual(to_paisa(0), 0)

    def test_from_paisa(self):
        self.assertEqual(from_paisa(6500), 65.0)
        self.assertEqual(from_paisa(1001), 10.01)
        self.assertEqual(from_paisa(-800000), -8000.0)

    def test_amount_paisa_exact(self):
        self.assertEqual(amount_paisa(10, 6500), 65000)
        self.assertEqual(amount_paisa(0.1, 655), 66)  # 0.1 L at 6.55 NPR
        self.assertEqual(amount_paisa(12.5, 6500), 81250)


class TestRatePaisa(unittest.TestCase):
    def test_fat_snf_example_is_6500_paisa(self):
        # The documented example: fat 4.0 x 12.00 + snf 8.5 x 2.00 = 65.00
        self.assertEqual(
            rate_paisa_per_litre("FAT_SNF", fat=4.0, snf=8.5,
                                 fat_rate=12.0, snf_rate=2.0), 6500)
        self.assertEqual(
            rate_per_litre("FAT_SNF", fat=4.0, snf=8.5,
                           fat_rate=12.0, snf_rate=2.0), 65.0)

    def test_amount_paisa_for(self):
        self.assertEqual(amount_paisa_for(10, 6500), 65000)
        self.assertEqual(amount_paisa_for(10, 6500) / 100, 650.0)

    def test_zero_chart_rejected(self):
        with self.assertRaises(ValueError):
            rate_paisa_per_litre("FAT_SNF", fat=4.0, snf=8.5,
                                 fat_rate=0.0, snf_rate=0.0)


class TestBillingPaisa(unittest.TestCase):
    def test_no_drift_on_repeating_paisa_amounts(self):
        # 0.1 + 0.2 style drift: 3 x 33.33 must be exactly 99.99.
        cols = [{"date_ad": "2026-11-26", "litres": 1, "amount": 33.33}
                for _ in range(3)]
        bill = cycle_bill(cols, [], [], "2026-11-25", "2026-12-04")
        self.assertEqual(bill["earned"], 99.99)
        # 100 x 0.07 = 7.00 exactly (float 0.07*100 is 7.000000000000001).
        cols = [{"date_ad": "2026-11-26", "litres": 0.1, "amount": 0.07}
                for _ in range(100)]
        bill = cycle_bill(cols, [], [], "2026-11-25", "2026-12-04")
        self.assertEqual(bill["earned"], 7.0)

    def test_paisa_and_npr_paths_agree(self):
        cols_npr = [{"date_ad": "2026-11-26", "litres": 10, "amount": 650.0},
                    {"date_ad": "2026-11-20", "litres": 5, "amount": 325.0}]
        deds_npr = [{"date_ad": "2026-11-26", "amount": 100.0}]
        pays_npr = [{"date_ad": "2026-11-27", "amount": 200.0}]
        cols_p = [{"date_ad": "2026-11-26", "litres": 10, "amount": 65000},
                  {"date_ad": "2026-11-20", "litres": 5, "amount": 32500}]
        deds_p = [{"date_ad": "2026-11-26", "amount": 10000}]
        pays_p = [{"date_ad": "2026-11-27", "amount": 20000}]
        a = cycle_bill(cols_npr, deds_npr, pays_npr, "2026-11-25", "2026-12-04")
        b = cycle_bill_paisa(cols_p, deds_p, pays_p, "2026-11-25", "2026-12-04")
        self.assertEqual(a, b)
        self.assertEqual(a["opening_balance"], 325.0)
        self.assertEqual(a["closing_balance"], 675.0)

    def test_bill_from_totals_matches_cycle_bill(self):
        bill = bill_from_totals(15.0, 97500, 32500, 10000, 20000)
        self.assertEqual(bill["earned"], 975.0)
        self.assertEqual(bill["opening_balance"], 325.0)
        self.assertEqual(bill["closing_balance"], 1000.0)
        self.assertEqual(bill["skipped_rows"], 0)


class TestBuyerAgeing(unittest.TestCase):
    def test_fifo_net_ageing(self):
        # DDC: 10,000 dispatched 65 days ago, 5,000 dispatched 20 days
        # ago; 8,000 paid. FIFO pays the oldest first: 2,000 still
        # owed over 60 days, 5,000 owed 0-30 days. v2 would have
        # reported the gross 15,000 as 10,000 over 60 days + 5,000.
        today = date(2026, 12, 11)
        disp = [
            {"buyer_name": "DDC", "amount": 10000.0,
             "date_ad": (today - timedelta(days=65)).isoformat()},
            {"buyer_name": "DDC", "amount": 5000.0,
             "date_ad": (today - timedelta(days=20)).isoformat()},
        ]
        pays = [{"buyer_name": "DDC", "amount": 8000.0}]
        out = buyer_ageing(disp, pays, today)
        self.assertEqual(out["per_buyer"]["DDC"]["over 60 days"], 2000.0)
        self.assertEqual(out["per_buyer"]["DDC"]["0-30 days"], 5000.0)
        self.assertEqual(out["per_buyer"]["DDC"]["31-60 days"], 0.0)
        self.assertEqual(out["total_due"], 7000.0)
        # buyer_dues total must agree with ageing total.
        self.assertEqual(buyer_dues(disp, pays)["total_due"], 7000.0)

    def test_overpayment_is_credit_not_negative_bucket(self):
        today = date(2026, 12, 11)
        disp = [{"buyer_name": "X", "amount": 1000.0,
                 "date_ad": today.isoformat()}]
        pays = [{"buyer_name": "X", "amount": 1500.0}]
        out = buyer_ageing(disp, pays, today)
        self.assertEqual(out["per_buyer"]["X"]["overpaid"], 500.0)
        self.assertEqual(out["total_due"], -500.0)


class TestMigration(unittest.TestCase):
    """Build a real v2-format database (REAL money, schema_version 2,
    no payments.status, no users.centre_id), migrate it with v3 code,
    and verify no paisa is gained or lost."""

    V2_DDL = """
    CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT,
      username TEXT UNIQUE NOT NULL, salt TEXT NOT NULL,
      password_hash TEXT NOT NULL, role TEXT NOT NULL,
      created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
      expires_at INTEGER NOT NULL);
    CREATE TABLE centres (id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL, location TEXT, phone TEXT);
    CREATE TABLE farmers (id INTEGER PRIMARY KEY AUTOINCREMENT,
      centre_id INTEGER NOT NULL REFERENCES centres(id),
      code TEXT NOT NULL, name TEXT NOT NULL, phone TEXT,
      milk_type TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
      UNIQUE (centre_id, code));
    CREATE TABLE rate_charts (id INTEGER PRIMARY KEY AUTOINCREMENT,
      centre_id INTEGER NOT NULL REFERENCES centres(id),
      milk_type TEXT NOT NULL, method TEXT NOT NULL,
      fat_rate REAL NOT NULL DEFAULT 0, snf_rate REAL NOT NULL DEFAULT 0,
      fixed_rate REAL NOT NULL DEFAULT 0,
      incentive_per_litre REAL NOT NULL DEFAULT 0,
      effective_from TEXT NOT NULL);
    CREATE TABLE collections (id INTEGER PRIMARY KEY AUTOINCREMENT,
      centre_id INTEGER NOT NULL,
      farmer_id INTEGER NOT NULL REFERENCES farmers(id),
      date_ad TEXT NOT NULL, date_bs TEXT,
      shift TEXT NOT NULL, milk_type TEXT NOT NULL, litres REAL NOT NULL,
      fat REAL, snf REAL, clr REAL,
      rate_per_litre REAL NOT NULL, amount REAL NOT NULL,
      status TEXT NOT NULL DEFAULT 'active', reversal_of INTEGER,
      created_by TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE deductions (id INTEGER PRIMARY KEY AUTOINCREMENT,
      farmer_id INTEGER NOT NULL REFERENCES farmers(id),
      date_ad TEXT NOT NULL, date_bs TEXT, kind TEXT NOT NULL,
      amount REAL NOT NULL CHECK (amount > 0), note TEXT);
    CREATE TABLE payments (id INTEGER PRIMARY KEY AUTOINCREMENT,
      farmer_id INTEGER NOT NULL REFERENCES farmers(id),
      date_ad TEXT NOT NULL, date_bs TEXT,
      amount REAL NOT NULL CHECK (amount > 0),
      method TEXT NOT NULL, ref TEXT);
    CREATE TABLE dispatches (id INTEGER PRIMARY KEY AUTOINCREMENT,
      centre_id INTEGER NOT NULL, buyer_name TEXT NOT NULL,
      date_ad TEXT NOT NULL, date_bs TEXT,
      litres REAL NOT NULL CHECK (litres > 0),
      rate_per_litre REAL NOT NULL, amount REAL NOT NULL);
    CREATE TABLE buyer_payments (id INTEGER PRIMARY KEY AUTOINCREMENT,
      buyer_name TEXT NOT NULL, date_ad TEXT NOT NULL, date_bs TEXT,
      amount REAL NOT NULL CHECK (amount > 0), method TEXT NOT NULL, ref TEXT);
    CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT,
      username TEXT, action TEXT NOT NULL, detail TEXT,
      created_at TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE expenses (id INTEGER PRIMARY KEY AUTOINCREMENT,
      centre_id INTEGER NOT NULL REFERENCES centres(id),
      date_ad TEXT NOT NULL, date_bs TEXT, kind TEXT NOT NULL,
      amount REAL NOT NULL CHECK (amount > 0), note TEXT, created_by TEXT);
    """

    def _build_v2_db(self, path):
        conn = sqlite3.connect(path)
        conn.executescript(self.V2_DDL)
        conn.execute("INSERT INTO meta VALUES ('schema_version', '2')")
        conn.execute("INSERT INTO centres (name) VALUES ('Test Kendra')")
        conn.execute(
            "INSERT INTO rate_charts (centre_id, milk_type, method, fat_rate, snf_rate, effective_from)"
            " VALUES (1, 'cow', 'FAT_SNF', 12.0, 2.0, '2026-11-25')")
        conn.execute(
            "INSERT INTO farmers (centre_id, code, name, milk_type) VALUES (1, 'F001', 'Sita', 'cow')")
        # Amounts chosen to expose float drift: 33.33, 0.07, 6.55.
        conn.execute(
            "INSERT INTO collections (centre_id, farmer_id, date_ad, date_bs, shift, milk_type,"
            " litres, fat, snf, rate_per_litre, amount) VALUES"
            " (1, 1, '2026-11-26', '2083-08-10', 'morning', 'cow', 1, 4.0, 8.5, 65.0, 33.33),"
            " (1, 1, '2026-11-26', '2083-08-10', 'evening', 'cow', 1, 4.0, 8.5, 65.0, 0.07),"
            " (1, 1, '2026-11-20', '2083-08-04', 'morning', 'cow', 1, 4.0, 8.5, 65.0, 6.55)")
        conn.execute(
            "INSERT INTO deductions (farmer_id, date_ad, date_bs, kind, amount)"
            " VALUES (1, '2026-11-26', '2083-08-10', 'feed', 100.0)")
        conn.execute(
            "INSERT INTO payments (farmer_id, date_ad, date_bs, amount, method, ref)"
            " VALUES (1, '2026-11-27', '2083-08-11', 200.0, 'cash', 'T1')")
        conn.execute(
            "INSERT INTO dispatches (centre_id, buyer_name, date_ad, date_bs, litres, rate_per_litre, amount)"
            " VALUES (1, 'DDC', '2026-12-05', '2083-08-19', 100.0, 72.0, 7200.0)")
        conn.execute(
            "INSERT INTO buyer_payments (buyer_name, date_ad, date_bs, amount, method, ref)"
            " VALUES ('DDC', '2026-12-08', '2083-08-22', 1000.0, 'bank', 'B1')")
        conn.execute(
            "INSERT INTO expenses (centre_id, date_ad, date_bs, kind, amount)"
            " VALUES (1, '2026-12-01', '2083-08-15', 'transport', 500.0)")
        conn.commit()
        conn.close()

    def test_v2_to_v3_migration_keeps_every_paisa(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "v2.db")
        self._build_v2_db(path)
        # Bill before migration, from the v2 NPR values.
        before = cycle_bill(
            [{"date_ad": "2026-11-26", "litres": 1, "amount": 33.33},
             {"date_ad": "2026-11-26", "litres": 1, "amount": 0.07},
             {"date_ad": "2026-11-20", "litres": 1, "amount": 6.55}],
            [{"date_ad": "2026-11-26", "amount": 100.0}],
            [{"date_ad": "2026-11-27", "amount": 200.0}],
            "2026-11-25", "2026-12-04")
        init_db(path)  # runs migrate()
        conn = connect(path)
        try:
            version = conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
            self.assertEqual(version, str(SCHEMA_VERSION))
            # Every money column is INTEGER now, with exact paisa.
            checks = [
                ("rate_charts", "fat_rate", 1200),
                ("collections", "rate_per_litre", 6500),
                ("deductions", "amount", 10000),
                ("payments", "amount", 20000),
                ("dispatches", "amount", 720000),
                ("buyer_payments", "amount", 100000),
                ("expenses", "amount", 50000),
            ]
            for table, col, expected in checks:
                typ = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)
                       if r[1] == col][0]
                got = conn.execute("SELECT %s FROM %s LIMIT 1" % (col, table)).fetchone()[0]
                self.assertEqual(got, expected, (table, col, got))
                coltype = [r[2] for r in conn.execute("PRAGMA table_info(%s)" % table)
                           if r[1] == col][0]
                self.assertEqual(coltype.upper(), "INTEGER", (table, col))
            # The awkward amounts survived exactly: 33.33 + 0.07.
            amounts = [r[0] for r in conn.execute(
                "SELECT amount FROM collections WHERE date_ad='2026-11-26' ORDER BY id")]
            self.assertEqual(amounts, [3333, 7])
            self.assertEqual(sum(amounts), 3340)
            # New v3 columns exist with defaults.
            pay_cols = [r[1] for r in conn.execute("PRAGMA table_info(payments)")]
            self.assertIn("status", pay_cols)
            self.assertIn("reversal_of", pay_cols)
            user_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)")]
            self.assertIn("centre_id", user_cols)
            # Bill after migration, from paisa rows, equals before.
            rows = conn.execute(
                "SELECT date_ad, litres, amount FROM collections WHERE farmer_id=1").fetchall()
            cols = [{"date_ad": r[0], "litres": r[1], "amount": r[2]} for r in rows]
            deds = [{"date_ad": r[0], "amount": r[1]} for r in conn.execute(
                "SELECT date_ad, amount FROM deductions WHERE farmer_id=1")]
            pays = [{"date_ad": r[0], "amount": r[1]} for r in conn.execute(
                "SELECT date_ad, amount FROM payments WHERE farmer_id=1")]
            after = cycle_bill_paisa(cols, deds, pays, "2026-11-25", "2026-12-04")
            self.assertEqual(after, before)
        finally:
            conn.close()
        # Migrating again is a no-op, not an error.
        init_db(path)

    def test_fresh_v3_db_is_already_v3(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "fresh.db")
        init_db(path)
        conn = connect(path)
        try:
            typ = [r[2] for r in conn.execute("PRAGMA table_info(collections)")
                   if r[1] == "amount"][0]
            self.assertEqual(typ.upper(), "INTEGER")
        finally:
            conn.close()


def _start_server():
    import server as srv
    tmp = tempfile.mkdtemp()
    db = os.path.join(tmp, "test.db")
    srv.Handler.db_path = db
    from dudh_hisab.seed import seed
    seed(db)
    httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1], db


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""

    def call(self, method, path, body=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        payload = raw if raw is not None else (json.dumps(body) if body is not None else None)
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        set_cookie = resp.getheader("Set-Cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";")[0]
        conn.close()
        try:
            parsed = json.loads(data.decode())
        except Exception:
            parsed = None
        return resp.status, parsed, data

    def login(self, user="admin", pw="AdminPass123"):
        return self.call("POST", "/api/login", {"username": user, "password": pw})


class TestServerV3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.port, cls.db = _start_server()
        cls.admin = Client(cls.port)
        assert cls.admin.login()[0] == 200
        cls.collector = Client(cls.port)
        assert cls.collector.login("collector", "CollectPass123")[0] == 200

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_money_is_stored_as_integer_paisa(self):
        conn = connect(self.db)
        try:
            typ = conn.execute(
                "SELECT typeof(amount) FROM collections LIMIT 1").fetchone()[0]
            self.assertEqual(typ, "integer")
            rate_typ = conn.execute(
                "SELECT typeof(fat_rate) FROM rate_charts LIMIT 1").fetchone()[0]
            self.assertEqual(rate_typ, "integer")
        finally:
            conn.close()

    def test_sql_bills_match_cycle_bill(self):
        # Independent check: /api/bills (SQL path) vs cycle_bill over
        # raw rows (Python path) must agree for every seed farmer.
        # Both paths sum EVERY row: a reversal is a compensating
        # negative row, so original + reversal net to zero.
        s, bills, _ = self.admin.call(
            "GET", "/api/bills?centre_id=1&start=2026-11-25&end=2026-12-08")
        self.assertEqual(s, 200, bills)
        conn = connect(self.db)
        try:
            for item in bills:
                fid = item["farmer"]["id"]
                cols = [{"date_ad": r[0], "litres": r[1], "amount": r[2] / 100}
                        for r in conn.execute(
                            "SELECT date_ad, litres, amount FROM collections"
                            " WHERE farmer_id=?", (fid,))]
                deds = [{"date_ad": r[0], "amount": r[1] / 100} for r in conn.execute(
                    "SELECT date_ad, amount FROM deductions WHERE farmer_id=?", (fid,))]
                pays = [{"date_ad": r[0], "amount": r[1] / 100} for r in conn.execute(
                    "SELECT date_ad, amount FROM payments WHERE farmer_id=?", (fid,))]
                expected = cycle_bill(cols, deds, pays, "2026-11-25", "2026-12-08")
                self.assertEqual(item["bill"], expected, item["farmer"]["code"])
        finally:
            conn.close()

    def test_dashboard_liability_matches_bills(self):
        s, dash, _ = self.admin.call("GET", "/api/dashboard?centre_id=1&date=2026-12-08")
        self.assertEqual(s, 200, dash)
        s, bills, _ = self.admin.call(
            "GET", "/api/bills?centre_id=1&start=%s&end=2026-12-08" % dash["cycle"]["start"])
        self.assertEqual(s, 200, bills)
        total = round(sum(b["bill"]["closing_balance"] for b in bills
                          if b["farmer"]["active"] == 1), 2)
        self.assertEqual(dash["liability"], total)

    def test_collection_reversal_bill_is_exact(self):
        # v2 bug, found by the v3 audit and verified against v2 code:
        # reversing a 650 NPR collection dropped the bill by 1,300
        # (the original was excluded and the negative row counted).
        # v3: original + reversal net to zero, bill returns exactly.
        s, b, _ = self.admin.call("POST", "/api/farmers", {
            "centre_id": 1, "code": "F300", "name": "Reversal Check",
            "milk_type": "cow"})
        self.assertEqual(s, 200, b)
        fid = b["id"]

        def bill_f300():
            s, b, _ = self.admin.call(
                "GET", "/api/bills?centre_id=1&start=2026-11-25&end=2026-12-08")
            self.assertEqual(s, 200)
            found = [r["bill"] for r in b if r["farmer"]["code"] == "F300"]
            return found[0] if found else None

        self.assertIsNone(bill_f300())
        s, b, _ = self.admin.call("POST", "/api/collections", {
            "centre_id": 1, "farmer_id": fid, "date_ad": "2026-12-08",
            "shift": "morning", "litres": 10, "fat": 4.2, "snf": 8.6})
        self.assertEqual(s, 200, b)
        cid = b["id"]
        amount = b["amount"]
        mid = bill_f300()
        self.assertIsNotNone(mid)
        self.assertEqual(mid["earned"], amount)
        self.assertEqual(mid["closing_balance"], amount)
        s, b, _ = self.admin.call("POST", "/api/reverse-collection",
                                  {"collection_id": cid})
        self.assertEqual(s, 200, b)
        # Bill is back to nothing: the voided delivery nets to zero.
        self.assertIsNone(bill_f300())

    def test_payment_reversal_restores_bill(self):
        # Farmer F002: bill before, add a payment, bill drops by the
        # payment, reverse it, bill is back exactly.
        def bill_f002():
            s, b, _ = self.admin.call(
                "GET", "/api/bills?centre_id=1&start=2026-11-25&end=2026-12-08")
            self.assertEqual(s, 200)
            return [r["bill"] for r in b if r["farmer"]["code"] == "F002"][0]

        before = bill_f002()
        self.assertGreater(before["closing_balance"], 0)
        s, b, _ = self.admin.call("POST", "/api/payments", {
            "farmer_id": 2, "date_ad": "2026-12-08", "amount": 1000, "method": "cash"})
        self.assertEqual(s, 200, b)
        pid = b["id"]
        mid = bill_f002()
        self.assertEqual(mid["closing_balance"],
                         round(before["closing_balance"] - 1000, 2))
        s, b, _ = self.admin.call("POST", "/api/reverse-payment", {"payment_id": pid})
        self.assertEqual(s, 200, b)
        after = bill_f002()
        self.assertEqual(after, before)
        # Reversing the reversal is forbidden; the original is gone
        # from the payments list; the negative reversal row is there.
        s, b, _ = self.admin.call("POST", "/api/reverse-payment", {"payment_id": b["reversal_id"]})
        self.assertEqual(s, 400, b)
        s, b, _ = self.admin.call("GET", "/api/payments?farmer_id=2")
        self.assertEqual(s, 200)
        self.assertTrue(all(p["id"] != pid for p in b))
        self.assertTrue(any(p["amount"] == -1000.0 for p in b))
        # Collector cannot reverse payments (admin only).
        s, b, _ = self.collector.call("POST", "/api/reverse-payment", {"payment_id": pid})
        self.assertEqual(s, 403, b)

    def test_bs_autofilled_on_deduction_and_payment(self):
        s, b, _ = self.admin.call("POST", "/api/deductions", {
            "farmer_id": 1, "date_ad": "2026-12-09", "kind": "feed", "amount": 50})
        self.assertEqual(s, 200, b)
        s, b, _ = self.admin.call("GET", "/api/deductions?farmer_id=1")
        self.assertEqual(s, 200)
        found = [d for d in b if d["kind"] == "feed" and d["date_ad"] == "2026-12-09"]
        self.assertTrue(found)
        self.assertEqual(found[0]["date_bs"], ad_to_bs("2026-12-09"))

    def test_zero_rate_chart_rejected_at_creation(self):
        s, b, _ = self.admin.call("POST", "/api/rate-charts", {
            "centre_id": 1, "milk_type": "cow", "method": "FAT_SNF",
            "fat_rate": 0, "snf_rate": 0, "effective_from": "2026-12-10"})
        self.assertEqual(s, 400, b)
        s, b, _ = self.admin.call("POST", "/api/rate-charts", {
            "centre_id": 1, "milk_type": "cow", "method": "FAT_SNF",
            "fat_rate": 12, "snf_rate": 2, "effective_from": "2026-12-10"})
        self.assertEqual(s, 200, b)

    def test_centre_scoping_for_collector(self):
        # A second centre, reachable only by an admin.
        conn = connect(self.db)
        try:
            cur = conn.execute("INSERT INTO centres (name) VALUES ('Second Kendra')")
            centre2 = cur.lastrowid
            cur = conn.execute(
                "INSERT INTO farmers (centre_id, code, name, milk_type) VALUES (?, 'X001', 'Other', 'cow')",
                (centre2,))
            farmer2 = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        s, b, _ = self.collector.call("GET", "/api/farmers?centre_id=%d" % centre2)
        self.assertEqual(s, 403, b)
        s, b, _ = self.admin.call("GET", "/api/farmers?centre_id=%d" % centre2)
        self.assertEqual(s, 200, b)
        self.assertEqual(len(b), 1)
        s, b, _ = self.collector.call("GET", "/api/farmer?id=%d" % farmer2)
        self.assertEqual(s, 403, b)
        s, b, _ = self.admin.call("GET", "/api/farmer?id=%d" % farmer2)
        self.assertEqual(s, 200, b)

    def test_buyer_dues_ageing_is_net_of_payments(self):
        # Seed: DDC dispatched 129,600 on 2026-12-05 and paid 60,000;
        # Chitwan dispatched 70,300 on 2026-12-06, paid nothing.
        s, b, _ = self.admin.call("GET", "/api/buyer-dues?centre_id=1")
        self.assertEqual(s, 200, b)
        self.assertEqual(b["total_due"], 139900.0)
        self.assertEqual(b["per_buyer"]["Dairy Development Corporation"], 69600.0)
        ddc = b["ageing"]["Dairy Development Corporation"]
        self.assertEqual(sum(ddc[k] for k in ("0-30 days", "31-60 days", "over 60 days")),
                         69600.0)
        self.assertEqual(ddc["overpaid"], 0.0)
        chitwan = b["ageing"]["Chitwan Private Dairy"]
        self.assertEqual(sum(chitwan[k] for k in ("0-30 days", "31-60 days", "over 60 days")),
                         70300.0)

    def test_backup_is_valid_sqlite(self):
        s, b, raw = self.admin.call("GET", "/api/backup")
        self.assertEqual(s, 200)
        self.assertTrue(raw.startswith(b"SQLite format 3"))
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "copy.db")
        with open(path, "wb") as fh:
            fh.write(raw)
        conn = connect(path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM farmers").fetchone()[0]
            self.assertGreaterEqual(count, 12)
        finally:
            conn.close()

    def test_nepali_toggle_present(self):
        s, b, raw = self.admin.call("GET", "/")
        self.assertEqual(s, 200)
        html = raw.decode()
        self.assertIn('id="lang-toggle"', html)
        self.assertIn("नेपाली", html)

    def test_health_reports_schema_v3(self):
        s, b, _ = self.admin.call("GET", "/api/health")
        self.assertEqual(s, 200)
        self.assertEqual(b["schema_version"], 3)


if __name__ == "__main__":
    unittest.main()
