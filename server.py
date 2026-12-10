"""Dudh Hisab server. Python standard library only, no dependencies.

Run:
  python3 server.py            (seeds data/dudh.db on first run, port 8000)
  python3 server.py --port 8080 --db data/dudh.db

Default login after seeding: admin and collector. Set their passwords
with DUDH_ADMIN_PASSWORD and DUDH_COLLECTOR_PASSWORD before the first
run, or the seed prints a random generated password once. Never run
with a published or shared password. The server
binds to 127.0.0.1 only, so it is a local tool for one centre computer
or one phone hotspot, not a public website.
"""

import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from dudh_hisab.billing import buyer_dues, cycle_bill
from dudh_hisab.rate import amount_for, rate_per_litre, snf_from_clr, validate_quality
from dudh_hisab.security import (
    check_password, clear_failed_logins, hash_token, login_allowed,
    new_session_token, record_failed_login,
)
from dudh_hisab.seed import seed
from dudh_hisab.store import audit, connect, init_db

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "data", "dudh.db")


def rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def active_rate(conn, centre_id, milk_type, on_date):
    charts = rows(conn,
        "SELECT * FROM rate_charts WHERE centre_id=? AND milk_type=? AND effective_from<=? ORDER BY effective_from DESC",
        (centre_id, milk_type, on_date))
    return charts[0] if charts else None


