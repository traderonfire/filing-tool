"""Guided menu for the filing tool: run `.\\filing.ps1` with no arguments.

It asks for what each step needs, remembers the yearly answers per company in <data folder>\\years\\<year>.json,
shows where the year stands, and recommends the next step. It only calls the same commands as the command line,
so every safety check (Test-in-Live before live, typed confirmations, conflicted-copy refusal) still applies.
"""
import argparse
import contextlib
import datetime as dt
import getpass
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

F = None            # the filing module, set by run()


class Quit(Exception):
    pass


class Back(Exception):
    pass


# ----------------------------------------------------------------------------- small input helpers

def say(text=""):
    print(text)


def ask(prompt, default=None, validate=None):
    """Free-text question. Enter accepts the default. 'q' quits the menu."""
    while True:
        suffix = f" [{default}]" if default not in (None, "") else ""
        try:
            raw = input(f"{prompt}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            raise Quit()
        if raw.lower() == "q":
            raise Quit()
        if raw == "" and default is not None:
            raw = str(default)
        if raw == "" and default is None:
            say("  Please enter a value (or q to quit).")
            continue
        if validate:
            try:
                return validate(raw)
            except (ValueError, SystemExit) as e:
                msg = e.code if isinstance(e, SystemExit) else e
                say(f"  {str(msg).strip()}")
                continue
        return raw


def yesno(prompt, default=False):
    d = "y" if default else "n"
    while True:
        r = ask(f"{prompt} (y/n)", d).lower()
        if r in ("y", "yes"):
            return True
        if r in ("n", "no"):
            return False
        say("  Please answer y or n.")


def choose(title, options, default=1, back="Back"):
    """Numbered menu. options: list of (label, note). Returns 1..n, or 0 for back/quit."""
    say("")
    say(title)
    for i, (label, note) in enumerate(options, 1):
        say(f"  {i:>2}. {label}" + (f"  {note}" if note else ""))
    say(f"   0. {back}")
    while True:
        r = ask("Choose a number", default if default is not None else "0")
        if r.isdigit() and 0 <= int(r) <= len(options):
            return int(r)
        say(f"  Please type a number from 0 to {len(options)}.")


def pause():
    try:
        input("\nPress Enter to continue...")
    except (EOFError, KeyboardInterrupt):
        raise Quit()


def number(raw):
    try:
        return float(raw.replace(",", "").replace("GBP", "").replace("£", "").strip())
    except ValueError:
        raise ValueError("That is not a number. Type for example 0 or 1800.50")


def amount(raw):
    v = number(raw)
    if v < 0:
        raise ValueError("Enter a positive number")
    return v


def datev(raw):
    return F.parse_date(raw).isoformat()


def ns(**kw):
    return argparse.Namespace(**kw)


def attempt(fn):
    """Run one action; show errors in plain text and return to the menu instead of exiting."""
    try:
        fn()
        return True
    except Quit:
        raise
    except Back:
        return False
    except KeyboardInterrupt:
        say("\nCancelled.")
    except SystemExit as e:
        if e.code not in (None, 0):
            say(str(e.code).rstrip())
        else:
            return True
    except Exception as e:           # unexpected: show it, stay in the menu
        say(f"\nUnexpected problem: {type(e).__name__}: {e}")
        say("The details are in the run log of that year. Send them to whoever maintains the tool.")
    return False


def open_path(p):
    p = str(p)
    try:
        if os.name == "nt":
            os.startfile(p)          # noqa
        elif sys.platform == "darwin":
            subprocess.run(["open", p], check=False)
        else:
            subprocess.run(["xdg-open", p], check=False)
    except Exception:
        say(f"  Could not open it automatically. It is at: {p}")


# ----------------------------------------------------------------------------- remembered yearly answers

def years_file(slug, year):
    return F.cdata(slug) / "years" / f"{year}.json"


def load_year(slug, year):
    f = years_file(slug, year)
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_year(slug, year, data):
    f = years_file(slug, year)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, indent=2), encoding="utf-8")


def previous_year_answers(slug, year):
    """Last year's answers are the best default for this year's."""
    try:
        return load_year(slug, int(year) - 1)
    except Exception:
        return {}


# ----------------------------------------------------------------------------- reading results

def read_boxes(rd):
    f = rd / "form-values.yaml"
    if not f.exists():
        return {}
    d = F.yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    return {str(k): v for k, v in (d.get("ct600") or {}).items()}


def last_build_log(rd):
    f = rd / "run.log"
    if not f.exists():
        return []
    lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    idx = [i for i, l in enumerate(lines) if l.startswith("=== build")]
    return lines[idx[-1]:] if idx else lines


def money(v):
    n = F.num(v)
    return "-" if n is None else f"{n:,.2f}"


