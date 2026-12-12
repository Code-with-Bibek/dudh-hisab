"""Rate engine for Dudh Hisab.

Price per litre is built from quality, never from memory:
  FAT_ONLY : rate = fat * fat_rate
  FAT_SNF  : rate = fat * fat_rate + snf * snf_rate
  FAT_CLR  : snf is always derived from CLR first, then FAT_SNF formula.
  An entered SNF on a FAT_CLR chart is ignored (the derived value is
  stored instead), so CLR is never silently discarded.
  FIXED    : rate = fixed_rate

Units, stated plainly so a centre can check them against its buyer chart:
  fat_rate and snf_rate are NPR per litre per point.
  Example: fat 4.0, fat_rate 12.00, snf 8.5, snf_rate 2.00
  gives 4.0*12 + 8.5*2 = 48 + 17 = NPR 65.00 per litre,
  which matches the Nepal minimum support price of Rs 65 per litre
  cited in the research (NDDB, via myRepublica, Sep 2026).

v3: the rate itself is computed in integer paisa
(rate_paisa_per_litre) and rate_per_litre is a thin NPR wrapper, so a
rate can never carry a float rounding error into a bill. SNF from CLR
uses the Richmond formula variant common in South Asia:
  snf = clr / 4 + 0.22 * fat + 0.72
Centres must confirm their own buyer formula. The constants are
parameters here, not hidden magic, so a centre can change them.
"""

from .money import amount_paisa, from_paisa, to_paisa

METHODS = ("FAT_ONLY", "FAT_SNF", "FAT_CLR", "FIXED")


def snf_from_clr(clr, fat, clr_divisor=4.0, fat_factor=0.22, constant=0.72):
    if clr is None or fat is None:
        raise ValueError("CLR and fat are both required to derive SNF")
    return round(clr / clr_divisor + fat_factor * fat + constant, 2)


def validate_quality(milk_type, litres, fat=None, snf=None, clr=None):
    if milk_type not in ("cow", "buffalo"):
        raise ValueError("milk_type must be cow or buffalo")
    if litres is None or not (0 < float(litres) <= 200):
        raise ValueError("litres must be between 0 and 200")
    if fat is not None and not (2.0 <= float(fat) <= 12.0):
        raise ValueError("fat must be between 2.0 and 12.0")
    if snf is not None and not (6.0 <= float(snf) <= 12.0):
        raise ValueError("snf must be between 6.0 and 12.0")
    if clr is not None and not (20.0 <= float(clr) <= 40.0):
        raise ValueError("clr must be between 20.0 and 40.0")


def rate_paisa_per_litre(method, fat=None, snf=None, clr=None,
                         fat_rate=0.0, snf_rate=0.0, fixed_rate=0.0,
                         incentive_per_litre=0.0):
    """Rate in integer paisa per litre. Rates in NPR, quality as given.

    The multiplication fat * fat_rate_paisa is exact in integers when
    fat has one decimal (the scale resolution centres actually record);
    the result is rounded to the nearest paisa once, at the end.
    """
    if method not in METHODS:
        raise ValueError("unknown rate method: %s" % method)
    incentive_paisa = to_paisa(incentive_per_litre)
    if method == "FIXED":
        if fixed_rate <= 0:
            raise ValueError("fixed_rate must be positive for FIXED method")
        return to_paisa(fixed_rate) + incentive_paisa
    if fat is None:
        raise ValueError("fat is required for quality based pricing")
    if method == "FAT_CLR":
        if clr is None:
            raise ValueError("clr is required for FAT_CLR method")
        snf = snf_from_clr(clr, fat)  # derived SNF always wins on FAT_CLR
    if method == "FAT_ONLY":
        rate = round(float(fat) * to_paisa(fat_rate))
    else:
        if snf is None:
            raise ValueError("snf is required for %s method" % method)
        rate = round(float(fat) * to_paisa(fat_rate)
                     + float(snf) * to_paisa(snf_rate))
    rate += incentive_paisa
    if rate <= 0:
        raise ValueError("computed rate must be positive; check the rate chart")
    return int(rate)


def rate_per_litre(method, fat=None, snf=None, clr=None,
                   fat_rate=0.0, snf_rate=0.0, fixed_rate=0.0,
                   incentive_per_litre=0.0):
    """Rate in NPR per litre (API-facing wrapper over the paisa core)."""
    return from_paisa(rate_paisa_per_litre(
        method, fat=fat, snf=snf, clr=clr, fat_rate=fat_rate,
        snf_rate=snf_rate, fixed_rate=fixed_rate,
        incentive_per_litre=incentive_per_litre))


def amount_for(litres, rate):
    """NPR amount for litres at an NPR rate (API-facing wrapper)."""
    return from_paisa(amount_paisa(litres, to_paisa(rate)))


def amount_paisa_for(litres, rate_paisa):
    """Amount in integer paisa for litres at a paisa rate."""
    return amount_paisa(litres, rate_paisa)
