"""Dudh Hisab v3 server. Python standard library only, no dependencies.

Run: python3 server.py (seeds data/dudh.db on first run, port 8000)
Passwords via DUDH_ADMIN_PASSWORD / DUDH_COLLECTOR_PASSWORD env vars.
Binds to 127.0.0.1 only. All errors return JSON, never a dropped
connection. Roles: admin does everything; collector adds collections
and reversals and reads. AD is canonical; BS is display only (2083
table in dudh_hisab/bs.py). Billing rule unchanged from v1.

v3: money is stored as integer paisa in the database (see
dudh_hisab/money.py) and converted to NPR floats at this boundary
only; bills and dashboard liability are computed with SQL aggregates
instead of loading every farmer's full history; buyer dues ageing is
net of payments (FIFO); farmer payments can be reversed; a
non-admin user can only see their own centre; backups use the
SQLite backup API instead of a raw file copy.
"""

import argparse
import csv
import io
import json
import os
import sqlite3
import time
import traceback
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from dudh_hisab.billing import (bill_from_totals, buyer_ageing,
                                buyer_dues, cycle_bill)
from dudh_hisab.bs import ad_to_bs
from dudh_hisab.money import from_paisa, to_paisa
from dudh_hisab.rate import (amount_for, amount_paisa_for,
                            rate_paisa_per_litre, rate_per_litre,
                            snf_from_clr, validate_quality)
from dudh_hisab.security import (check_password, clear_failed_logins,
                                 hash_token, login_allowed,
                                 new_session_token, purge_expired_sessions,
                                 record_failed_login)
from dudh_hisab.seed import seed
from dudh_hisab.store import SCHEMA_VERSION, audit, connect, init_db
from dudh_hisab.validate import (DEDUCTION_KINDS, MILK_TYPES, PAYMENT_METHODS,
                                 RATE_METHODS, opt_float, parse_ad, parse_bs,
                                 req_enum, req_float, req_int, req_str,
                                 validate_phone)

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "data", "dudh.db")
MAX_BODY = 1024 * 1024
ADMIN_POST = {"/api/farmers", "/api/farmers/update", "/api/deductions",
              "/api/payments", "/api/dispatches", "/api/buyer-payments",
              "/api/rate-charts", "/api/bulk-payment", "/api/expenses",
              "/api/restore", "/api/sessions/revoke",
              "/api/reverse-payment"}


# Money columns in the v3 database hold INTEGER paisa. rows() converts
# them back to NPR floats, so every endpoint keeps speaking NPR and
# only this function knows about the storage unit. Aggregate aliases
# (earned_in, litres_in, ...) are not money keys: they stay paisa
# for the SQL bills path, which converts them itself.
MONEY_KEYS = ("amount", "rate_per_litre", "fat_rate", "snf_rate",
              "fixed_rate", "incentive_per_litre")


def rows(conn, sql, params=(), money=True):
    out = [dict(r) for r in conn.execute(sql, params).fetchall()]
    if money:
        for row in out:
            for key in MONEY_KEYS:
                if key in row and row[key] is not None:
                    row[key] = from_paisa(row[key])
    return out


def bills_sql(conn, centre, start, end, include_empty=False):
    """Cycle bills for every farmer in a centre, from SQL aggregates.

    v2 loaded each farmer's full history into Python and ran
    cycle_bill per farmer: O(farmers x history) queries, which is
    fine at 12 farmers and slow at 2,000. v3 asks SQLite for the six
    paisa totals per farmer in three grouped queries, then builds
    each bill with billing.bill_from_totals, the same arithmetic
    cycle_bill uses, so the two paths can never disagree.
    Returns [{"farmer": ..., "bill": ...}] in the /api/bills shape.
    """
    def _totals(table, farmer_col, extra=""):
        where = (" WHERE " + extra) if extra else ""
        sql = """SELECT %(fc)s AS farmer_id,
            COALESCE(SUM(CASE WHEN date_ad BETWEEN ? AND ? THEN amount ELSE 0 END), 0) AS in_cycle,
            COALESCE(SUM(CASE WHEN date_ad < ? THEN amount ELSE 0 END), 0) AS before_cycle
            FROM %(table)s%(where)s GROUP BY %(fc)s""" % {
                "fc": farmer_col, "table": table, "where": where}
        return {r["farmer_id"]: (r["in_cycle"], r["before_cycle"])
                for r in conn.execute(sql, (start, end, start)).fetchall()}

    cols = conn.execute(
        """SELECT farmer_id,
           COALESCE(SUM(CASE WHEN date_ad BETWEEN ? AND ? THEN amount ELSE 0 END), 0) AS earned_in,
           COALESCE(SUM(CASE WHEN date_ad < ? THEN amount ELSE 0 END), 0) AS earned_before,
           COALESCE(SUM(CASE WHEN date_ad BETWEEN ? AND ? THEN litres ELSE 0 END), 0) AS litres_in
           FROM collections GROUP BY farmer_id""",
        (start, end, start, start, end)).fetchall()
    col_map = {r["farmer_id"]: (r["earned_in"], r["earned_before"], r["litres_in"])
               for r in cols}
    ded_map = _totals("deductions", "farmer_id")
    pay_map = _totals("payments", "farmer_id")
    out = []
    for f in rows(conn, "SELECT * FROM farmers WHERE centre_id=? ORDER BY code",
                  (centre,), money=False):
        fid = f["id"]
        earned_in, earned_before, litres_in = col_map.get(fid, (0, 0, 0.0))
        ded_in, ded_before = ded_map.get(fid, (0, 0))
        pay_in, pay_before = pay_map.get(fid, (0, 0))
        opening = earned_before - ded_before - pay_before
        bill = bill_from_totals(litres_in, earned_in, opening, ded_in, pay_in)
        if include_empty or bill["litres"] or bill["opening_balance"] or bill["deductions"] or bill["payments"]:
            out.append({"farmer": f, "bill": bill})
    return out


