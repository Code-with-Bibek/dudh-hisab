# Dudh Hisab

Milk collection and farmer payment ledger for Nepali dairy cooperatives

## What problem this solves

A Nepali dairy collection centre takes milk twice a day from dozens of farmers, tests fat and SNF, prices each delivery by quality, and pays farmers every 10 days. Most small centres still do this in paper books. The research behind this project found, in published sources from 2026:

* More than 1,700 dairy cooperatives in Nepal, with 200 to 2,000 farmer members each, and about 600,000 cooperative affiliated farmers supplying about 1.2 million litres a day.
* Paper milk sheets with 12 to 18 percent data entry errors, rate disputes, 2 to 3 extra hours of daily reconciliation, and up to 22 percent payment delays at one large cooperative before it digitised.
* About Rs 3.5 billion in unpaid milk dues in September 2026, owed by the Dairy Development Corporation and private dairies to cooperatives, which then could not pay farmers. Farmers protested nationwide.
* Full dairy ERP systems exist for large processors, and cheap Indian milk apps exist for Indian village centres, but neither is built for a small Nepali centre: Bikram Sambat dates, Nepali language, NPR, eSewa and Khalti payments, cow and buffalo rate charts, and the centre to buyer dues trail.

Dudh Hisab is built for the small centre, not the large plant. It does one job well: every litre is recorded once, priced by the centre's own rate chart, and traceable from the farmer to the buyer to the payment.

## What it does

* Fast morning and evening collection entry, with fat, SNF or CLR, cow and buffalo priced separately.
* Rate charts versioned by date, so an old slip keeps its old rate. Methods: fat only, fat and SNF, fat and CLR (SNF derived by the Richmond formula), or a fixed rate per litre.
* Farmer bills for 10, 15 or 30 day cycles, with opening balance, deductions for feed, advance and loans, payments by cash, bank, eSewa or Khalti, and a closing balance. The same billing rule is used by the web page, the farmer statement and the CSV export, so they can never disagree. Bulk payment pays every farmer their closing balance for a cycle in one action, and running it twice for the same cycle pays nobody twice.
* Buyer dispatch and dues: litres sent to DDC or a private dairy, the amount receivable, payments received, and the amount still owed, per buyer. This is the trail that paper books lose.
* Farmer statements for a cycle, printable and shareable, with BS dates from the verified 2083 lookup table (see `dudh_hisab/bs.py`).
* Dashboard with real numbers from the database only: today by shift, farmers served, cycle totals, farmer liability, buyer dues, trends, alerts for missing farmers and odd fat. Cow and buffalo are split out on the dashboard and in the bills CSV.
* Daily reconciliation ("Close the day" on the dashboard): litres and money collected vs dispatched for the day, farmers expected vs served, missing farmers, and odd fat entries, so the day can be checked before it is closed.
* Rapid collection entry with farmer search by code, name or phone, live rate preview before saving, and quick farmer creation.
* Farmer management: search, filter, activate and deactivate (inactive farmers cannot receive collections).
* Rate chart management from the UI, bulk payment of a whole cycle, buyer dues ageing, centre expenses, audit log view, session list and revoke, password change.
* Backup download and restore from the UI, plus schema versioning: a v1 database is migrated to v2 in place (see `dudh_hisab/store.py` migrate). Restore is recorded in the audit log. Backups are the plain SQLite file; the server keeps short-lived connections, so the file always holds the latest writes.
* No deletes. A wrong entry is reversed with a matching negative entry, and both stay in the audit log. A reversal entry cannot be reversed again. A wrong farmer payment has no reversal yet; correct it with a matching adjustment and see the roadmap.

## Reports

Every report below is built from the same billing rule and the same database, so the screen, the statement and the CSV agree.

* Daily: dashboard for any date (today by shift, farmers served, cycle totals, buyer dues), plus the "Close the day" reconciliation (collected vs dispatched, missing farmers, odd fat).
* Weekly and monthly: the bills endpoint and the CSV export take any start and end date, so a 7-day or 30-day cycle is the same report with different dates.
* Farmer-wise: bills table, per-farmer statement (collections, deductions, payments, closing balance), and the CSV export, which carries farmer code, name and milk type on every row.
* Cow vs buffalo: dashboard split for today and for the cycle, and the milk_type column in the bills CSV.
* Quality: odd-fat alerts on the dashboard and in reconciliation, and fat/SNF/CLR on every collection row and statement.
* Payments: recent deductions and payments on the Billing tab, per-farmer payments on the statement, bulk payment summary.
* Buyer dues: per-buyer totals and ageing (0-30, 31-60, over 60 days) on the Buyer Management and Reports tabs.
* Expenses: centre expenses by date and kind on the Expenses tab, with the cycle total on the dashboard.
* CSV export: bills for any cycle, quoted with the csv module, so a name with a comma does not break the file.
* Offline first. Runs on one computer with no internet. Data is a single SQLite file that can be copied as a backup.

## What it deliberately does not do

