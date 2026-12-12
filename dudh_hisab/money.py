"""Money in Dudh Hisab v3: integer paisa, always.

v2 stored money as REAL (NPR with round(x, 2)). That is exact at seed
scale but it is still binary floating point: 0.1 + 0.2 style drift is
possible, and a centre that runs for years accumulates thousands of
roundings. v3 stores every money value as an INTEGER number of paisa
(1 NPR = 100 paisa) in the database and does all arithmetic in ints.

Rules:
  * The database holds paisa ints only. No REAL money column survives
    the v2 to v3 migration (see store.py).
  * The HTTP API still speaks NPR floats (e.g. 65.00), so v2 clients,
    the UI and the CSV export do not change. Conversion happens at the
    server boundary only, in server.py.
  * Conversion uses Decimal with ROUND_HALF_UP on the decimal text, so
    10.005 NPR becomes 1001 paisa, never 1000 through float error.
  * Litres, fat, SNF and CLR are measurements, not money: they stay
    REAL and are rounded to 2 decimals only for display.
"""

from decimal import Decimal, ROUND_HALF_UP

PAISA_PER_NPR = 100


def to_paisa(npr):
    """NPR (float, int, or decimal text) -> integer paisa, half up."""
    if isinstance(npr, int):
        return npr * PAISA_PER_NPR
    value = Decimal(str(npr)) * PAISA_PER_NPR
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_paisa(paisa):
    """Integer paisa -> NPR float with exactly 2 decimals."""
    return round(int(paisa) / PAISA_PER_NPR, 2)


def amount_paisa(litres, rate_paisa):
    """Litres (float) x rate in paisa per litre -> amount in paisa.

    Litres come from a scale with 0.1 L resolution, so the product is
    rounded to the nearest paisa once, at the end, never per litre.
    """
    value = Decimal(str(litres)) * int(rate_paisa)
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def sum_paisa(values):
    """Exact integer sum of paisa values (no float anywhere)."""
    total = 0
    for v in values:
        total += int(v)
    return total
