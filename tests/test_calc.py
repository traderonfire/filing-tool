"""Unit tests for the tax arithmetic and the loss/amendment rules. Run:  python -m unittest discover -s tests -v
(from the tool folder, with the tool's virtual environment)."""
import datetime as dt
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import filing_calc as c          # noqa: E402

d = dt.date.fromisoformat
Y2026 = (d("2026-01-01"), d("2026-12-31"))


class Deadlines(unittest.TestCase):
    def test_calendar_year_end(self):
        self.assertEqual(c.filing_deadline(d("2025-12-31")), d("2026-12-31"))
        self.assertEqual(c.amendment_deadline(d("2025-12-31")), d("2027-12-31"))

    def test_leap_day(self):
        self.assertEqual(c.add_months(d("2024-02-29"), 12), d("2025-02-28"))
        self.assertEqual(c.add_months(d("2024-02-29"), 48), d("2028-02-29"))

    def test_month_end(self):
        self.assertEqual(c.add_months(d("2026-03-31"), 12), d("2027-03-31"))
        self.assertEqual(c.add_months(d("2026-08-31"), 6), d("2027-02-28"))


class Limits(unittest.TestCase):
    def test_full_year_no_associates(self):
        self.assertEqual(c.limits(*Y2026, 0), (Decimal(50000), Decimal(250000)))

    def test_one_associate_halves(self):
        self.assertEqual(c.limits(*Y2026, 1), (Decimal(25000), Decimal(125000)))

    def test_short_period_prorated(self):
        lo, up = c.limits(d("2026-01-01"), d("2026-06-30"), 0)      # 181 days
        self.assertAlmostEqual(float(up), 250000 * 181 / 365, places=6)

    def test_expected_rate(self):
        self.assertEqual(c.expected_first_rate(*Y2026, 20000, 1), 19)
        self.assertEqual(c.expected_first_rate(*Y2026, 25000, 1), 19)      # at the lower limit
        self.assertIsNone(c.expected_first_rate(*Y2026, 80000, 1))
        self.assertEqual(c.expected_first_rate(*Y2026, 125000, 1), 25)     # at the upper limit
        self.assertEqual(c.expected_first_rate(*Y2026, 300000, 0), 25)


class MarginalRelief(unittest.TestCase):
    def test_hand_worked(self):
        # one associate: U = 125,000; N = A = 80,000: 3/200 x 45,000 = 675
        self.assertEqual(c.marginal_relief(*Y2026, 80000, 80000, 1), Decimal("675.00"))
        # no associates, N = A = 100,000: 3/200 x 150,000 = 2,250
        self.assertEqual(c.marginal_relief(*Y2026, 100000, 100000, 0), Decimal("2250.00"))

    def test_distributions_raise_augmented_profits(self):
        # N 70,000, A 90,000 (20,000 of franked investment income), U 125,000: 3/200 x 35,000 x 70/90
        self.assertEqual(c.marginal_relief(*Y2026, 70000, 90000, 1), Decimal("408.33"))

    def test_effective_rate_between_19_and_25(self):
        for n in (30000, 60000, 90000, 120000):
            tax = Decimal("0.25") * n - c.marginal_relief(*Y2026, n, n, 1)
            self.assertTrue(Decimal("0.19") * n < tax < Decimal("0.25") * n, n)

    def test_continuity_at_both_limits(self):
        # just above the lower limit, 25% less relief is (almost) 19%; at the upper limit relief is zero
        n = Decimal("25000.01")
        tax = Decimal("0.25") * n - c.marginal_relief(*Y2026, n, n, 1)
        self.assertAlmostEqual(float(tax), 0.19 * 25000, delta=0.5)
        self.assertEqual(c.marginal_relief(*Y2026, 125000, 125000, 1), 0)

    def test_none_outside_band_or_without_profit(self):
        self.assertEqual(c.marginal_relief(*Y2026, 20000, 20000, 1), 0)
        self.assertEqual(c.marginal_relief(*Y2026, 200000, 200000, 1), 0)
        self.assertEqual(c.marginal_relief(*Y2026, 0, 80000, 1), 0)
        self.assertEqual(c.marginal_relief(*Y2026, -5, 80000, 1), 0)


class LossPool(unittest.TestCase):
    P = {"2023-12-31": {"arising": 2051.46}, "2024-12-31": {"arising": 471.91},
         "2025-12-31": {"used": 2523.37}}

    def test_pool_over_time(self):
        self.assertEqual(c.pool_before(self.P, d("2024-01-01")), Decimal("2051.46"))
        self.assertEqual(c.pool_before(self.P, d("2025-01-01")), Decimal("2523.37"))
        self.assertEqual(c.pool_before(self.P, d("2026-01-01")), Decimal("0.00"))

    def test_carry_back_reduces_pool(self):
        p = {"2026-12-31": {"arising": 40000, "carried_back": 30000}}
        self.assertEqual(c.pool_before(p, d("2027-01-01")), Decimal(10000))

    def test_own_and_later_periods_excluded(self):
        self.assertEqual(c.pool_before(self.P, d("2025-12-31")), Decimal("2523.37"))   # 2025's own use not counted

    def test_negative_pool_rejected(self):
        with self.assertRaises(ValueError):
            c.pool_before({"2024-12-31": {"used": 5}}, d("2026-01-01"))

    def test_bf_use(self):
        self.assertEqual(c.losses_brought_forward_used(2523.37, 152354), Decimal("2523.37"))
        self.assertEqual(c.losses_brought_forward_used(5000, 3000), Decimal(3000))
        self.assertEqual(c.losses_brought_forward_used(5000, 0), 0)
        self.assertEqual(c.losses_brought_forward_used(5000, -10), 0)
        self.assertEqual(c.losses_brought_forward_used(0, 3000), 0)


class LossBoxes(unittest.TestCase):
    def setUp(self):
        import filing
        self.f, self.log = filing, (lambda m: None)

    def test_no_loss_no_boxes(self):
        self.assertEqual(self.f.loss_boxes(0, None, 1000, self.log), {})

    def test_loss_without_claim(self):
        self.assertEqual(self.f.loss_boxes(40000, None, 185000, self.log), {"780": 40000})

    def test_full_claim_limited_by_prior_profit(self):
        self.assertEqual(self.f.loss_boxes(40000, "all", 185000, self.log), {"780": 40000, "275": 40000, "45": True})
        self.assertEqual(self.f.loss_boxes(40000, "all", 15000, self.log)["275"], 15000)

    def test_partial_and_excess_claims(self):
        self.assertEqual(self.f.loss_boxes(40000, "30000", 185000, self.log)["275"], 30000)
        with self.assertRaises(SystemExit):
            self.f.loss_boxes(40000, "50000", 185000, self.log)       # more than the loss
        with self.assertRaises(SystemExit):
            self.f.loss_boxes(40000, "30000", 10000, self.log)        # more than last period's profit
        with self.assertRaises(SystemExit):
            self.f.loss_boxes(40000, "all", None, self.log)           # nothing to check against

    def test_claim_without_loss_refused(self):
        with self.assertRaises(SystemExit):
            self.f.loss_boxes(0, "all", 1000, self.log)


if __name__ == "__main__":
    unittest.main()
