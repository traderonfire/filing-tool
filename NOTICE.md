# Notices and attribution

This tool is released under the GNU General Public License, version 3 or (at your option) any later version
(see `LICENSE`). It is a thin, careful workflow around work by others, and could not exist without it:

| Component | Author / source | Licence | How it is used |
|---|---|---|---|
| ixbrl-reporter | Cybermaggedon (github.com/cybermaggedon/ixbrl-reporter) | GPL-3.0-or-later | installed from PyPI; run as a separate process to produce the iXBRL files |
| ixbrl-reporter-jsonnet | Cybermaggedon (github.com/cybermaggedon/ixbrl-reporter-jsonnet) | GPL-3.0 | cloned at a pinned commit; `starter/templates/` are modified copies (`starter/PATCHES.diff` lists every change) |
| ct600 | Cybermaggedon (github.com/cybermaggedon/ct600) | GPL-3.0-or-later | installed at a pinned commit; builds and submits the HMRC CT600 message (`tools/ct600_run.py` imports it) |
| ct600-fill | Cybermaggedon (github.com/cybermaggedon/ct600-fill) | GPL-3.0 | cloned at a pinned commit; fills the CT600 PDF preview |
| companies-house-filing | Cybermaggedon (github.com/cybermaggedon/companies-house-filing) | GPL-3.0-or-later | installed from PyPI; submits accounts to Companies House |
| piecash | Sébastien de Menten and contributors | MIT | reads GnuCash SQLite books |
| go-jsonnet | Google | Apache-2.0 | downloaded at a pinned version; evaluates the jsonnet templates |
| cryptography | the Python Cryptographic Authority | Apache-2.0 OR BSD-3-Clause | encrypts the credentials file and backups |

Exact versions and hashes are in `tools/pins.json` and `tools/requirements.txt`. The `tests/accounts-tree.csv`
chart of accounts is the example from ixbrl-reporter-jsonnet's "real-world" sample.

HMRC, Companies House, GnuCash and the other names above belong to their owners. This project is not affiliated
with or endorsed by any of them.
