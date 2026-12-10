import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dudh_hisab.billing import buyer_dues, centre_margin, cycle_bill
from dudh_hisab.rate import amount_for, rate_per_litre, snf_from_clr, validate_quality


class TestRate(unittest.TestCase):
    def test_cow_fat_snf_matches_nepal_support_price(self):
        # fat 4.0 at 12 plus snf 8.5 at 2 = 65, the Rs 65 support price
        self.assertEqual(rate_per_litre("FAT_SNF", fat=4.0, snf=8.5, fat_rate=12.0, snf_rate=2.0), 65.0)

    def test_snf_from_clr(self):
        # Richmond formula: 30/4 + 0.22*4 + 0.72 = 9.1
        self.assertEqual(snf_from_clr(30, 4.0), 9.1)

    def test_fat_clr_uses_derived_snf(self):
        rate = rate_per_litre("FAT_CLR", fat=4.0, clr=30, fat_rate=12.0, snf_rate=2.0)
        self.assertEqual(rate, 66.2)

    def test_fixed_rate(self):
        self.assertEqual(rate_per_litre("FIXED", fixed_rate=60.0, incentive_per_litre=2.0), 62.0)

    def test_amount(self):
        self.assertEqual(amount_for(10, 65.0), 650.0)

    def test_invalid_fat_rejected(self):
        with self.assertRaises(ValueError):
            validate_quality("cow", 10, fat=20.0)

    def test_invalid_litres_rejected(self):
        with self.assertRaises(ValueError):
            validate_quality("cow", 0)

    def test_unknown_method_rejected(self):
        with self.assertRaises(ValueError):
            rate_per_litre("MAGIC", fat=4.0, snf=8.5)


class TestBilling(unittest.TestCase):
    def test_cycle_bill_with_opening_and_deductions(self):
        cols = [
            {"date_ad": "2026-11-20", "litres": 10, "amount": 650.0},
            {"date_ad": "2026-11-26", "litres": 10, "amount": 650.0},
            {"date_ad": "2026-11-27", "litres": 5, "amount": 325.0},
        ]
        deds = [{"date_ad": "2026-11-26", "amount": 100.0}]
        pays = [{"date_ad": "2026-11-27", "amount": 200.0}]
        bill = cycle_bill(cols, deds, pays, "2026-11-25", "2026-12-04")
        self.assertEqual(bill["opening_balance"], 650.0)
        self.assertEqual(bill["earned"], 975.0)
        self.assertEqual(bill["closing_balance"], 650.0 + 975.0 - 100.0 - 200.0)

    def test_empty_cycle_is_zero(self):
        bill = cycle_bill([], [], [], "2026-11-25", "2026-12-04")
        self.assertEqual(bill["closing_balance"], 0.0)

    def test_buyer_dues(self):
        dues = buyer_dues(
            [{"buyer_name": "DDC", "amount": 129600.0}, {"buyer_name": "Private", "amount": 70300.0}],
            [{"buyer_name": "DDC", "amount": 60000.0}])
        self.assertEqual(dues["per_buyer"]["DDC"], 69600.0)
        self.assertEqual(dues["total_due"], 139900.0)

    def test_margin(self):
        self.assertEqual(centre_margin(100000.0, 120000.0), 20000.0)


if __name__ == "__main__":
    unittest.main()
