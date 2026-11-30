# UK company filing tool

Small UK limited companies: produce the **statutory accounts** (iXBRL, for Companies House) and the
**CT600 corporation tax return with computations** (iXBRL, for HMRC) straight from a **GnuCash** book, check them,
and file them. Menu-driven, for any number of companies.

It is a careful workflow around the open-source tools by Cybermaggedon (ixbrl-reporter, ct600, ct600-fill,
companies-house-filing; see `NOTICE.md`). They do the heavy lifting; this tool adds a guided menu, per-company
data folders, encrypted credentials, loss and marginal-relief handling, amended returns, checks that refuse to
proceed when something is off, an archive of everything filed, and backup/restore.

> **Read this first.**
> * This is not tax, accounting or legal advice, and it comes with no warranty (GPL-3.0-or-later). You are
>   responsible for what you file. Check every figure against your own records, and use an accountant if unsure.
> * The author has built and tested the calculations and the filing pipeline on real books, but the final steps
>   (HMRC Test-in-Live and live submission, Companies House submission) have **not** been exercised end to end by
>   the author. Use Test-in-Live first, and read each return before filing.
> * **Live filing needs credentials this repository cannot give you.** HMRC submission needs your Government
>   Gateway login and a *vendor id* that HMRC issues to registered software developers (HMRC does not allow vendor
>   ids to be shared; see the `ct600` project's README). Companies House needs presenter credentials and the
>   company authentication code. Without them you can still **build, check and review** everything, which is useful
>   on its own.
> * Scope: the starter templates produce **unaudited micro-entity accounts** for private limited companies. Other
>   account types need different templates.

## What you need

* Windows with **PowerShell 7** (`pwsh`), Python 3.12 or 3.13, git, and `tar` (standard on Windows 11). The Python
  code was also exercised on Linux, but the scripts and instructions are written for Windows.
* Your accounts in **GnuCash saved in SQLite format** (GnuCash: File > Save As..., data format `sqlite3`).
* The patience to map your chart of accounts to the templates once (the menu helps check it).

## Install

```powershell
git clone <this repository> filing-tool
cd filing-tool
.\bootstrap.ps1        # creates a private Python environment and downloads the pinned tools
.\filing.ps1 doctor    # every line should say ok (credentials lines may fail until you enter them)
```

Keep the tool folder somewhere local and not synced. Your company data is **not** kept in it.

## Quick start: the guided menu

Run `.\filing.ps1` with no arguments, or double-click `Filing.cmd`. Type the number of a choice and press Enter;
Enter alone takes the suggested choice or default; `q` quits at any question.

```
MAIN MENU
   1. Work on a company   (build, check and file accounts and tax)
   2. New company         (guided setup)
   3. Backup and restore  (export or import a company's data)
   4. Setup and tools     (installation check, credentials)
```

1. **New company.** Asks for the company's details, directors, contact details, tax settings and where to keep
   its data and its GnuCash file, then creates the data folder and registers it. It then compares the templates with
   your GnuCash accounts and offers to store your credentials. Nothing company-specific is ever written inside the
   tool's own folder.
2. **Work on a company.** Pick the company and year. The screen shows where the year stands and marks the
   recommended next step: *Build*, *Review*, HMRC *Test-in-Live*, *Confirm the email arrived*, *File live*,
   *Companies House*. Each step explains itself and asks only for what it needs. Your yearly answers (period end,
   dividends received, small profits rate, average employees, loss decision) are remembered per company, and last
   year's are offered as the defaults.
3. **Backup and restore.** One file per company, optionally protected by a passphrase (see below).

The menu only calls the same commands as the command line, so every safety check still applies and live steps
still ask you to type a confirmation. Nothing is sent to HMRC or Companies House unless you choose a
Test-in-Live or live step and confirm it.

## How it works

The tool folder holds no company data and can be deleted and re-created at any time. Each company has a **data
folder** (you choose where, ideally somewhere backed up and not inside the tool folder). A small machine-specific
file, `sources.local.json` (gitignored), says where each company's data folder and GnuCash book are on this computer.

| Path in a company's data folder | What it is |
|---|---|
| `company.json` | company details used in the accounts (dates are computed, never stored) |
| `submit.json` | non-secret Companies House and HMRC submission details |
| `ct-overrides.yaml` | CT600 boxes that are the same every year (associated companies, bank details for refunds) |
| `templates/` | the jsonnet that maps your GnuCash accounts to the accounts and tax computations |
| `secrets.enc` | credentials, **encrypted** (scrypt + AES-GCM); the passphrase is stored nowhere |
| `state/` | Companies House counters, the filing ledger, the trading loss ledger (`losses.json`) |
| `years/<year>.json` | the menu's remembered answers for that year |
| `archive/<year>/`, `<year>.v2/` ... | an immutable snapshot of every live filing |

A **build** snapshots your book, generates both iXBRL files and the CT600 values, applies the fixed boxes, writes
a preview PDF, and runs checks: the balance sheet balances (this year and last), the report agrees with the books,
the CT period matches the accounts period, the tax rate matches the profit limits, losses and marginal relief are
consistent, and the HMRC XML builds locally. Read every `CHECK` line. The prior-year column is always rebuilt from
your GnuCash book, never copied from an earlier filing; the archived filing is only compared with it, for information.

### Your chart of accounts

The starter templates are the upstream "real-world" example and expect its chart of accounts. Yours will differ.
Run `.\filing.ps1 check-chart <company>` (or the menu: Setup and tools) to list the account names the templates use
that your book lacks, and the balance sheet accounts with transactions that no template line covers. Then edit
`mapping-accts.jsonnet`, `comps-accts.jsonnet` and `mapping-ct.jsonnet` in the company's `templates/` folder. A balance
sheet that does not foot is caught by the build.

## Credentials

Stored encrypted per company (`secrets-set`, or the menu). You choose the passphrase; keep it in a password manager,
because it cannot be recovered. They are decrypted in memory and written only to a temporary config that is deleted
straight after. Set `FILING_PASSPHRASE` to avoid the prompt in a script.

## Backup and restore

```powershell
.\filing.ps1 backup mycompany --encrypt [--no-archive] [--no-secrets] [--include-book] [--out FILE]
.\filing.ps1 restore FILE --data-dir "C:/Users/you/Documents/FilingData/mycompany" [--company NAME] [--gnucash PATH]
```

A backup is one file with the company's data folder: details, templates, remembered answers, loss ledger, filing
counters, the archive of filed returns (optional), the already-encrypted credentials (optional) and, if you ask, a
copy of the GnuCash book. The old plain-text `import/` folder and temporary credential configs are never included.
`--encrypt` protects the whole file with a passphrase (a different one from the credentials passphrase is fine).
Restore goes into a **new or empty** folder, refuses unsafe paths, and registers the company. The tool folder itself
and `sources.local.json` are not part of a backup: install the tool again, then restore. Back up your live GnuCash
file separately. Backups contain your company's financial records: keep them private.

Moving to a new computer: install the tool, `restore` each backup, run `doctor`.

## Each year, from the command line

`.\filing.ps1 status <company> <year>` shows what is done and what is next. Every command also checks its own
prerequisites and refuses to run out of order.

```powershell
# close GnuCash first
.\filing.ps1 build mycompany 2026 --period-end 2026-12-31 --set 620=0 --set 329=false
.\filing.ps1 ct-submit mycompany 2026        # HMRC Test-in-Live (the default)
.\filing.ps1 mark-til-ok mycompany 2026      # only after HMRC's confirmation email arrives
.\filing.ps1 ch-submit mycompany 2026        # Companies House, polls for acceptance
.\filing.ps1 ct-submit mycompany 2026 --live
```

Boxes 620 (franked investment income: dividends from companies outside your group) and 329 (small profits rate) and
the declaration date are yearly decisions and are never carried forward silently.

| Command | Purpose |
|---|---|
| `menu` (or no arguments) | guided menus |
| `new-company` | guided setup of a new company |
| `init-company` | create a company's data folder with placeholder files (non-interactive) |
| `build`, `preview`, `status`, `history`, `regress` | build, inspect, compare |
| `ct-submit`, `mark-til-ok`, `ch-submit`, `ch-status` | HMRC and Companies House |
| `losses` | show or edit the trading loss ledger |
| `backup`, `restore` | export and import a company's data |
| `check-chart` | compare the templates with your GnuCash accounts |
| `secrets-set`, `secrets-import`, `secrets-check` | credentials |
| `migrate` | advanced: one-off import of config files from an older setup (`<data>/import/`) |
| `doctor [--secrets]` | check pins, files, state and (optionally) credentials |

## Corporation tax rate, associated companies and marginal relief

The profit limits (50,000 and 250,000) are divided by 1 plus the number of associated companies (box 326) and
prorated for periods shorter than a year. With none, 19% applies up to 50,000 and 25% above 250,000. With one
associate the limits are 25,000 and 125,000. **The rate is chosen for you** from the profits and the limits unless
you set it: `--rate 25` for one run, or per financial year in `company.json`:

```json
"ct_rates": { "2025": 25, "2026": 25 }
```

(keys are financial years; a period ending 31 December 2026 covers FY2025 and FY2026; a period ending 31 March 2026
covers FY2025 only). If only one of the two years is configured and marginal relief applies, the build stops and names the missing year. The `CT rate` check always
compares the result with the limits.

**Marginal relief** (box 435) is computed when augmented profits (profits chargeable plus box 620) lie between the
limits: relief = 3/200 x (upper limit - augmented profits) x profits chargeable / augmented profits, applied to the
whole period. It goes into the computations, so the iXBRL and the form agree, and box 440 is net of it. Valid for
financial years from 2023.

## Losses

`ct600` never fills boxes 160, 275, 780 or 45, so `build` derives them.

* **Loss ledger** (`state/losses.json`): per accounting period, the loss arising, the part carried back and the part
  used. The pool at the start of a period is the sum over earlier periods. It is updated automatically by a LIVE CT600
  filing and can be viewed or edited (menu, or `losses --set 2024-12-31 --arising 471.91`). With no ledger the pool is
  taken as 0 and the build warns, so enter earlier losses once.
* **Brought-forward losses** are set against the period's trading profits (box 160), never more than the profit.
  Boxes 155 - 160 = 165 are checked.
* **A loss period** gets box 155 = 0 and box 780 = the loss. `--carry-back` (or the menu's loss question) also sets
  box 275 and box 45, limited to the previous period's profits chargeable (read from the archived filed
  computations); `--carry-back 30000` claims only that amount. Without it the loss carries forward.
* Not proven against HMRC: acceptance of a carry-back claim, and the computations do not state the carried-back amount
  separately. Run Test-in-Live and read HMRC's response. This is a tax decision: check HMRC's guidance or an adviser.

## Archive and amended returns

Every LIVE filing is copied into the company's `archive/` as an immutable snapshot: the XHTML files, the CT600 values,
preview PDF, HMRC XML, the exact templates used, **a copy of the GnuCash book it was built from**, the run log and a
manifest (hashes, versions, submission ids). The first filing of a year goes to `archive/<year>`, an amendment to
`<year>.v2`, and so on; nothing is overwritten. `history` lists them.

To amend a filed CT600, build with `--amend` (or the menu's *Amend* step). It needs a live filing in the archive and
refuses after HMRC's window closes: 12 months after the filing deadline (the deadline is 12 months after the period
end; a period ending 31 Dec 2025 can be amended until 31 Dec 2027). The return is sent as `ReturnType="amended"`;
`tools/ct600_run.py` changes only that attribute, before the IRmark is computed. Without `--amend`, `ct-submit` refuses
a second original return for a year already filed. Companies House accounts are not amended by this tool.

## Safety rails (what the tool refuses to do)

* Live CT submission without a Test-in-Live recorded for the exact same files, or if any file changed since.
* Live CT or Companies House submission without typing `FILE <company> <year>`.
* Companies House filing if `state.json` is missing or behind its ledger (the upstream tool would silently restart
  its counters at 1).
* Filing while a "conflicted copy" file exists in the data folder (two machines editing the same folder).
* A second original return for a year already filed; an amendment after the window; a carry-back larger than the loss
  or than last year's profits.
* Restoring a backup into a non-empty folder, or one containing unsafe paths.

## Upgrading the pinned tools (deliberately, never by `git pull` in `vendor/`)

Versions are pinned in `tools/pins.json` and `tools/requirements.txt` (hash-locked). To move to newer versions edit
the pins and `tools/requirements.in`, recompile the lock
(`uv pip compile requirements.in --universal --python-version 3.12 --exclude-newer <date 14+ days ago> --generate-hashes -o requirements.txt`),
run `bootstrap.ps1`, then rebuild a year you already filed and compare with its archive:

```powershell
.\filing.ps1 regress mycompany 2025 --accounts "<data_dir>\archive\2025\accts.xhtml" --computations "<data_dir>\archive\2025\ct.xhtml"
```

Explain every difference before adopting the new pins. `starter/PATCHES.diff` lists every change the starter
templates make to upstream.

## Known limits

* Losses: the deductions allowance (profits over GBP 5 million) is not implemented; carried-forward losses are set
  against trading profits only (box 160); no sideways relief, group relief or terminal loss relief. Interest received
  is treated as trading turnover by the starter mapping.
* Marginal relief assumes limits shared equally by 1 + box 326 and prorated by days/365 for short periods; a change in
  the number of associated companies during the period (boxes 327, 328) is not handled.
* Every accounting period end date is supported. A period inside a single financial year (a 31 March year end, or a
  short period that does not cross 31 March) is filed with FY1 only: boxes 380 to 395 are left empty and the tax is all
  FY1's. The pinned templates still print a nil "FY2" line in the computations; that is expected, and it is not sent
  in the CT600 itself. Periods that cross 31 March fill both years, as before.
* The `industry-sector` value in `company.json` is the upstream example's; check it against the ixbrl-reporter docs.
* GnuCash must be closed during `build`; a lock produces a warning.
* HMRC and Companies House live submissions are untested by the author (see the notice at the top).

## Tests

```powershell
tools\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Unit tests cover the tax arithmetic, loss pool, amendment deadlines, carry-back rules, company set-up, backup and
restore (including encryption and path safety), and the menu's input handling. They need neither GnuCash nor network
access. `tests/make_test_book.py` builds a synthetic GnuCash book (no real data) for smoke-testing a build.

## Contributing

Issues and pull requests are welcome, especially for other chart-of-accounts templates, other account types, and
reports of real Test-in-Live and live filings. Never post real company data, credentials, UTRs, bank details or logs
containing them. See `SECURITY.md`.

## Licence

GPL-3.0-or-later (see `LICENSE`), as required by the upstream components it builds on (see `NOTICE.md`).
