"""Financial-year split of an accounting period (build_period): any year end must work."""
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import filing  # noqa: E402

D = dt.date


class FinancialYears(unittest.TestCase):
    def test_calendar_year_spans_two_financial_years(self):
        p = filing.build_period(D(2025, 12, 31))
        self.assertEqual((p["fy1"]["year"], p["fy1"]["start"], p["fy1"]["end"]), ("2024", "2025-01-01", "2025-03-31"))
        self.assertEqual((p["fy2"]["year"], p["fy2"]["start"], p["fy2"]["end"]), ("2025", "2025-04-01", "2025-12-31"))
        self.assertEqual(filing.fy_keys(p), ["fy1", "fy2"])

    def test_31_march_year_end_is_one_financial_year(self):
        p = filing.build_period(D(2026, 3, 31))
        self.assertEqual(p["start"], "2025-04-01")
        self.assertEqual((p["fy1"]["year"], p["fy1"]["start"], p["fy1"]["end"]), ("2025", "2025-04-01", "2026-03-31"))
        self.assertEqual(p["fy2"]["year"], "")
        self.assertEqual(filing.fy_keys(p), ["fy1"])

    def test_empty_fy2_is_zero_days_long(self):
        """The pinned templates apportion profit by days; the placeholder must take none."""
        p = filing.build_period(D(2026, 3, 31))
        s, e = (dt.date.fromisoformat(p["fy2"][k]) for k in ("start", "end"))
        self.assertEqual((e - s).days + 1, 0)

    def test_short_period_inside_one_financial_year(self):
        p = filing.build_period(D(2024, 12, 31), D(2024, 7, 1))
        self.assertEqual(filing.fy_keys(p), ["fy1"])
        self.assertEqual((p["fy1"]["start"], p["fy1"]["end"]), ("2024-07-01", "2024-12-31"))

    def test_short_period_ending_on_31_march_starting_mid_year(self):
        p = filing.build_period(D(2025, 3, 31), D(2024, 10, 1))
        self.assertEqual(filing.fy_keys(p), ["fy1"])
        self.assertEqual(p["fy1"]["end"], "2025-03-31")

    def test_day_after_31_march_adds_a_one_day_second_year(self):
        p = filing.build_period(D(2026, 4, 1), D(2025, 4, 2))
        self.assertEqual(filing.fy_keys(p), ["fy1", "fy2"])
        self.assertEqual((p["fy2"]["start"], p["fy2"]["end"]), ("2026-04-01", "2026-04-01"))

    def test_every_month_end_builds(self):
        for m in range(1, 13):
            end = dt.date(2026, m + 1, 1) - dt.timedelta(days=1) if m < 12 else D(2026, 12, 31)
            p = filing.build_period(end)
            self.assertIn("fy1", filing.fy_keys(p), end)
            # FY1 always starts with the period; the last covered year ends with it
            self.assertEqual(p["fy1"]["start"], p["start"])
            last = p["fy2"] if "fy2" in filing.fy_keys(p) else p["fy1"]
            self.assertEqual(last["end"], p["end"])


if __name__ == "__main__":
    unittest.main()
