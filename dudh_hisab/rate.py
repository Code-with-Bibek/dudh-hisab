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

SNF from CLR uses the Richmond formula variant common in South Asia:
  snf = clr / 4 + 0.22 * fat + 0.72
Centres must confirm their own buyer formula. The constants are
parameters here, not hidden magic, so a centre can change them.
"""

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


def rate_per_litre(method, fat=None, snf=None, clr=None,
                   fat_rate=0.0, snf_rate=0.0, fixed_rate=0.0,
                   incentive_per_litre=0.0):
    if method not in METHODS:
        raise ValueError("unknown rate method: %s" % method)
    if method == "FIXED":
        if fixed_rate <= 0:
            raise ValueError("fixed_rate must be positive for FIXED method")
        return round(float(fixed_rate) + float(incentive_per_litre), 2)
    if fat is None:
        raise ValueError("fat is required for quality based pricing")
    if method == "FAT_CLR":
        if clr is None:
            raise ValueError("clr is required for FAT_CLR method")
        snf = snf_from_clr(clr, fat)  # derived SNF always wins on FAT_CLR
    if method == "FAT_ONLY":
        rate = float(fat) * float(fat_rate)
    else:
        if snf is None:
            raise ValueError("snf is required for %s method" % method)
        rate = float(fat) * float(fat_rate) + float(snf) * float(snf_rate)
    rate += float(incentive_per_litre)
    if rate <= 0:
        raise ValueError("computed rate must be positive; check the rate chart")
    return round(rate, 2)


def amount_for(litres, rate):
    return round(float(litres) * float(rate), 2)