def review(slug, year, open_pdf_prompt=True):
    rd = F.run_dir(slug, year)
    b = read_boxes(rd)
    if not b:
        say("\nNothing is built for this year yet. Choose 'Build' first.")
        return
    rt = (rd / "return-type").read_text().strip() if (rd / "return-type").exists() else "new"
    say("\n" + "=" * 70)
    say(f"RESULTS  {slug} {year}" + ("   (AMENDED return)" if rt == "amended" else ""))
    say("=" * 70)
    rows = [("Turnover", "145"), ("Trading profit before losses", "155"), ("Losses brought forward used", "160"),
            ("Net trading profit", "165"), ("Profits chargeable to corporation tax", "315"),
            ("Corporation tax before relief", "430"), ("Marginal relief", "435"), ("Corporation tax payable", "475"),
            ("Trading loss this period", "780"), ("Loss claimed against earlier period (carry-back)", "275")]
    for label, box in rows:
        v = F.num(b.get(box))
        if v or (v is not None and box in ("315", "475")):
            say(f"  {label:<52} box {box}  {v:>14,.2f}")
    try:
        s = json.loads((rd / "build-summary.json").read_text(encoding="utf-8"))
        per = s["period"]
        pl = F.cfact(F.facts(rd / "ct.xhtml"), per, "ProfitLossPerAccounts")
        na = F.num(F.facts(rd / "accts.xhtml").get(f"instant.{per['end']}.NetAssetsLiabilities.value"))
        say("")
        if pl is not None:
            say(f"  {'Accounts: profit/(loss) before tax for the period':<60}  {pl:>14,.2f}")
        if na is not None:
            say(f"  {'Accounts: net assets at ' + per['end']:<60}  {na:>14,.2f}")
    except Exception:
        pass
    log = last_build_log(rd)
    bad = [l for l in log if l.startswith("CHECK FAILED") or l.startswith("ERROR")]
    warn = [l for l in log if l.startswith("CHECK WARN") or l.startswith("WARNING") or l.startswith("REMINDER")]
    notes = [l for l in log if re.match(r"(LOSS|MARGINAL|RATE|AMENDED|INFO)", l.strip())]
    say("")
    if bad:
        say(f"PROBLEMS ({len(bad)}), fix these before filing:")
        for l in bad:
            say("  [x] " + l[:300])
    if warn:
        say(f"TO CHECK ({len(warn)}):")
        for l in warn:
            say("  [!] " + l[:300])
    if notes:
        say("NOTES:")
        for l in notes:
            say("  [i] " + l.strip()[:300])
    if not bad and not warn:
        say("All automatic checks passed.")
    say(f"\nFiles are in: {rd}")
    pdf = rd / "ct600-preview.pdf"
    if open_pdf_prompt and pdf.exists() and yesno("Open the CT600 preview PDF now?", False):
        open_path(pdf)


# ----------------------------------------------------------------------------- where the year stands

def stage(slug, year):
    rd = F.run_dir(slug, year)
    built = all((rd / n).exists() for n in ("form-values.yaml", "accts.xhtml", "ct.xhtml"))
    out = {"built": built, "fresh": False, "warnings": 0, "til_sent": False, "til_ok": False,
           "ct_live": False, "ch": False, "filed_before": bool(F.ct_filed_versions(slug, year))}
    if not built:
        return out
    cur = F.combined_hash(rd)
    summ = json.loads((rd / "build-summary.json").read_text()) if (rd / "build-summary.json").exists() else {}
    out["fresh"] = summ.get("hash") == cur
    out["warnings"] = summ.get("warnings", 0)
    out["til_sent"] = (rd / "til-sent-hash").exists() and (rd / "til-sent-hash").read_text() == cur
    out["til_ok"] = (rd / "til-ok").exists() and (rd / "til-ok").read_text().strip() == cur
    for _, d in F.version_dirs(slug, year):
        mf = d / "manifest.json"
        if mf.exists():
            m = json.loads(mf.read_text(encoding="utf-8"))
            if m.get("build_hash") == cur:
                out["ct_live"] |= any(e["kind"] == "ct-live" for e in m["events"])
                out["ch"] |= any(e["kind"] == "ch-accounts" for e in m["events"])
    return out


def recommended(st):
    if not st["built"] or not st["fresh"]:
        return "build"
    if not st["ct_live"] and not st["til_sent"]:
        return "review" if st["warnings"] else "til"
    if st["til_sent"] and not st["til_ok"] and not st["ct_live"]:
        return "marktil"
    if st["til_ok"] and not st["ct_live"]:
        return "live"
    if st["ct_live"] and not st["ch"]:
        return "ch"
    return None


# ----------------------------------------------------------------------------- actions

