"""Shared input validation for Dudh Hisab.

Every write endpoint validates here before touching the database, so
a bad value returns a readable 400 instead of a SQLite CHECK failure
that used to drop the connection. Raises ValueError with a plain
message; the server maps ValueError to 400.
"""

import re
from datetime import date

from .bs import validate_bs

SHIFTS = ("morning", "evening")
DEDUCTION_KINDS = ("feed", "advance", "loan", "other")
PAYMENT_METHODS = ("cash", "bank", "esewa", "khalti", "other")
MILK_TYPES = ("cow", "buffalo")
RATE_METHODS = ("FAT_ONLY", "FAT_SNF", "FAT_CLR", "FIXED")
MAX_TEXT = 200


def parse_ad(text, field="date_ad"):
    if text is None or str(text).strip() == "":
        raise ValueError("%s is required (YYYY-MM-DD)" % field)
    try:
        d = date.fromisoformat(str(text).strip())
    except ValueError:
        raise ValueError("%s must be a real date like 2026-12-10" % field)
    if d.year < 2000 or d.year > 2100:
        raise ValueError("%s is out of range" % field)
    return d.isoformat()


def parse_bs(text, field="date_bs"):
    """Optional BS date: empty is fine, otherwise must be a real 2083 date."""
    if text is None or str(text).strip() == "":
        return ""
    text = str(text).strip()
    if not validate_bs(text):
        raise ValueError("%s must be a real Bikram Sambat date in 2083, like 2083-08-09" % field)
    return text


def req_str(data, field, required=True, max_len=MAX_TEXT):
    v = data.get(field)
    if v is None or str(v).strip() == "":
        if required:
            raise ValueError("%s is required" % field)
        return ""
    v = str(v).strip()
    if len(v) > max_len:
        raise ValueError("%s is too long (max %d characters)" % (field, max_len))
    if "<" in v or ">" in v:
        raise ValueError("%s must not contain < or >" % field)
    return v


def req_int(data, field, required=True, minimum=None):
    v = data.get(field)
    if v is None or v == "":
        if required:
            raise ValueError("%s is required" % field)
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError("%s must be a whole number" % field)
    if isinstance(v, bool) or (isinstance(v, float) and not v.is_integer()):
        raise ValueError("%s must be a whole number" % field)
    if minimum is not None and n < minimum:
        raise ValueError("%s must be at least %s" % (field, minimum))
    return n


def req_float(data, field, required=True, minimum=None):
    v = data.get(field)
    if v is None or v == "":
        if required:
            raise ValueError("%s is required" % field)
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number" % field)
    if minimum is not None and n <= minimum:
        raise ValueError("%s must be more than %s" % (field, minimum))
    return n


def opt_float(data, field):
    v = data.get(field)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number" % field)


def req_enum(data, field, allowed):
    v = data.get(field)
    if v not in allowed:
        raise ValueError("%s must be one of: %s" % (field, ", ".join(allowed)))
    return v


def validate_phone(phone):
    if not phone:
        return ""
    phone = str(phone).strip()
    if not re.fullmatch(r"[+\d][\d\s\-]{6,14}", phone):
        raise ValueError("phone must be 7 to 15 digits, optionally starting with +")
    return phone


def npr(amount):
    """NPR formatting with Nepali-style grouping: 1234567.89 -> 12,34,567.89."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return "NPR 0.00"
    negative = value < 0
    value = abs(value)
    whole, _, frac = ("%0.2f" % value).partition(".")
    if len(whole) > 3:
        last3 = whole[-3:]
        rest = whole[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        whole = ",".join(groups) + "," + last3
    return ("-NPR " if negative else "NPR ") + whole + "." + frac
