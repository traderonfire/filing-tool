"""Company setup, backup/restore and chart-of-accounts checking for the filing tool.

Nothing here asks questions: menu.py gathers the answers and calls these functions, and filing.py exposes them as
commands, so they can be unit-tested. Company data never goes inside the tool's own folder (which may be public):
it lives in a per-company data folder that you choose, and sources.local.json (gitignored) points to it.
"""
import base64
import copy
import datetime as dt
import io
import json
import os
import re
import shutil
import sqlite3
import zipfile
from pathlib import Path

BACKUP_FORMAT = 1
MAGIC_ENC = b"UKFBAK1E\n"           # encrypted backup; an unencrypted backup is a plain zip file
BACKUP_AAD = b"ukfiling-backup-v1"
COUNTRIES = {                       # key: (ixbrl country code, jurisdiction text, Companies House type code, label)
    "england-and-wales": ("england-and-wales", "England and Wales", "EW", "England and Wales"),
    "scotland": ("scotland", "Scotland", "SC", "Scotland"),
    "northern-ireland": ("northern-ireland", "Northern Ireland", "NI", "Northern Ireland"),
}


class SetupError(Exception):
    pass


# ----------------------------------------------------------------------------- validation helpers

def digits_only(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def check_company_number(s: str) -> str:
    s = (s or "").strip().upper().replace(" ", "")
    if not re.fullmatch(r"[A-Z0-9]{8}", s):
        raise ValueError("A Companies House number is 8 characters, for example 12345678 or SC123456 (pad with leading zeros).")
    return s


def check_utr(s: str) -> str:
    d = digits_only(s)
    if len(d) != 10:
        raise ValueError("A Unique Taxpayer Reference has 10 digits.")
    return d


def check_sort_code(s: str) -> str:
    d = digits_only(s)
    if len(d) != 6:
        raise ValueError("A sort code has 6 digits.")
    return d


def check_slug(s: str) -> str:
    s = (s or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", s):
        raise ValueError("Use 1 to 31 lower-case letters, digits, - or _ (no spaces), for example mycompany.")
    return s


def split_name(full: str):
    parts = (full or "").split()
    if len(parts) < 2:
        return full, ""
    return " ".join(parts[:-1]), parts[-1]


# ----------------------------------------------------------------------------- building the data-folder files

def build_company_json(starter: dict, a: dict) -> dict:
    """company.json from the starter file and the wizard's answers (keys documented in menu.new_company)."""
    c = copy.deepcopy(starter)
    c.pop("_note", None)
    country = COUNTRIES[a.get("country", "england-and-wales")]
    c["name"] = a["name"]
    b = c["business"]
    b["company-name"] = a["name"]
    b["company-number"] = a["number"]
    b["activities"] = a.get("activities", "")
    b["average-employees"] = list(a.get("employees", [0, 0]))
    b["company-formation"] = {"country": country[0], "date": a["formation_date"], "form": "private-limited-company"}
    b["jurisdiction"] = country[1]
    codes = [x for x in a.get("sic_codes", []) if x][:4]
    b["sic-codes"] = codes + [""] * max(0, 2 - len(codes))
    contact = {
        "name": a.get("contact_name", "Company Secretary"),
        "address": [x for x in a.get("address", []) if x][:3],
        "location": a.get("location", ""),
        "county": a.get("county", ""),
        "postcode": a.get("postcode", ""),
        "country": "UK",
        "email": a.get("email", ""),
    }
    ph = a.get("phone")
    contact["phone"] = ({"country": "+44", "area": ph["area"], "number": ph["number"], "type": ph.get("type", "mobile")}
                        if ph else {"country": "+44", "area": "", "number": "", "type": "landline"})
    b["contact"] = contact
    b["directors"] = list(a["directors"])
    b["vat-registration"] = a.get("vat", "")
    b["website"] = {"description": a.get("website_description", "Corporate website"), "url": a.get("website", "")}
    b["is-dormant"] = False
    signer = a["directors"][a.get("signer_index", 1) - 1]
    acc = c["accounting"]
    acc["signed-by"] = signer
    acc["directors-report-signed-by"] = signer
    acc["signing-officer"] = acc["directors-report-signing-officer"] = f"director{a.get('signer_index', 1)}"
    c["tax"] = {"rnd-additional-notification-submitted": False, "rnd-claim-notification-submitted": False,
                "utr": a["utr"]}
    return c


def build_submit_json(starter: dict, a: dict) -> dict:
    s = copy.deepcopy(starter)
    s["_note"] = "Non-secret filing details. Credentials live in secrets.enc (see secrets-set). Dates are filled in at submission time."
    country = COUNTRIES[a.get("country", "england-and-wales")]
    signer = a["directors"][a.get("signer_index", 1) - 1]
    first, second = a.get("declaration_first"), a.get("declaration_second")
    if not first:
        first, second = split_name(signer)
    ph = a.get("phone")
    national = a.get("phone_display") or (("0" + ph["area"] + ph["number"]) if ph else "")
    s["ch"].update({"company-number": a["number"], "company-name": a["name"], "email": a.get("email", ""),
                    "company-type": country[2], "contact-name": a.get("contact_name", signer),
                    "contact-number": national})
    s["hmrc"].update({"declaration-name": signer, "declaration-status": a.get("declaration_status", "Director"),
                      "title": a.get("title", "Mr"), "first-name": first, "second-name": second,
                      "email": a.get("email", ""), "phone": ("44" + ph["area"] + ph["number"]) if ph else ""})
    return s


def build_overrides_text(a: dict) -> str:
    sets = {}
    sets[326] = int(a.get("associated", 0))
    bank = a.get("bank")
    if bank:
        sets.update({920: bank["bank_name"], 925: bank["sort_code"], 930: bank["account_number"], 935: bank["account_name"]})
    signer = a["directors"][a.get("signer_index", 1) - 1]
    sets[975] = signer
    sets[985] = a.get("declaration_status", "Director")
    lines = [
        "# CT600 boxes set by hand, the same every year. Applied after the computed values.",
        "# Yearly decisions (329, 620) and the declaration date (980) do NOT belong here: the menu asks for them each year.",
        "# 326 = number of associated companies; 920-935 = bank details for repayments (private: this file is not for sharing);",
        "# 975/985 = name and status of the person signing the declaration (printed on the preview PDF).",
        "# 'remove' drops a box the generator pre-fills with example values. Other boxes (for example 690, annual",
        "# investment allowance) can be added here when you claim them: copy the value from your return.",
        "set:",
    ]
    for k, v in sets.items():
        lines.append(f"  {k}: {json.dumps(v) if isinstance(v, str) else v}")
    lines.append("remove: [650, 960]")
    return "\n".join(lines) + "\n"


def create_company_files(starter_dir: Path, data_dir: Path, answers: dict = None):
    """Create a company's data folder. With no answers the starter files are copied as they are (EDIT-ME placeholders)."""
    data_dir = Path(data_dir)
    if (data_dir / "company.json").exists():
        raise SetupError(f"{data_dir / 'company.json'} already exists; refusing to overwrite an existing company folder")
    data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(starter_dir / "templates", data_dir / "templates", dirs_exist_ok=True)
    if answers:
        sc = json.loads((starter_dir / "company.json").read_text(encoding="utf-8"))
        ss = json.loads((starter_dir / "submit.json").read_text(encoding="utf-8"))
        (data_dir / "company.json").write_text(json.dumps(build_company_json(sc, answers), indent=2, ensure_ascii=False),
                                               encoding="utf-8")
        (data_dir / "submit.json").write_text(json.dumps(build_submit_json(ss, answers), indent=2, ensure_ascii=False),
                                              encoding="utf-8")
        (data_dir / "ct-overrides.yaml").write_text(build_overrides_text(answers), encoding="utf-8")
    else:
        for f in ("company.json", "submit.json", "ct-overrides.yaml"):
            shutil.copy2(starter_dir / f, data_dir / f)
    (data_dir / "state").mkdir(exist_ok=True)
    (data_dir / "state" / "state.json").write_text(json.dumps({"transaction-id": 0, "submission-id": 0}), encoding="utf-8")
    (data_dir / "archive").mkdir(exist_ok=True)
    (data_dir / "years").mkdir(exist_ok=True)


# ----------------------------------------------------------------------------- backup and restore

_SKIP_DIRS = {"import"}            # legacy plain-text credential files: never put them in a backup
_SKIP_PREFIX = (".cfg-",)


def _iter_files(root: Path, include_archive: bool, include_secrets: bool):
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if rel.parts[0] in _SKIP_DIRS:
            continue
        if rel.parts[0] == "archive" and not include_archive:
            continue
        if p.name == "secrets.enc" and not include_secrets:
            continue
        if p.name.startswith(_SKIP_PREFIX) or "conflicted copy" in p.name.lower():
            continue
        yield p, rel


def estimate_backup_size(data_dir: Path, include_archive=True) -> int:
    return sum(p.stat().st_size for p, _ in _iter_files(Path(data_dir), include_archive, True))


def _kdf(pw: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(pw.encode("utf-8"))


def make_backup(slug: str, data_dir: Path, dest: Path, gnucash_file: str = None, include_archive=True,
                include_secrets=True, include_book=False, passphrase: str = None, tool_version="") -> Path:
    data_dir, dest = Path(data_dir), Path(dest)
    if not (data_dir / "company.json").exists():
        raise SetupError(f"{data_dir} does not look like a company data folder (no company.json)")
    buf = io.BytesIO()
    n_files = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p, rel in _iter_files(data_dir, include_archive, include_secrets):
            z.write(p, "data/" + rel.as_posix())
            n_files += 1
        book_name = None
        if include_book and gnucash_file and Path(gnucash_file).is_file():
            book_name = Path(gnucash_file).name
            z.write(gnucash_file, "book/" + book_name)
        manifest = {"format": BACKUP_FORMAT, "kind": "ukfiling-company-backup", "company": slug,
                    "created": dt.datetime.now().isoformat(timespec="seconds"), "files": n_files,
                    "includes": {"archive": include_archive, "secrets": include_secrets, "book": bool(book_name)},
                    "book_file": book_name, "original_gnucash_path": gnucash_file or "", "tool": tool_version}
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
    raw = buf.getvalue()
    if passphrase:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        n, r, p_ = 2 ** 15, 8, 1
        salt, nonce = os.urandom(16), os.urandom(12)
        header = json.dumps({"kdf": "scrypt", "n": n, "r": r, "p": p_,
                             "salt": base64.b64encode(salt).decode(), "nonce": base64.b64encode(nonce).decode()}).encode()
        ct = AESGCM(_kdf(passphrase, salt, n, r, p_)).encrypt(nonce, raw, BACKUP_AAD)
        raw = MAGIC_ENC + len(header).to_bytes(4, "big") + header + ct
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, dest)
    return dest


def backup_is_encrypted(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(len(MAGIC_ENC)) == MAGIC_ENC


def _open_backup(path: Path, passphrase: str = None) -> bytes:
    raw = Path(path).read_bytes()
    if raw.startswith(MAGIC_ENC):
        if not passphrase:
            raise SetupError("this backup is encrypted; a passphrase is needed")
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        off = len(MAGIC_ENC)
        hl = int.from_bytes(raw[off:off + 4], "big")
        h = json.loads(raw[off + 4:off + 4 + hl])
        try:
            return AESGCM(_kdf(passphrase, base64.b64decode(h["salt"]), h["n"], h["r"], h["p"])).decrypt(
                base64.b64decode(h["nonce"]), raw[off + 4 + hl:], BACKUP_AAD)
        except InvalidTag:
            raise SetupError("wrong passphrase, or the backup file is damaged")
    if not raw.startswith(b"PK"):
        raise SetupError("this is not a backup made by this tool")
    return raw


def read_manifest(path: Path, passphrase: str = None) -> dict:
    with zipfile.ZipFile(io.BytesIO(_open_backup(path, passphrase))) as z:
        try:
            m = json.loads(z.read("manifest.json"))
        except KeyError:
            raise SetupError("this zip is not a company backup (no manifest.json)")
    if m.get("kind") != "ukfiling-company-backup" or m.get("format") != BACKUP_FORMAT:
        raise SetupError("this backup has an unknown format or version")
    return m


def restore_backup(path: Path, data_dir: Path, passphrase: str = None) -> dict:
    """Unpack a backup into an EMPTY (or new) folder. Returns the manifest, plus 'book_path' when a book was included."""
    data_dir = Path(data_dir)
    if data_dir.exists() and any(data_dir.iterdir()):
        raise SetupError(f"{data_dir} is not empty. Restore into a new or empty folder so nothing is overwritten.")
    raw = _open_backup(path, passphrase)
    root = data_dir.resolve()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        m = json.loads(z.read("manifest.json"))
        if m.get("kind") != "ukfiling-company-backup" or m.get("format") != BACKUP_FORMAT:
            raise SetupError("this backup has an unknown format or version")
        for info in z.infolist():                      # check every path first, so a doctored backup writes nothing
            n_ = info.filename
            if n_ != "manifest.json" and not info.is_dir() and n_.startswith(("data/", "book/")):
                t_ = (data_dir / ("books/" + n_[5:] if n_.startswith("book/") else n_[5:])).resolve()
                if root not in t_.parents and t_ != root:
                    raise SetupError(f"unsafe path in backup: {n_}")
        created = not data_dir.exists()
        data_dir.mkdir(parents=True, exist_ok=True)
        for info in z.infolist():
            name = info.filename
            if name == "manifest.json" or info.is_dir():
                continue
            if name.startswith("data/"):
                target = (data_dir / name[5:])
            elif name.startswith("book/"):
                target = data_dir / "books" / name[5:]
                m["book_path"] = str(target)
            else:
                continue
            t = target.resolve()
            if root not in t.parents and t != root:           # refuse path tricks such as ../ in a doctored backup
                raise SetupError(f"unsafe path in backup: {name}")
            t.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(t, "wb") as dst:
                shutil.copyfileobj(src, dst)
    if not (data_dir / "company.json").exists():
        if created:
            shutil.rmtree(data_dir, ignore_errors=True)
        raise SetupError("the backup holds no company.json")
    return m


# ----------------------------------------------------------------------------- chart of accounts check

_ACCT_RE = re.compile(r'"((?:Assets|Liabilities|Equity|Income|Revenue|Expenses|Expense)(?::[^"\\]+)+)"')


def book_accounts(gnucash_file: Path) -> dict:
    """{full account name: (account_type, number of splits)} from a GnuCash SQLite book."""
    con = sqlite3.connect(f"file:{gnucash_file}?mode=ro", uri=True)
    rows = {g: (n, p, t) for g, n, p, t in con.execute("select guid, name, parent_guid, account_type from accounts")}

    def full(g):
        out = []
        while g and g in rows:
            n, p, _ = rows[g]
            if p is None or rows.get(p, (None, None, None))[2] == "ROOT":
                out.append(n)
                break
            out.append(n)
            g = p
        return ":".join(reversed(out))

    used = {g: c for g, c in con.execute("select account_guid, count(*) from splits group by account_guid")}
    return {full(g): (t, used.get(g, 0)) for g, (n, p, t) in rows.items() if t != "ROOT"}


def template_accounts(templates_dir: Path) -> set:
    found = set()
    for f in Path(templates_dir).glob("*.jsonnet"):
        if f.name.startswith(("corptax", "accts")) and not f.name.startswith(("comps", "mapping")):
            continue
        found.update(m.group(1) for m in _ACCT_RE.finditer(f.read_text(encoding="utf-8", errors="replace")))
    return found


def check_chart(gnucash_file: Path, templates_dir: Path) -> dict:
    """Which accounts the templates refer to that the book does not have, and which balance-sheet accounts the
    templates never reach. A parent in the templates covers all its sub-accounts."""
    have = book_accounts(gnucash_file)
    wanted = template_accounts(templates_dir)
    names = set(have)
    missing = sorted(a for a in wanted if a not in names and not any(n.startswith(a + ":") for n in names))
    bs_types = {"ASSET", "BANK", "CASH", "RECEIVABLE", "STOCK", "MUTUAL", "LIABILITY", "CREDIT", "PAYABLE", "EQUITY"}
    unreached = sorted(n for n, (t, used) in have.items()
                       if used > 0 and t in bs_types and not any(n == w or n.startswith(w + ":") for w in wanted)
                       and not any(w.startswith(n + ":") for w in wanted))
    return {"missing": missing, "unreached": unreached, "templates_refer_to": len(wanted), "book_accounts": len(have)}
