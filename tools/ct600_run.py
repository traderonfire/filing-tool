"""Run the ct600 command line, optionally as an AMENDED return.

ct600 hard-codes ReturnType="new" on the CompanyTaxReturn element. With CT600_RETURN_TYPE=amended this wrapper
changes that attribute on the tree ct600 builds, before ct600 computes the IRmark and submits, so the installed
package is left untouched. It refuses to run if the element is not found exactly once with the value "new".
"""
import os
import sys

from lxml import etree

from ct600 import corptax
from ct600.cli import main

rt = os.environ.get("CT600_RETURN_TYPE", "new")
if rt not in ("new", "amended"):
    sys.exit(f"CT600_RETURN_TYPE must be 'new' or 'amended', got {rt!r}")

if rt == "amended":
    _orig = corptax.InputBundle.get_return

    def get_return(self):
        tree = _orig(self)
        els = [e for e in tree.iter() if isinstance(e.tag, str) and etree.QName(e).localname == "CompanyTaxReturn"]
        if len(els) != 1 or els[0].get("ReturnType") != "new":
            sys.exit("ct600_run: cannot set ReturnType (CompanyTaxReturn not found exactly once with ReturnType=new)")
        els[0].set("ReturnType", "amended")
        return tree

    corptax.InputBundle.get_return = get_return

main()