def explain_boxes():
    say("""
Two yearly answers go on the CT600 and the tool cannot know them from the books:
  Box 620  Franked investment income: dividends received from companies that are not part of
           your group. Enter 0 if there were none. It counts towards the profit limits that
           decide the tax rate (marginal relief).
  Box 329  Whether the return claims the small profits rate (answer no unless you did last year).
Your answers from last year are offered as the default.""")


def do_build(slug, year, amend=False):
    prev = previous_year_answers(slug, year)
    saved = load_year(slug, year)
    base = {**prev, **saved}
    sets = base.get("sets", {})
    say("\nBUILD: reads your GnuCash book and produces the accounts, the tax computations and the CT600 values."
        "\nNothing is sent anywhere. Close GnuCash first so the file is fully saved.")
    if amend:
        say("This builds an AMENDED return that replaces the one already filed for this year.")
    try:
        default_end = saved.get("period_end") or f"{year}-12-31"
        end = ask("Accounting period end date (YYYY-MM-DD)", default_end, datev)
        explain_boxes()
        v620 = ask("Box 620, franked investment income in GBP", sets.get("620", 0), amount)
        v329 = yesno("Box 329, claim the small profits rate?", bool(sets.get("329", False)))
        sign = ask("Declaration date to put on the return (YYYY-MM-DD)", dt.date.today().isoformat(), datev)
        say("\nThe accounts state the average number of employees for this year and last year.")
        try:
            cfg_emp = F.load_json(F.cdata(slug) / "company.json")["business"].get("average-employees", [0, 0])
        except Exception:
            cfg_emp = [0, 0]
        pe = prev.get("average_employees")
        emp_default = saved.get("average_employees") or ([pe[0], pe[0]] if pe else cfg_emp)
        e1 = ask("Average number of employees (including directors) this year", emp_default[0], lambda r: int(r))
        e2 = ask("Average number of employees last year", emp_default[1], lambda r: int(r))
    except Quit:
        raise
    carry = saved.get("carry_back")
    save_year(slug, year, {**saved, "period_end": end, "sets": {"620": v620, "329": v329}, "carry_back": carry,
                           "average_employees": [e1, e2]})

    def go(carry_back):
        say("\nBuilding. This takes a minute or two...")
        a = ns(company=slug, year=year, period_end=end, period_start=None, report_date=None, sign_date=sign,
               set=[f"620={v620:g}", f"329={'true' if v329 else 'false'}"], no_xml_check=False, amend=amend,
               carry_back=carry_back, rate=None)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                F.cmd_build(a)
        except BaseException:
            tail = buf.getvalue().rstrip().splitlines()[-12:]
            say("\nThe build stopped. The last lines of its log:")
            for l in tail:
                say("  " + l[:240])
            raise

    go(carry)
    save_year(slug, year, {**saved, "period_end": end, "sets": {"620": v620, "329": v329}, "carry_back": carry,
                           "average_employees": [e1, e2]})
    # a loss period needs a decision
    rd = F.run_dir(slug, year)
    b = read_boxes(rd)
    loss = F.num(b.get("780")) or 0.0
    if loss > 0:
        say("\n" + "-" * 70)
        say(f"This period shows a TRADING LOSS of {loss:,.2f}. What should the return do with it?")
        say("  Carry forward: nothing is claimed now; the loss reduces future profits (default).")
        say("  Carry back:    claim it against the previous 12 months' profits, which can bring a tax refund")
        say("                 for tax already paid for that earlier period. Limited to that period's profits.")
        say("This is a tax decision. Check it with HMRC guidance or an adviser if unsure.")
        c = choose("Loss decision", [("Carry forward", "(no claim)"),
                                     ("Carry back the whole loss", "(as far as last year's profits allow)"),
                                     ("Carry back a smaller amount", "")],
                   default=1 if carry in (None, "") else (2 if carry == "all" else 3), back="Leave as it is")
        if c != 0:
            newcarry = {1: None, 2: "all"}.get(c)
            if c == 3:
                newcarry = str(ask("Amount to carry back in GBP", None, amount))
            if newcarry != carry:
                go(newcarry)
                save_year(slug, year, {**load_year(slug, year), "carry_back": newcarry})
    review(slug, year)


def do_til(slug, year):
    say("\nTEST-IN-LIVE: sends this return to HMRC's live system flagged as a test. Nothing is filed. HMRC then emails\n"
        "you a confirmation. Do this once per build, then use 'Confirm the Test-in-Live email arrived'.")
    if yesno("Send the Test-in-Live submission now?", False):
        F.cmd_ct_submit(ns(company=slug, year=year, live=False))


