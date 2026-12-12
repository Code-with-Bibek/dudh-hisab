"""Billing: cycle bills, opening and closing balances, buyer dues.

A cycle is a date range, typically 10 days in Nepal, but the centre
chooses 10, 15 or 30. Nothing is ever deleted. A wrong collection is
reversed with a matching negative entry and the audit log keeps both.
A wrong farmer payment is reversed the same way in v3 (see
server.py reverse-payment): the original is marked reversed and a
matching negative payment is kept, so the audit log keeps both.

Balance rule, kept in one place so the UI, the statement and the
export can never disagree:
  opening  = all earned before cycle start
             - all deductions before cycle start
             - all payments before cycle start
  closing  = opening + earned in cycle - deductions in cycle
             - payments in cycle

Reversal rule (v3 fix): billing sums EVERY collection and payment
row. A reversal is a compensating negative row, so the original and
its reversal net to zero. v2 filtered status='active' in the billing
queries, which counted the reversal without the original and dropped
the bill by twice the reversed amount (verified: reversing a 650 NPR
collection moved the bill from 17,732.70 to 16,432.70 instead of back
to 17,082.70). The status flag only controls the list display and
the duplicate-shift guard, never the sums.

v3: all money is summed in integer paisa (see money.py) and only
converted to NPR floats at the return boundary, so a bill can never
drift by a paisa through float addition. The function signature and
the returned NPR numbers are unchanged from v2, so the API, the UI
and the CSV export do not change.
"""

from datetime import date

from .money import from_paisa, to_paisa


def parse_date(text):
    return date.fromisoformat(text)


def cycle_bill(collections, deductions, payments, start, end):
    """collections/deductions/payments are lists of dicts with date and amount.

    Collections use key 'amount'; deductions and payments use 'amount'.
    Amounts may be NPR floats (API) or integer paisa (server internals
    pass paisa when they already have it: see cycle_bill_paisa).
    Returns a dict with litres, earned, deductions, payments, opening, closing.
    Rows with an unparseable date are skipped and counted in
    'skipped_rows' instead of breaking the whole bill (defence in depth:
    writes now validate dates, but a bad row must never poison billing
    for the whole centre again).
    """
    return _cycle_bill(collections, deductions, payments, start, end,
                       amounts_are_paisa=False)


def cycle_bill_paisa(collections, deductions, payments, start, end):
    """Same as cycle_bill, but every amount is already integer paisa.

    Used by the server's SQL-aggregated bills path, where the database
    already holds paisa. Returns the same NPR dict as cycle_bill.
    """
    return _cycle_bill(collections, deductions, payments, start, end,
                       amounts_are_paisa=True)


def _cycle_bill(collections, deductions, payments, start, end,
                amounts_are_paisa):
    start_d = parse_date(start) if isinstance(start, str) else start
    end_d = parse_date(end) if isinstance(end, str) else end
    earned = deductions_in = payments_in = 0  # integer paisa
    opening = 0  # integer paisa
    litres = 0.0
    skipped = 0

    def _amt(row):
        amount = row["amount"]
        if amounts_are_paisa:
            return int(amount)
        return to_paisa(amount)

    def _d(row):
        nonlocal skipped
        try:
            return parse_date(row["date_ad"]) if isinstance(row["date_ad"], str) else row["date_ad"]
        except (ValueError, TypeError, KeyError):
            skipped += 1
            return None

    for c in collections:
        d = _d(c)
        if d is None:
            continue
        if start_d <= d <= end_d:
            earned += _amt(c)
            litres += float(c["litres"])
        elif d < start_d:
            opening += _amt(c)
    for x in deductions:
        d = _d(x)
        if d is None:
            continue
        amt = _amt(x)
        if start_d <= d <= end_d:
            deductions_in += amt
        elif d < start_d:
            opening -= amt
    for p in payments:
        d = _d(p)
        if d is None:
            continue
        amt = _amt(p)
        if start_d <= d <= end_d:
            payments_in += amt
        elif d < start_d:
            opening -= amt
    closing = opening + earned - deductions_in - payments_in
    bill = bill_from_totals(litres, earned, opening,
                            deductions_in, payments_in)
    bill["skipped_rows"] = skipped
    return bill


