"""Tests for the menu's input handling and its next-step logic (no GnuCash, no network)."""
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import filing           # noqa: E402
import menu             # noqa: E402

menu.F = filing


def feed(*lines):
    return mock.patch("builtins.input", side_effect=list(lines))


class Inputs(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(menu.number("1,800.50"), 1800.5)
        self.assertEqual(menu.amount("0"), 0.0)
        with self.assertRaises(ValueError):
            menu.number("<value>")
        with self.assertRaises(ValueError):
            menu.amount("-5")

    def test_date(self):
        self.assertEqual(menu.datev("2026-12-31"), "2026-12-31")
        with self.assertRaises(SystemExit):
            menu.datev("31/12/2026")

    def test_ask_reprompts_until_valid_and_uses_default(self):
        with feed("abc", "", "12"), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(menu.ask("n", 5, menu.amount), 5.0)     # 'abc' rejected, '' takes the default
        with feed("abc", "12"), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(menu.ask("n", None, menu.amount), 12.0)

    def test_q_quits(self):
        with feed("q"), self.assertRaises(menu.Quit):
            menu.ask("x", "1")

    def test_choose_rejects_out_of_range(self):
        with feed("9", "x", "2"), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(menu.choose("t", [("a", ""), ("b", "")]), 2)

    def test_yesno(self):
        with feed("maybe", "y"), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertTrue(menu.yesno("ok?"))
        with feed(""), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertFalse(menu.yesno("ok?", False))


class NextStep(unittest.TestCase):
    def st(self, **kw):
        base = {"built": True, "fresh": True, "warnings": 0, "til_sent": False, "til_ok": False,
                "ct_live": False, "ch": False, "filed_before": False}
        base.update(kw)
        return base

    def test_sequence(self):
        r = menu.recommended
        self.assertEqual(r(self.st(built=False)), "build")
        self.assertEqual(r(self.st(fresh=False)), "build")
        self.assertEqual(r(self.st(warnings=2)), "review")
        self.assertEqual(r(self.st()), "til")
        self.assertEqual(r(self.st(til_sent=True)), "marktil")
        self.assertEqual(r(self.st(til_sent=True, til_ok=True)), "live")
        self.assertEqual(r(self.st(til_sent=True, til_ok=True, ct_live=True)), "ch")
        self.assertIsNone(r(self.st(til_sent=True, til_ok=True, ct_live=True, ch=True)))


if __name__ == "__main__":
    unittest.main()