def active_rate(conn, centre_id, milk_type, on_date):
    charts = rows(conn,
        "SELECT * FROM rate_charts WHERE centre_id=? AND milk_type=? AND effective_from<=? ORDER BY effective_from DESC",
        (centre_id, milk_type, on_date))
    return charts[0] if charts else None


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    db_path = DB_PATH
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    # ---------- plumbing ----------
    def _json(self, obj, status=200, headers=None):
        body = json.dumps(obj).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _error(self, status, message):
        self._json({"error": message}, status=status)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError(413, "request body too large")
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode())
        except Exception:
            raise ApiError(400, "request body must be valid JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "request body must be a JSON object")
        return data

    def _read_raw(self, limit=50 * 1024 * 1024):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ApiError(413, "backup file too large")
        return self.rfile.read(length) if length else b""

    def _client(self):
        return self.client_address[0] if self.client_address else ""

    def _user(self):
        cookie = self.headers.get("Cookie") or ""
        token = ""
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith("session="):
                token = part[len("session="):]
        if not token:
            return None
        conn = connect(self.db_path)
        try:
            row = conn.execute(
                "SELECT username, expires_at FROM sessions WHERE token_hash=?",
                (hash_token(token),)).fetchone()
            if not row or row["expires_at"] < int(time.time()):
                return None
            user = conn.execute("SELECT username, role, centre_id FROM users WHERE username=?",
                                (row["username"],)).fetchone()
            return dict(user) if user else None
        finally:
            conn.close()

    def _require_user(self):
        user = self._user()
        if not user:
            raise ApiError(401, "login required")
        # Remembered for _centre(): a non-admin user may only see
        # their own centre. Each request gets its own Handler
        # instance, so this is per-request state, not shared.
        self._current_user = user
        return user

    def _require_admin(self, user):
        if user["role"] != "admin":
            raise ApiError(403, "admin only: collectors cannot do this")

    def _centre(self, conn, qs=None, data=None):
        raw = None
        if qs is not None:
            raw = qs.get("centre_id", [None])[0]
        if raw is None and data is not None:
            raw = data.get("centre_id", 1)
        try:
            cid = int(raw) if raw is not None else 1
        except (TypeError, ValueError):
            raise ApiError(400, "centre_id must be a whole number")
        if not conn.execute("SELECT 1 FROM centres WHERE id=?", (cid,)).fetchone():
            raise ApiError(404, "centre not found")
        # v3: a centre's own staff only see their own centre. Admins
        # see all centres (the union dashboard case). v2 let any
        # logged-in user pass any centre_id and read another centre.
        user = getattr(self, "_current_user", None)
        if user and user["role"] != "admin" and user.get("centre_id") and cid != user["centre_id"]:
            raise ApiError(403, "you can only see your own centre")
        return cid

    def _farmer(self, conn, farmer_id, centre_id=None):
        try:
            fid = int(farmer_id)
        except (TypeError, ValueError):
            raise ApiError(400, "farmer_id must be a whole number")
        row = conn.execute("SELECT * FROM farmers WHERE id=?", (fid,)).fetchone()
        if not row:
            raise ApiError(404, "farmer not found")
        if centre_id is not None and row["centre_id"] != centre_id:
            raise ApiError(400, "farmer belongs to a different centre")
        return dict(row)

    # ---------- dispatch with global error handling ----------
    def do_GET(self):
        try:
            self._dispatch_get()
        except ApiError as e:
            self._error(e.status, e.message)
        except (ValueError, KeyError) as e:
            self._error(400, str(e) or "invalid input")
        except Exception:
            traceback.print_exc()
            try:
                self._error(500, "server error, please try again")
            except Exception:
                pass

    def do_POST(self):
        try:
            self._dispatch_post()
        except ApiError as e:
            self._error(e.status, e.message)
        except (ValueError, KeyError) as e:
            self._error(400, str(e) or "invalid input")
        except sqlite3.IntegrityError as e:
            self._error(400, "invalid data: %s" % str(e))
        except Exception:
            traceback.print_exc()
            try:
                self._error(500, "server error, please try again")
            except Exception:
                pass

    def _serve_file(self, rel, ctype):
        path = os.path.join(BASE, rel)
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------- GET ----------
    def _dispatch_get(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        if path == "/":
            return self._serve_file("templates/index.html", "text/html")
        if path == "/api/health":
            return self._json({"ok": True, "app": "dudh-hisab", "schema_version": SCHEMA_VERSION})
        user = self._require_user()
        conn = connect(self.db_path)
        try:
            if path == "/api/me":
                return self._json(user)
            if path == "/api/centres":
                return self._json(rows(conn, "SELECT * FROM centres ORDER BY id"))
            if path == "/api/farmers":
                centre = self._centre(conn, qs)
                q = (qs.get("q", [""])[0] or "").strip()
                active = qs.get("active", [""])[0]
                sql = "SELECT * FROM farmers WHERE centre_id=?"
                params = [centre]
                if q:
                    sql += " AND (code LIKE ? OR name LIKE ? OR phone LIKE ?)"
                    params += ["%%%s%%" % q] * 3
                if active in ("0", "1"):
                    sql += " AND active=?"
                    params.append(int(active))
                return self._json(rows(conn, sql + " ORDER BY code", params))
            if path == "/api/farmer":
                fid = qs.get("id", [None])[0]
                if fid is None:
                    raise ApiError(400, "id is required")
                farmer = self._farmer(conn, fid)
                if user["role"] != "admin" and user.get("centre_id") and farmer["centre_id"] != user["centre_id"]:
                    raise ApiError(403, "you can only see your own centre")
                return self._json(farmer)
            if path == "/api/collections":
                centre = self._centre(conn, qs)
                try:
                    limit = int(qs.get("limit", ["100"])[0])
                except ValueError:
                    raise ApiError(400, "limit must be a whole number")
                if not 1 <= limit <= 500:
                    raise ApiError(400, "limit must be between 1 and 500")
                sql = """SELECT c.*, f.name AS farmer_name, f.code AS farmer_code
                         FROM collections c JOIN farmers f ON f.id=c.farmer_id
                         WHERE c.centre_id=? AND c.status='active'"""
                params = [centre]
                if qs.get("farmer_id", [""])[0]:
                    params.append(self._farmer(conn, qs["farmer_id"][0])["id"])
                    sql += " AND c.farmer_id=?"
                if qs.get("date", [""])[0]:
                    sql += " AND c.date_ad=?"
                    params.append(parse_ad(qs["date"][0], "date"))
                if qs.get("shift", [""])[0]:
                    sql += " AND c.shift=?"
                    params.append(req_enum({"shift": qs["shift"][0]}, "shift", ("morning", "evening")))
                if qs.get("q", [""])[0]:
                    sql += " AND (f.code LIKE ? OR f.name LIKE ?)"
                    params += ["%%%s%%" % qs["q"][0]] * 2
                return self._json(rows(conn, sql + " ORDER BY c.date_ad DESC, c.id DESC LIMIT ?", params + [limit]))
            if path == "/api/bills":
                centre = self._centre(conn, qs)
                start = qs.get("start", [None])[0]
                end = qs.get("end", [None])[0]
                if not start or not end:
                    raise ApiError(400, "start and end are required (YYYY-MM-DD)")
                start, end = parse_ad(start, "start"), parse_ad(end, "end")
                if start > end:
                    raise ApiError(400, "start must not be after end")
                return self._json(bills_sql(conn, centre, start, end))
            if path == "/api/buyer-dues":
                centre = self._centre(conn, qs)
                disp = rows(conn, "SELECT buyer_name, amount, date_ad FROM dispatches WHERE centre_id=?", (centre,))
                pays = rows(conn, "SELECT buyer_name, amount FROM buyer_payments WHERE centre_id=?", (centre,))
                dues = buyer_dues(disp, pays)
                today = date.today()
                # v3: age only what is still owed, oldest dispatch
                # paid first. v2 aged the gross dispatched amount and
                # ignored buyer payments entirely.
                dues["ageing"] = buyer_ageing(disp, pays, today)["per_buyer"]
                return self._json(dues)
            if path == "/api/dispatches":
                centre = self._centre(conn, qs)
                return self._json(rows(conn, "SELECT * FROM dispatches WHERE centre_id=? ORDER BY date_ad DESC LIMIT 50", (centre,)))
            if path == "/api/buyer-payments":
                centre = self._centre(conn, qs)
                return self._json(rows(conn, "SELECT * FROM buyer_payments WHERE centre_id=? ORDER BY date_ad DESC LIMIT 50", (centre,)))
            if path == "/api/deductions":
                fid = qs.get("farmer_id", [None])[0]
                if fid:
                    centre = self._centre(conn, qs)
                    self._farmer(conn, fid, centre)
                    return self._json(rows(conn, "SELECT * FROM deductions WHERE farmer_id=? ORDER BY date_ad DESC LIMIT 100", (fid,)))
                centre = self._centre(conn, qs)
                return self._json(rows(conn, """SELECT d.* FROM deductions d JOIN farmers f ON f.id=d.farmer_id
                    WHERE f.centre_id=? ORDER BY d.date_ad DESC LIMIT 100""", (centre,)))
            if path == "/api/payments":
                fid = qs.get("farmer_id", [None])[0]
                if fid:
                    centre = self._centre(conn, qs)
                    self._farmer(conn, fid, centre)
                    return self._json(rows(conn, "SELECT * FROM payments WHERE farmer_id=? AND status='active' ORDER BY date_ad DESC LIMIT 100", (fid,)))
                centre = self._centre(conn, qs)
                return self._json(rows(conn, """SELECT p.* FROM payments p JOIN farmers f ON f.id=p.farmer_id
                    WHERE f.centre_id=? AND p.status='active' ORDER BY p.date_ad DESC LIMIT 100""", (centre,)))
            if path == "/api/expenses":
                centre = self._centre(conn, qs)
                return self._json(rows(conn, "SELECT * FROM expenses WHERE centre_id=? ORDER BY date_ad DESC LIMIT 100", (centre,)))
            if path == "/api/statement":
                fid = qs.get("farmer_id", [None])[0]
                if fid is None:
                    raise ApiError(400, "farmer_id is required")
                start = qs.get("start", [None])[0]
                end = qs.get("end", [None])[0]
                if not start or not end:
                    raise ApiError(400, "start and end are required (YYYY-MM-DD)")
                start, end = parse_ad(start, "start"), parse_ad(end, "end")
                farmer = self._farmer(conn, fid)
                if user["role"] != "admin" and user.get("centre_id") and farmer["centre_id"] != user["centre_id"]:
                    raise ApiError(403, "you can only see your own centre")
                # Billing sums EVERY collection and payment row. A
                # reversal is a compensating negative row, so the
                # original and its reversal net to zero; filtering
                # status='active' here would count the reversal
                # without the original and double-subtract (the v2
                # bug: reversing a 650 NPR collection dropped the
                # bill by 1,300). The status flag only controls the
                # list display and the duplicate-shift guard.
                cols = rows(conn, "SELECT * FROM collections WHERE farmer_id=? AND date_ad BETWEEN ? AND ? ORDER BY date_ad, shift",
                            (farmer["id"], start, end))
                all_cols = rows(conn, "SELECT date_ad, litres, amount FROM collections WHERE farmer_id=?", (farmer["id"],))
                deds = rows(conn, "SELECT * FROM deductions WHERE farmer_id=? AND date_ad BETWEEN ? AND ? ORDER BY date_ad", (farmer["id"], start, end))
                pays = rows(conn, "SELECT * FROM payments WHERE farmer_id=? AND date_ad BETWEEN ? AND ? ORDER BY date_ad", (farmer["id"], start, end))
                all_deds = rows(conn, "SELECT date_ad, amount FROM deductions WHERE farmer_id=?", (farmer["id"],))
                all_pays = rows(conn, "SELECT date_ad, amount FROM payments WHERE farmer_id=?", (farmer["id"],))
                bill = cycle_bill(all_cols, all_deds, all_pays, start, end)
                centre = conn.execute("SELECT * FROM centres WHERE id=?", (farmer["centre_id"],)).fetchone()
                return self._json({"farmer": farmer, "centre": dict(centre) if centre else None,
                                   "collections": cols, "deductions": deds, "payments": pays,
                                   "bill": bill, "start": start, "end": end,
                                   "start_bs": ad_to_bs(start), "end_bs": ad_to_bs(end)})
            if path == "/api/export/bills.csv":
                centre = self._centre(conn, qs)
                start = qs.get("start", [None])[0]
                end = qs.get("end", [None])[0]
                if not start or not end:
                    raise ApiError(400, "start and end are required (YYYY-MM-DD)")
                start, end = parse_ad(start, "start"), parse_ad(end, "end")
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["farmer_code", "farmer_name", "milk_type", "litres", "earned", "deductions", "payments", "opening_balance", "closing_balance"])
                for item in bills_sql(conn, centre, start, end, include_empty=True):
                    f, b = item["farmer"], item["bill"]
                    w.writerow([f["code"], f["name"], f["milk_type"], b["litres"], b["earned"],
                                b["deductions"], b["payments"], b["opening_balance"], b["closing_balance"]])
                body = buf.getvalue().encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Disposition", "attachment; filename=bills.csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/dashboard":
                centre = self._centre(conn, qs)
                today = qs.get("date", [None])[0]
                today = parse_ad(today, "date") if today else date.today().isoformat()
                week_ago = (date.fromisoformat(today) - timedelta(days=6)).isoformat()
                cycle_start = (date.fromisoformat(today) - timedelta(days=9)).isoformat()
                t = rows(conn, """SELECT shift, COUNT(*) n, COALESCE(SUM(litres),0) litres,
                    COALESCE(SUM(amount),0) amount FROM collections
                    WHERE centre_id=? AND date_ad=? GROUP BY shift""", (centre, today))
                today_total = {"litres": 0.0, "amount": 0.0, "entries": 0, "morning": {}, "evening": {}}
                for r in t:
                    today_total["litres"] = round(today_total["litres"] + float(r["litres"]), 2)
                    today_total["amount"] = round(today_total["amount"] + float(r["amount"]), 2)
                    today_total["entries"] += int(r["n"])
                    today_total[r["shift"]] = {"entries": int(r["n"]), "litres": round(float(r["litres"]), 2), "amount": round(float(r["amount"]), 2)}
                farmers_today = conn.execute("SELECT COUNT(DISTINCT farmer_id) FROM collections WHERE centre_id=? AND date_ad=? AND status='active'", (centre, today)).fetchone()[0]
                active_farmers = conn.execute("SELECT COUNT(*) FROM farmers WHERE centre_id=? AND active=1", (centre,)).fetchone()[0]
                cycle = rows(conn, """SELECT COALESCE(SUM(litres),0) litres, COALESCE(SUM(amount),0) amount,
                    COUNT(*) entries FROM collections WHERE centre_id=? AND date_ad BETWEEN ? AND ?""",
                    (centre, cycle_start, today))[0]
                # Cow vs buffalo split, today and for the cycle (farmer-wise
                # detail is in the bills CSV, which carries milk_type).
                def _by_type(start_d, end_d):
                    out = {}
                    for r in rows(conn, """SELECT milk_type, COUNT(*) entries,
                        COALESCE(SUM(litres),0) litres, COALESCE(SUM(amount),0) amount
                        FROM collections WHERE centre_id=? AND date_ad BETWEEN ? AND ?
                        GROUP BY milk_type""", (centre, start_d, end_d)):
                        out[r["milk_type"]] = {"entries": int(r["entries"]), "litres": round(float(r["litres"]), 2),
                                               "amount": round(float(r["amount"]), 2)}
                    return out
                today_by_type = _by_type(today, today)
                cycle_by_type = _by_type(cycle_start, today)
                disp = rows(conn, "SELECT buyer_name, amount FROM dispatches WHERE centre_id=?", (centre,))
                pays = rows(conn, "SELECT buyer_name, amount FROM buyer_payments WHERE centre_id=?", (centre,))
                dues = buyer_dues(disp, pays)
                # Liability: sum of closing balances for the current 10-day cycle.
                # v3 uses the SQL bills path (three grouped queries) instead
                # of loading every active farmer's full history; the bill
                # arithmetic is the same bill_from_totals in both paths.
                liability = 0.0
                pending = paid = 0
                for item in bills_sql(conn, centre, cycle_start, today):
                    if item["farmer"]["active"] != 1:
                        continue
                    b = item["bill"]
                    liability = round(liability + b["closing_balance"], 2)
                    if b["closing_balance"] > 0:
                        pending += 1
                    elif b["closing_balance"] <= 0 and (b["earned"] or b["payments"]):
                        paid += 1
                trend = rows(conn, """SELECT date_ad, ROUND(COALESCE(SUM(litres),0),2) litres, ROUND(COALESCE(SUM(amount),0),2) amount
                    FROM collections WHERE centre_id=? AND date_ad BETWEEN ? AND ?
                    GROUP BY date_ad ORDER BY date_ad""", (centre, week_ago, today))
                missing = rows(conn, """SELECT code, name FROM farmers WHERE centre_id=? AND active=1 AND id NOT IN
                    (SELECT farmer_id FROM collections WHERE centre_id=? AND date_ad=? AND status='active') ORDER BY code""",
                    (centre, centre, today))
                alerts = []
                if missing:
                    alerts.append("%d active farmers have no collection today" % len(missing))
                odd = rows(conn, """SELECT f.code, c.fat FROM collections c JOIN farmers f ON f.id=c.farmer_id
                    WHERE c.centre_id=? AND c.date_ad=? AND c.status='active' AND (c.fat < 3.0 OR c.fat > 8.0) LIMIT 5""",
                    (centre, today))
                for o in odd:
                    alerts.append("Unusual fat %s for farmer %s today, check before billing" % (o["fat"], o["code"]))
                recent = rows(conn, "SELECT * FROM audit ORDER BY id DESC LIMIT 10")
                expenses = conn.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE centre_id=? AND date_ad BETWEEN ? AND ?",
                                        (centre, cycle_start, today)).fetchone()[0]
                # SUM(amount) is raw paisa here (scalar query, not rows()).
                cycle_expenses = from_paisa(expenses or 0)
                return self._json({
                    "date": today, "date_bs": ad_to_bs(today), "centre_id": centre,
                    "today": today_total, "farmers_today": farmers_today,
                    "active_farmers": active_farmers,
                    "today_by_milk_type": today_by_type,
                    "cycle_by_milk_type": cycle_by_type,
                    "cycle": {"start": cycle_start, "end": today, "litres": round(float(cycle["litres"]), 2),
                              "amount": round(float(cycle["amount"]), 2), "entries": int(cycle["entries"])},
                    "liability": liability, "pending_farmers": pending, "paid_farmers": paid,
                    "buyer_dues": dues, "trend": trend, "missing_today": missing,
                    "alerts": alerts, "recent_activity": recent,
                    "cycle_expenses": cycle_expenses,
                })
            if path == "/api/reconcile":
                # Daily session closing check: what came in, what went out,
                # who is missing, and anything odd. Read only, so the
                # collector closing the day can use it too.
                centre = self._centre(conn, qs)
                day = qs.get("date", [None])[0]
                day = parse_ad(day, "date") if day else date.today().isoformat()
                collected = rows(conn, """SELECT milk_type, shift, COUNT(*) entries,
                    COALESCE(SUM(litres),0) litres, COALESCE(SUM(amount),0) amount
                    FROM collections WHERE centre_id=? AND date_ad=?
                    GROUP BY milk_type, shift ORDER BY milk_type, shift""", (centre, day))
                tot = rows(conn, """SELECT COUNT(*) entries, COALESCE(SUM(litres),0) litres,
                    COALESCE(SUM(amount),0) amount FROM collections
                    WHERE centre_id=? AND date_ad=?""", (centre, day))[0]
                dispatched = rows(conn, """SELECT buyer_name, COALESCE(SUM(litres),0) litres,
                    COALESCE(SUM(amount),0) amount FROM dispatches
                    WHERE centre_id=? AND date_ad=? GROUP BY buyer_name""", (centre, day))
                disp_litres = round(sum(float(d["litres"]) for d in dispatched), 2)
                disp_amount = round(sum(float(d["amount"]) for d in dispatched), 2)
                served = conn.execute("SELECT COUNT(DISTINCT farmer_id) FROM collections WHERE centre_id=? AND date_ad=? AND status='active'", (centre, day)).fetchone()[0]
                expected = conn.execute("SELECT COUNT(*) FROM farmers WHERE centre_id=? AND active=1", (centre,)).fetchone()[0]
                missing = rows(conn, """SELECT code, name FROM farmers WHERE centre_id=? AND active=1 AND id NOT IN
                    (SELECT farmer_id FROM collections WHERE centre_id=? AND date_ad=? AND status='active') ORDER BY code""",
                    (centre, centre, day))
                odd = rows(conn, """SELECT f.code, f.name, c.shift, c.litres, c.fat, c.snf
                    FROM collections c JOIN farmers f ON f.id=c.farmer_id
                    WHERE c.centre_id=? AND c.date_ad=? AND c.status='active' AND (c.fat < 3.0 OR c.fat > 8.0)""",
                    (centre, day))
                by_type = {}
                for r in collected:
                    by_type.setdefault(r["milk_type"], {"entries": 0, "litres": 0.0, "amount": 0.0})
                    by_type[r["milk_type"]]["entries"] += int(r["entries"])
                    by_type[r["milk_type"]]["litres"] = round(by_type[r["milk_type"]]["litres"] + float(r["litres"]), 2)
                    by_type[r["milk_type"]]["amount"] = round(by_type[r["milk_type"]]["amount"] + float(r["amount"]), 2)
                return self._json({
                    "date": day, "date_bs": ad_to_bs(day), "centre_id": centre,
                    "collected": {"entries": int(tot["entries"]), "litres": round(float(tot["litres"]), 2),
                                  "amount": round(float(tot["amount"]), 2)},
                    "by_shift": [{"shift": r["shift"], "milk_type": r["milk_type"], "entries": int(r["entries"]),
                                  "litres": round(float(r["litres"]), 2), "amount": round(float(r["amount"]), 2)} for r in collected],
                    "by_milk_type": by_type,
                    "dispatched": dispatched,
                    "dispatched_litres": disp_litres, "dispatched_amount": disp_amount,
                    "litres_difference": round(float(tot["litres"]) - disp_litres, 2),
                    "farmers_expected": expected, "farmers_served": served,
                    "missing_farmers": missing,
                    "odd_fat_entries": odd,
                    "balanced": (len(missing) == 0 and len(odd) == 0),
                })
            if path == "/api/rate-charts":
                centre = self._centre(conn, qs)
                return self._json(rows(conn, "SELECT * FROM rate_charts WHERE centre_id=? ORDER BY milk_type, effective_from DESC", (centre,)))
            if path == "/api/preview-rate":
                centre = self._centre(conn, qs)
                fid = qs.get("farmer_id", [None])[0]
                if fid is None:
                    raise ApiError(400, "farmer_id is required")
                farmer = self._farmer(conn, fid, centre)
                on = qs.get("date", [date.today().isoformat()])[0]
                on = parse_ad(on, "date")
                chart = active_rate(conn, centre, farmer["milk_type"], on)
                if not chart:
                    raise ApiError(400, "no rate chart for %s milk on %s" % (farmer["milk_type"], on))
                fat = opt_float({"v": qs.get("fat", [""])[0]}, "v")
                snf = opt_float({"v": qs.get("snf", [""])[0]}, "v")
                clr = opt_float({"v": qs.get("clr", [""])[0]}, "v")
                litres = req_float({"v": qs.get("litres", ["0"])[0]}, "v")
                validate_quality(farmer["milk_type"], litres, fat=fat, snf=snf, clr=clr)
                if chart["method"] == "FAT_CLR" and clr is not None:
                    snf = snf_from_clr(clr, fat)
                rate = rate_per_litre(chart["method"], fat=fat, snf=snf, clr=clr,
                                      fat_rate=chart["fat_rate"], snf_rate=chart["snf_rate"],
                                      fixed_rate=chart["fixed_rate"],
                                      incentive_per_litre=chart["incentive_per_litre"])
                return self._json({"rate_per_litre": rate, "amount": amount_for(litres, rate),
                                   "snf_used": snf, "method": chart["method"], "chart_id": chart["id"]})
            if path == "/api/audit":
                self._require_admin(user)
                try:
                    limit = int(qs.get("limit", ["100"])[0])
                except ValueError:
                    raise ApiError(400, "limit must be a whole number")
                limit = max(1, min(limit, 500))
                return self._json(rows(conn, "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)))
            if path == "/api/sessions":
                self._require_admin(user)
                purge_expired_sessions(conn)
                return self._json(rows(conn, "SELECT token_hash, username, expires_at FROM sessions ORDER BY expires_at DESC"))
            if path == "/api/backup":
                self._require_admin(user)
                conn.close()
                # v3: use the SQLite backup API instead of copying the
                # raw file. A raw copy can catch the WAL mid-write if
                # another request is writing; backup() gives a
                # consistent snapshot even while the server runs.
                tmp = self.db_path + ".backup-tmp"
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                try:
                    src = connect(self.db_path)
                    try:
                        dst = sqlite3.connect(tmp)
                        try:
                            src.backup(dst)
                        finally:
                            dst.close()
                    finally:
                        src.close()
                    with open(tmp, "rb") as fh:
                        body = fh.read()
                finally:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename=dudh-hisab-backup-%s.db" % date.today().isoformat())
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            raise ApiError(404, "not found")
        except ApiError:
            raise
        except sqlite3.IntegrityError as e:
            raise ApiError(400, "invalid data: %s" % str(e))
        finally:
            try:
                conn.close()
            except Exception:
                pass

    # ---------- POST ----------
    def _dispatch_post(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/restore":
            user = self._require_user()
            self._require_admin(user)
            raw = self._read_raw()
            if not raw.startswith(b"SQLite format 3\x00"):
                raise ApiError(400, "not a valid SQLite backup file")
            tmp = self.db_path + ".restore-tmp"
            with open(tmp, "wb") as fh:
                fh.write(raw)
            try:
                check = connect(tmp)
                check.execute("SELECT COUNT(*) FROM farmers").fetchone()
                check.close()
            except Exception:
                os.remove(tmp)
                raise ApiError(400, "backup file is not a valid Dudh Hisab database")
            os.replace(tmp, self.db_path)
            init_db(self.db_path)
            conn2 = connect(self.db_path)
            try:
                audit(conn2, user["username"], "restore", "database restored from backup file")
                conn2.commit()
            finally:
                conn2.close()
            return self._json({"ok": True})
        data = self._read_json()
        if path == "/api/login":
            return self._login(data)
        user = self._require_user()
        conn = connect(self.db_path)
        try:
            if path in ADMIN_POST:
                self._require_admin(user)
            if path == "/api/logout":
                cookie = self.headers.get("Cookie") or ""
                token = ""
                for part in cookie.split(";"):
                    part = part.strip()
                    if part.startswith("session="):
                        token = part[len("session="):]
                if token:
                    conn.execute("DELETE FROM sessions WHERE token_hash=?", (hash_token(token),))
                    conn.commit()
                return self._json({"ok": True},
                                  headers={"Set-Cookie": "session=; HttpOnly; Path=/; SameSite=Lax; Max-Age=0"})
            if path == "/api/collections":
                return self._add_collection(conn, user, data)
            if path == "/api/reverse-collection":
                return self._reverse_collection(conn, user, data)
            if path == "/api/farmers":
                return self._add_farmer(conn, user, data)
            if path == "/api/farmers/update":
                return self._update_farmer(conn, user, data)
            if path == "/api/deductions":
                return self._simple_insert(conn, user, data, "deductions",
                    ("farmer_id", "date_ad", "date_bs", "kind", "amount", "note"), centre_scoped=True)
            if path == "/api/payments":
                return self._simple_insert(conn, user, data, "payments",
                    ("farmer_id", "date_ad", "date_bs", "amount", "method", "ref"), centre_scoped=True)
            if path == "/api/dispatches":
                centre = self._centre(conn, data=data)
                litres = req_float(data, "litres", minimum=0)
                rate = req_float(data, "rate_per_litre", minimum=0)
                buyer = req_str(data, "buyer_name")
                date_ad = parse_ad(data.get("date_ad"), "date_ad")
                date_bs = parse_bs(data.get("date_bs", ""))
                if not date_bs:
                    date_bs = ad_to_bs(date_ad) or ""
                rate_paisa = to_paisa(rate)
                cur = conn.execute(
                    "INSERT INTO dispatches (centre_id, buyer_name, date_ad, date_bs, litres, rate_per_litre, amount) VALUES (?,?,?,?,?,?,?)",
                    (centre, buyer, date_ad, date_bs, litres, rate_paisa, amount_paisa_for(litres, rate_paisa)))
                audit(conn, user["username"], "dispatch", "buyer=%s date=%s litres=%s rate=%s amount=%s" % (buyer, date_ad, litres, rate, amount_for(litres, rate)))
                conn.commit()
                return self._json({"ok": True, "id": cur.lastrowid})
            if path == "/api/buyer-payments":
                centre = self._centre(conn, data=data)
                amount = req_float(data, "amount", minimum=0)
                buyer = req_str(data, "buyer_name")
                date_ad = parse_ad(data.get("date_ad"), "date_ad")
                date_bs = parse_bs(data.get("date_bs", ""))
                if not date_bs:
                    date_bs = ad_to_bs(date_ad) or ""
                method = req_enum(data, "method", PAYMENT_METHODS)
                cur = conn.execute(
                    "INSERT INTO buyer_payments (centre_id, buyer_name, date_ad, date_bs, amount, method, ref) VALUES (?,?,?,?,?,?,?)",
                    (centre, buyer, date_ad, date_bs, to_paisa(amount), method, req_str(data, "ref", required=False)))
                audit(conn, user["username"], "buyer-payment", "buyer=%s date=%s amount=%s method=%s" % (buyer, date_ad, amount, method))
                conn.commit()
                return self._json({"ok": True, "id": cur.lastrowid})
            if path == "/api/rate-charts":
                centre = self._centre(conn, data=data)
                milk_type = req_enum(data, "milk_type", MILK_TYPES)
                method = req_enum(data, "method", RATE_METHODS)
                eff = parse_ad(data.get("effective_from"), "effective_from")
                fat_rate = opt_float(data, "fat_rate") or 0.0
                snf_rate = opt_float(data, "snf_rate") or 0.0
                fixed = opt_float(data, "fixed_rate") or 0.0
                incentive = opt_float(data, "incentive_per_litre") or 0.0
                if method == "FIXED" and fixed <= 0:
                    raise ApiError(400, "fixed_rate must be positive for FIXED method")
                # v3: validate the chart before it is stored. v2
                # accepted a chart that priced every pour at zero and
                # only failed later, at collection time, with a
                # confusing error. Probe with a typical pour.
                try:
                    rate_per_litre(method, fat=4.0, snf=8.5, clr=29.0,
                                   fat_rate=fat_rate, snf_rate=snf_rate,
                                   fixed_rate=fixed, incentive_per_litre=incentive)
                except ValueError as e:
                    raise ApiError(400, "rate chart prices a typical pour at zero or less: %s" % e)
                cur = conn.execute(
                    "INSERT INTO rate_charts (centre_id, milk_type, method, fat_rate, snf_rate, fixed_rate, incentive_per_litre, effective_from) VALUES (?,?,?,?,?,?,?,?)",
                    (centre, milk_type, method, to_paisa(fat_rate), to_paisa(snf_rate), to_paisa(fixed), to_paisa(incentive), eff))
                audit(conn, user["username"], "add-rate-chart", "%s %s from %s" % (milk_type, method, eff))
                conn.commit()
                return self._json({"ok": True, "id": cur.lastrowid})
            if path == "/api/bulk-payment":
                centre = self._centre(conn, data=data)
                start = parse_ad(data.get("start"), "start")
                end = parse_ad(data.get("end"), "end")
                method = req_enum(data, "method", PAYMENT_METHODS)
                date_ad = parse_ad(data.get("date_ad"), "date_ad")
                date_bs = parse_bs(data.get("date_bs", ""))
                if not date_bs:
                    date_bs = ad_to_bs(date_ad) or ""
                paid, skipped, already_paid = [], [], []
                for item in bills_sql(conn, centre, start, end, include_empty=True):
                    f, bill = item["farmer"], item["bill"]
                    if f["active"] != 1:
                        continue
                    if bill["closing_balance"] > 0:
                        # Idempotency: a second run of the same cycle must not
                        # pay anyone twice. The ref is deterministic per cycle.
                        ref = "bulk %s to %s" % (start, end)
                        done = conn.execute("SELECT 1 FROM payments WHERE farmer_id=? AND ref=?",
                                            (f["id"], ref)).fetchone()
                        if done:
                            already_paid.append(f["code"])
                            continue
                        conn.execute("INSERT INTO payments (farmer_id, date_ad, date_bs, amount, method, ref) VALUES (?,?,?,?,?,?)",
                                     (f["id"], date_ad, date_bs, to_paisa(bill["closing_balance"]), method, ref))
                        paid.append({"farmer": f["code"], "amount": bill["closing_balance"]})
                    else:
                        skipped.append(f["code"])
                audit(conn, user["username"], "bulk-payment",
                      "cycle %s to %s, %d farmers paid, %d already paid, total %s" % (start, end, len(paid), len(already_paid), round(sum(p["amount"] for p in paid), 2)))
                conn.commit()
                return self._json({"ok": True, "paid": paid, "skipped": skipped, "already_paid": already_paid,
                                   "total": round(sum(p["amount"] for p in paid), 2)})
            if path == "/api/expenses":
                centre = self._centre(conn, data=data)
                date_ad = parse_ad(data.get("date_ad"), "date_ad")
                date_bs = parse_bs(data.get("date_bs", ""))
                if not date_bs:
                    date_bs = ad_to_bs(date_ad) or ""
                kind = req_str(data, "kind")
                amount = req_float(data, "amount", minimum=0)
                cur = conn.execute(
                    "INSERT INTO expenses (centre_id, date_ad, date_bs, kind, amount, note, created_by) VALUES (?,?,?,?,?,?,?)",
                    (centre, date_ad, date_bs, kind, to_paisa(amount), req_str(data, "note", required=False), user["username"]))
                audit(conn, user["username"], "add-expense", "%s %s on %s" % (kind, amount, date_ad))
                conn.commit()
                return self._json({"ok": True, "id": cur.lastrowid})
            if path == "/api/reverse-payment":
                # v3: a wrong farmer payment is reversed like a
                # collection: the original is marked reversed and a
                # matching negative payment is kept, so the audit log
                # keeps both and the bill is correct again. v2 had no
                # reversal; the only fix was a manual adjustment.
                try:
                    pid = int(data.get("payment_id"))
                except (TypeError, ValueError):
                    raise ApiError(400, "payment_id must be a whole number")
                row = conn.execute("SELECT * FROM payments WHERE id=? AND status='active'", (pid,)).fetchone()
                if not row:
                    raise ApiError(404, "active payment not found")
                if row["reversal_of"] is not None:
                    raise ApiError(400, "a reversal entry cannot be reversed again")
                conn.execute("UPDATE payments SET status='reversed' WHERE id=?", (row["id"],))
                cur = conn.execute(
                    """INSERT INTO payments
                       (farmer_id, date_ad, date_bs, amount, method, ref, status, reversal_of)
                       VALUES (?,?,?,?,?,?,'active',?)""",
                    (row["farmer_id"], row["date_ad"], row["date_bs"], -int(row["amount"]),
                     row["method"], "reversal of #%s" % row["id"], row["id"]))
                audit(conn, user["username"], "reverse-payment",
                      "payment=%s farmer=%s date=%s amount=%s" % (
                          row["id"], row["farmer_id"], row["date_ad"], from_paisa(row["amount"])))
                conn.commit()
                return self._json({"ok": True, "reversal_id": cur.lastrowid})
            if path == "/api/sessions/revoke":
                token_hash = req_str(data, "token_hash")
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
                conn.commit()
                return self._json({"ok": True})
            if path == "/api/change-password":
                self._require_admin(user)
                username = req_str(data, "username")
                new_pw = str(data.get("new_password", ""))
                if len(new_pw) < 8:
                    raise ApiError(400, "new password must be at least 8 characters")
                from dudh_hisab.security import hash_password
                salt, digest = hash_password(new_pw)
                cur = conn.execute("UPDATE users SET salt=?, password_hash=? WHERE username=?", (salt, digest, username))
                if cur.rowcount == 0:
                    raise ApiError(404, "user not found")
                conn.execute("DELETE FROM sessions WHERE username=?", (username,))
                audit(conn, user["username"], "change-password", username)
                conn.commit()
                return self._json({"ok": True})
            raise ApiError(404, "not found")
        except ApiError:
            raise
        except sqlite3.IntegrityError as e:
            raise ApiError(400, "invalid data: %s" % str(e))
        finally:
            conn.close()

    def _login(self, data):
        username = str(data.get("username", "")).strip()
        password = str(data.get("password", ""))
        if not username or not password:
            raise ApiError(400, "username and password are required")
        client = self._client()
        if not login_allowed(username, client):
            raise ApiError(429, "too many failed logins from this address, try again in 15 minutes")
        conn = connect(self.db_path)
        try:
            purge_expired_sessions(conn)
            row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not row or not check_password(password, row["salt"], row["password_hash"]):
                record_failed_login(username, client)
                raise ApiError(401, "wrong username or password")
            clear_failed_logins(username, client)
            token = new_session_token()
            conn.execute("INSERT INTO sessions (token_hash, username, expires_at) VALUES (?,?,?)",
                         (hash_token(token), username, int(time.time()) + 12 * 3600))
            conn.commit()
            return self._json({"ok": True, "username": username, "role": row["role"]},
                              headers={"Set-Cookie": "session=%s; HttpOnly; Path=/; SameSite=Lax" % token})
        finally:
            conn.close()

    def _simple_insert(self, conn, user, data, table, fields, centre_scoped=False):
        centre = self._centre(conn, data=data) if centre_scoped else None
        farmer = self._farmer(conn, data.get("farmer_id"), centre)
        if not farmer["active"]:
            raise ApiError(400, "farmer %s is inactive" % farmer["code"])
        values = []
        for f in fields:
            if f == "farmer_id":
                values.append(farmer["id"])
            elif f == "date_ad":
                values.append(parse_ad(data.get("date_ad"), "date_ad"))
            elif f == "date_bs":
                # v3: auto-fill BS from AD like collections do. v2 left
                # deductions and payments with a blank BS unless the
                # operator typed one.
                bs = parse_bs(data.get("date_bs", ""))
                if not bs:
                    bs = ad_to_bs(values[fields.index("date_ad")]) or ""
                values.append(bs)
            elif f == "amount":
                values.append(to_paisa(req_float(data, "amount", minimum=0)))
            elif f == "kind":
                values.append(req_enum(data, "kind", DEDUCTION_KINDS))
            elif f == "method":
                values.append(req_enum(data, "method", PAYMENT_METHODS))
            else:
                values.append(req_str(data, f, required=False))
        cols = ",".join(fields)
        marks = ",".join("?" * len(fields))
        cur = conn.execute("INSERT INTO %s (%s) VALUES (%s)" % (table, cols, marks), values)
        audit(conn, user["username"], "insert-" + table,
              "farmer=%s date=%s amount=%s" % (farmer["code"], values[fields.index("date_ad")], req_float(data, "amount", minimum=0)))
        conn.commit()
        return self._json({"ok": True, "id": cur.lastrowid})

    def _add_farmer(self, conn, user, data):
        centre = self._centre(conn, data=data)
        name = req_str(data, "name")
        code = req_str(data, "code")
        milk_type = req_enum(data, "milk_type", MILK_TYPES)
        phone = validate_phone(data.get("phone", ""))
        try:
            cur = conn.execute(
                "INSERT INTO farmers (centre_id, code, name, phone, milk_type) VALUES (?,?,?,?,?)",
                (centre, code, name, phone, milk_type))
        except sqlite3.IntegrityError:
            raise ApiError(400, "farmer code already exists in this centre")
        audit(conn, user["username"], "add-farmer", "%s %s" % (code, name))
        conn.commit()
        return self._json({"ok": True, "id": cur.lastrowid})

    def _update_farmer(self, conn, user, data):
        farmer = self._farmer(conn, data.get("farmer_id"))
        name = req_str(data, "name", required=False) or farmer["name"]
        phone = validate_phone(data.get("phone", farmer["phone"] or ""))
        milk_type = data.get("milk_type") or farmer["milk_type"]
        if milk_type not in MILK_TYPES:
            raise ApiError(400, "milk_type must be cow or buffalo")
        active = data.get("active")
        if active is not None:
            active = 1 if active in (1, True, "1", "true") else 0
        else:
            active = farmer["active"]
        conn.execute("UPDATE farmers SET name=?, phone=?, milk_type=?, active=? WHERE id=?",
                     (name, phone, milk_type, active, farmer["id"]))
        audit(conn, user["username"], "update-farmer",
              "%s active=%s" % (farmer["code"], active))
        conn.commit()
        return self._json({"ok": True})

    def _add_collection(self, conn, user, data):
        centre = self._centre(conn, data=data)
        farmer = self._farmer(conn, data.get("farmer_id"), centre)
        if not farmer["active"]:
            raise ApiError(400, "farmer %s is inactive, activate them first" % farmer["code"])
        date_ad = parse_ad(data.get("date_ad"), "date_ad")
        date_bs = parse_bs(data.get("date_bs", ""))
        if not date_bs:
            date_bs = ad_to_bs(date_ad) or ""
        shift = req_enum(data, "shift", ("morning", "evening"))
        litres = req_float(data, "litres")
        fat = opt_float(data, "fat")
        snf = opt_float(data, "snf")
        clr = opt_float(data, "clr")
        milk_type = farmer["milk_type"]
        validate_quality(milk_type, litres, fat=fat, snf=snf, clr=clr)
        dup = conn.execute(
            "SELECT id FROM collections WHERE farmer_id=? AND date_ad=? AND shift=? AND status='active'",
            (farmer["id"], date_ad, shift)).fetchone()
        if dup:
            raise ApiError(409, "this farmer already has an active %s entry for %s; reverse it first" % (shift, date_ad))
        chart = active_rate(conn, centre, milk_type, date_ad)
        if not chart:
            raise ApiError(400, "no rate chart for %s milk on %s" % (milk_type, date_ad))
        if chart["method"] == "FAT_CLR" and clr is not None:
            snf = snf_from_clr(clr, fat)
        # v3: rate and amount are computed and stored in integer
        # paisa; the API still returns NPR floats.
        rate_paisa = rate_paisa_per_litre(chart["method"], fat=fat, snf=snf, clr=clr,
                                          fat_rate=chart["fat_rate"], snf_rate=chart["snf_rate"],
                                          fixed_rate=chart["fixed_rate"],
                                          incentive_per_litre=chart["incentive_per_litre"])
        amount_paisa = amount_paisa_for(litres, rate_paisa)
        cur = conn.execute(
            """INSERT INTO collections
               (centre_id, farmer_id, date_ad, date_bs, shift, milk_type, litres, fat, snf, clr,
                rate_per_litre, amount, created_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (centre, farmer["id"], date_ad, date_bs, shift, milk_type,
             litres, fat, snf, clr, rate_paisa, amount_paisa, user["username"]))
        audit(conn, user["username"], "add-collection",
              "farmer=%s date=%s shift=%s litres=%s fat=%s snf=%s rate=%s amount=%s" % (
                  farmer["code"], date_ad, shift, litres, fat, snf, from_paisa(rate_paisa), from_paisa(amount_paisa)))
        conn.commit()
        return self._json({"ok": True, "id": cur.lastrowid, "rate_per_litre": from_paisa(rate_paisa),
                           "amount": from_paisa(amount_paisa), "date_bs": date_bs, "snf_used": snf})

    def _reverse_collection(self, conn, user, data):
        try:
            cid = int(data.get("collection_id"))
        except (TypeError, ValueError):
            raise ApiError(400, "collection_id must be a whole number")
        row = conn.execute("SELECT * FROM collections WHERE id=? AND status='active'", (cid,)).fetchone()
        if not row:
            raise ApiError(404, "active collection not found")
        if row["reversal_of"] is not None:
            raise ApiError(400, "a reversal entry cannot be reversed again")
        conn.execute("UPDATE collections SET status='reversed' WHERE id=?", (row["id"],))
        cur = conn.execute(
            """INSERT INTO collections
               (centre_id, farmer_id, date_ad, date_bs, shift, milk_type, litres, fat, snf, clr,
                rate_per_litre, amount, status, reversal_of, created_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'active', ?, ?)""",
            (row["centre_id"], row["farmer_id"], row["date_ad"], row["date_bs"], row["shift"],
             row["milk_type"], -float(row["litres"]), row["fat"], row["snf"], row["clr"],
             row["rate_per_litre"], -int(row["amount"]), row["id"], user["username"]))
        audit(conn, user["username"], "reverse-collection",
              "collection=%s farmer=%s date=%s shift=%s litres=%s amount=%s" % (
                  row["id"], row["farmer_id"], row["date_ad"], row["shift"], row["litres"], from_paisa(row["amount"])))
        conn.commit()
        return self._json({"ok": True, "reversal_id": cur.lastrowid})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default=DB_PATH)
    args = parser.parse_args()
    Handler.db_path = args.db
    os.makedirs(os.path.dirname(args.db) or ".", exist_ok=True)
    if not os.path.exists(args.db):
        seed(args.db)
    else:
        init_db(args.db)
        conn = connect(args.db)
        try:
            purge_expired_sessions(conn)
        finally:
            conn.close()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("Dudh Hisab v3 running at http://127.0.0.1:%d  db=%s" % (args.port, args.db))
    print("Login users: admin, collector. Set DUDH_ADMIN_PASSWORD and DUDH_COLLECTOR_PASSWORD before first run, or use the generated passwords printed during seeding.")
    server.serve_forever()


if __name__ == "__main__":
    main()
