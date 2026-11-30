// Computed values that filing.py supplies to the CT computations (period.constants).
// Staged by filing.py as an addition to the company's own comps-ct.jsonnet, which stays untouched.
//   losses_bf         trading losses brought forward used this period (box 160), from the loss ledger
//   marginal_relief   marginal relief (box 435), computed from the profits of a first pass
local p = std.extVar("period");
local k = if std.objectHas(p, "constants") then p.constants else {};
local val(v) = { kind: "constant", values: { [p.end]: v } };
function(accts)
  (if std.objectHas(k, "losses_bf") then [
     accts.library.line("ct-trading-losses-brought-forward", "Trading losses brought forward")
       .in_year()
       .segment("business-type", "company") + val(k.losses_bf),
   ] else [])
  + (if std.objectHas(k, "marginal_relief") then [
     accts.library.line("marginal-rate-relief-for-ring-fence-trades-payable", "Marginal relief")
       .in_year()
       .segment("business-type", "company") + val(k.marginal_relief),
   ] else [])
