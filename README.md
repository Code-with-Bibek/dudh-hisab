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
* Farmer bills for 10, 15 or 30 day cycles, with opening balance, deductions for feed, advance and loans, payments by cash, bank, eSewa or Khalti, and a closing balance. The same billing rule is used by the web page, the farmer statement and the CSV export, so they can never disagree.
* Buyer dispatch and dues: litres sent to DDC or a private dairy, the amount receivable, payments received, and the amount still owed, per buyer. This is the trail that paper books lose.
* Farmer statements for a cycle, printable and shareable, with BS date as entered by the operator.
* No deletes. A wrong entry is reversed with a matching negative entry, and both stay in the audit log.
* Offline first. Runs on one computer with no internet. Data is a single SQLite file that can be copied as a backup.

## What it deliberately does not do

* No core banking, no loans underwriting, no cooperative share accounting. Those are regulated and already served by larger systems. This tool records milk money only.
* No automatic BS date conversion. The operator enters the BS date from their own calendar. A wrong conversion would put the wrong date on a farmer bill.
* No SMS or WhatsApp sending built in. Statements are printable text the centre can share on WhatsApp itself. Sending needs a paid provider and a phone number, and is a later step, not a day one feature.
* No milk analyser or weighing scale integration yet. Entries are typed. Hardware integration is on the roadmap, after 10 centres use the typed version daily.

## Run it

Requirements: Python 3.10 or newer. No packages to install.

```sh
python3 server.py
```

Open http://127.0.0.1:8000 in a browser. The first run seeds sample data: one centre in Bharatpur, Chitwan, 12 farmers, 14 days of collections, deductions, a payment, dispatches to DDC and a private dairy, and a part payment from DDC.

Sample logins: admin and collector. Set their passwords before the first run with the environment variables `DUDH_ADMIN_PASSWORD` and `DUDH_COLLECTOR_PASSWORD`. If you do not set them, the seed generates a random password for each and prints it once, save it then. There is no default password. The server binds to 127.0.0.1 only.

Run the tests:

```sh
python3 -m unittest discover -s tests -v
```

## Project layout

* `server.py`: web server, standard library only, JSON API and HTML pages.
* `dudh_hisab/rate.py`: rate engine and quality validation.
* `dudh_hisab/billing.py`: cycle bills and buyer dues.
* `dudh_hisab/store.py`: SQLite schema and audit log.
* `dudh_hisab/security.py`: PBKDF2 passwords, session tokens, login throttling.
* `dudh_hisab/seed.py`: sample data.
* `templates/index.html`: phone friendly interface, no external scripts or styles.
* `tests/test_dudh_hisab.py`: rate and billing tests.

## Security basics

Passwords are hashed with PBKDF2, sessions are random tokens stored hashed with a 12 hour expiry, login is throttled after 5 failed attempts, all database queries are parameterised, and every write is recorded in the audit log. Back up `data/dudh.db` daily. Do not expose this server to the public internet; it is a local tool for one centre.

## Roadmap

1. Farmer SMS in Nepali with the cycle total, using a local SMS provider, after the first 3 centres ask for it.
2. Weighing scale and milk analyser input, starting with typed serial input, then Bluetooth where the hardware supports it.
3. Multi centre dashboard for a union that collects from several centres.
4. Export for the centre accountant, and a read only farmer view by phone number and code.
5. India, Bangladesh and Kenya localisation: same fat and SNF collection, different currency, date and payment rails.

## Licence

MIT. See LICENSE.