def do_marktil(slug, year):
    say("\nRecord that HMRC's Test-in-Live email has arrived. Only answer yes if you have actually received it,\n"
        "because this unlocks the live filing.")
    if yesno("Has the Test-in-Live email arrived for this exact build?", False):
        F.cmd_mark_til_ok(ns(company=slug, year=year))


def do_live(slug, year):
    say("\nFILE THE CT600 LIVE WITH HMRC. This is a real filing. It cannot be withdrawn; changes later need an amended\n"
        "return. You will be asked to type a confirmation phrase and your credentials passphrase.")
    rd = F.run_dir(slug, year)
    if (rd / "return-type").exists() and (rd / "return-type").read_text().strip() == "amended":
        say("This is an AMENDED return replacing the one already filed.")
    if yesno("Continue to the live filing?", False):
        F.cmd_ct_submit(ns(company=slug, year=year, live=True))


def do_ch(slug, year):
    say("\nFILE THE ACCOUNTS WITH COMPANIES HOUSE. A real filing. The tool then checks for acceptance for about 10 minutes.")
    if yesno("Continue to the Companies House filing?", False):
        sign = ask("Date of approval of the accounts (YYYY-MM-DD)", dt.date.today().isoformat(), datev)
        F.cmd_ch_submit(ns(company=slug, year=year, sign_date=sign, polls=20, poll_seconds=30))


def do_ch_status(slug, year):
    sub = ask("Companies House submission id (shown when you filed, e.g. 0001)")
    F.cmd_ch_status(ns(company=slug, year=year, submission=sub))


def do_amend(slug, year):
    if not F.ct_filed_versions(slug, year):
        say(f"\nThere is no live CT600 filing archived for {year}, so there is nothing to amend.")
        return
    end = F.parse_date(load_year(slug, year).get("period_end") or f"{year}-12-31")
    dl = F.calc.amendment_deadline(end)
    say(f"\nAMEND A FILED RETURN. HMRC accepts an amended CT600 until {dl} (12 months after the filing deadline).")
    say("The accounts at Companies House are not amended by this tool.")
    if dl < dt.date.today():
        say("That date has passed. Write to HMRC instead.")
        return
    if yesno("Build an amended return for this year?", False):
        do_build(slug, year, amend=True)


def do_regress(slug, year):
    say("\nCOMPARE with what was filed: lists the differences between this build and the newest archived filing.")
    if not (F.run_dir(slug, year) / "accts.xhtml").exists():
        say("Nothing is built for this year yet. Choose 'Build' first, then compare.")
        return
    ref_a = F.latest_archived(slug, year, "accts.xhtml")
    ref_c = F.latest_archived(slug, year, "ct.xhtml")
    if not ref_a or not ref_c:
        say("No archived filing for this year to compare with.")
        return
    say(f"Comparing against {ref_a.parent}")
    F.cmd_regress(ns(company=slug, year=year, accounts=str(ref_a), computations=str(ref_c), max_lines=60))


def do_losses(slug):
    while True:
        F.cmd_losses(ns(company=slug, set=None, delete=None, arising=None, used=None, carried_back=None, note=None))
        c = choose("Loss ledger", [("Add or change a period", "(arising, used, carried back)"),
                                   ("Remove a period", "")], default=0, back="Back")
        if c == 0:
            return
        if c == 1:
            end = ask("Period end date (YYYY-MM-DD)", None, datev)
            arising = ask("Loss arising in that period in GBP", 0, amount)
            used = ask("Losses used against that period's profits in GBP", 0, amount)
            back = ask("Part carried back to an earlier period in GBP", 0, amount)
            note = ask("Note", "entered by hand")
            F.cmd_losses(ns(company=slug, set=end, delete=None, arising=arising, used=used, carried_back=back, note=note))
        if c == 2:
            end = ask("Period end date to remove (YYYY-MM-DD)", None, datev)
            if yesno(f"Remove {end} from the ledger?", False):
                F.cmd_losses(ns(company=slug, set=None, delete=end, arising=None, used=None, carried_back=None, note=None))


def do_open_folder(slug, year):
    open_path(F.run_dir(slug, year))


# ----------------------------------------------------------------------------- screens

def setup_menu(slug=None):
    while True:
        c = choose("Setup and tools", [
            ("Check that everything is installed and in place", "(doctor)"),
            ("Check the saved HMRC and Companies House credentials", "(asks your passphrase)"),
            ("Enter or change the credentials for a company", ""),
            ("Compare a company's templates with its GnuCash accounts", "(find accounts the templates do not match)"),
            ("Advanced: import old config files of a previous setup", "(migrate)")], default=0, back="Back")
        if c == 0:
            return
        try:
            if c == 1:
                attempt(lambda: F.cmd_doctor(ns(secrets=False)))
            elif c == 2:
                attempt(lambda: F.cmd_doctor(ns(secrets=True)))
            elif c == 3:
                s = slug or pick_company()
                attempt(lambda: credentials_screen(s))
            elif c == 4:
                s = slug or pick_company()
                attempt(lambda: F.cmd_check_chart(ns(company=s)))
            elif c == 5:
                s = slug or pick_company()
                attempt(lambda: F.cmd_migrate(ns(company=s, force=False, no_secrets=False)))
        except Back:
            continue
        pause()


