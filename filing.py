#!/usr/bin/env python3
"""filing.py: UK company accounts (Companies House) and CT600 (HMRC) from GnuCash.

This tool holds NO company data. Each company has a data folder (its "filing_data") that holds
everything specific to it: templates, company details, fixed CT600 boxes, Companies House counters,
filed copies, and its credentials in an encrypted file. sources.local.json says where those folders
and the GnuCash books are on this machine. Run through filing.ps1 (uses the pinned virtual environment).

    .\\filing.ps1                                     # guided menus (recommended)
    .\\filing.ps1 doctor
    .\\filing.ps1 build mycompany 2026 --period-end 2026-12-31 --set 620=0 --set 329=false
    .\\filing.ps1 ct-submit mycompany 2026            # Test-in-Live (default)
    .\\filing.ps1 mark-til-ok mycompany 2026          # after HMRC's "would have been processed" email
    .\\filing.ps1 ch-submit mycompany 2026
    .\\filing.ps1 ct-submit mycompany 2026 --live

Only ch-submit and ct-submit talk to HMRC or Companies House.
"""
import argparse
import base64
import copy
import datetime as dt
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

import filing_calc as calc
import setup_tools as st

ROOT = Path(__file__).resolve().parent
PINS = json.loads((ROOT / "tools" / "pins.json").read_text(encoding="utf-8"))
VENDOR = ROOT / "vendor" / "ixbrl-reporter-jsonnet"
GLUE = ROOT / "tools" / "glue"
STARTER = ROOT / "starter"
IS_WIN = os.name == "nt"

# CT600 boxes that are set by hand rather than computed.
FIXED_BOXES = [4, 40, 80, 326, 618, 650, 690, 920, 925, 930, 935, 960, 975, 985]
# Boxes that are a fresh decision every year: never carried forward silently.
YEARLY_BOXES = [329, 620, 980]
DECLARATION_DATE_BOX = 980
HMRC_SECRETS = ["username", "password", "vendor-id"]
CH_SECRETS = ["presenter-id", "authentication", "company-authentication-code"]
STATE_KEYS = ("transaction-id", "submission-id")
CT600_RUN = ROOT / "tools" / "ct600_run.py"
_RETURN_TYPE = "new"      # set per command: "new" or "amended" (see ct600_run.py)
SECRETS_FILE = "secrets.enc"
AAD = b"ukfiling-secrets-v1"


class Fatal(SystemExit):
    def __init__(self, msg):
        super().__init__(f"\nERROR: {msg}\n")


# ----------------------------------------------------------------------------- generic helpers

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def venv_script(name: str) -> str:
    p = Path(sys.executable).parent / (name + (".exe" if IS_WIN else ""))
    if not p.exists():
        raise Fatal(f"{name} not found next to the Python interpreter ({p}). Run bootstrap.ps1 first.")
    return str(p)


def jsonnet_bin() -> str:
    p = ROOT / "tools" / "bin" / ("jsonnet.exe" if IS_WIN else "jsonnet")
    if not p.exists():
        raise Fatal(f"jsonnet not found at {p}. Run bootstrap.ps1 first.")
    return str(p)


def env() -> dict:
    e = dict(os.environ)
    e["PYTHONUTF8"] = "1"
    e["PYTHONIOENCODING"] = "utf-8"
    e["CT600_RETURN_TYPE"] = _RETURN_TYPE
    return e


