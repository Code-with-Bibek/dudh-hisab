"""Billing: cycle bills, opening and closing balances, buyer dues.

A cycle is a date range, typically 10 days in Nepal, but the centre
chooses 10, 15 or 30. Nothing is ever deleted. A wrong collection is
reversed with a matching negative entry and the audit log keeps both.

Balance rule, kept in one place so the UI, the statement and the
export can never disagree:
  opening  = all earned before cycle start
             - all deductions before cycle start
             - all payments before cycle start
  closing  = opening + earned in cycle - deductions in cycle
             - payments in cycle
"""

from datetime import date


def parse_date(text):
    return date.fromisoformat(text)


def cycle_bill(collections, deductions, payments, start, end):
    """collections/deductions/payments are lists of dicts with date and amount.

    Collections use key 'amount'; deductions and payments use 'amount'.
    Returns a dict with litres, earned, deductions, payments, opening, closing.
    Rows with an unparseable date are skipped and counted in
    'skipped_rows' instead of breaking the whole bill (defence in depth:
    writes now validate dates, but a bad row must never poison billing
    for the whole centre again).
    """
    start_d = parse_date(start) if isinstance(start, str) else start
    end_d = parse_date(end) if isinstance(end, str) else end
    earned = deductions_in = payments_in = 0.0
    opening = 0.0
    litres = 0.0
    skipped = 0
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
            earned += float(c["amount"])
            litres += float(c["litres"])
        elif d < start_d:
            opening += float(c["amount"])
    for x in deductions:
        d = _d(x)
        if d is None:
            continue
        amt = float(x["amount"])
        if start_d <= d <= end_d:
            deductions_in += amt
        elif d < start_d:
            opening -= amt
    for p in payments:
        d = _d(p)
        if d is None:
            continue
        amt = float(p["amount"])
        if start_d <= d <= end_d:
            payments_in += amt
        elif d < start_d:
            opening -= amt
    closing = opening + earned - deductions_in - payments_in
    return {
        "litres": round(litres, 2),
        "earned": round(earned, 2),
        "deductions": round(deductions_in, 2),
        "payments": round(payments_in, 2),
        "opening_balance": round(opening, 2),
        "closing_balance": round(closing, 2),
        "skipped_rows": skipped,
    }


def buyer_dues(dispatches, buyer_payments):
    """Total the centre is owed by buyers, per buyer and overall.

    dispatches: dicts with buyer_name, amount.
    buyer_payments: dicts with buyer_name, amount.
    """
    owed = {}
    for d in dispatches:
        owed[d["buyer_name"]] = owed.get(d["buyer_name"], 0.0) + float(d["amount"])
    for p in buyer_payments:
        owed[p["buyer_name"]] = owed.get(p["buyer_name"], 0.0) - float(p["amount"])
    total = round(sum(owed.values()), 2)
    return {"per_buyer": {k: round(v, 2) for k, v in owed.items()}, "total_due": total}


def centre_margin(farmer_earned, buyer_amount):
    return round(float(buyer_amount) - float(farmer_earned), 2)
