"""Tests for company setup, backup/restore and the new-company wizard (no GnuCash, no network)."""
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import filing           # noqa: E402
import menu             # noqa: E402
import setup_tools as st    # noqa: E402

STARTER = Path(__file__).resolve().parent.parent / "starter"

ANSWERS = {"name": "Acme Widgets Limited", "number": "12345678", "utr": "1234567890", "country": "scotland",
           "formation_date": "2020-09-11", "activities": "Widgets", "sic_codes": ["62020"],
           "address": ["1 High Street", "Floor 2"], "location": "Glasgow", "county": "", "postcode": "G1 1AA",
           "email": "info@acme.example", "phone": {"type": "landline", "area": "141", "number": "4960000"},
           "directors": ["Jane Doe", "John Roe"], "signer_index": 2, "employees": [3, 2], "associated": 1,
           "bank": {"bank_name": "Example Bank", "sort_code": "123456", "account_number": "12345678",
                    "account_name": "Acme Widgets Ltd"}}


def silent():
    return mock.patch("sys.stdout", new=io.StringIO())


class Validators(unittest.TestCase):
    def test_company_number(self):
        self.assertEqual(st.check_company_number("sc 123456"), "SC123456")
        with self.assertRaises(ValueError):
            st.check_company_number("1234")

    def test_utr_and_sort_code(self):
        self.assertEqual(st.check_utr("12345 67890"), "1234567890")
        with self.assertRaises(ValueError):
            st.check_utr("123")
        self.assertEqual(st.check_sort_code("12-34-56"), "123456")
        with self.assertRaises(ValueError):
            st.check_sort_code("1234")

    def test_slug(self):
        self.assertEqual(st.check_slug(" MyCo "), "myco")
        for bad in ("", "my co", "-x", "a" * 40):
            with self.assertRaises(ValueError):
                st.check_slug(bad)


class CreateFiles(unittest.TestCase):
    def test_answers_land_in_the_right_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d) / "acme"
            st.create_company_files(STARTER, d, ANSWERS)
            c = json.loads((d / "company.json").read_text(encoding="utf-8"))
            s = json.loads((d / "submit.json").read_text(encoding="utf-8"))
            o = (d / "ct-overrides.yaml").read_text(encoding="utf-8")
            self.assertEqual(c["business"]["company-number"], "12345678")
            self.assertEqual(c["business"]["jurisdiction"], "Scotland")
            self.assertEqual(c["business"]["average-employees"], [3, 2])
            self.assertEqual(c["accounting"]["signed-by"], "John Roe")
            self.assertEqual(c["accounting"]["signing-officer"], "director2")
            self.assertEqual(c["tax"]["utr"], "1234567890")
            self.assertEqual(c["business"]["sic-codes"], ["62020", ""])
            self.assertEqual(s["ch"]["company-type"], "SC")
            self.assertEqual(s["hmrc"]["first-name"], "John")
            self.assertEqual(s["hmrc"]["phone"], "441414960000")
            self.assertIn("326: 1", o)
            self.assertIn("920: \"Example Bank\"", o)
            self.assertIn("925: \"123456\"", o)
            self.assertTrue((d / "templates" / "accts.jsonnet").exists())
            self.assertEqual(json.loads((d / "state" / "state.json").read_text()), {"transaction-id": 0, "submission-id": 0})
            import yaml
            self.assertEqual(yaml.safe_load(o)["remove"], [650, 960])

    def test_no_company_data_leaks_from_the_starter(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d) / "x"
            st.create_company_files(STARTER, d, ANSWERS)
            text = (d / "company.json").read_text(encoding="utf-8") + (d / "submit.json").read_text(encoding="utf-8")
            for leftover in ("EDIT-ME", "Bloggs", "example.com", "1241241244", "Placee"):
                self.assertNotIn(leftover, text)

    def test_refuses_to_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d) / "acme"
            st.create_company_files(STARTER, d, ANSWERS)
            with self.assertRaises(st.SetupError):
                st.create_company_files(STARTER, d, ANSWERS)