def credentials_screen(slug):
    say("""
CREDENTIALS are stored encrypted in the company's data folder (secrets.enc), protected by a passphrase of your
choosing. Keep that passphrase in a password manager: without it the file cannot be read. Nothing is shown as you type.
  HMRC:  your Government Gateway user id and password, and the vendor id HMRC issued to the software developer
         (live and Test-in-Live submission need it; building and reviewing do not).
  Companies House:  presenter id, authentication value and company authentication code (for filing accounts).
Leave a question blank to keep what is stored, or to skip it for now.""")
    F.cmd_secrets_set(ns(company=slug))


def pick_company():
    cs = list(F.companies())
    if not cs:
        raise F.Fatal("no companies are set up yet. Choose 'New company' from the main menu.")
    if len(cs) == 1:
        return cs[0]
    last = None
    lf = F.ROOT / ".menu-last.json"
    try:
        last = json.loads(lf.read_text()).get("company")
    except Exception:
        pass
    default = (cs.index(last) + 1) if last in cs else 1
    c = choose("Which company?", [(s, "") for s in cs], default=default, back="Back to the main menu")
    if c == 0:
        raise Back()
    try:
        lf.write_text(json.dumps({"company": cs[c - 1]}))
    except Exception:
        pass
    return cs[c - 1]


def known_years(slug):
    ys = set()
    try:
        for p in (F.cdata(slug) / "archive").iterdir():
            m = re.match(r"(\d{4})", p.name)
            if m and p.is_dir():
                ys.add(int(m.group(1)))
        for p in (F.cdata(slug) / "years").glob("*.json"):
            if p.stem.isdigit():
                ys.add(int(p.stem))
    except Exception:
        pass
    return sorted(ys)


def pick_year(slug):
    ys = known_years(slug)
    filed = [y for y in ys if F.ct_filed_versions(slug, y)]
    suggested = (max(filed) + 1) if filed else dt.date.today().year - 1
    say(f"\n{slug}: filed so far: {', '.join(map(str, filed)) or 'nothing recorded'}")
    opts = [(f"Year {suggested}", "(the next one to do)")]
    opts += [(f"Year {y}", "(filed; to compare or amend)") for y in reversed(filed[-2:])]
    opts.append(("Another year", ""))
    c = choose("Which year do you want to work on?", opts, default=1,
               back="Back to the main menu")
    if c == 0:
        return None
    if c == len(opts):
        return str(ask("Year (the calendar year the accounting period ends in)", suggested,
                       lambda r: str(int(r))))
    label = opts[c - 1][0].split()[1]
    return label


def home(slug, year):
    while True:
        st = stage(slug, year)
        say("\n" + "=" * 70)
        say(f"{slug}  year {year}")
        say("=" * 70)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            attempt(lambda: F.cmd_status(ns(company=slug, year=year)))
        for l in buf.getvalue().splitlines():
            if not l.startswith("next:"):
                say(l)
        rec = recommended(st)
        mark = lambda k: "   <-- next step" if rec == k else ""
        items = [
            ("build", f"Build (or rebuild) this year{mark('build')}", do_build),
            ("review", f"Review the results and checks{mark('review')}", None),
            ("til", f"Send the HMRC Test-in-Live submission{mark('til')}", do_til),
            ("marktil", f"Confirm the Test-in-Live email arrived{mark('marktil')}", do_marktil),
            ("live", f"File the CT600 LIVE with HMRC{mark('live')}", do_live),
            ("ch", f"File the accounts with Companies House{mark('ch')}", do_ch),
            ("chs", "Check a Companies House submission", do_ch_status),
            ("amend", "Amend a return that was already filed", do_amend),
            ("regress", "Compare this build with what was filed", do_regress),
            ("losses", "Trading loss ledger (losses carried forward)", None),
            ("folder", "Open the folder with all the files of this build", do_open_folder),
            ("setup", "Setup and tools", None),
        ]
        c = choose("What would you like to do?", [(label, "") for _, label, _ in items],
                   default=([k for k, _, _ in items].index(rec) + 1) if rec else 1, back="Choose another company or year")
        if c == 0:
            return
        key, _, fn = items[c - 1]
        if key == "review":
            attempt(lambda: review(slug, year))
        elif key == "losses":
            attempt(lambda: do_losses(slug))
        elif key == "setup":
            setup_menu(slug)
            continue
        else:
            attempt(lambda: fn(slug, year))
        pause()