def bill_from_totals(litres, earned_in, opening_paisa,
                     deductions_in, payments_in):
    """Build a bill dict from integer-paisa totals (SQL path).

    This is the one place the closing-balance arithmetic lives:
    _cycle_bill sums rows into these same totals and calls this, and
    the server's SQL-aggregated bills path calls it directly, so the
    two can never disagree. All money arguments are integer paisa;
    the returned dict is NPR floats, like cycle_bill.
    """
    closing = opening_paisa + earned_in - deductions_in - payments_in
    return {
        "litres": round(float(litres), 2),
        "earned": from_paisa(earned_in),
        "deductions": from_paisa(deductions_in),
        "payments": from_paisa(payments_in),
        "opening_balance": from_paisa(opening_paisa),
        "closing_balance": from_paisa(closing),
        # SQL aggregates only see validated rows, so nothing is ever
        # skipped on this path; the key exists so the SQL path and
        # the row path return identical dicts.
        "skipped_rows": 0,
    }


def buyer_dues(dispatches, buyer_payments):
    """Total the centre is owed by buyers, per buyer and overall.

    dispatches: dicts with buyer_name, amount.
    buyer_payments: dicts with buyer_name, amount.
    Amounts are NPR floats here (API-facing); the server converts.
    """
    owed = {}
    for d in dispatches:
        owed[d["buyer_name"]] = owed.get(d["buyer_name"], 0) + to_paisa(d["amount"])
    for p in buyer_payments:
        owed[p["buyer_name"]] = owed.get(p["buyer_name"], 0) - to_paisa(p["amount"])
    total = sum(owed.values())
    return {"per_buyer": {k: from_paisa(v) for k, v in owed.items()},
            "total_due": from_paisa(total)}


def buyer_ageing(dispatches, buyer_payments, today):
    """Net outstanding per buyer, aged by dispatch date (v3 fix).

    v2 aged the GROSS dispatched amount and ignored buyer payments, so
    a buyer who had paid most of a 70-day-old dispatch still showed the
    full amount as over 60 days old. v3 applies each buyer's payments
    to their oldest dispatches first (FIFO: the oldest milk gets paid
    first, which is how centres actually settle), then ages only what
    is still outstanding. A buyer who overpaid shows an "overpaid"
    credit instead of a negative bucket.

    dispatches: dicts with buyer_name, amount (NPR), date_ad.
    buyer_payments: dicts with buyer_name, amount (NPR).
    today: date or "YYYY-MM-DD" string.
    Returns {"per_buyer": {name: {"0-30 days": n, "31-60 days": n,
    "over 60 days": n, "overpaid": n}}, "total_due": n} in NPR.
    """
    if isinstance(today, str):
        today = parse_date(today)
    buckets = ("0-30 days", "31-60 days", "over 60 days")
    per_buyer_dispatch = {}
    for d in dispatches:
        try:
            d_date = parse_date(d["date_ad"]) if isinstance(d["date_ad"], str) else d["date_ad"]
        except (ValueError, TypeError, KeyError):
            continue
        per_buyer_dispatch.setdefault(d["buyer_name"], []).append(
            (d_date, to_paisa(d["amount"])))
    paid = {}
    for p in buyer_payments:
        paid[p["buyer_name"]] = paid.get(p["buyer_name"], 0) + to_paisa(p["amount"])
    out = {}
    total = 0
    for buyer, items in per_buyer_dispatch.items():
        items.sort(key=lambda item: item[0])
        remaining_paid = paid.get(buyer, 0)
        aged = {b: 0 for b in buckets}
        overpaid = 0
        for d_date, amount_paisa in items:
            # Oldest dispatch is paid first.
            settled = min(remaining_paid, amount_paisa)
            remaining_paid -= settled
            outstanding = amount_paisa - settled
            if outstanding:
                days = (today - d_date).days
                bucket = "0-30 days" if days <= 30 else ("31-60 days" if days <= 60 else "over 60 days")
                aged[bucket] += outstanding
        if remaining_paid:
            overpaid = remaining_paid
        out[buyer] = {b: from_paisa(aged[b]) for b in buckets}
        out[buyer]["overpaid"] = from_paisa(overpaid)
        total += sum(aged.values()) - overpaid
    # Buyers who paid with no dispatches at all are pure credit.
    for buyer, amount_paisa in paid.items():
        if buyer not in out and amount_paisa:
            out[buyer] = {b: 0.0 for b in buckets}
            out[buyer]["overpaid"] = from_paisa(amount_paisa)
            total -= amount_paisa
    return {"per_buyer": out, "total_due": from_paisa(total)}


def centre_margin(farmer_earned, buyer_amount):
    return from_paisa(to_paisa(buyer_amount) - to_paisa(farmer_earned))
