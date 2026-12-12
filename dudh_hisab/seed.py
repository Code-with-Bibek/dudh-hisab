"""Seed sample data: one centre, 12 farmers, 14 days of collections.

Run: python3 -m dudh_hisab.seed [db path]
Default db path is data/dudh.db. Safe to rerun on an empty db only;
it refuses to seed a db that already has farmers.
"""

import os
import random
import secrets
import sys
from datetime import date, timedelta

from .bs import ad_to_bs
from .money import to_paisa
from .rate import amount_paisa_for, rate_paisa_per_litre, snf_from_clr, validate_quality
from .security import hash_password
from .store import connect, init_db

FARMERS = [
    ("F001", "Sita Sharma", "cow"), ("F002", "Ram Thapa", "cow"),
    ("F003", "Maya Gurung", "buffalo"), ("F004", "Hari KC", "cow"),
    ("F005", "Laxmi Rai", "buffalo"), ("F006", "Bikash Tamang", "cow"),
    ("F007", "Sunita Magar", "cow"), ("F008", "Dipak Yadav", "buffalo"),
    ("F009", "Kamala Basnet", "cow"), ("F010", "Nabin Shrestha", "cow"),
    ("F011", "Anita Poudel", "buffalo"), ("F012", "Suresh Adhikari", "cow"),
]