def default_data_dir(slug):
    return str(Path.home() / "Documents" / "FilingData" / slug)


def valid_folder_outside_tool(raw):
    p = Path(raw).expanduser()
    try:
        p.resolve().relative_to(F.ROOT.resolve())
        raise ValueError("Do not keep company data inside the tool's own folder (it may be shared or published). "
                         "Choose a folder elsewhere, ideally one that is backed up.")
    except ValueError as e:
        if "Do not keep" in str(e):
            raise
    return str(p)


def valid_gnucash_file(raw):
    if raw.strip() == "-":
        return ""
    p = Path(raw.strip().strip('"')).expanduser()
    if not p.is_file():
        raise ValueError("That file was not found. Type its full path, or - to set it later.")
    with open(p, "rb") as f:
        head = f.read(16)
    if not head.startswith(b"SQLite format 3"):
        raise ValueError("This tool needs a GnuCash file saved in the SQLite format. In GnuCash use File > Save As..., "
                         "choose the data format 'sqlite3', then give that new file here.")
    return str(p)


def one_of(options):
    def f(raw):
        r = raw.strip()
        for o in options:
            if r.lower() == o.lower():
                return o
        raise ValueError("Please type one of: " + ", ".join(options))
    return f


def new_company():
    st = F.st
    say("""
NEW COMPANY: guided setup. Have these to hand: the company name and number, its UTR, the incorporation date,
the registered office address, the directors, and (optional) the HMRC and Companies House credentials.
Everything you enter is saved in a data folder that you choose. It is private to you and is never put in the tool's
own folder. You can change any answer later by editing the files named at the end. Type q to cancel.""")
    a = {}
    say("\n--- 1. Names")
    slug = ask("Short name for this company, used in folders and commands (for example mycompany)", None,
               lambda r: (st.check_slug(r) if r.strip().lower() not in safe_companies() else (_ for _ in ()).throw(
                   ValueError("That short name is already used here. Choose another."))))
    a["name"] = ask("Registered company name exactly as at Companies House (for example Acme Widgets Limited)")
    a["number"] = ask("Company number (8 characters, for example 12345678 or SC123456)", None, st.check_company_number)
    a["utr"] = ask("Corporation Tax Unique Taxpayer Reference (10 digits)", None, st.check_utr)
    keys = list(st.COUNTRIES)
    c = choose("Where is the company registered?", [(st.COUNTRIES[k][3], "") for k in keys], default=1, back="Cancel")
    if c == 0:
        raise Quit()
    a["country"] = keys[c - 1]
    a["formation_date"] = ask("Date of incorporation (YYYY-MM-DD)", None, datev)
    a["activities"] = ask("What does the company do? One line for the accounts (for example Software consultancy)", "")
    codes = ask("SIC codes, comma separated, up to 4 (for example 62020, 62090), blank if unsure", "")
    a["sic_codes"] = [x.strip() for x in codes.split(",") if x.strip()]
    say("\n--- 2. Contact details (they appear in the accounts)")
    a["address"] = [ask("Registered office, address line 1")]
    for n in (2, 3):
        v = ask(f"Address line {n} (blank to skip)", "")
        if v:
            a["address"].append(v)
    a["location"] = ask("Town or city")
    a["county"] = ask("County (blank if none)", "")
    a["postcode"] = ask("Postcode").upper()
    a["email"] = ask("Contact email address")
    say("UK phone, split like this: 07700 900123 is type mobile, area code 7700, number 900123;")
    say("020 7946 0958 is type landline, area code 20, number 79460958. Leave the type blank to skip the phone.")
    ptype = ask("Phone type (mobile / landline / blank to skip)", "", lambda r: "" if r == "" else one_of(["mobile", "landline"])(r))
    if ptype:
        area = ask("Area code or mobile prefix, without the leading 0", None, lambda r: st.digits_only(r) or (_ for _ in ()).throw(ValueError("digits only")))
        number_ = ask("Rest of the number", None, lambda r: st.digits_only(r) or (_ for _ in ()).throw(ValueError("digits only")))
        a["phone"] = {"type": ptype, "area": area, "number": number_}
    a["vat"] = ask("VAT registration number (blank if none)", "")
    a["website"] = ask("Company website (blank if none)", "")
    say("\n--- 3. People")
    dirs = []
    while True:
        d = ask("Director's full name" + (" (blank when done)" if dirs else ""), "" if dirs else None)
        if not d:
            break
        dirs.append(d)
        if not yesno("Add another director?", False):
            break
    a["directors"] = dirs
    a["signer_index"] = 1
    if len(dirs) > 1:
        c = choose("Which director signs the accounts and the directors' report?", [(d, "") for d in dirs], default=1, back="Cancel")
        if c == 0:
            raise Quit()
        a["signer_index"] = c
    signer = dirs[a["signer_index"] - 1]
    a["contact_name"] = ask("Contact name shown in the accounts", signer)
    a["employees"] = [ask("Average number of employees this year (including directors)", 1, int),
                      ask("Average number of employees last year", 1, int)]
    say("\nThe person who signs the tax return declaration:")
    a["title"] = ask("Title (Mr, Mrs, Ms, Miss, Dr, ...)", "Mr")
    f1, f2 = st.split_name(signer)
    a["declaration_first"] = ask("First name(s)", f1)
    a["declaration_second"] = ask("Surname", f2)
    a["declaration_status"] = ask("Status (for example Director)", "Director")
    say("\n--- 4. Corporation tax settings")
    say("Associated companies: companies under common control with this one (for example the same owner). They divide the\n"
        "profit limits for the lower rate and marginal relief. Enter 0 if there are none.")
    a["associated"] = ask("Number of associated companies", 0, lambda r: int(r))
    if yesno("Do you want repayment bank details on the return (for any corporation tax refund)?", False):
        a["bank"] = {"bank_name": ask("Name of bank"), "sort_code": ask("Sort code", None, st.check_sort_code),
                     "account_number": ask("Account number"), "account_name": ask("Name of account")}
    say("\n--- 5. Where things are kept")
    a["data_dir"] = ask("Folder for this company's data files", default_data_dir(slug), valid_folder_outside_tool)
    say("The tool reads your accounts from a GnuCash file saved in SQLite format.")
    a["gnucash"] = ask("Full path of the GnuCash file (or - to set it later)", "-", valid_gnucash_file)
    say("\n" + "=" * 70)
    say(f"SUMMARY  {slug}: {a['name']} ({a['number']}), UTR {a['utr']}")
    say(f"  Directors: {', '.join(dirs)}   signs: {signer}")
    say(f"  Data folder: {a['data_dir']}")
    say(f"  GnuCash file: {a['gnucash'] or 'not set yet'}")
    say("=" * 70)
    if not yesno("Create the company with these answers?", True):
        say("Nothing was created.")
        return None
    F.create_company(slug, a["data_dir"], a["gnucash"] or None, a)
    d = a["data_dir"]
    say(f"""
Created. Files in {d}:
  company.json     company details used in the accounts
  submit.json      filing details for HMRC and Companies House (no passwords)
  ct-overrides.yaml  fixed CT600 boxes (includes bank details if you gave them: keep private)
  templates\\      how your GnuCash accounts map to the accounts and tax computations
  years\\          the yearly answers the menu remembers
  archive\\        a snapshot of everything you file
The setup is registered in sources.local.json in the tool's folder.""")
    if a["gnucash"] and yesno("Compare the templates with your GnuCash accounts now?", True):
        attempt(lambda: F.cmd_check_chart(ns(company=slug)))
        say("\nThe starter templates expect a particular chart of accounts. Edit the account names in the templates\n"
            "folder (mapping-accts.jsonnet, comps-accts.jsonnet, mapping-ct.jsonnet) until nothing is missing.")
    if yesno("Enter the HMRC and Companies House credentials now?", False):
        attempt(lambda: credentials_screen(slug))
    say(f"\nNext: choose 'Work on a company' > {slug} > a year > Build. Back up the new data folder (menu: Backup and restore).")
    return slug


