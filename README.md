# Dudh Hisab

Milk collection and farmer payment ledger for Nepali dairy cooperatives

Status, stated plainly: this is a working, tested system (66 tests,
seeded sample data, runs offline on one computer), but no dairy centre
uses it yet. The next step is interviews at small centres and a pilot,
not more features. Everything below describes what the code does today.

## What problem this solves

A Nepali dairy collection centre takes milk twice a day from dozens of farmers, tests fat and SNF, prices each delivery by quality, and pays farmers every 10 days. Most small centres still do this in paper books. The research behind this project found, in published sources from 2026:

* More than 1,700 dairy cooperatives in Nepal, with 200 to 2,000 farmer members each, and about 600,000 cooperative affiliated farmers supplying about 1.2 million litres a day.
* Paper milk sheets with 12 to 18 percent data entry errors, rate disputes, 2 to 3 extra hours of daily reconciliation, and up to 22 percent payment delays at one large cooperative before it digitised.
* About Rs 3.5 billion in unpaid milk dues in September 2026, owed by the Dairy Development Corporation and private dairies to cooperatives, which then could not pay farmers. Farmers protested nationwide. The Supreme Court ordered the government to clear the dues in August 2026, and DDC cut its arrears from Rs 72 crore to Rs 20 crore by September 2026 while raising the farmer price to Rs 66 per litre.
* Full dairy ERP systems exist for large processors, and cheap Indian milk apps exist for Indian village centres, but neither is built for a small Nepali centre: Bikram Sambat dates, Nepali language, NPR, eSewa and Khalti payments, cow and buffalo rate charts, and the centre to buyer dues trail.

Dudh Hisab is built for the small centre, not the large plant. It does one job well: every litre is recorded once, priced by the centre's own rate chart, and traceable from the farmer to the buyer to the payment.

## What is new in v3

* **Integer-paisa money.** Every money value is stored as an integer number of paisa in the database and all arithmetic is done in integers. v2 stored REAL NPR with round(x, 2), which is exact at seed scale but is still binary floating point. A v2 database is migrated in place (see "Upgrading" below); all 12 seed farmers' bills are identical before and after migration, verified by test and by a live migration check.
* **Reversal billing fixed.** v2 double-counted reversals: reversing a 650 NPR collection dropped the bill by 1,300, because the billing queries excluded the original but counted the negative reversal row. v3 sums every row, so an original and its reversal net to zero. The `status` flag now only controls the list display and the duplicate-shift guard, never the sums.
* **Payment reversals.** A wrong farmer payment is reversed like a collection: the original is marked reversed and a matching negative payment is kept, so the audit log keeps both and the bill is correct again. v2 had no reversal; the only fix was a manual adjustment.
* **Buyer dues ageing is net of payments.** v2 aged the gross dispatched amount and ignored buyer payments, so a buyer who had paid most of a 70-day-old dispatch still showed the full amount as over 60 days old. v3 applies each buyer's payments to their oldest dispatches first (FIFO) and ages only what is still outstanding. Overpayment shows as a credit.
* **Bills and dashboard use SQL aggregates.** v2 loaded every farmer's full history into Python for every bills request and dashboard load: fine at 12 farmers, slow at 2,000. v3 asks SQLite for the six paisa totals per farmer in three grouped queries, using the same bill arithmetic, so the two paths can never disagree. Verified: the SQL path and the row path return identical bills for every seed farmer.
* **Centre scoping.** v2 let any logged-in user pass any centre_id and read another centre. In v3 a non-admin user can only see their own centre; admins see all centres.
* **BS dates auto-filled everywhere.** Collections auto-filled BS from AD in v2; deductions, payments, dispatches, buyer payments and expenses left it blank unless typed. v3 fills it everywhere.
* **Rate charts validated at creation.** v2 accepted a chart that priced every pour at zero and only failed later, at collection time. v3 probes a typical pour and rejects a zero-pricing chart with a clear error.
* **Backups use the SQLite backup API.** v2 copied the raw database file, which can catch the WAL mid-write if another request is writing. v3 takes a consistent snapshot even while the server runs.
* **Nepali / English toggle.** The main headings switch between bilingual and Nepali-only with the नेपाली button in the header; the choice is remembered on that computer.
* **Indexes** on the farmer ledger tables (deductions, payments, buyer payments, expenses).

## What it does