class Handler(BaseHTTPRequestHandler):
    db_path = DB_PATH

    def log_message(self, *args):
        pass

    def _json(self, obj, status=200, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, message):
        self._json({"error": message}, status=status)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode())
        except Exception:
            return {}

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
            user = conn.execute("SELECT username, role FROM users WHERE username=?",
                                (row["username"],)).fetchone()
            return dict(user) if user else None
        finally:
            conn.close()

    def _require_user(self):
        user = self._user()
        if not user:
            self._error(401, "login required")
            return None
        return user

    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        if path == "/":
            return self._serve_file("templates/index.html", "text/html")
        if path == "/api/health":
            return self._json({"ok": True, "app": "dudh-hisab"})
        user = self._require_user()
        if not user:
            return
        conn = connect(self.db_path)
        try:
            if path == "/api/me":
                return self._json(user)
            if path == "/api/centres":
                return self._json(rows(conn, "SELECT * FROM centres ORDER BY id"))
            if path == "/api/farmers":
                centre = qs.get("centre_id", ["1"])[0]
                return self._json(rows(conn,
                    "SELECT * FROM farmers WHERE centre_id=? ORDER BY code", (centre,)))
            if path == "/api/collections":
                centre = qs.get("centre_id", ["1"])[0]
                limit = int(qs.get("limit", ["100"])[0])
                return self._json(rows(conn,
                    """SELECT c.*, f.name AS farmer_name, f.code AS farmer_code
                       FROM collections c JOIN farmers f ON f.id=c.farmer_id
                       WHERE c.centre_id=? AND c.status='active'
                       ORDER BY c.date_ad DESC, c.id DESC LIMIT ?""", (centre, limit)))
            if path == "/api/bills":
                centre = qs.get("centre_id", ["1"])[0]
                start, end = qs["start"][0], qs["end"][0]
                farmers = rows(conn, "SELECT * FROM farmers WHERE centre_id=? ORDER BY code", (centre,))
                out = []
                for f in farmers:
                    cols = rows(conn,
                        "SELECT date_ad, litres, amount FROM collections WHERE farmer_id=? AND status='active'",
                        (f["id"],))
                    deds = rows(conn, "SELECT date_ad, amount FROM deductions WHERE farmer_id=?", (f["id"],))
                    pays = rows(conn, "SELECT date_ad, amount FROM payments WHERE farmer_id=?", (f["id"],))
                    bill = cycle_bill(cols, deds, pays, start, end)
                    if bill["litres"] or bill["opening_balance"] or bill["deductions"] or bill["payments"]:
                        out.append({"farmer": f, "bill": bill})
                return self._json(out)
            if path == "/api/buyer-dues":
                disp = rows(conn, "SELECT buyer_name, amount FROM dispatches")
                pays = rows(conn, "SELECT buyer_name, amount FROM buyer_payments")
                return self._json(buyer_dues(disp, pays))
            if path == "/api/dispatches":
                return self._json(rows(conn, "SELECT * FROM dispatches ORDER BY date_ad DESC LIMIT 50"))
            if path == "/api/statement":
                farmer_id = qs["farmer_id"][0]
                start, end = qs["start"][0], qs["end"][0]
                farmer = conn.execute("SELECT * FROM farmers WHERE id=?", (farmer_id,)).fetchone()
                if not farmer:
                    return self._error(404, "farmer not found")
                cols = rows(conn,
                    "SELECT * FROM collections WHERE farmer_id=? AND status='active' AND date_ad BETWEEN ? AND ? ORDER BY date_ad, shift",
                    (farmer_id, start, end))
                all_cols = rows(conn, "SELECT date_ad, litres, amount FROM collections WHERE farmer_id=? AND status='active'", (farmer_id,))
                deds = rows(conn, "SELECT date_ad, amount FROM deductions WHERE farmer_id=?", (farmer_id,))
                pays = rows(conn, "SELECT date_ad, amount FROM payments WHERE farmer_id=?", (farmer_id,))
                bill = cycle_bill(all_cols, deds, pays, start, end)
                return self._json({"farmer": dict(farmer), "collections": cols, "bill": bill, "start": start, "end": end})
            if path == "/api/export/bills.csv":
                centre = qs.get("centre_id", ["1"])[0]
                start, end = qs["start"][0], qs["end"][0]
                farmers = rows(conn, "SELECT * FROM farmers WHERE centre_id=? ORDER BY code", (centre,))
                lines = ["farmer_code,farmer_name,milk_type,litres,earned,deductions,payments,opening_balance,closing_balance"]
                for f in farmers:
                    cols = rows(conn, "SELECT date_ad, litres, amount FROM collections WHERE farmer_id=? AND status='active'", (f["id"],))
                    deds = rows(conn, "SELECT date_ad, amount FROM deductions WHERE farmer_id=?", (f["id"],))
                    pays = rows(conn, "SELECT date_ad, amount FROM payments WHERE farmer_id=?", (f["id"],))
                    b = cycle_bill(cols, deds, pays, start, end)
                    lines.append("%s,%s,%s,%s,%s,%s,%s,%s,%s" % (
                        f["code"], f["name"], f["milk_type"], b["litres"], b["earned"],
                        b["deductions"], b["payments"], b["opening_balance"], b["closing_balance"]))
                body = ("\n".join(lines) + "\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Disposition", "attachment; filename=bills.csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            return self._error(404, "not found")
        finally:
            conn.close()

    def _serve_file(self, rel, ctype):
        path = os.path.join(BASE, rel)
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        data = self._read_json()
        if path == "/api/login":
            username = str(data.get("username", "")).strip()
            password = str(data.get("password", ""))
            if not login_allowed(username):
                return self._error(429, "too many failed logins, try again in 15 minutes")
            conn = connect(self.db_path)
            try:
                row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
                if not row or not check_password(password, row["salt"], row["password_hash"]):
                    record_failed_login(username)
                    return self._error(401, "wrong username or password")
                clear_failed_logins(username)
                token = new_session_token()
                conn.execute("INSERT INTO sessions (token_hash, username, expires_at) VALUES (?,?,?)",
                             (hash_token(token), username, int(time.time()) + 12 * 3600))
                conn.commit()
                return self._json({"ok": True, "username": username, "role": row["role"]},
                                  headers={"Set-Cookie": "session=%s; HttpOnly; Path=/; SameSite=Lax" % token})
            finally:
                conn.close()
        user = self._require_user()
        if not user:
            return
        conn = connect(self.db_path)
        try:
            if path == "/api/logout":
                return self._json({"ok": True})
            if path == "/api/collections":
                return self._add_collection(conn, user, data)
            if path == "/api/reverse-collection":
                return self._reverse_collection(conn, user, data)
            if path == "/api/farmers":
                return self._add_farmer(conn, user, data)
            if path == "/api/deductions":
                return self._simple_insert(conn, user, data, "deductions",
                    ("farmer_id", "date_ad", "date_bs", "kind", "amount", "note"))
            if path == "/api/payments":
                return self._simple_insert(conn, user, data, "payments",
                    ("farmer_id", "date_ad", "date_bs", "amount", "method", "ref"))
            if path == "/api/dispatches":
                litres = float(data["litres"]); rate = float(data["rate_per_litre"])
                if litres <= 0 or rate <= 0:
                    return self._error(400, "litres and rate must be positive")
                cur = conn.execute(
                    "INSERT INTO dispatches (centre_id, buyer_name, date_ad, date_bs, litres, rate_per_litre, amount) VALUES (?,?,?,?,?,?,?)",
                    (data.get("centre_id", 1), data["buyer_name"], data["date_ad"],
                     data.get("date_bs", ""), litres, rate, round(litres * rate, 2)))
                audit(conn, user["username"], "dispatch", "buyer=%s litres=%s" % (data["buyer_name"], litres))
                conn.commit()
                return self._json({"ok": True, "id": cur.lastrowid})
            if path == "/api/buyer-payments":
                if float(data["amount"]) <= 0:
                    return self._error(400, "amount must be positive")
                cur = conn.execute(
                    "INSERT INTO buyer_payments (buyer_name, date_ad, date_bs, amount, method, ref) VALUES (?,?,?,?,?,?)",
                    (data["buyer_name"], data["date_ad"], data.get("date_bs", ""),
                     float(data["amount"]), data.get("method", "bank"), data.get("ref", "")))
                audit(conn, user["username"], "buyer-payment", "buyer=%s amount=%s" % (data["buyer_name"], data["amount"]))
                conn.commit()
                return self._json({"ok": True, "id": cur.lastrowid})
            return self._error(404, "not found")
        except (ValueError, KeyError) as exc:
            return self._error(400, str(exc))
        finally:
            conn.close()

    def _simple_insert(self, conn, user, data, table, fields):
        values = []
        for f in fields:
            v = data.get(f, "")
            if f == "amount" and float(v) <= 0:
                return self._error(400, "amount must be positive")
            values.append(v)
        cols = ",".join(fields)
        marks = ",".join("?" * len(fields))
        cur = conn.execute("INSERT INTO %s (%s) VALUES (%s)" % (table, cols, marks), values)
        audit(conn, user["username"], "insert-" + table, str(values))
        conn.commit()
        return self._json({"ok": True, "id": cur.lastrowid})

    def _add_farmer(self, conn, user, data):
        name = str(data.get("name", "")).strip()
        code = str(data.get("code", "")).strip()
        if not name or not code or data.get("milk_type") not in ("cow", "buffalo"):
            return self._error(400, "name, code and milk_type cow or buffalo are required")
        try:
            cur = conn.execute(
                "INSERT INTO farmers (centre_id, code, name, phone, milk_type) VALUES (?,?,?,?,?)",
                (data.get("centre_id", 1), code, name, data.get("phone", ""), data["milk_type"]))
        except Exception:
            return self._error(400, "farmer code already exists in this centre")
        audit(conn, user["username"], "add-farmer", code)
        conn.commit()
        return self._json({"ok": True, "id": cur.lastrowid})

    def _add_collection(self, conn, user, data):
        centre_id = data.get("centre_id", 1)
        farmer_id = int(data["farmer_id"])
        date_ad = data["date_ad"]
        shift = data["shift"]
        litres = float(data["litres"])
        fat = float(data["fat"]) if data.get("fat") not in (None, "") else None
        snf = float(data["snf"]) if data.get("snf") not in (None, "") else None
        clr = float(data["clr"]) if data.get("clr") not in (None, "") else None
        farmer = conn.execute("SELECT milk_type FROM farmers WHERE id=?", (farmer_id,)).fetchone()
        if not farmer:
            return self._error(404, "farmer not found")
        milk_type = farmer["milk_type"]
        validate_quality(milk_type, litres, fat=fat, snf=snf, clr=clr)
        dup = conn.execute(
            "SELECT id FROM collections WHERE farmer_id=? AND date_ad=? AND shift=? AND status='active'",
            (farmer_id, date_ad, shift)).fetchone()
        if dup:
            return self._error(409, "this farmer already has an active %s entry for %s; reverse it first" % (shift, date_ad))
        chart = active_rate(conn, centre_id, milk_type, date_ad)
        if not chart:
            return self._error(400, "no rate chart for %s milk on %s" % (milk_type, date_ad))
        if chart["method"] == "FAT_CLR" and clr is not None and snf is None:
            snf = snf_from_clr(clr, fat)
        rate = rate_per_litre(chart["method"], fat=fat, snf=snf, clr=clr,
                              fat_rate=chart["fat_rate"], snf_rate=chart["snf_rate"],
                              fixed_rate=chart["fixed_rate"],
                              incentive_per_litre=chart["incentive_per_litre"])
        cur = conn.execute(
            """INSERT INTO collections
               (centre_id, farmer_id, date_ad, date_bs, shift, milk_type, litres, fat, snf, clr,
                rate_per_litre, amount, created_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (centre_id, farmer_id, date_ad, data.get("date_bs", ""), shift, milk_type,
             litres, fat, snf, clr, rate, amount_for(litres, rate), user["username"]))
        audit(conn, user["username"], "add-collection",
              "farmer=%s litres=%s rate=%s" % (farmer_id, litres, rate))
        conn.commit()
        return self._json({"ok": True, "id": cur.lastrowid, "rate_per_litre": rate,
                           "amount": amount_for(litres, rate)})

    def _reverse_collection(self, conn, user, data):
        row = conn.execute("SELECT * FROM collections WHERE id=? AND status='active'",
                           (int(data["collection_id"]),)).fetchone()
        if not row:
            return self._error(404, "active collection not found")
        conn.execute("UPDATE collections SET status='reversed' WHERE id=?", (row["id"],))
        cur = conn.execute(
            """INSERT INTO collections
               (centre_id, farmer_id, date_ad, date_bs, shift, milk_type, litres, fat, snf, clr,
                rate_per_litre, amount, status, reversal_of, created_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'active', ?, ?)""",
            (row["centre_id"], row["farmer_id"], row["date_ad"], row["date_bs"], row["shift"],
             row["milk_type"], -float(row["litres"]), row["fat"], row["snf"], row["clr"],
             row["rate_per_litre"], -float(row["amount"]), row["id"], user["username"]))
        audit(conn, user["username"], "reverse-collection", "collection=%s" % row["id"])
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
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("Dudh Hisab running at http://127.0.0.1:%d  db=%s" % (args.port, args.db))
    print("Login users: admin, collector. Set DUDH_ADMIN_PASSWORD and DUDH_COLLECTOR_PASSWORD before first run, or use the generated passwords printed during seeding.")
    server.serve_forever()


if __name__ == "__main__":
    main()