class Backup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.d = self.root / "acme"
        st.create_company_files(STARTER, self.d, ANSWERS)
        (self.d / "secrets.enc").write_text("{encrypted}")
        (self.d / "archive" / "2025").mkdir(parents=True)
        (self.d / "archive" / "2025" / "accts.xhtml").write_text("<x/>")
        (self.d / "import").mkdir()
        (self.d / "import" / "hmrc-config.json").write_text('{"password": "plain"}')
        (self.d / ".cfg-abc.json").write_text('{"password": "plain"}')
        (self.d / "state" / "ledger (conflicted copy).jsonl").write_text("x")

    def tearDown(self):
        self.tmp.cleanup()

    def names(self, path, pw=None):
        raw = st._open_backup(path, pw)
        return zipfile.ZipFile(io.BytesIO(raw)).namelist()

    def test_never_includes_plaintext_credentials_or_temp_files(self):
        out = st.make_backup("acme", self.d, self.root / "b.zip")
        n = self.names(out)
        self.assertFalse([x for x in n if "import" in x or ".cfg-" in x or "conflicted" in x])
        self.assertIn("data/secrets.enc", n)
        self.assertIn("data/archive/2025/accts.xhtml", n)

    def test_options_leave_things_out(self):
        out = st.make_backup("acme", self.d, self.root / "b.zip", include_archive=False, include_secrets=False)
        n = self.names(out)
        self.assertNotIn("data/secrets.enc", n)
        self.assertFalse([x for x in n if "archive" in x])

    def test_round_trip_plain_and_encrypted(self):
        for pw in (None, "s3cret"):
            out = st.make_backup("acme", self.d, self.root / f"b{pw}.bak", passphrase=pw)
            self.assertEqual(st.backup_is_encrypted(out), bool(pw))
            dest = self.root / f"restored{pw}"
            m = st.restore_backup(out, dest, pw)
            self.assertEqual(m["company"], "acme")
            self.assertEqual((dest / "company.json").read_bytes(), (self.d / "company.json").read_bytes())
            self.assertEqual((dest / "secrets.enc").read_text(), "{encrypted}")

    def test_encrypted_backup_needs_the_right_passphrase_and_hides_content(self):
        out = st.make_backup("acme", self.d, self.root / "e.ukfbak", passphrase="s3cret")
        self.assertNotIn(b"Acme Widgets", out.read_bytes())
        with self.assertRaises(st.SetupError):
            st.restore_backup(out, self.root / "r1", "wrong")
        with self.assertRaises(st.SetupError):
            st.restore_backup(out, self.root / "r2", None)
        self.assertFalse((self.root / "r1").exists() and any((self.root / "r1").iterdir()))

    def test_restore_refuses_non_empty_folder(self):
        out = st.make_backup("acme", self.d, self.root / "b.zip")
        with self.assertRaises(st.SetupError):
            st.restore_backup(out, self.d)

    def test_restore_rejects_path_tricks_and_writes_nothing(self):
        evil = self.root / "evil.zip"
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr("manifest.json", json.dumps({"format": 1, "kind": "ukfiling-company-backup", "company": "e",
                                                    "created": "x", "files": 1,
                                                    "includes": {"archive": 0, "secrets": 0, "book": 0}}))
            z.writestr("data/company.json", "{}")
            z.writestr("data/../../escaped.txt", "x")
        with self.assertRaises(st.SetupError):
            st.restore_backup(evil, self.root / "r3")
        self.assertFalse((self.root / "escaped.txt").exists())
        self.assertFalse((self.root / "r3").exists())

    def test_not_a_backup(self):
        junk = self.root / "junk"
        junk.write_text("hello")
        with self.assertRaises(st.SetupError):
            st.read_manifest(junk)

    def test_includes_book_when_asked(self):
        book = self.root / "my.gnucash"
        book.write_bytes(b"SQLite format 3\x00data")
        out = st.make_backup("acme", self.d, self.root / "b.zip", gnucash_file=str(book), include_book=True)
        m = st.restore_backup(out, self.root / "rb")
        self.assertEqual(Path(m["book_path"]).read_bytes(), book.read_bytes())


class Wizard(unittest.TestCase):
    def test_wizard_creates_and_registers_a_company(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FILING_SOURCES"] = str(Path(tmp) / "sources.json")
            menu.F = filing
            data = str(Path(tmp) / "data" / "acme")
            answers = ["acme", "Acme Widgets Limited", "12345678", "1234567890", "", "2020-09-11", "Widgets", "62020",
                       "1 High Street", "", "", "London", "", "ab1 2cd", "info@acme.example",
                       "landline", "20", "79460958", "", "", "Jane Doe", "n", "", "3", "2", "", "", "", "",
                       "1", "y", "Example Bank", "12-34-56", "12345678", "Acme Ltd", data, "-", "", "n"]
            try:
                with mock.patch("builtins.input", side_effect=answers), silent():
                    self.assertEqual(menu.new_company(), "acme")
                reg = json.loads((Path(tmp) / "sources.json").read_text())["companies"]["acme"]
                self.assertEqual(reg["data_dir"], data.replace("\\", "/"))
                c = json.loads((Path(data) / "company.json").read_text(encoding="utf-8"))
                self.assertEqual(c["business"]["contact"]["postcode"], "AB1 2CD")
                self.assertEqual(c["business"]["average-employees"], [3, 2])
                self.assertIn("326: 1", (Path(data) / "ct-overrides.yaml").read_text())
            finally:
                os.environ.pop("FILING_SOURCES", None)

    def test_wizard_rejects_data_inside_the_tool_folder(self):
        menu.F = filing
        with self.assertRaises(ValueError):
            menu.valid_folder_outside_tool(str(filing.ROOT / "mydata"))
        self.assertTrue(menu.valid_folder_outside_tool("/tmp/elsewhere"))

    def test_gnucash_file_must_be_sqlite(self):
        menu.F = filing
        with tempfile.TemporaryDirectory() as tmp:
            x = Path(tmp) / "a.gnucash"
            x.write_bytes(b"\x1f\x8b gzip xml")
            with self.assertRaises(ValueError):
                menu.valid_gnucash_file(str(x))
            x.write_bytes(b"SQLite format 3\x00rest")
            self.assertEqual(menu.valid_gnucash_file(str(x)), str(x))
            self.assertEqual(menu.valid_gnucash_file("-"), "")


if __name__ == "__main__":
    unittest.main()
