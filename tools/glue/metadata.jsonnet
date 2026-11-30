// Accounts metadata. Static company details come from config/companies/<co>/company.json;
// every date comes from period.json, computed by filing.py. Nothing here is edited by hand.
local c = std.extVar("company");
local p = std.extVar("period");
{
    business: c.business,
    directors: { "report-date": p.report_date },
    accounting: c.accounting + {
        "authorised-date": p.report_date,
        "balance-sheet-date": p.end,
        date: p.report_date,
        periods: [
            { name: p.name, start: p.start, end: p.end },
            { name: p.prior.name, start: p.prior.start, end: p.prior.end },
        ],
    },
}
