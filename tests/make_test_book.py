"""Build a small synthetic GnuCash SQLite book for smoke-testing the pipeline.

Uses the upstream 'real-world' account tree, so the stock templates map onto it.
Contains no real data. All equity is current-year profit, so the stock mapping balances. Usage: python make_test_book.py out.gnucash
"""
import csv, sys, datetime as dt, pathlib
from decimal import Decimal
import piecash

out = pathlib.Path(sys.argv[1])
out.unlink(missing_ok=True)
tree = pathlib.Path(__file__).with_name("accounts-tree.csv")
TYPES = {"STOCK": "ASSET", "CASH": "CASH"}   # STOCK needs a commodity; keep the test simple

book = piecash.create_book(str(out), currency="GBP", keep_foreign_keys=False)
gbp = book.default_currency
accts = {}
root = book.root_account
rows = list(csv.DictReader(open(tree, encoding="utf-8")))
for r in rows:
    full = r["Full Account Name"].strip()
    parts = full.split(":")
    parent = accts.get(":".join(parts[:-1]), root)
    t = TYPES.get(r["Type"], r["Type"])
    accts[full] = piecash.Account(name=parts[-1].strip(), type=t, parent=parent,
                                  commodity=gbp, placeholder=(r["Placeholder"] == "T"))
book.flush()

def tx(date, desc, lines):
    piecash.Transaction(currency=gbp, description=desc, post_date=date,
        splits=[piecash.Split(account=accts[a], value=Decimal(v)) for a, v in lines])

D = dt.date
bank = "Assets:Current Assets:Bank Accounts:Monzo Bank Account"
for yr, sales, rent in ((2024, "41000", "9500"), (2025, "52000", "11200")):
    tx(D(yr, 3, 15), "Client invoice paid", [(bank, sales), ("Revenue:Sales", "-" + sales)])
    tx(D(yr, 6, 30), "Dividend received", [(bank, "1800"), ("Revenue:Dividend Income", "-1800")])
    tx(D(yr, 9, 1), "Insurance", [("Expenses:Insurance", "640"), (bank, "-640")])
    tx(D(yr, 10, 1), "Admin costs", [("Expenses:Administration and office expenses", rent), (bank, "-" + rent)])
book.save()
book.close()
print("wrote", out)