def seed(path):
    init_db(path)
    conn = connect(path)
    try:
        if conn.execute("SELECT COUNT(*) FROM farmers").fetchone()[0]:
            print("already seeded, refusing to add duplicate sample data")
            return
        # Sample logins only. Passwords come from the environment, or a
        # random one is generated per seed and printed once. Never ship
        # a known default password.
        admin_password = os.environ.get("DUDH_ADMIN_PASSWORD") or secrets.token_urlsafe(16)
        collector_password = os.environ.get("DUDH_COLLECTOR_PASSWORD") or secrets.token_urlsafe(16)
        if not os.environ.get("DUDH_ADMIN_PASSWORD"):
            print("Generated admin password (save it, it is shown once): %s" % admin_password)
        if not os.environ.get("DUDH_COLLECTOR_PASSWORD"):
            print("Generated collector password (save it, it is shown once): %s" % collector_password)
        # Centre first: v3 users carry a centre_id foreign key, so the
        # centre must exist before the users who belong to it.
        cur = conn.execute(
            "INSERT INTO centres (name, location, phone) VALUES (?,?,?)",
            ("Shree Dudh Sankalan Kendra", "Bharatpur, Chitwan", "9845000001"),
        )
        centre_id = cur.lastrowid
        salt, digest = hash_password(admin_password)
        conn.execute(
            "INSERT INTO users (username, salt, password_hash, role, centre_id) VALUES (?,?,?,?,?)",
            ("admin", salt, digest, "admin", centre_id),
        )
        salt2, digest2 = hash_password(collector_password)
        conn.execute(
            "INSERT INTO users (username, salt, password_hash, role, centre_id) VALUES (?,?,?,?,?)",
            ("collector", salt2, digest2, "collector", centre_id),
        )
        for milk_type, fat_rate, snf_rate in (("cow", 12.0, 2.0), ("buffalo", 13.0, 2.2)):
            conn.execute(
                """INSERT INTO rate_charts
                   (centre_id, milk_type, method, fat_rate, snf_rate, effective_from)
                   VALUES (?,?,?,?,?,?)""",
                (centre_id, milk_type, "FAT_SNF", to_paisa(fat_rate), to_paisa(snf_rate), "2026-11-25"),
            )
        random.seed(42)
        start = date(2026, 11, 25)
        farmer_ids = {}
        for code, name, milk_type in FARMERS:
            cur = conn.execute(
                "INSERT INTO farmers (centre_id, code, name, phone, milk_type) VALUES (?,?,?,?,?)",
                (centre_id, code, name, "98%08d" % random.randint(10000000, 99999999), milk_type),
            )
            farmer_ids[code] = cur.lastrowid
        for day in range(14):
            day_date = start + timedelta(days=day)
            bs = ad_to_bs(day_date) or ""
            for code, name, milk_type in FARMERS:
                if random.random() < 0.12:
                    continue
                for shift in ("morning", "evening"):
                    if random.random() < 0.08:
                        continue
                    litres = round(random.uniform(4, 18), 1) if milk_type == "cow" else round(random.uniform(3, 12), 1)
                    fat = round(random.uniform(3.8, 4.6), 1) if milk_type == "cow" else round(random.uniform(6.0, 7.2), 1)
                    snf = round(random.uniform(8.2, 8.9), 1) if milk_type == "cow" else round(random.uniform(8.8, 9.4), 1)
                    validate_quality(milk_type, litres, fat=fat, snf=snf)
                    fat_rate, snf_rate = (12.0, 2.0) if milk_type == "cow" else (13.0, 2.2)
                    rate_paisa = rate_paisa_per_litre("FAT_SNF", fat=fat, snf=snf, fat_rate=fat_rate, snf_rate=snf_rate)
                    conn.execute(
                        """INSERT INTO collections
                           (centre_id, farmer_id, date_ad, date_bs, shift, milk_type,
                            litres, fat, snf, rate_per_litre, amount, created_by)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (centre_id, farmer_ids[code], day_date.isoformat(), bs, shift,
                         milk_type, litres, fat, snf, rate_paisa, amount_paisa_for(litres, rate_paisa), "admin"),
                    )
        # Deductions and a payment in the cycle, so bills are not trivial.
        conn.execute(
            "INSERT INTO deductions (farmer_id, date_ad, date_bs, kind, amount, note) VALUES (?,?,?,?,?,?)",
            (farmer_ids["F003"], "2026-11-30", "2083-08-14", "feed", to_paisa(2500.0), "Cattle feed, November"),
        )
        conn.execute(
            "INSERT INTO deductions (farmer_id, date_ad, date_bs, kind, amount, note) VALUES (?,?,?,?,?,?)",
            (farmer_ids["F001"], "2026-12-02", "2083-08-16", "advance", to_paisa(5000.0), "Advance against December milk"),
        )
        conn.execute(
            "INSERT INTO payments (farmer_id, date_ad, date_bs, amount, method, ref) VALUES (?,?,?,?,?,?)",
            (farmer_ids["F001"], "2026-12-05", "2083-08-19", to_paisa(8000.0), "esewa", "ESW-1001"),
        )
        # Dispatches to buyers: DDC pays part, private dairy pays nothing yet.
        # This is the dues trail the research found missing in paper systems.
        conn.execute(
            "INSERT INTO dispatches (centre_id, buyer_name, date_ad, date_bs, litres, rate_per_litre, amount) VALUES (?,?,?,?,?,?,?)",
            (centre_id, "Dairy Development Corporation", "2026-12-05", "2083-08-19", 1800.0, to_paisa(72.0), to_paisa(129600.0)),
        )
        conn.execute(
            "INSERT INTO dispatches (centre_id, buyer_name, date_ad, date_bs, litres, rate_per_litre, amount) VALUES (?,?,?,?,?,?,?)",
            (centre_id, "Chitwan Private Dairy", "2026-12-06", "2083-08-20", 950.0, to_paisa(74.0), to_paisa(70300.0)),
        )
        conn.execute(
            "INSERT INTO buyer_payments (buyer_name, date_ad, date_bs, amount, method, ref) VALUES (?,?,?,?,?,?)",
            ("Dairy Development Corporation", "2026-12-08", "2083-08-22", to_paisa(60000.0), "bank", "DDC-5521"),
        )
        conn.commit()
        print("seeded %s" % path)
    finally:
        conn.close()


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join("data", "dudh.db")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    seed(path)