class Log:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, msg: str):
        line = f"{dt.datetime.now().isoformat(timespec='seconds')}  {msg}"
        print(msg)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def run(cmd, log, cwd=None, stdout_to: Path = None, check=True, quiet=False):
    """Run a command with no shell. Output is written as raw bytes, so there is no
    PowerShell redirection and none of its UTF-16 / BOM problems."""
    shown = " ".join(str(c) for c in cmd)
    log(f"$ {shown}")
    if stdout_to:
        with open(stdout_to, "wb") as f:
            p = subprocess.run(cmd, cwd=cwd, env=env(), stdout=f, stderr=subprocess.PIPE)
        err, out = p.stderr.decode("utf-8", "replace"), ""
    else:
        p = subprocess.run(cmd, cwd=cwd, env=env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out, err = p.stdout.decode("utf-8", "replace"), ""
        if out and not quiet:
            print(out.rstrip())
    if p.returncode != 0 and check:
        raise Fatal(f"command failed (exit {p.returncode}): {shown}\n{(err or out)[-1500:]}")
    if err.strip() and not quiet:
        with open(log.path, "a", encoding="utf-8") as f:
            f.write(err)
    return out


def load_json(p: Path) -> dict:
    if not p.exists():
        raise Fatal(f"missing {p}")
    return json.loads(p.read_text(encoding="utf-8-sig"))


def safe_write(path: Path, text: str, force: bool, note: str = ""):
    if path.exists() and not force:
        raise Fatal(f"{path} already exists. Re-run with --force to overwrite it.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {path}{note}")


# ----------------------------------------------------------------------------- where things are

def sources_file() -> Path:
    return Path(os.environ["FILING_SOURCES"]) if os.environ.get("FILING_SOURCES") else ROOT / "sources.local.json"


def load_sources(required=True) -> dict:
    f = sources_file()
    if not f.exists():
        if required:
            raise Fatal("sources.local.json not found. Copy sources.local.example.json to sources.local.json "
                        "and fill in your folders (or run init-company for a new company).")
        return {"companies": {}}
    return json.loads(f.read_text(encoding="utf-8-sig"))


def companies() -> dict:
    return load_sources().get("companies", {})


def cdata(slug: str) -> Path:
    """The company's own data folder: the single source of truth for everything company specific."""
    c = companies().get(slug)
    if not c:
        raise Fatal(f"company '{slug}' is not in sources.local.json (known: {', '.join(companies()) or 'none'})")
    d = Path(c.get("data_dir", ""))
    if not d.is_dir():
        raise Fatal(f"data folder for '{slug}' not found: {d}")
    return d


def books_path(slug: str) -> Path:
    p = companies().get(slug, {}).get("gnucash_file", "")
    if not p or str(p).startswith("EDIT-ME"):
        raise Fatal(f"No GnuCash path for '{slug}'. Set companies.{slug}.gnucash_file in sources.local.json.")
    return Path(p)


def run_dir(slug: str, year) -> Path:
    return ROOT / "runs" / slug / str(year)


def check_conflicts(slug: str):
    """A synced folder can fork files into 'conflicted copy' duplicates. Never file while one exists."""
    bad = [p for p in cdata(slug).rglob("*") if "conflicted copy" in p.name.lower()]
    if bad:
        raise Fatal("conflicted-copy files found in the data folder. Resolve them first (state.json especially):\n  "
                    + "\n  ".join(str(b) for b in bad[:10]))


# ----------------------------------------------------------------------------- encrypted credentials

_PASS = {}
_SECRETS = {}


def passphrase(confirm=False) -> str:
    if "p" in _PASS:
        return _PASS["p"]
    pw = os.environ.get("FILING_PASSPHRASE")
    if pw is None:
        pw = getpass.getpass("Passphrase for the credentials file: ")
        if confirm and getpass.getpass("Repeat passphrase: ") != pw:
            raise Fatal("passphrases do not match")
    if not pw:
        raise Fatal("empty passphrase")
    _PASS["p"] = pw
    return pw


def _kdf(pw: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(pw.encode("utf-8"))


def write_secrets(path: Path, payload: dict, pw: str):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    n, r, p = 2 ** 15, 8, 1
    salt, nonce = os.urandom(16), os.urandom(12)
    ct = AESGCM(_kdf(pw, salt, n, r, p)).encrypt(nonce, json.dumps(payload).encode("utf-8"), AAD)
    b64 = lambda b: base64.b64encode(b).decode()
    path.write_text(json.dumps({"v": 1, "kdf": "scrypt", "n": n, "r": r, "p": p,
                                "salt": b64(salt), "nonce": b64(nonce), "ct": b64(ct)}, indent=1), encoding="utf-8")


def read_secrets(path: Path, pw: str) -> dict:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = json.loads(path.read_text(encoding="utf-8"))
    try:
        raw = AESGCM(_kdf(pw, base64.b64decode(d["salt"]), d["n"], d["r"], d["p"])).decrypt(
            base64.b64decode(d["nonce"]), base64.b64decode(d["ct"]), AAD)
    except InvalidTag:
        raise Fatal("wrong passphrase, or the credentials file is damaged")
    return json.loads(raw)


def secrets_for(slug: str) -> dict:
    if slug not in _SECRETS:
        f = cdata(slug) / SECRETS_FILE
        if not f.exists():
            raise Fatal(f"{f} not found. Create it with: filing.ps1 secrets-set {slug} (or secrets-import)")
        _SECRETS[slug] = read_secrets(f, passphrase())
    return _SECRETS[slug]


def secret(slug: str, field: str) -> str:
    group, name = field.split("/")
    v = (secrets_for(slug).get(group) or {}).get(name)
    if not v:
        raise Fatal(f"credential {field} is missing for {slug}. Run: filing.ps1 secrets-set {slug}")
    return str(v)


# ----------------------------------------------------------------------------- dates

def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    m += 1
    last = (dt.date(y + (m == 12), (m % 12) + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, m, min(d.day, last))


def period_name(start: dt.date, end: dt.date) -> str:
    if start.month == 1 and start.day == 1 and end.month == 12:
        return str(end.year)
    return f"{start.year}/{str(end.year)[2:]}"


def build_period(end: dt.date, start: dt.date = None, months: int = 12, report_date: dt.date = None) -> dict:
    """All dates the jsonnet templates need, computed in one place."""
    start = start or add_months(end + dt.timedelta(days=1), -months)
    if start >= end:
        raise Fatal("period start is not before period end")
    prior_end = start - dt.timedelta(days=1)
    prior_start = add_months(start, -months)
    fy_year = lambda d: d.year if d.month >= 4 else d.year - 1
    iso = lambda d: d.isoformat()
    fy1_end = dt.date(fy_year(start) + 1, 3, 31)
    fy1 = {"name": "FY1", "year": str(fy_year(start)), "start": iso(start), "end": iso(min(end, fy1_end))}
    if end > fy1_end:
        # The period crosses 31 March, so it covers two financial years.
        fy2_start = fy1_end + dt.timedelta(days=1)
        fy2 = {"name": "FY2", "year": str(fy_year(fy2_start)), "start": iso(fy2_start), "end": iso(end)}
    else:
        # The period sits inside one financial year (any year end from 1 April to 31 March, including 31 March
        # itself). The pinned templates still read metadata.tax.fy2, but leave out the FY2 facts and boxes when its
        # year is "" (see tax-chargeable.libsonnet). The empty range (start one day after end) is 0 days long, so
        # the FY2 apportionment of profit is nil and the totals are FY1's alone.
        fy2 = {"name": "FY2", "year": "", "start": iso(end + dt.timedelta(days=1)), "end": iso(end)}
    fy = {"fy1": fy1, "fy2": fy2}
    return {
        "start": iso(start), "end": iso(end), "name": period_name(start, end),
        "prior": {"start": iso(prior_start), "end": iso(prior_end), "name": period_name(prior_start, prior_end)},
        "report_date": iso(report_date or end),
        "ct_report_date": iso(start),
        **fy,
    }


def fy_keys(period: dict) -> list:
    """The financial years a period really covers: ['fy1', 'fy2'], or just ['fy1'] inside a single financial year
    (where fy2 is an empty placeholder with year "")."""
    return [k for k in ("fy1", "fy2") if period.get(k, {}).get("year")]


def parse_date(s: str) -> dt.date:
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        raise Fatal(f"'{s}' is not a date in YYYY-MM-DD form")


# ----------------------------------------------------------------------------- build

def cmd_build(a):
    slug, year = a.company, str(a.year)
    cd = cdata(slug)
    check_conflicts(slug)
    company = load_json(cd / "company.json")
    end = parse_date(a.period_end)
    period = build_period(end, parse_date(a.period_start) if a.period_start else None,
                          report_date=parse_date(a.report_date) if a.report_date else None)
    if a.rate is not None:
        period["rate"] = a.rate          # first rate of tax (%), applied to both financial years
    rd = run_dir(slug, year)
    (rd / "inputs").mkdir(parents=True, exist_ok=True)
    log = Log(rd / "run.log")
    log(f"=== build {slug} {year}  period {period['start']} to {period['end']}")
    log(f"data folder: {cd}")
    global _RETURN_TYPE
    filed = ct_filed_versions(slug, year)
    if a.amend:
        if not filed:
            raise Fatal(f"--amend: no live CT600 filing of {slug} {year} is archived, so there is nothing to amend. "
                        "Build without --amend to file the original return.")
        deadline = calc.amendment_deadline(end)
        if dt.date.today() > deadline:
            raise Fatal(f"--amend: the window to amend this return closed on {deadline} (12 months after the "
                        f"filing deadline {calc.filing_deadline(end)}). Write to HMRC instead.")
        _RETURN_TYPE = "amended"
        log(f"AMENDED RETURN: replaces the filing archived as {filed[-1][1].name}. HMRC accepts amendments until {deadline}.")
    else:
        _RETURN_TYPE = "new"
        if filed:
            log(f"WARNING: a live CT600 for {year} is already archived ({filed[-1][1].name}). This build can only be "
                "used for checking. To file a changed return rebuild with --amend.")
    (rd / "return-type").write_text(_RETURN_TYPE, encoding="utf-8")

    # 1. snapshot the GnuCash book so the filing is reproducible from the run folder
    src = books_path(slug)
    if not src.exists():
        raise Fatal(f"GnuCash file not found: {src}")
    if Path(str(src) + ".LCK").exists():
        log("WARNING: GnuCash lock file present. Close GnuCash before building.")
    snap = rd / "inputs" / src.name
    shutil.copy2(src, snap)
    (rd / "inputs" / "SHA256.txt").write_text(f"{sha256(snap)}  {snap.name}\n", encoding="utf-8")
    log(f"snapshot {snap.name} sha256={sha256(snap)[:16]}...")
    try:                                    # an SQLite book records "open in GnuCash" in its gnclock table
        import sqlite3
        locks = sqlite3.connect(f"file:{snap}?mode=ro", uri=True).execute("select count(*) from gnclock").fetchone()[0]
        if locks:
            log("WARNING: GnuCash has this book open (lock recorded in the file). Edits made but not yet saved there "
                "are not in this snapshot. Close GnuCash and rebuild for the final filing.")
    except Exception:
        pass

    # 2. stage the exact templates used: the company's own files plus this tool's metadata glue
    if not (cd / "templates").is_dir():
        raise Fatal(f"{cd / 'templates'} missing. A company's templates live in its data folder.")
    tdir = rd / "templates"
    if tdir.exists():
        shutil.rmtree(tdir)
    shutil.copytree(cd / "templates", tdir)
    for g in ("metadata.jsonnet", "metadata-ct.jsonnet", "ct-constants.jsonnet"):
        shutil.copy2(GLUE / g, tdir / g)
    # Computed values (brought-forward losses, marginal relief) are added to the company's own comps-ct.jsonnet
    # by a wrapper, so the company's template stays as it is.
    own = tdir / "comps-ct.jsonnet"
    if own.exists():
        own.rename(tdir / "comps-ct-company.jsonnet")
        base = 'import "comps-ct-company.jsonnet"'
    else:
        base = "function(accts) []"
    own.write_text(f'local base = ({base});\nfunction(accts) base(accts) + (import "ct-constants.jsonnet")(accts)\n',
                   encoding="utf-8")
    ctx_file = rd / "period.json"
    ctx_file.write_text(json.dumps(period, indent=2), encoding="utf-8")
    company_file = cd / "company.json"
    yearly = cd / "years" / f"{year}.json"
    if yearly.exists():
        try:
            emp = json.loads(yearly.read_text(encoding="utf-8")).get("average_employees")
        except Exception:
            emp = None
        if emp:                       # the menu remembers this year's average employees; apply them to a run copy
            merged = copy.deepcopy(company)
            merged["business"]["average-employees"] = emp
            company_file = rd / "company.json"
            company_file.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
            log(f"average employees {emp[0]} (this year) / {emp[1]} (last year) from years/{year}.json")

    def jsonnet(tmpl: str, out: str):
        run([jsonnet_bin(), "-J", str(VENDOR), "-J", str(tdir),
             "--ext-str", f"gnucash_file={snap}",
             "--ext-code-file", f"company={company_file}",
             "--ext-code-file", f"period={ctx_file}",
             str(tdir / tmpl), "-o", str(rd / out)], log)

    def ixbrl(js, x):
        run([sys.executable, "-m", "ixbrl_reporter", str(rd / js), "report", "ixbrl"], log, cwd=rd, stdout_to=rd / x)
        if (rd / x).stat().st_size < 2000:
            raise Fatal(f"{x} is suspiciously small ({(rd / x).stat().st_size} bytes). Check run.log.")

    # 3. accounts iXBRL
    jsonnet("accts.jsonnet", "accts.json")
    ixbrl("accts.json", "accts.xhtml")

    # 3b. CT computations, in up to three passes: (1) profit before losses, (2) with brought-forward losses from the
    # loss ledger, (3) with marginal relief computed from the resulting profits. See tools/glue/ct-constants.jsonnet.
    fixed = fixed_boxes(cd, a.set or [])
    assoc = int(num(fixed.get("326")) or 0)
    franked = num(fixed.get("620")) or 0.0
    ledger = load_losses(slug)
    try:
        pool = calc.pool_before(ledger["periods"], parse_date(period["start"]))
    except ValueError as e:
        raise Fatal(f"loss ledger ({losses_path(slug)}): {e}")
    constants = {"losses_bf": 0}

    def ct_pass():
        period["constants"] = constants
        ctx_file.write_text(json.dumps(period, indent=2), encoding="utf-8")
        jsonnet("corptax.jsonnet", "ct.json")
        ixbrl("ct.json", "ct.xhtml")
        return facts(rd / "ct.xhtml")

    cf = ct_pass()
    trading = cfact(cf, period, "AdjustedTradingProfitOfThisPeriod") or 0.0
    bf = calc.losses_brought_forward_used(pool, trading)
    if bf > 0:
        constants["losses_bf"] = -float(bf)          # the library's internal sign: a deduction is negative
        cf = ct_pass()
        got = cfact(cf, period, "TradingLossesBroughtForward")
        net = cfact(cf, period, "NetTradingProfits")
        if got is None or abs(got - float(bf)) > 0.005 or net is None or abs(net - (trading - float(bf))) > 1.0:
            raise Fatal(f"brought-forward losses of {bf} were not picked up correctly by the computations "
                        f"(box 160 fact {got}, net trading profits {net}, expected {trading - float(bf):,.2f}).")
    if not ledger.get("exists"):
        log(f"WARNING: no loss ledger at {losses_path(slug)}: brought-forward losses are taken as 0. If the company "
            "has trading losses from earlier periods, record them with the losses command before filing.")
    chargeable = cfact(cf, period, "TotalProfitsChargeableToCorporationTax") or 0.0
    augmented = chargeable + franked
    if "rate" not in period and not any(period[k]["year"] in (company.get("ct_rates") or {}) for k in fy_keys(period)):
        # No rate configured for either financial year: take it from the profit limits instead of defaulting to 19%.
        want = calc.expected_first_rate(parse_date(period["start"]), parse_date(period["end"]), augmented, assoc)
        auto = 25 if want is None else want
        log(f"RATE: none configured for {' / '.join('FY' + period[k]['year'] for k in fy_keys(period))} (company.json ct_rates "
            f"or --rate); using {auto}% from the profit limits (augmented profits {augmented:,.0f}, associated companies {assoc}).")
        if auto != 19:
            period["rate"] = auto
            cf = ct_pass()
    mr = calc.marginal_relief(parse_date(period["start"]), parse_date(period["end"]), chargeable, augmented, assoc)
    if mr > 0:
        used = [cfact(cf, period, f"FY{k[2]}FirstRateOfTax") for k in fy_keys(period)]
        if any(r is not None and abs(r - 25) > 1e-9 for r in used):
            raise Fatal(f"augmented profits {augmented:,.0f} are in the marginal relief band (associated companies {assoc}), "
                        f"which needs the first rate set to 25% (rates used: {used}). company.json ct_rates has no entry for "
                        f"{', '.join('FY' + period[k]['year'] for k in fy_keys(period) if period[k]['year'] not in (company.get('ct_rates') or {})) or 'some year'}"
                        ": add it (25), or pass --rate 25.")
        constants["marginal_relief"] = float(mr)
        cf = ct_pass()
        got = cfact(cf, period, "MarginalRateReliefForRingFenceTradesPayable")
        if got is None or abs(got - float(mr)) > 0.005:
            raise Fatal(f"marginal relief {mr} was not picked up by the computations (fact shows {got}).")
        log(f"MARGINAL RELIEF: augmented profits {augmented:,.2f} lie between the limits; relief {mr:,.2f} "
            "computed and entered in box 435.")
    arising = cfact(cf, period, "TradingLossesOfThisOrLaterAP") or 0.0
    prior = prior_chargeable(slug, year)
    derived = loss_boxes(arising, carry_back=a.carry_back, prior_profit=prior, log=log)
    if bf > 0:       # the library fills 155 and 165 from the same (net) fact and leaves 160 empty
        derived["155"] = round(trading, 2)
        derived["160"] = float(bf)
    if "fy2" not in fy_keys(period):
        # Inside one financial year: the computations carry a nil FY2 line, but the return must have no FY2 boxes
        # (380-395 empty), or the submission would contain a FinancialYearTwo with a profit and tax but no year.
        for box in ("380", "385", "390", "395"):
            derived[box] = None
        log(f"FY: the period lies inside one financial year (FY{period['fy1']['year']}), so the CT600 has no FY2 boxes.")
    claimed = num(derived.get("275")) or 0.0
    log(f"LOSS POOL: brought forward {pool:,.2f}, used this period {bf:,.2f}, arising {arising:,.2f}, "
        f"carried back {claimed:,.2f}, carried forward after this period {pool - bf + D(arising) - D(claimed):,.2f}. "
        "The ledger is updated only when a LIVE filing is made.")
    period["losses"] = {"pool_bf": float(pool), "used": float(bf), "arising": arising, "carried_back": claimed}

    # 4. CT600 form values: generate, then apply the fixed boxes
    gen = rd / "form-values.generated.yaml"
    run([sys.executable, "-m", "ct600", "--computations", str(rd / "ct.xhtml"), "--output-form-values"],
        log, cwd=rd, stdout_to=gen)
    merged = merge_form_values(gen, cd / "ct-overrides.yaml", a.set or [], a.sign_date, log, derived)
    (rd / "form-values.yaml").write_text(merged, encoding="utf-8", newline="\n")

    # 5. checks
    problems = run_checks(slug, year, rd, period, log)
    if not a.no_xml_check:
        dry_run_ct_xml(slug, rd, log)
    try:
        make_preview(rd, log)
    except SystemExit as e:
        log(f"WARNING: CT600 preview PDF not created: {str(e).strip()[:160]}")
    (rd / "build-summary.json").write_text(json.dumps(
        {"built_at": dt.datetime.now().isoformat(timespec="seconds"), "warnings": problems,
         "period": period, "hash": combined_hash(rd)}, indent=2), encoding="utf-8")
    for stale in ("til-sent-hash", "til-ok"):      # a rebuild invalidates any earlier Test-in-Live
        (rd / stale).unlink(missing_ok=True)
    log("")
    log("BUILD COMPLETE" + (f" with {problems} warning(s), read them above" if problems else ""))
    log(f"outputs in {rd}")
    log(f"Next: review form-values.yaml and ct600-preview.pdf, then ct-submit. 'filing.ps1 status {slug} {year}' shows where you are.")


def D(x):
    return calc.D(x)


def loss_boxes(loss: float, carry_back, prior_profit, log) -> dict:
    """The ct600 library never fills boxes 275, 780 or 45, although the computations carry the loss
    (TradingLossesOfThisOrLaterAP). Derive them here.
    780 = the loss arising in this period (always); 275 and 45 only when a carry-back claim is asked for.
    A carry-back can use at most the previous period's profits chargeable (prior_profit, from the archived filing)."""
    if loss <= 0:
        if carry_back:
            raise Fatal("--carry-back given but this period has no trading loss in the computations.")
        return {}
    out = {"780": round(loss, 2)}
    log(f"LOSS PERIOD: trading loss {loss:,.2f}. Box 155 stays 0 and box 780 is set to the loss.")
    if carry_back:
        if prior_profit is None:
            raise Fatal("--carry-back needs last year's filed computations (archive/<year-1>/ct.xhtml) to see the "
                        "profits the loss would be set against.")
        room = max(prior_profit, 0.0)
        amount = min(loss, room) if carry_back == "all" else num(carry_back)
        if amount is None or amount <= 0 or amount > loss + 0.005:
            raise Fatal(f"--carry-back amount must be between 0 and the loss ({loss:,.2f}), got {carry_back!r}")
        if amount > room + 0.005:
            raise Fatal(f"--carry-back {amount:,.2f} exceeds the previous period's profits chargeable ({room:,.2f}); "
                        "a carry-back can only be set against those.")
        out["275"] = round(amount, 2)
        out["45"] = True
        log(f"           CARRY-BACK CLAIM: box 275 = {amount:,.2f}, box 45 (claim affecting an earlier period) = X "
            f"(previous period's profits chargeable: {room:,.2f}).")
        log("           Repayment follows only for tax actually paid for the earlier period, after anything owed. "
            "NOT yet proven against HMRC: Test-in-Live first, then read the claim back in the HMRC response.")
    else:
        log("           No claim: the loss is recorded in box 780 and carries forward (the ledger tracks it after a live "
            "filing). To claim it against the previous 12 months rebuild with --carry-back (within 2 years of the "
            "period end).")
    return out


def fixed_boxes(cd: Path, sets: list) -> dict:
    """The boxes that are set by hand (ct-overrides.yaml) plus --set values, before the build runs."""
    out = {}
    f = cd / "ct-overrides.yaml"
    if f.exists():
        ov = yaml.safe_load(f.read_text(encoding="utf-8-sig")) or {}
        out.update({str(k): v for k, v in (ov.get("set") or {}).items()})
    for s_ in sets:
        if "=" in s_:
            k, v = s_.split("=", 1)
            out[k.strip()] = yaml.safe_load(v)
    return out


def cfact(c: dict, period: dict, name: str):
    """A numeric fact of the CT computations for this period (company context)."""
    pre = f"period.{period['start']}:{period['end']}"
    for k, v in c.items():
        if k.startswith(pre) and k.endswith(f".{name}.value") and num(v) is not None:
            return num(v)
    return None


def ct_filed_versions(slug: str, year) -> list:
    """Archived LIVE CT600 filings for a year (legacy archive folders without a manifest count as filed)."""
    out = []
    for v, d in version_dirs(slug, year):
        mf = d / "manifest.json"
        if mf.exists():
            m = json.loads(mf.read_text(encoding="utf-8"))
            if any(e.get("kind") == "ct-live" for e in m.get("events", [])):
                out.append((v, d))
        elif (d / "ct.xhtml").exists():
            out.append((v, d))
    return out


def prior_chargeable(slug: str, year):
    """Profits chargeable to corporation tax of the previous period, from the archived filed computations."""
    f = latest_archived(slug, int(year) - 1, "ct.xhtml")
    if f is None:
        return None
    for k, v in facts(f).items():
        if k.endswith("Company.TotalProfitsChargeableToCorporationTax.value") and num(v) is not None:
            return num(v)
    return None


# ----------------------------------------------------------------------------- trading loss ledger

def losses_path(slug: str) -> Path:
    return state_dir(slug) / "losses.json"


def load_losses(slug: str) -> dict:
    p = losses_path(slug)
    if not p.exists():
        return {"exists": False, "periods": {}}
    d = json.loads(p.read_text(encoding="utf-8"))
    d["exists"] = True
    d.setdefault("periods", {})
    return d


def save_losses(slug: str, d: dict):
    p = losses_path(slug)
    p.parent.mkdir(parents=True, exist_ok=True)
    out = {"note": "Trading losses by accounting period (period end date). Pool at the start of a period = sum of "
                   "arising - carried_back - used over earlier periods. Written by 'filing.ps1 losses' and by live CT filings.",
           "periods": dict(sorted(d["periods"].items()))}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def record_losses(slug: str, period: dict, boxes: dict, source: str):
    """After a LIVE CT filing: what the filed return says about losses for that period."""
    d = load_losses(slug)
    d["periods"][period["end"]] = {
        "arising": float(calc.pence(num(boxes.get("780")) or 0)),
        "carried_back": float(calc.pence((num(boxes.get("275")) or 0) if boxes.get("45") is True else 0)),
        "used": float(calc.pence(num(boxes.get("160")) or 0)),
        "source": source}
    save_losses(slug, d)


def cmd_losses(a):
    slug = a.company
    d = load_losses(slug)
    if a.delete:
        d["periods"].pop(a.delete, None)
        save_losses(slug, d)
    if a.set:
        parse_date(a.set)
        d["periods"][a.set] = {"arising": a.arising or 0.0, "carried_back": a.carried_back or 0.0,
                               "used": a.used or 0.0, "source": a.note or "entered by hand"}
        try:
            calc.pool_before(d["periods"], dt.date(9999, 1, 1))
        except ValueError as e:
            raise Fatal(f"not saved: {e}")
        save_losses(slug, d)
    print(f"trading loss ledger for {slug}  ({losses_path(slug)})" + ("" if d.get("exists") or a.set else "  [none yet]"))
    pool = D(0)
    for end in sorted(d["periods"]):
        r = d["periods"][end]
        pool += D(r.get("arising")) - D(r.get("carried_back")) - D(r.get("used"))
        print(f"  {end}  arising {D(r.get('arising')):>10,.2f}  carried back {D(r.get('carried_back')):>10,.2f}  "
              f"used {D(r.get('used')):>10,.2f}  pool after {pool:>10,.2f}   ({r.get('source', '')})")
    print(f"  pool carried forward now: {pool:,.2f}")


def merge_form_values(gen: Path, overrides_file: Path, sets: list, sign_date, log, derived: dict = None) -> str:
    data = yaml.safe_load(gen.read_text(encoding="utf-8-sig")) or {}
    boxes = {str(k): v for k, v in (data.get("ct600") or {}).items()}
    boxes.update(derived or {})
    ov = {}
    if overrides_file.exists():
        ov = yaml.safe_load(overrides_file.read_text(encoding="utf-8-sig")) or {}
    for k, v in (ov.get("set") or {}).items():
        boxes[str(k)] = v
    for k in ov.get("remove") or []:
        boxes.pop(str(k), None)
    cli = {}
    for s in sets:
        if "=" not in s:
            raise Fatal(f"--set expects BOX=VALUE, got '{s}'")
        k, v = s.split("=", 1)
        cli[k.strip()] = yaml.safe_load(v)
    boxes.update(cli)
    sd = parse_date(sign_date) if sign_date else dt.date.today()
    boxes[str(DECLARATION_DATE_BOX)] = sd
    missing = [b for b in YEARLY_BOXES if str(b) not in cli and b != DECLARATION_DATE_BOX]
    if missing:
        log("REMINDER: yearly-decision boxes not set on this command line: "
            + ", ".join(f"{b} (currently {boxes.get(str(b), 'blank')!r})" for b in missing))
        log("          Confirm each is right for this year, or pass --set BOX=VALUE.")
    ordered = dict(sorted(boxes.items(), key=lambda kv: int(kv[0])))
    return "ct600:\n" + "".join(f"  {k}: {yaml_scalar(v)}".rstrip() + "\n" for k, v in ordered.items())


def yaml_scalar(v) -> str:
    if v is None or v == "":
        return ""
    return yaml.safe_dump(v, width=10 ** 9, default_flow_style=True).split("\n...")[0].strip()


def facts(path: Path) -> dict:
    out = subprocess.run([venv_script("ixbrl-to-kv"), str(path)], env=env(), capture_output=True, text=True,
                         encoding="utf-8")
    d = {}
    for line in out.stdout.splitlines():
        if "|" in line:
            k, v = line.split("|", 1)
            d[re.sub(r"^entity\.[^.]+\.", "", k)] = v
    return d


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def run_checks(slug, year, rd, period, log) -> int:
    n = 0
    f = facts(rd / "accts.xhtml")
    end = period["end"]
    snap = next((p for p in (rd / "inputs").iterdir() if p.suffix != ".txt"), None)
    # (a) the balance sheet balances, and agrees with the books themselves: this period and the prior-year column
    n += check_footing(f, snap, end, "", log)
    n += check_footing(f, snap, period["prior"]["end"], "prior-year column: ", log)
    # (b) the prior-year column is rebuilt from the books. It is compared with last year's filing for information only.
    prev = latest_archived(slug, int(year) - 1, "accts.xhtml")
    if prev is None:
        log(f"INFO      comparatives: no archived prior-year accounts under {cdata(slug) / 'archive' / str(int(year) - 1)}; "
            "the prior-year column comes from the books alone.")
    else:
        pf, diffs, compared = facts(prev), [], 0
        pe = period["prior"]["end"]
        for k, v in pf.items():
            if k.endswith(".value") and (f"instant.{pe}." in k) and num(v) is not None and k in f:
                compared += 1
                if abs(num(v) - num(f[k])) > 0.5:
                    diffs.append((k, v, f[k]))
        if diffs:
            log(f"INFO      comparatives: the prior-year column is rebuilt from the books and differs from last year's filed "
                f"accounts in {len(diffs)} of {compared} figures (expected where the books changed after filing; the "
                "filed accounts are not altered):")
            for k, a_, b_ in diffs[:15]:
                log(f"    {k.split('.', 2)[-1]}  filed={a_}  now={b_}")
        else:
            log(f"CHECK ok  comparatives: {compared} prior-year figures equal last year's filed accounts")
    # (c) CT period matches the accounts period
    c = facts(rd / "ct.xhtml")
    cs = [v for k, v in c.items() if k.endswith("PeriodOfAccountStartDate.value")]
    ce = [v for k, v in c.items() if k.endswith("PeriodOfAccountEndDate.value")]
    if cs and ce and (cs[0], ce[0]) != (period["start"], period["end"]):
        n += 1
        log(f"CHECK FAILED CT period {cs[0]}..{ce[0]} differs from accounts period {period['start']}..{period['end']}")
    else:
        log("CHECK ok  CT computation period matches the accounts period")
    n += check_ct_rate(rd, period, log)
    n += check_losses(rd, log)
    try:
        con = __import__("sqlite3").connect(f"file:{snap}?mode=ro", uri=True)
        row = con.execute("""select sum(s.value_num*1.0/s.value_denom) from splits s join accounts a on a.guid=s.account_guid
            join transactions t on t.guid=s.tx_guid where a.name like '%Loss%Carry%Forward%'
            and substr(t.post_date,1,10) < ?""", (period["start"],)).fetchone()[0]
        if row is not None:
            book = -row
            pool = (period.get("losses") or {}).get("pool_bf", 0.0)
            tag = "ok  " if abs(book - pool) < 0.5 else "INFO"
            log(f"CHECK {tag}loss pool: ledger {pool:,.2f} brought forward; the books' 'Tax Loss Carry Forward' account "
                f"shows {book:,.2f} at the start of the period" + ("" if tag == "ok  " else " (differ; the ledger is what the return uses)"))
    except Exception:
        pass
    return n


def check_footing(f: dict, snap, d: str, label: str, log) -> int:
    """Net assets equal equity at date d in the report, and the report agrees with the books (GnuCash SQLite)."""
    n = 0
    na = num(f.get(f"instant.{d}.NetAssetsLiabilities.value"))
    sf = num(f.get(f"instant.{d}.ShareholderFunds.value")) or num(f.get(f"instant.{d}.Equity.value"))
    if na is None or sf is None:
        log(f"CHECK {label}balance sheet at {d}: could not find NetAssetsLiabilities / Equity facts to compare (info only)")
    elif abs(na - sf) > 0.5:
        n += 1
        log(f"CHECK FAILED {label}balance sheet at {d}: net assets {na:,.2f} != equity {sf:,.2f}")
    else:
        log(f"CHECK ok  {label}balance sheet at {d}: net assets = equity = {na:,.2f}")
    try:
        import sqlite3
        con = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
        books = con.execute("""select sum(s.value_num*1.0/s.value_denom) from splits s
            join accounts a on a.guid=s.account_guid join transactions t on t.guid=s.tx_guid
            where substr(t.post_date,1,10) <= ? and a.account_type in
            ('ASSET','BANK','CASH','RECEIVABLE','STOCK','MUTUAL','LIABILITY','CREDIT','PAYABLE')""", (d,)).fetchone()[0]
        if na is not None and books is not None:
            internal_ok = sf is not None and abs(na - sf) <= 0.5
            diff = na - books
            if abs(diff) <= 1.0:
                log(f"CHECK ok  {label}books vs report at {d}: GnuCash net assets {books:,.2f} match the report")
            elif internal_ok:
                log(f"INFO      {label}books vs report at {d}: GnuCash holds net assets {books:,.2f} at cost, the report shows "
                    f"{na:,.2f} ({diff:+,.2f}). Expected if investments are valued at market; confirm it is.")
            else:
                n += 1
                log(f"CHECK FAILED {label}books vs report at {d}: GnuCash net assets {books:,.2f}, report {na:,.2f} ({diff:+,.2f}). "
                    "The report does not foot, so look for an asset or liability account that no mapping line "
                    "reaches (compare the Balance Sheet report in GnuCash with the mapping).")
    except Exception as e:
        log(f"CHECK skipped {label}books vs report ({type(e).__name__}: {e})")
    return n


def check_losses(rd: Path, log) -> int:
    """A loss period must carry the loss in box 780, and a claim (275) must come with box 45."""
    try:
        b = {str(k): v for k, v in (yaml.safe_load((rd / "form-values.yaml").read_text(encoding="utf-8")) or {})
             .get("ct600", {}).items()}
    except Exception as e:
        log(f"CHECK skipped losses ({type(e).__name__})")
        return 0
    l780, l275, x45 = num(b.get("780")) or 0.0, num(b.get("275")) or 0.0, b.get("45") is True
    n = 0
    t155, t160, t165 = (num(b.get(k)) or 0.0 for k in ("155", "160", "165"))
    if abs(t155 - t160 - t165) > 1.0:
        n += 1
        log(f"CHECK FAILED losses: box 155 ({t155:,.2f}) less box 160 ({t160:,.2f}) does not equal box 165 ({t165:,.2f}).")
    elif t160 > 0:
        log(f"CHECK ok  losses: brought forward {t160:,.2f} used: 155 {t155:,.2f} - 160 = 165 {t165:,.2f}")
    if l780 <= 0 and l275 <= 0:
        if t160 <= 0:
            log("CHECK ok  losses: no trading loss in this period")
        return n
    if (num(b.get("155")) or 0.0) != 0.0:
        n += 1
        log(f"CHECK FAILED losses: box 780 shows a loss but box 155 is {b.get('155')} (must be 0).")
    if l275 > l780 + 0.005:
        n += 1
        log(f"CHECK FAILED losses: box 275 ({l275:,.2f}) exceeds the loss in box 780 ({l780:,.2f}); only valid if "
            "losses from a later period are brought back, which this tool does not support.")
    if l275 > 0 and not x45:
        n += 1
        log("CHECK FAILED losses: a loss is claimed in box 275 but box 45 (affects an earlier period) is not set.")
    if l275 <= 0:
        n += 1
        log(f"CHECK WARN losses: loss of {l780:,.2f} recorded in box 780 with NO claim. It carries forward "
            "(the ledger records it after a live filing). Decide: --carry-back, or carry forward.")
    else:
        log(f"CHECK ok  losses: 155=0, 780={l780:,.2f}, 275={l275:,.2f}, 45=X")
    return n


def check_ct_rate(rd: Path, period: dict, log) -> int:
    """Compare the rates used, and marginal relief, with what the profit limits imply (associated companies divide
    the limits). Augmented profits = profits chargeable (box 315) + franked investment income (box 620)."""
    try:
        boxes = {str(k): v for k, v in (yaml.safe_load((rd / "form-values.yaml").read_text(encoding="utf-8")) or {})
                 .get("ct600", {}).items()}
    except Exception as e:
        log(f"CHECK skipped CT rate ({type(e).__name__})")
        return 0
    profit = num(boxes.get("315"))
    if profit is None:
        profit = num(boxes.get("165")) or 0.0
    augmented = profit + (num(boxes.get("620")) or 0.0)
    assoc = int(num(boxes.get("326")) or 0)
    start, end = dt.date.fromisoformat(period["start"]), dt.date.fromisoformat(period["end"])
    lower, upper = calc.limits(start, end, assoc)
    used = [r for r in (num(boxes.get("340")), num(boxes.get("390"))) if r is not None]
    desc = (f"associated companies (box 326) = {assoc}: limits {float(lower):,.0f} / {float(upper):,.0f}; "
            f"augmented profits {augmented:,.0f}; rate(s) used {', '.join(f'{r:g}%' for r in used) or 'none'}")
    if profit <= 0:
        log(f"CHECK ok  CT rate: no profits chargeable, so the rate does not matter ({desc})")
        return 0
    expected = calc.expected_first_rate(start, end, augmented, assoc)
    if expected is None:
        want = calc.marginal_relief(start, end, profit, augmented, assoc)
        got = num(boxes.get("435")) or 0.0
        bad = [r for r in used if abs(r - 25) > 1e-9]
        if bad or abs(got - float(want)) > 0.005:
            log(f"CHECK FAILED CT rate: augmented profits are between the limits, so marginal relief applies: "
                f"expected rate 25% and relief {want} in box 435; return has rate(s) {used} and box 435 = {got}. {desc}")
            return 1
        log(f"CHECK ok  CT rate 25% with marginal relief {want} in box 435 ({desc})")
        return 0
    if any(abs(r - expected) > 1e-9 for r in used):
        log(f"CHECK FAILED CT rate: expected {expected:g}% but the return uses {', '.join(f'{r:g}%' for r in used)}. "
            f"Set it with --rate {expected:g} or ct_rates in company.json. {desc}")
        return 1
    if (num(boxes.get("435")) or 0.0) != 0.0:
        log(f"CHECK FAILED CT rate: box 435 (marginal relief) is {boxes.get('435')} but none applies. {desc}")
        return 1
    log(f"CHECK ok  CT rate {expected:g}% is consistent with the profit limits ({desc})")
    return 0


def hmrc_config(slug: str, mode: str, dummy=False) -> dict:
    sub = load_json(cdata(slug) / "submit.json")
    cfg = dict(sub["hmrc"])
    if dummy:
        cfg.update({"username": "dummy", "password": "dummy", "vendor-id": "0000"})
    else:
        for f in HMRC_SECRETS:
            cfg[f] = secret(slug, "hmrc/" + f)
    cfg["gateway-test"] = "0"
    cfg["url"] = "https://transaction-engine.tax.service.gov.uk/submission"
    cfg["class"] = "HMRC-CT-CT600-TIL" if mode == "til" else "HMRC-CT-CT600"
    if (mode == "til") != cfg["class"].endswith("-TIL"):
        raise Fatal("internal error: class does not match mode")
    return cfg


def dry_run_ct_xml(slug, rd, log):
    """Build the CT submission XML locally (no network) as a schema and config smoke test."""
    global _RETURN_TYPE
    _RETURN_TYPE = (rd / "return-type").read_text().strip() if (rd / "return-type").exists() else "new"
    cfgf = write_private(rd, hmrc_config(slug, "til", dummy=True))
    try:
        run([sys.executable, str(CT600_RUN), "--config", str(cfgf), "--accounts", str(rd / "accts.xhtml"),
             "--computations", str(rd / "ct.xhtml"), "--form-values", str(rd / "form-values.yaml"),
             "--output-ct"], log, cwd=rd, stdout_to=rd / "ct-submission.xml")
        xml = (rd / "ct-submission.xml").read_text(encoding="utf-8", errors="replace")
        if f'ReturnType="{_RETURN_TYPE}"' not in xml:
            raise Fatal(f"the submission XML does not carry ReturnType=\"{_RETURN_TYPE}\"")
        log(f"CHECK ok  CT submission XML builds ({(rd / 'ct-submission.xml').stat().st_size:,} bytes, ReturnType={_RETURN_TYPE})")
    finally:
        cfgf.unlink(missing_ok=True)


def write_private(rd: Path, cfg: dict) -> Path:
    fd, name = tempfile.mkstemp(prefix=".cfg-", suffix=".json", dir=rd)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    try:
        os.chmod(name, 0o600)
    except OSError:
        pass
    return Path(name)


# ----------------------------------------------------------------------------- preview / regress

def cmd_preview(a):
    rd = run_dir(a.company, a.year)
    make_preview(rd, Log(rd / "run.log"))


def make_preview(rd: Path, log):
    out = rd / "ct600-preview.pdf"
    fill = ROOT / "vendor" / "ct600-fill"
    form = PINS["ct600_form"]
    for need in (form["pdf"], form["spec"]):
        if not (fill / need).exists():
            raise Fatal(f"{fill / need} missing. Run bootstrap.ps1 (it clones ct600-fill into vendor/).")
    run([sys.executable, "-m", "ct600_fill", "--input", str(rd / "form-values.yaml"), "--output", str(out),
         "--ct600", str(fill / form["pdf"]), "--spec", str(fill / form["spec"])], log, cwd=rd)
    log(f"wrote {out}. Read every box against your records before submitting.")


def cmd_regress(a):
    """Compare freshly built iXBRL with a reference filing (e.g. a previously filed pair)."""
    rd = run_dir(a.company, a.year)
    log = Log(rd / "run.log")
    pairs = [(rd / "accts.xhtml", Path(a.accounts))] if a.accounts else []
    if a.computations:
        pairs.append((rd / "ct.xhtml", Path(a.computations)))
    for new, ref in pairs:
        if not new.exists():
            raise Fatal(f"{new} does not exist: build {a.company} {a.year} first.")
        if not ref.exists():
            raise Fatal(f"reference file not found: {ref}")
        log(f"--- {ref.name} vs {new.name}")
        out = run([venv_script("ixbrl-diff"), str(ref), str(new)], log, check=False, quiet=True)
        lines = [l for l in out.splitlines() if l.strip()]
        log(f"{len(lines)} difference line(s)")
        for l in lines[: a.max_lines]:
            print("   ", l)
        if len(lines) > a.max_lines:
            print(f"    ... {len(lines) - a.max_lines} more (use --max-lines)")


# ----------------------------------------------------------------------------- submissions

def confirm(prompt: str, expected: str):
    got = input(f"{prompt}\nType exactly '{expected}' to continue: ").strip()
    if got != expected:
        raise Fatal("confirmation did not match; nothing was submitted")


def combined_hash(rd: Path) -> str:
    h = hashlib.sha256()
    for n in ("accts.xhtml", "ct.xhtml", "form-values.yaml"):
        h.update(sha256(rd / n).encode())
    if (rd / "return-type").exists() and (rd / "return-type").read_text().strip() == "amended":
        h.update(b"amended")
    return h.hexdigest()


def cmd_ct_submit(a):
    slug, year = a.company, str(a.year)
    check_conflicts(slug)
    rd = run_dir(slug, year)
    log = Log(rd / "run.log")
    for need in ("accts.xhtml", "ct.xhtml", "form-values.yaml"):
        if not (rd / need).exists():
            raise Fatal(f"{rd / need} missing. Run build first.")
    company = load_json(cdata(slug) / "company.json")
    mode = "live" if a.live else "til"
    global _RETURN_TYPE
    _RETURN_TYPE = (rd / "return-type").read_text().strip() if (rd / "return-type").exists() else "new"
    filed = ct_filed_versions(slug, year)
    pend = dt.date.fromisoformat(json.loads((rd / "period.json").read_text())["end"])
    if _RETURN_TYPE == "new" and filed:
        raise Fatal(f"a live CT600 for {slug} {year} is already archived ({filed[-1][1].name}). A second ORIGINAL return "
                    "would be wrong; rebuild with --amend to file a changed return.")
    if _RETURN_TYPE == "amended":
        if not filed:
            raise Fatal("this build is an amendment but no live CT600 is archived for that year.")
        if dt.date.today() > calc.amendment_deadline(pend):
            raise Fatal(f"the window to amend this return closed on {calc.amendment_deadline(pend)}.")
        print(f"This is an AMENDED return (replaces {filed[-1][1].name}).")
    if mode == "live":
        if not (rd / "til-ok").exists():
            raise Fatal("no successful Test-in-Live recorded for this run. Submit with TIL first, wait for HMRC's "
                        f"email, then run: filing.ps1 mark-til-ok {slug} {year}")
        if (rd / "til-ok").read_text().strip() != combined_hash(rd):
            raise Fatal("accounts, computations or form values changed since the Test-in-Live was approved. "
                        "Re-run TIL, then mark-til-ok again.")
        confirm(f"About to make a LIVE Corporation Tax filing for {company['name']}, period ending "
                f"{json.loads((rd / 'period.json').read_text())['end']}.", f"FILE {slug} {year}")
    cfgf = write_private(rd, hmrc_config(slug, mode))
    try:
        run([sys.executable, str(CT600_RUN), "--config", str(cfgf), "--accounts", str(rd / "accts.xhtml"),
             "--computations", str(rd / "ct.xhtml"), "--form-values", str(rd / "form-values.yaml"), "--submit"],
            log, cwd=rd)
    finally:
        cfgf.unlink(missing_ok=True)
    if mode == "til":
        log("Test-in-Live sent. A GOOD result is an HMRC email saying the submission 'would have been processed "
            "if sent under non-test conditions'. The console may show an error even then.")
        (rd / "til-sent-hash").write_text(combined_hash(rd))
    else:
        archive_submission(slug, year, rd, log, kind="ct-live", detail={"return_type": _RETURN_TYPE})
        append_ledger(slug, {"event": "ct-live-submitted", "year": year, "return_type": _RETURN_TYPE})
        fv = yaml.safe_load((rd / "form-values.yaml").read_text(encoding="utf-8")) or {}
        record_losses(slug, json.loads((rd / "period.json").read_text()),
                      {str(k): v for k, v in (fv.get("ct600") or {}).items()},
                      f"live {_RETURN_TYPE} filing {dt.date.today()}")
        log(f"loss ledger updated for the period ending {pend}")
        log("LIVE submission sent. Check the HMRC confirmation email and your online account.")


def cmd_mark_til_ok(a):
    rd = run_dir(a.company, a.year)
    if not (rd / "til-sent-hash").exists():
        raise Fatal("no Test-in-Live was sent from this run folder")
    if (rd / "til-sent-hash").read_text() != combined_hash(rd):
        raise Fatal("files changed after the TIL was sent; send it again")
    (rd / "til-ok").write_text(combined_hash(rd))
    Log(rd / "run.log")(f"TIL marked OK for {a.company} {a.year}. Live filing is now permitted for these exact files.")


def version_dirs(slug: str, year) -> list:
    """Archived filings for a year, oldest first: archive/<year> is v1, then archive/<year>.v2, .v3 ..."""
    base = cdata(slug) / "archive"
    out = []
    if (base / str(year)).is_dir():
        out.append((1, base / str(year)))
    for p in base.glob(f"{year}.v*") if base.exists() else []:
        m = re.fullmatch(rf"{re.escape(str(year))}\.v(\d+)", p.name)
        if m and p.is_dir():
            out.append((int(m.group(1)), p))
    return sorted(out)


def latest_archived(slug: str, year, name: str):
    """Newest archived copy of a file for a year, or None."""
    for _, d in reversed(version_dirs(slug, year)):
        if (d / name).exists():
            return d / name
    return None


def archive_submission(slug, year, rd: Path, log, kind: str, detail: dict = None):
    """Copy everything about a LIVE submission into the data folder, as an immutable versioned snapshot.
    The first filing of a year goes to archive/<year>, an amendment to archive/<year>.v2 and so on.
    CT and Companies House submissions made from the same build share one version."""
    bh = combined_hash(rd)
    base = cdata(slug) / "archive"
    versions = version_dirs(slug, year)
    target = None
    for v, d in versions:
        mf = d / "manifest.json"
        if mf.exists() and json.loads(mf.read_text(encoding="utf-8")).get("build_hash") == bh:
            target, ver = d, v
    if target is None:
        ver = (versions[-1][0] + 1) if versions else 1
        target = base / (str(year) if ver == 1 else f"{year}.v{ver}")
    target.mkdir(parents=True, exist_ok=True)
    mf = target / "manifest.json"
    manifest = json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else {
        "company": slug, "year": str(year), "version": ver, "build_hash": bh,
        "period": json.loads((rd / "period.json").read_text()) if (rd / "period.json").exists() else None,
        "tool_pins": PINS, "events": [], "files": {}}

    def put(src: Path, rel: str, overwrite=False):
        dest = target / rel
        if dest.exists() and not overwrite and sha256(dest) != sha256(src):
            raise Fatal(f"refusing to overwrite archived {dest} with different content")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        manifest["files"][rel] = sha256(dest)

    for n in ("accts.xhtml", "ct.xhtml", "form-values.yaml", "ct-submission.xml", "period.json",
              "ct600-preview.pdf", "build-summary.json"):
        if (rd / n).exists():
            put(rd / n, n)
    if (rd / "inputs").is_dir():
        for f in (rd / "inputs").iterdir():
            put(f, f"books/{f.name}")
    if (rd / "templates").is_dir():
        for f in (rd / "templates").rglob("*"):
            if f.is_file():
                put(f, f"templates/{f.relative_to(rd / 'templates').as_posix()}")
    if (rd / "run.log").exists():
        put(rd / "run.log", "run.log", overwrite=True)
    manifest["events"].append(dict({"kind": kind, "at": dt.datetime.now().isoformat(timespec="seconds")}, **(detail or {})))
    mf.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log(f"archived to {target} (version {ver}; {len(manifest['events'])} filing event(s) in it)")
    return target


def cmd_history(a):
    for slug in ([a.company] if a.company else list(companies())):
        print(f"== {slug}")
        base = cdata(slug) / "archive"
        years = sorted({re.match(r"(\d{4})", p.name).group(1) for p in base.iterdir() if p.is_dir() and re.match(r"\d{4}", p.name)}) if base.exists() else []
        for y in years:
            for v, d in version_dirs(slug, y):
                mf = d / "manifest.json"
                if mf.exists():
                    m = json.loads(mf.read_text(encoding="utf-8"))
                    ev = "; ".join(f"{e['kind']} {e['at'][:10]}" + (f" {e['submission']}" if e.get("submission") else "") for e in m["events"])
                    print(f"  {d.name:10} v{v}  {ev}")
                else:
                    print(f"  {d.name:10} v{v}  (legacy folder, no manifest)")


def cmd_status(a):
    """Where this company/year stands, and what to do next. Reads what exists; changes nothing."""
    slug, year = a.company, str(a.year)
    rd = run_dir(slug, year)
    ledger = []
    lp = state_dir(slug) / "ledger.jsonl"
    if lp.exists():
        ledger = [json.loads(l) for l in lp.read_text().splitlines() if l.strip()]
    yr = [r for r in ledger if str(r.get("year")) == year]
    built = (rd / "form-values.yaml").exists() and (rd / "accts.xhtml").exists() and (rd / "ct.xhtml").exists()
    summ = json.loads((rd / "build-summary.json").read_text()) if (rd / "build-summary.json").exists() else {}
    fresh = built and summ.get("hash") == combined_hash(rd)
    til_sent = (rd / "til-sent-hash").exists() and built and (rd / "til-sent-hash").read_text() == combined_hash(rd)
    til_ok = (rd / "til-ok").exists() and built and (rd / "til-ok").read_text().strip() == combined_hash(rd)
    vs = version_dirs(slug, year)
    # what has been filed FROM THIS BUILD (matched by hash against the archived manifests)
    cur = combined_hash(rd) if built else None
    this_events = []
    for _, d in vs:
        mf = d / "manifest.json"
        if mf.exists():
            m = json.loads(mf.read_text(encoding="utf-8"))
            if m.get("build_hash") == cur:
                this_events += m["events"]
    ch = [e for e in this_events if e["kind"] == "ch-accounts"]
    ct_live = [e for e in this_events if e["kind"] == "ct-live"]
    ch_acc = [r for r in ledger if r.get("event") == "ch-accepted" and r.get("submission") in {c.get("submission") for c in ch}]
    earlier = bool(vs) and not this_events
    mark = lambda ok: "[x]" if ok else "[ ]"
    print(f"{slug} {year}")
    print(f" {mark(built)} built" + (f" ({summ['built_at']}, {summ['warnings']} warning(s))" if summ else ""))
    print(f" {mark(built and (rd / 'ct600-preview.pdf').exists())} CT600 preview PDF")
    print(f" {mark(til_sent)} Test-in-Live sent for these exact files")
    print(f" {mark(til_ok)} Test-in-Live confirmed OK (mark-til-ok)")
    print(f" {mark(bool(ch))} Companies House accounts submitted" + (f" as {ch[-1]['submission']}" if ch else "")
          + (" and accepted" if ch_acc else (" (acceptance not recorded)" if ch else "")))
    print(f" {mark(bool(ct_live))} CT600 filed live (this build)")
    if (rd / "return-type").exists() and (rd / "return-type").read_text().strip() == "amended":
        print(" i this build is an AMENDED return")
    print(f" {mark(bool(vs))} archived: " + (", ".join(f"{d.name} (v{v})" for v, d in vs) or "nothing yet"))
    if earlier:
        print(" i an earlier version of this year is archived; this build has not been filed (an amendment, if you proceed)")
    if built and not fresh:
        print(" ! the files changed since the last build: rebuild before submitting")
    nxt = ("build " + slug + f" {year} --period-end <date>" if not built else
           "fix the warnings, rebuild" if summ.get("warnings") and not til_sent and not ct_live else
           f"ct-submit {slug} {year}   (Test-in-Live)" if not til_sent and not ct_live else
           f"mark-til-ok {slug} {year}   (after HMRC's email)" if til_sent and not til_ok and not ct_live else
           f"ch-submit {slug} {year}" if not ch else
           f"ct-submit {slug} {year} --live" if not ct_live and til_ok else
           "nothing: filed and archived" if ct_live else "ct-submit --live needs a confirmed Test-in-Live first")
    print(f"\nnext: .\\filing.ps1 {nxt}" if "nothing" not in nxt else f"\n{nxt}")


# ---- Companies House ----

def state_dir(slug: str) -> Path:
    return cdata(slug) / "state"


def append_ledger(slug: str, rec: dict):
    sd = state_dir(slug)
    sd.mkdir(parents=True, exist_ok=True)
    st = sd / "state.json"
    rec = dict(rec, at=dt.datetime.now().isoformat(timespec="seconds"),
               state=json.loads(st.read_text()) if st.exists() else None)
    with open(sd / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def state_preflight(slug: str) -> dict:
    """ch_filing silently restarts its counters at zero if state.json is missing or unreadable.
    Refuse to run unless the file exists and is not behind our own ledger."""
    st = state_dir(slug) / "state.json"
    if not st.exists():
        raise Fatal(f"{st} is missing. Never run Companies House filing without it: the counters would restart at 1. "
                    "Restore it from your backup or from the ledger.")
    cur = json.loads(st.read_text())
    lp = state_dir(slug) / "ledger.jsonl"
    if lp.exists():
        last = [json.loads(l) for l in lp.read_text().splitlines() if l.strip()]
        last = [r for r in last if r.get("state")]
        if last:
            prev = last[-1]["state"]
            for k in STATE_KEYS:
                if cur.get(k, 0) < prev.get(k, 0):
                    raise Fatal(f"state.json {k}={cur.get(k)} is behind the ledger ({prev.get(k)}). Not proceeding.")
    return cur


def import_state(slug: str, src: Path):
    """Bring in a live state.json, but never let counters go backwards."""
    d = json.loads(src.read_text(encoding="utf-8-sig"))
    if not set(STATE_KEYS) <= set(d):
        raise Fatal(f"{src} does not look like a ch_filing state.json")
    dest = state_dir(slug) / "state.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        cur = json.loads(dest.read_text())
        if any(d[k] < cur.get(k, 0) for k in STATE_KEYS):
            raise Fatal(f"{src} has LOWER counters {d} than the working copy {cur}. Not overwriting. "
                        "Work out which one is the live copy before filing anything.")
        if all(d[k] == cur.get(k) for k in STATE_KEYS):
            print(f"  state.json already matches {d}")
            return
    shutil.copy2(src, dest)
    append_ledger(slug, {"event": "state-imported", "from": str(src)})
    print(f"  state.json counters set to {d}")


def ch_config(slug: str, sign_date: dt.date) -> dict:
    sub = load_json(cdata(slug) / "submit.json")
    cfg = dict(sub["ch"])
    for f in CH_SECRETS:
        cfg[f] = secret(slug, "ch/" + f)
    d = sign_date.isoformat()
    cfg.update({"made-up-date": d, "date-signed": d, "date": d, "test-flag": cfg.get("test-flag", 0)})
    return cfg


def cmd_ch_submit(a):
    slug, year = a.company, str(a.year)
    check_conflicts(slug)
    rd = run_dir(slug, year)
    log = Log(rd / "run.log")
    if not (rd / "accts.xhtml").exists():
        raise Fatal("accts.xhtml missing. Run build first.")
    state_preflight(slug)
    sd = parse_date(a.sign_date) if a.sign_date else dt.date.today()
    company = load_json(cdata(slug) / "company.json")
    statef = state_dir(slug) / "state.json"
    backup = state_dir(slug) / "backups"
    backup.mkdir(exist_ok=True)
    shutil.copy2(statef, backup / f"state-{dt.datetime.now():%Y%m%d-%H%M%S}-before.json")
    cfgf = write_private(rd, ch_config(slug, sd))
    base = [sys.executable, "-m", "ch_filing", "-c", str(cfgf), "--state", str(statef)]
    try:
        log(f"Companies House authentication test for {company['name']} ...")
        run(base + ["--get-company-data"], log, cwd=rd)
        confirm(f"About to FILE ACCOUNTS at Companies House for {company['name']} (made-up date {sd}).",
                f"FILE {slug} {year}")
        out = run(base + ["--accounts", str(rd / "accts.xhtml"), "--submit-accounts"], log, cwd=rd)
        m = re.search(r"Submission ID is:\s*(S\d+)", out)
        if not m:
            raise Fatal("could not find a submission ID in the output. Do NOT resubmit; check Companies House "
                        "WebFiling and run.log first.")
        sid = m.group(1)
        shutil.copy2(statef, backup / f"state-{dt.datetime.now():%Y%m%d-%H%M%S}-after.json")
        append_ledger(slug, {"event": "ch-accounts-submitted", "year": year, "submission": sid})
        archive_submission(slug, year, rd, log, kind="ch-accounts", detail={"submission": sid})
        log(f"submitted as {sid}; polling status ...")
        for i in range(a.polls):
            time.sleep(a.poll_seconds)
            res = run(base + ["-G", "-i", sid], log, cwd=rd, quiet=True)
            log(f"  poll {i + 1}: {res.strip()[-200:]}")
            if "ACCEPT" in res.upper():
                log(f"{sid}: ACCEPTED")
                append_ledger(slug, {"event": "ch-accepted", "year": year, "submission": sid})
                return
            if "REJECT" in res.upper():
                append_ledger(slug, {"event": "ch-rejected", "submission": sid})
                raise Fatal(f"{sid} was REJECTED. See run.log for the reason.")
        log(f"not accepted yet. Re-check later with: filing.ps1 ch-status {slug} {year} {sid}")
    finally:
        cfgf.unlink(missing_ok=True)


def cmd_ch_status(a):
    rd = run_dir(a.company, a.year)
    log = Log(rd / "run.log")
    state_preflight(a.company)
    cfgf = write_private(rd, ch_config(a.company, dt.date.today()))
    try:
        run([sys.executable, "-m", "ch_filing", "-c", str(cfgf), "--state", str(state_dir(a.company) / "state.json"),
             "-G", "-i", a.submission], log, cwd=rd)
    finally:
        cfgf.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- credentials commands

def _store(slug: str, payload: dict, force_new=False):
    f = cdata(slug) / SECRETS_FILE
    pw = passphrase(confirm=not f.exists())
    write_secrets(f, payload, pw)
    _SECRETS[slug] = payload
    print(f"wrote {f} (encrypted). Keep the passphrase in KeePass; without it this file cannot be read.")


def cmd_secrets_set(a):
    f = cdata(a.company) / SECRETS_FILE
    cur = read_secrets(f, passphrase()) if f.exists() else {}
    for group, names in (("hmrc", HMRC_SECRETS), ("ch", CH_SECRETS)):
        cur.setdefault(group, {})
        for n in names:
            have = "set" if cur[group].get(n) else "missing"
            v = getpass.getpass(f"{a.company} {group}/{n} [{have}; blank keeps it]: ")
            if v:
                cur[group][n] = v
    _store(a.company, cur)


def cmd_secrets_import(a):
    """Load credentials from a local plain JSON file (e.g. pasted from KeePass) into secrets.enc."""
    src = Path(a.file)
    data = load_json(src)
    payload = {g: {k: str(v) for k, v in (data.get(g) or {}).items() if k in names and v}
               for g, names in (("hmrc", HMRC_SECRETS), ("ch", CH_SECRETS))}
    _store(a.company, payload)
    print(f"{src} still holds the credentials in plain text; delete it when you are happy.")


def cmd_secrets_check(a):
    d = secrets_for(a.company)
    bad = 0
    for g, names in (("hmrc", HMRC_SECRETS), ("ch", CH_SECRETS)):
        for n in names:
            ok = bool((d.get(g) or {}).get(n))
            bad += not ok
            print(("ok    " if ok else "MISSING ") + f"{g}/{n}")
    sys.exit(1 if bad else 0)


# ----------------------------------------------------------------------------- migration and new companies

def cmd_migrate(a):
    """One-off: turn the four legacy files in <data_dir>/import/ into the canonical data-folder files."""
    slug = a.company
    cd = cdata(slug)
    imp = cd / "import"
    if not imp.is_dir():
        raise Fatal(f"{imp} not found")
    pick = lambda n: imp / n if (imp / n).exists() else None
    chf, hmf, syf, stf = pick("ch-config.json"), pick("hmrc-config.json"), pick("form-values-submitted.yaml"), pick("state.json")
    sub = {"ch": {}, "hmrc": {}}
    payload = {"ch": {}, "hmrc": {}}
    if chf:
        c = load_json(chf)
        payload["ch"] = {k: str(c[k]) for k in CH_SECRETS if c.get(k)}
        sub["ch"] = {k: v for k, v in c.items() if k not in CH_SECRETS + ["made-up-date", "date-signed", "date"]}
    if hmf:
        c = load_json(hmf)
        payload["hmrc"] = {k: str(c[k]) for k in HMRC_SECRETS if c.get(k)}
        sub["hmrc"] = {k: v for k, v in c.items() if k not in HMRC_SECRETS + ["class", "gateway-test", "url", "timestamp"]}
    if chf or hmf:
        safe_write(cd / "submit.json", json.dumps(sub, indent=2), a.force, " (no secrets in it)")
    if syf:
        raw = yaml.safe_load(syf.read_text(encoding="utf-8-sig"))
        boxes = {str(k): v for k, v in (raw.get("ct600") or raw).items()}
        setv = {b: boxes[str(b)] for b in FIXED_BOXES if boxes.get(str(b)) not in (None, "")}
        rem = [b for b in FIXED_BOXES if boxes.get(str(b)) in (None, "")]
        text = ("# CT600 boxes set by hand, the same every year. Applied after the computed values.\n"
                "# Yearly decisions (329, 620) and the declaration date (980) are NOT here on purpose.\n"
                + yaml.safe_dump({"set": setv, "remove": rem}, sort_keys=False))
        safe_write(cd / "ct-overrides.yaml", text, a.force, f" ({len(setv)} fixed boxes; holds bank details)")
    if stf:
        import_state(slug, stf)
    if (chf or hmf) and not a.no_secrets:
        sf = cd / SECRETS_FILE
        if sf.exists() and not a.force:
            raise Fatal(f"{sf} already exists. Re-run with --force to replace it.")
        _store(slug, payload)
    print("\nNothing was deleted. The plain-text credential files in import/ are now redundant: verify with\n"
          f"  .\\filing.ps1 secrets-check {slug}\nthen delete import/ yourself if you wish (KeePass holds the originals).")


def register_company(slug: str, data_dir, gnucash: str = None):
    s = load_sources(required=False)
    s.setdefault("companies", {})[slug] = {"data_dir": str(data_dir).replace("\\", "/"),
                                           "gnucash_file": (str(gnucash).replace("\\", "/") if gnucash
                                                            else "EDIT-ME: path to the .gnucash file")}
    sources_file().write_text(json.dumps(s, indent=2), encoding="utf-8")


def create_company(slug: str, data_dir, gnucash: str = None, answers: dict = None):
    """Create a company's data folder (from the wizard's answers, or the placeholder starter files) and register it."""
    if slug in load_sources(required=False).get("companies", {}):
        raise Fatal(f"'{slug}' is already registered in sources.local.json")
    try:
        st.create_company_files(STARTER, Path(data_dir), answers)
    except st.SetupError as e:
        raise Fatal(str(e))
    register_company(slug, data_dir, gnucash)


def cmd_init_company(a):
    """Create the data folder for a NEW company from the placeholder starter files (the menu's wizard fills them in)."""
    create_company(a.company, a.data_dir, a.gnucash)
    print(f"created {a.data_dir} and registered '{a.company}' in sources.local.json.\n"
          "Next: edit company.json, submit.json and ct-overrides.yaml, adjust templates/ to your chart of accounts, "
          f"set the GnuCash path, then run: .\\filing.ps1 secrets-set {a.company}\n"
          "(Or run .\\filing.ps1 with no arguments and choose 'New company' for a guided setup.)")


def default_backup_dir() -> Path:
    return Path.home() / "filing-backups"


def cmd_backup(a):
    slug = a.company
    cd = cdata(slug)
    pw = None
    if a.encrypt:
        pw = os.environ.get("FILING_BACKUP_PASSPHRASE")
        if pw is None:
            pw = getpass.getpass("Passphrase for the backup file (not the credentials passphrase): ")
            if getpass.getpass("Repeat passphrase: ") != pw:
                raise Fatal("passphrases do not match")
        if not pw:
            raise Fatal("empty passphrase")
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    out = Path(a.out) if a.out else default_backup_dir() / f"{slug}-{stamp}{'.ukfbak' if pw else '.zip'}"
    gc = companies()[slug].get("gnucash_file")
    try:
        st.make_backup(slug, cd, out, gnucash_file=gc, include_archive=not a.no_archive,
                       include_secrets=not a.no_secrets, include_book=a.include_book, passphrase=pw, tool_version="filing")
    except st.SetupError as e:
        raise Fatal(str(e))
    print(f"backup written: {out}  ({out.stat().st_size / 1e6:,.1f} MB, {'encrypted' if pw else 'NOT encrypted'})")
    if not pw:
        print("This file holds your company details" + ("" if a.no_secrets else ", your encrypted credentials")
              + " and the bank details in ct-overrides.yaml. Keep it somewhere private, or use --encrypt.")


def cmd_restore(a):
    src = Path(a.file)
    pw = None
    try:
        if st.backup_is_encrypted(src):
            pw = os.environ.get("FILING_BACKUP_PASSPHRASE") or getpass.getpass("Backup passphrase: ")
        m = st.read_manifest(src, pw)
        slug = st.check_slug(a.company or m["company"])
        if slug in companies():
            raise Fatal(f"'{slug}' is already registered here. Choose another --company name, or remove it from "
                        "sources.local.json first.")
        m = st.restore_backup(src, Path(a.data_dir), pw)
    except (st.SetupError, ValueError) as e:
        raise Fatal(str(e))
    book = a.gnucash or m.get("book_path") or None
    register_company(slug, a.data_dir, book)
    print(f"restored '{slug}' into {a.data_dir} (backup made {m['created']}).")
    if not book:
        print(f"Set the GnuCash file path for '{slug}' in sources.local.json (the backup was made with: "
              f"{m.get('original_gnucash_path') or 'unknown'}).")


def cmd_check_chart(a):
    slug = a.company
    gc = Path(books_path(slug))
    if not gc.exists():
        raise Fatal(f"GnuCash file not found: {gc}")
    r = st.check_chart(gc, cdata(slug) / "templates")
    print(f"{slug}: the templates refer to {r['templates_refer_to']} account(s); the book has {r['book_accounts']}.")
    if r["missing"]:
        print("\nAccounts the templates use that are NOT in your book (edit templates/mapping-*.jsonnet and comps-*.jsonnet "
              "to your own account names, or create the account in GnuCash):")
        for n in r["missing"]:
            print("   " + n)
    else:
        print("\nEvery account the templates name exists in your book.")
    if r["unreached"]:
        print("\nBalance sheet accounts in your book that no template line covers (their balances would be left out of "
              "the accounts; map them in templates/comps-accts.jsonnet):")
        for n in r["unreached"]:
            print("   " + n)
    else:
        print("No balance sheet account is left out.")


def cmd_doctor(a):
    from importlib import metadata
    ok = True

    def line(good, msg):
        nonlocal ok
        ok &= good
        print(("ok    " if good else "FAIL  ") + msg)

    for pkg, ver in PINS["python"].items():
        try:
            got = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            got = None
        line(got == ver, f"{pkg} {got} (pinned {ver})")
    for pkg, spec in PINS["git_packages"].items():
        try:
            commit = json.loads(metadata.distribution(pkg).read_text("direct_url.json"))["vcs_info"]["commit_id"]
        except Exception:
            commit = None
        line(commit == spec["commit"], f"{pkg} git commit {str(commit)[:10]} (pinned {spec['commit'][:10]})")
    try:
        v = subprocess.run([jsonnet_bin(), "--version"], capture_output=True, text=True).stdout.strip()
        line(PINS["jsonnet"]["version"] in v, f"jsonnet: {v}")
    except SystemExit as e:
        line(False, str(e).strip())
    try:
        r = subprocess.run([sys.executable, str(CT600_RUN), "--help"], capture_output=True, text=True, env=env())
        line(r.returncode == 0, "tools/ct600_run.py runs (amended-return support)")
    except Exception as e:
        line(False, f"tools/ct600_run.py failed: {e}")
    if (VENDOR / ".git").exists():
        head = subprocess.run(["git", "-C", str(VENDOR), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        line(head.startswith(PINS["templates"]["commit"]), f"templates commit {head[:10]} (pinned {PINS['templates']['commit'][:10]})")
    else:
        line(False, f"{VENDOR} is not a git checkout. Run bootstrap.ps1")
    srcs = load_sources(required=False).get("companies", {})
    line(bool(srcs), "sources.local.json lists at least one company")
    for slug, c in srcs.items():
        d = Path(c.get("data_dir", ""))
        line(d.is_dir(), f"{slug}: data folder {d}")
        if not d.is_dir():
            continue
        for f in ("company.json", "submit.json", "ct-overrides.yaml", "templates/accts.jsonnet", SECRETS_FILE):
            line((d / f).exists(), f"{slug}: {f}")
        st = d / "state" / "state.json"
        line(st.exists(), f"{slug}: state.json {json.loads(st.read_text()) if st.exists() else 'MISSING'}")
        gp = c.get("gnucash_file", "")
        line(bool(gp) and not gp.startswith("EDIT-ME") and Path(gp).exists(), f"{slug}: GnuCash file {gp}")
        conflicts = [p.name for p in d.rglob("*") if "conflicted copy" in p.name.lower()]
        line(not conflicts, f"{slug}: no conflicted-copy files {conflicts[:3] or ''}")
        if a.secrets and (d / SECRETS_FILE).exists():
            data = read_secrets(d / SECRETS_FILE, passphrase())
            for g, names in (("hmrc", HMRC_SECRETS), ("ch", CH_SECRETS)):
                for n in names:
                    line(bool((data.get(g) or {}).get(n)), f"{slug}: credential {g}/{n}")
    sys.exit(0 if ok else 1)


# ----------------------------------------------------------------------------- CLI

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)

    def co(x, year=True):
        x.add_argument("company")
        if year:
            x.add_argument("year")
        return x

    x = co(sp.add_parser("build", help="snapshot books, generate iXBRL + CT600 values, run checks"))
    x.add_argument("--period-end", required=True)
    x.add_argument("--period-start")
    x.add_argument("--report-date", help="date used inside the accounts iXBRL (default: period end)")
    x.add_argument("--sign-date", help="CT600 declaration date, box 980 (default: today)")
    x.add_argument("--set", action="append", metavar="BOX=VALUE", help="set a CT600 box for this run, e.g. 620=1800")
    x.add_argument("--no-xml-check", action="store_true")
    x.add_argument("--amend", action="store_true",
                   help="build an AMENDED return replacing a live filing already archived for this year "
                        "(HMRC accepts amendments until 12 months after the filing deadline)")
    x.add_argument("--carry-back", nargs="?", const="all", metavar="AMOUNT",
                   help="loss period only: claim the trading loss against the previous 12 months (boxes 275 and 45). "
                        "No value = the whole loss; a number = that amount. Without it a loss is only recorded (box 780)")
    x.add_argument("--rate", type=float, help="first rate of tax in %% for every financial year covered (default: company.json ct_rates, else 19)")
    x.set_defaults(fn=cmd_build)

    co(sp.add_parser("preview", help="CT600 PDF of the form values (build already makes one)")).set_defaults(fn=cmd_preview)
    co(sp.add_parser("status", help="where this company/year stands and what to do next")).set_defaults(fn=cmd_status)
    x = sp.add_parser("history", help="list everything archived (versions, amendments, submission IDs)")
    x.add_argument("company", nargs="?"); x.set_defaults(fn=cmd_history)

    x = co(sp.add_parser("losses", help="show or edit the trading loss ledger (losses carried forward)"), year=False)
    x.add_argument("--set", metavar="PERIOD_END", help="record a period: --set 2024-12-31 --arising 471.91")
    x.add_argument("--arising", type=float); x.add_argument("--used", type=float)
    x.add_argument("--carried-back", dest="carried_back", type=float)
    x.add_argument("--note"); x.add_argument("--delete", metavar="PERIOD_END")
    x.set_defaults(fn=cmd_losses)

    x = co(sp.add_parser("regress", help="diff built iXBRL against a reference filing"))
    x.add_argument("--accounts"); x.add_argument("--computations"); x.add_argument("--max-lines", type=int, default=40)
    x.set_defaults(fn=cmd_regress)

    x = co(sp.add_parser("ct-submit", help="HMRC CT600: Test-in-Live by default, --live to file for real"))
    x.add_argument("--live", action="store_true"); x.set_defaults(fn=cmd_ct_submit)
    co(sp.add_parser("mark-til-ok", help="record that HMRC's Test-in-Live email arrived")).set_defaults(fn=cmd_mark_til_ok)

    x = co(sp.add_parser("ch-submit", help="Companies House accounts filing, then poll to ACCEPT"))
    x.add_argument("--sign-date"); x.add_argument("--polls", type=int, default=20)
    x.add_argument("--poll-seconds", type=int, default=30); x.set_defaults(fn=cmd_ch_submit)
    x = co(sp.add_parser("ch-status", help="check a Companies House submission"))
    x.add_argument("submission"); x.set_defaults(fn=cmd_ch_status)

    co(sp.add_parser("secrets-set", help="enter credentials; stored encrypted in the company's data folder"),
       year=False).set_defaults(fn=cmd_secrets_set)
    x = co(sp.add_parser("secrets-import", help="encrypt credentials from a plain JSON file (e.g. from KeePass)"), year=False)
    x.add_argument("file"); x.set_defaults(fn=cmd_secrets_import)
    co(sp.add_parser("secrets-check", help="decrypt the credentials file and confirm all fields are present"),
       year=False).set_defaults(fn=cmd_secrets_check)

    x = co(sp.add_parser("migrate", help="one-off: build the data-folder files from <data_dir>/import/"), year=False)
    x.add_argument("--force", action="store_true", help="overwrite existing files")
    x.add_argument("--no-secrets", action="store_true", help="skip creating secrets.enc")
    x.set_defaults(fn=cmd_migrate)

    x = co(sp.add_parser("backup", help="back up a company's data folder to one file"), year=False)
    x.add_argument("--out"); x.add_argument("--encrypt", action="store_true", help="protect the file with a passphrase")
    x.add_argument("--no-archive", action="store_true", help="leave out archive/ (the copies of what was filed)")
    x.add_argument("--no-secrets", action="store_true", help="leave out secrets.enc")
    x.add_argument("--include-book", action="store_true", help="also include a copy of the GnuCash file")
    x.set_defaults(fn=cmd_backup)
    x = sp.add_parser("restore", help="restore a backup into a new folder and register the company")
    x.add_argument("file"); x.add_argument("--data-dir", required=True)
    x.add_argument("--company", help="short name (default: the one in the backup)"); x.add_argument("--gnucash")
    x.set_defaults(fn=cmd_restore)
    co(sp.add_parser("check-chart", help="compare the templates' account names with your GnuCash book"),
       year=False).set_defaults(fn=cmd_check_chart)
    x = co(sp.add_parser("init-company", help="create the data folder for a new company from the starter files"), year=False)
    x.add_argument("--data-dir", required=True); x.add_argument("--gnucash")
    x.set_defaults(fn=cmd_init_company)

    x = sp.add_parser("doctor", help="verify pins, files, state and (with --secrets) credentials")
    x.add_argument("--secrets", action="store_true", help="also decrypt each credentials file (asks for the passphrase)")
    x.set_defaults(fn=cmd_doctor)
    sp.add_parser("menu", help="guided menus (this is also what runs with no arguments)")
    sp.add_parser("new-company", help="guided setup of a new company")
    if len(sys.argv) == 2 and sys.argv[1] == "new-company":
        import menu
        menu.run(sys.modules[__name__], start="new-company")
        return
    if len(sys.argv) == 1 or sys.argv[1] == "menu":
        import menu
        menu.run(sys.modules[__name__])
        return
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
