// Corporation tax metadata. Static data from company.json, dates and any --rate from period.json.
local c = std.extVar("company");
local p = std.extVar("period");
// First rate of tax (%) per financial year. --rate wins, then company.json ct_rates {"<FY year>": rate}, else 19.
local rates = std.get(c, "ct_rates", {});
local rate_for(fy) = if std.objectHas(p, "rate") then p.rate
                     else if std.objectHas(rates, fy.year) then rates[fy.year] else 19;
{
    business: {
        "company-name": c.business["company-name"],
        "company-number": c.business["company-number"],
        "entity-scheme": c.business["entity-scheme"],
    },
    accounting: c.ct_accounting + {
        date: p.ct_report_date,
        periods: [
            { name: p.name, start: p.start, end: p.end },
        ],
    },
    tax: c.tax + {
        period: { name: p.name, start: p.start, end: p.end },
        fy1: p.fy1 + { rate: rate_for(p.fy1) },
        fy2: p.fy2 + { rate: rate_for(p.fy2) },
    },
}