* Fast morning and evening collection entry, with fat, SNF or CLR, cow and buffalo priced separately.
* Rate charts versioned by date, so an old slip keeps its old rate. Methods: fat only, fat and SNF, fat and CLR (SNF derived by the Richmond formula), or a fixed rate per litre.
* Farmer bills for 10, 15 or 30 day cycles, with opening balance, deductions for feed, advance and loans, payments by cash, bank, eSewa or Khalti, and a closing balance. The same billing rule is used by the web page, the farmer statement and the CSV export, so they can never disagree. Bulk payment pays every farmer their closing balance for a cycle in one action, and running it twice for the same cycle pays nobody twice.
* Buyer dispatch and dues: litres sent to DDC or a private dairy, the amount receivable, payments received, and the amount still owed, per buyer, aged net of payments. This is the trail that paper books lose.
* Farmer statements for a cycle, printable and shareable, with BS dates from the verified 2083 lookup table (see `dudh_hisab/bs.py`). A reversed collection or payment shows on the statement as the original plus its matching negative entry, so the correction is visible, not hidden.
* Dashboard with real numbers from the database only: today by shift, farmers served, cycle totals, farmer liability, buyer dues, trends, alerts for missing farmers and odd fat. Cow and buffalo are split out on the dashboard and in the bills CSV.
* Daily reconciliation ("Close the day" on the dashboard): litres and money collected vs dispatched for the day, farmers expected vs served, missing farmers, and odd fat entries, so the day can be checked before it is closed.
* Rapid collection entry with farmer search by code, name or phone, live rate preview before saving, and quick farmer creation.
* Farmer management: search, filter, activate and deactivate (inactive farmers cannot receive collections).
* Rate chart management from the UI, bulk payment of a whole cycle, buyer dues ageing, centre expenses, audit log view, session list and revoke, password change.
* Backup download and restore from the UI, plus schema versioning: a v1 database is migrated to v3 in place (see `dudh_hisab/store.py` migrate). Restore is recorded in the audit log. Backups are a consistent SQLite snapshot taken with the backup API.
* No deletes. A wrong entry is reversed with a matching negative entry, and both stay in the audit log. A reversal entry cannot be reversed again. This now applies to farmer payments as well as collections.

## Reports

Every report below is built from the same billing rule and the same database, so the screen, the statement and the CSV agree.

* Daily: dashboard for any date (today by shift, farmers served, cycle totals, buyer dues), plus the "Close the day" reconciliation (collected vs dispatched, missing farmers, odd fat).
* Weekly and monthly: the bills endpoint and the CSV export take any start and end date, so a 7-day or 30-day cycle is the same report with different dates.
* Farmer-wise: bills table, per-farmer statement (collections, deductions, payments, closing balance), and the CSV export, which carries farmer code, name and milk type on every row.
* Cow vs buffalo: dashboard split for today and for the cycle, and the milk_type column in the bills CSV.
* Quality: odd-fat alerts on the dashboard and in reconciliation, and fat/SNF/CLR on every collection row and statement.
* Payments: recent deductions and payments on the Billing tab, per-farmer payments on the statement, bulk payment summary.
* Buyer dues: per-buyer totals and net ageing (0-30, 31-60, over 60 days, plus overpaid credit) on the Buyer Management and Reports tabs.
* Expenses: centre expenses by date and kind on the Expenses tab, with the cycle total on the dashboard.
* CSV export: bills for any cycle, quoted with the csv module, so a name with a comma does not break the file.
* Offline first. Runs on one computer with no internet. Data is a single SQLite file that can be copied as a backup.

## What it deliberately does not do

* No core banking, no loans underwriting, no cooperative share accounting. Those are regulated and already served by larger systems. This tool records milk money only.
* BS dates for 2083 use a verified lookup table (month lengths published by the Nepal Calendar Determination Committee, checked against three converters on 2026-12-10). Dates outside 2083 BS are entered by hand. AD stays canonical for billing; BS is display only.
* No SMS or WhatsApp sending built in. Statements are printable text the centre can share on WhatsApp itself. Sending needs a paid provider and a phone number, and is a later step, not a day one feature.
* No milk analyser or weighing scale integration yet. Entries are typed. Hardware integration is on the roadmap, after 10 centres use the typed version daily.
* No 2D FAT x SNF rate matrix yet. Indian competitors (Milky 2.0, TechAzhon DMS) price from a full matrix of FAT x SNF points; Dudh Hisab prices from a linear formula (fat x fat_rate + SNF x snf_rate), which matches how small Nepali centres read their buyer charts today. A matrix is on the roadmap if centres ask for it.
* No farmer self-service login yet. MilkDesk-style farmer logins are on the roadmap after the first centres are live.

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

### Upgrading a v1 or v2 database

