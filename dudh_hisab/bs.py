"""Bikram Sambat conversion for 2083 BS only.

BS month lengths are set yearly by the Nepal Calendar Determination
Committee and cannot be computed by a formula, so this module is a
lookup table, not a formula. Table verified 2026-12-10 against
goreto.edu.np, npdates.org and nepal-tourism.com, which agree:
2083 BS runs 2026-04-14 to 2027-04-13, 365 days.
Month lengths: Baisakh 31, Jestha 31, Ashadh 32, Shrawan 31, Bhadra 31,
Ashwin 31, Kartik 30, Mangsir 29, Poush 30, Magh 29, Falgun 30, Chaitra 30.
Anchor checks: 2026-11-25 is 2083-08-09, 2026-12-10 is 2083-08-24.
AD stays canonical for sorting and billing; BS is display only.
Dates outside 2083 return None so the caller can fall back to
operator-entered BS text instead of printing a wrong date.
"""

from datetime import date, timedelta

BS_YEAR = 2083
BS_START = date(2026, 4, 14)  # 2083-01-01
MONTH_DAYS = [31, 31, 32, 31, 31, 31, 30, 29, 30, 29, 30, 30]
MONTH_NAMES_EN = ["Baisakh", "Jestha", "Ashadh", "Shrawan", "Bhadra",
                  "Ashwin", "Kartik", "Mangsir", "Poush", "Magh",
                  "Falgun", "Chaitra"]
MONTH_NAMES_NE = ["\u092c\u0948\u0936\u093e\u0916", "\u091c\u0947\u0920", "\u0905\u0938\u093e\u0930",
                  "\u0936\u094d\u0930\u093e\u0935\u0923", "\u092d\u0926\u094c", "\u0906\u0936\u094d\u0935\u093f\u0928",
                  "\u0915\u093e\u0930\u094d\u0924\u093f\u0915", "\u092e\u0902\u0938\u093f\u0930",
                  "\u092a\u0941\u0937", "\u092e\u093e\u0918", "\u092b\u093e\u0932\u094d\u0917\u0941\u0928",
                  "\u091a\u0948\u0924\u094d\u0930"]


def ad_to_bs(ad):
    """Return 'YYYY-MM-DD' BS string for an AD date in 2083, else None."""
    if isinstance(ad, str):
        try:
            ad = date.fromisoformat(ad)
        except ValueError:
            return None
    delta = (ad - BS_START).days
    if delta < 0 or delta >= sum(MONTH_DAYS):
        return None
    month = 0
    while delta >= MONTH_DAYS[month]:
        delta -= MONTH_DAYS[month]
        month += 1
    return "%04d-%02d-%02d" % (BS_YEAR, month + 1, delta + 1)


def bs_to_ad(bs):
    """Return an AD date for a BS date string in 2083, else None."""
    try:
        parts = [int(p) for p in str(bs).split("-")]
        if len(parts) != 3:
            return None
        year, month, day = parts
    except ValueError:
        return None
    if year != BS_YEAR or not 1 <= month <= 12:
        return None
    if not 1 <= day <= MONTH_DAYS[month - 1]:
        return None
    return BS_START + timedelta(days=sum(MONTH_DAYS[:month - 1]) + day - 1)


def validate_bs(text):
    """True only if text is a real date in 2083 BS (format and day count)."""
    if not text:
        return False
    return bs_to_ad(text) is not None


def bs_display(bs):
    """'2083-08-09' -> '9 Mangsir 2083' for statements; '' on bad input."""
    ad = bs_to_ad(bs)
    if ad is None:
        return ""
    year, month, day = (int(p) for p in str(bs).split("-"))
    return "%d %s %d" % (day, MONTH_NAMES_EN[month - 1], year)