def backup_menu():
    while True:
        c = choose("Backup and restore", [
            ("Back up one company to a file", ""),
            ("Back up every company", "(one file each)"),
            ("Restore a company from a backup file", "(onto a new machine, or after a loss)"),
            ("What is in a backup?", "")], default=0, back="Back")
        if c == 0:
            return
        if c == 4:
            say("""
A backup is one file holding the company's data folder: company.json, submit.json, ct-overrides.yaml (bank details),
the templates, the remembered yearly answers, the loss ledger and filing counters (state), your encrypted credentials
(secrets.enc, optional) and the archive of what you filed (optional; it contains copies of your GnuCash book). The old
plain-text 'import' folder is never included. You can protect the whole file with a passphrase. The tool's own folder and
sources.local.json are not part of it: install the tool again, then restore. Your live GnuCash file is yours to back up
(there is an option to include a copy).
Keep backups private: they contain your company's financial records.""")
            pause()
            continue
        if c in (1, 2):
            try:
                slugs = [pick_company()] if c == 1 else list(F.companies())
            except (Back, SystemExit):
                continue
            attempt(lambda: do_backup(slugs))
        if c == 3:
            attempt(do_restore)
        pause()


def do_backup(slugs):
    st = F.st
    first = slugs[0]
    cd = F.cdata(first)
    say("")
    inc_arch = yesno("Include the archive of filed returns? (recommended; larger file)", True)
    inc_sec = yesno("Include the encrypted credentials file (secrets.enc)?", True)
    inc_book = yesno("Include a copy of the GnuCash file too?", False)
    enc = yesno("Protect the backup with a passphrase? (strongly recommended)", True)
    folder = ask("Folder to save the backup in", str(F.default_backup_dir()))
    for slug in slugs:
        try:
            size = st.estimate_backup_size(F.cdata(slug), inc_arch)
            say(f"\n{slug}: about {size / 1e6:,.1f} MB before compression")
        except Exception:
            pass
        out = Path(folder) / f"{slug}-{dt.datetime.now().strftime('%Y%m%d-%H%M')}{'.ukfbak' if enc else '.zip'}"
        F.cmd_backup(ns(company=slug, out=str(out), encrypt=enc, no_archive=not inc_arch, no_secrets=not inc_sec,
                        include_book=inc_book))
    say("\nCopy the file(s) somewhere safe that is not this computer. Remember the passphrase: it cannot be recovered.")