Start the v3 server with the old database file (or copy the old `data/dudh.db` over the v3 one before the first run). On startup `migrate()` upgrades it in place: v1 to v2 (meta table, expenses table, centre_id on buyer_payments, corrected BS dates), then v2 to v3 (every money column becomes INTEGER paisa, payments gains status/reversal_of, users gains centre_id, new indexes). The money conversion is `CAST(ROUND(amount * 100) AS INTEGER)` per value, and the migration is verified by `tests/test_v3.py` (synthetic v2 database) and by a live check (real v2 seed database: all 12 farmers' bills identical before and after). The migration is safe to run repeatedly. Always download a backup first from Settings, or copy `data/dudh.db` by hand while the server is stopped.

### Backup

Download a backup from Settings, Backup (admin only). The file is the SQLite database; keep a copy somewhere safe, ideally off the centre computer. To restore, choose a backup `.db` file in Settings and confirm; restore replaces the current database, so download a backup first. A restore is recorded in the audit log.

Run the tests:

```sh
python3 -m unittest discover -s tests -v
```

66 tests: 41 from v2 (unchanged, still passing: rate and billing, BS, validation, billing edges, live server) and 25 new in v3 (integer-paisa money, v2 to v3 migration round trip, payment and collection reversal billing, net buyer ageing, BS autofill, rate-chart validation, centre scoping, SQL bills equivalence, backup, Nepali toggle, schema version).

## Project layout

* `server.py`: web server, standard library only, JSON API and HTML pages.
* `dudh_hisab/money.py`: integer-paisa conversion and arithmetic (new in v3).
* `dudh_hisab/rate.py`: rate engine and quality validation; rates computed in paisa.
* `dudh_hisab/billing.py`: cycle bills and buyer dues; bills summed in paisa, ageing FIFO net of payments.
* `dudh_hisab/store.py`: SQLite schema (v3), v1 to v3 migration, audit log.
* `dudh_hisab/security.py`: PBKDF2 passwords, session tokens, per username plus address login throttling.
* `dudh_hisab/bs.py`: verified 2083 BS lookup table (AD to BS and back).
* `dudh_hisab/validate.py`: shared input validation and NPR formatting.
* `dudh_hisab/seed.py`: sample data with correct BS dates.
* `templates/index.html`: phone friendly interface, no external scripts or styles, all user data escaped on render, Nepali/English toggle for main headings.
* `tests/test_dudh_hisab.py`: rate and billing tests (12).
* `tests/test_v2.py`: BS, validation, billing edges, and live server tests (29).
* `tests/test_v3.py`: paisa money, migration, reversals, net ageing, centre scoping, SQL bills equivalence, backup, Nepali toggle (25).
* `V3_PLAN.md`: audit, competitor research, redesign rationale, and release readiness for this version.

## Security basics

Passwords are hashed with PBKDF2, sessions are random tokens stored hashed with a 12 hour expiry, login is throttled after 5 failed attempts per username plus client address (so an attacker cannot lock the real admin out), expired sessions are purged on login and startup, all database queries are parameterised, all dates and enums are validated before any insert, every error returns JSON (never a dropped connection), and every write is recorded in the audit log. Roles are enforced: collectors add collections and reversals only; admin-only writes return 403 for collectors. A non-admin user can only see their own centre (new in v3). Back up `data/dudh.db` daily. Do not expose this server to the public internet; it is a local tool for one centre.

Known limits, stated plainly: login throttling is in memory and clears on restart (fails open for the operator); there is no CSRF token (the session cookie is SameSite=Lax, which blocks cross-site POSTs from modern browsers); a centre's staff share two logins (admin, collector) rather than per-person accounts; the entries count on the dashboard counts ledger rows, so a reversed collection and its reversal row count as two entries while their litres and money net to zero.

## Roadmap

1. Real-browser click-through of every tab on Jensen's laptop, then centre interviews at 3 small centres before any price is fixed. See the release checklist in `V3_PLAN.md`.
2. BS lookup table for 2084 when the Nepal calendar is published (currently 2083 only; dates outside 2083 fall back to operator-entered BS text).
3. Farmer SMS in Nepali with the cycle total, using a local SMS provider, after the first 3 centres ask for it. SMS is a pass-through add-on at cost, never inside the base price.
4. Weighing scale and milk analyser input, starting with typed serial input, then Bluetooth where the hardware supports it. Competitors connect Eko/Lacto analysers and digital scales over RS232; Dudh Hisab should meet that bar before chasing larger centres.
5. 2D FAT x SNF rate matrix (import from Excel), if centres ask for it: the linear formula matches small-centre buyer charts today, the matrix matches how larger buyers publish.
6. Multi centre dashboard for a union that collects from several centres (centre scoping in v3 is the groundwork).
7. Export for the centre accountant, and a read only farmer view by phone number and code.
8. India, Bangladesh and Kenya localisation: same fat and SNF collection, different currency, date and payment rails.

## Licence

MIT. See LICENSE.