* No core banking, no loans underwriting, no cooperative share accounting. Those are regulated and already served by larger systems. This tool records milk money only.
* BS dates for 2083 use a verified lookup table (month lengths published by the Nepal Calendar Determination Committee, checked against three converters on 2026-12-10). Dates outside 2083 BS are entered by hand. AD stays canonical for billing; BS is display only.
* No SMS or WhatsApp sending built in. Statements are printable text the centre can share on WhatsApp itself. Sending needs a paid provider and a phone number, and is a later step, not a day one feature.
* No milk analyser or weighing scale integration yet. Entries are typed. Hardware integration is on the roadmap, after 10 centres use the typed version daily.

## Run it

Requirements: Python 3.10 or newer. No packages to install.

```sh
python3 server.py
```

Open http://127.0.0.1:8000 in a browser. The first run seeds sample data: one centre in Bharatpur, Chitwan, 12 farmers, 14 days of collections, deductions, a payment, dispatches to DDC and a private dairy, and a part payment from DDC.

Sample logins: admin and collector. Set their passwords before the first run with the environment variables `DUDH_ADMIN_PASSWORD` and `DUDH_COLLECTOR_PASSWORD`. If you do not set them, the seed generates a random password for each and prints it once, save it then. There is no default password. The server binds to 127.0.0.1 only. To change a password later, use Settings in the app (admin only); changing a password logs that user out everywhere. To run on another port or another database file:

```sh
python3 server.py --port 8001 --db /path/to/dudh.db
```

Or use `run.sh`, which passes its arguments through to `server.py`.

### Upgrading a v1 database

Start the v2 server with the v1 database file (or copy the v1 `data/dudh.db` over the v2 one before the first run). On startup `migrate()` upgrades it in place: it adds the `meta` table with `schema_version` 2, the `expenses` table, `centre_id` on `buyer_payments`, and corrects the v1 off-by-one BS dates (2026-11-25 AD is 2083-08-09, not 2083-08-10) only where the stored BS is blank or exactly one day after the correct date. Rows outside 2083 BS are left alone. The migration is safe to run repeatedly. Always download a backup first from Settings, or copy `data/dudh.db` by hand while the server is stopped.

### Backup

Download a backup from Settings, Backup (admin only). The file is the SQLite database; keep a copy somewhere safe, ideally off the centre computer. To restore, choose a backup `.db` file in Settings and confirm; restore replaces the current database, so download a backup first. A restore is recorded in the audit log. The backup file holds the latest writes because the server uses short-lived connections and the SQLite WAL is checkpointed when each connection closes.

Run the tests:

```sh
python3 -m unittest discover -s tests -v
```

## Project layout

* `server.py`: web server, standard library only, JSON API and HTML pages.
* `dudh_hisab/rate.py`: rate engine and quality validation.
* `dudh_hisab/billing.py`: cycle bills and buyer dues.
* `dudh_hisab/store.py`: SQLite schema, v1 to v2 migration, audit log.
* `dudh_hisab/security.py`: PBKDF2 passwords, session tokens, per username plus address login throttling.
* `dudh_hisab/bs.py`: verified 2083 BS lookup table (AD to BS and back).
* `dudh_hisab/validate.py`: shared input validation and NPR formatting.
* `dudh_hisab/seed.py`: sample data with correct BS dates.
* `templates/index.html`: phone friendly interface, no external scripts or styles, all user data escaped on render.
* `tests/test_dudh_hisab.py`: rate and billing tests (12).
* `tests/test_v2.py`: BS, validation, billing edges, and live server tests (29). The live server tests cover every audit section 4 defect, the Phase 6 fixes (collector cannot update farmers, bulk payment idempotency, daily reconciliation, dashboard cow/buffalo split, buyer payment method validation), and backup/restore round trips.

## Security basics

Passwords are hashed with PBKDF2, sessions are random tokens stored hashed with a 12 hour expiry, login is throttled after 5 failed attempts per username plus client address (so an attacker cannot lock the real admin out), expired sessions are purged on login and startup, all database queries are parameterised, all dates and enums are validated before any insert, every error returns JSON (never a dropped connection), and every write is recorded in the audit log. Roles are enforced: collectors add collections and reversals only; admin-only writes return 403 for collectors. Back up `data/dudh.db` daily. Do not expose this server to the public internet; it is a local tool for one centre.

## Roadmap

1. Real-browser click-through of every tab on Jensen's laptop, then centre interviews at 3 small centres before any price is fixed. See `release-checklist.md` in the project docs.
2. Integer-paisa money storage (currently REAL with round(x, 2); exact at seed scale, but integer paisa removes the drift class entirely). Needs a schema change and a migration, so it ships with the next schema version.
3. BS lookup table for 2084 when the Nepal calendar is published (currently 2083 only; dates outside 2083 fall back to operator-entered BS text).
4. Payment reversals: a wrong farmer payment currently needs a matching adjustment; a proper reversal endpoint like collections have is planned.
5. Farmer SMS in Nepali with the cycle total, using a local SMS provider, after the first 3 centres ask for it. SMS is a pass-through add-on at cost, never inside the base price.
6. Weighing scale and milk analyser input, starting with typed serial input, then Bluetooth where the hardware supports it.
7. Multi centre dashboard for a union that collects from several centres.
8. Export for the centre accountant, and a read only farmer view by phone number and code.
9. India, Bangladesh and Kenya localisation: same fat and SNF collection, different currency, date and payment rails.

## Licence

MIT. See LICENSE.