def do_restore():
    st = F.st
    say("\nRESTORE a company from a backup file into a new folder on this computer.")
    src = ask("Path of the backup file (.ukfbak or .zip)", None,
              lambda r: r.strip().strip('"') if Path(r.strip().strip('"')).is_file() else (_ for _ in ()).throw(ValueError("File not found.")))
    pw = None
    if st.backup_is_encrypted(Path(src)):
        pw = getpass.getpass("Backup passphrase (nothing is shown as you type): ")
    try:
        m = st.read_manifest(Path(src), pw)
    except st.SetupError as e:
        raise F.Fatal(str(e))
    say(f"\nThis backup is of '{m['company']}', made {m['created']}, {m['files']} files "
        f"(archive: {'yes' if m['includes']['archive'] else 'no'}, credentials: {'yes' if m['includes']['secrets'] else 'no'}, "
        f"GnuCash copy: {'yes' if m['includes']['book'] else 'no'}).")
    slug = ask("Short name to register it under on this computer", m["company"],
               lambda r: st.check_slug(r) if r.strip().lower() not in safe_companies() else (_ for _ in ()).throw(
                   ValueError("That name is already used here. Choose another.")))
    data_dir = ask("New, empty folder for its data files", default_data_dir(slug), valid_folder_outside_tool)
    gc = ""
    if not m["includes"]["book"]:
        orig = m.get("original_gnucash_path") or ""
        gc = ask("Path of the GnuCash file on this computer (or - to set it later)",
                 orig if orig and Path(orig).is_file() else "-", valid_gnucash_file)
    if pw:
        os.environ["FILING_BACKUP_PASSPHRASE"] = pw
    try:
        F.cmd_restore(ns(file=src, data_dir=data_dir, company=slug, gnucash=gc or None))
    finally:
        os.environ.pop("FILING_BACKUP_PASSPHRASE", None)
    say("\nRestored. Choose 'Work on a company' to continue. If the credentials were included, they open with the "
        "same passphrase as before.")


def main_menu(start=None):
    while True:
        has = bool(safe_companies())
        if start == "new-company":
            start = None
            attempt(new_company)
            pause()
            continue
        rec = 1 if has else 2
        c = choose("MAIN MENU", [
            ("Work on a company", "(build, check and file accounts and tax)" + ("   <-- next step" if rec == 1 else "")),
            ("New company", "(guided setup)" + ("   <-- start here" if rec == 2 else "")),
            ("Backup and restore", "(export or import a company's data)"),
            ("Setup and tools", "(installation check, credentials)")], default=rec, back="Quit")
        if c == 0:
            raise Quit()
        if c == 1:
            if not has:
                say("\nNo company is set up yet. Choose 'New company' first.")
                pause()
                continue
            try:
                slug = pick_company()
            except Back:
                continue
            year = pick_year(slug)
            if year is None:
                continue
            home(slug, year)
        elif c == 2:
            attempt(new_company)
            pause()
        elif c == 3:
            backup_menu()
        elif c == 4:
            setup_menu()


def safe_companies():
    try:
        return list(F.companies())
    except SystemExit:
        return []


def run(mod, start=None):
    global F
    F = mod
    say("=" * 70)
    say("COMPANY FILING TOOL: accounts and corporation tax from your GnuCash books")
    say("Answer with the number of a choice and press Enter. Type q at any question to quit.")
    say("Nothing is sent to HMRC or Companies House unless you choose a Test-in-Live or live step and confirm it.")
    say("=" * 70)
    try:
        main_menu(start)
    except Quit:
        say("\nGoodbye.")
