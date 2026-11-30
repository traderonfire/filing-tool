"""Pure calculations used by filing.py. No file or network access, so they are unit-tested (tests/test_calc.py).

Money is handled as Decimal and rounded half-up to pence.
"""
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP

PENCE = Decimal("0.01")
# Corporation tax small profits / upper limits for a 12-month period (FY2023 onwards), before dividing by associates.
LOWER_LIMIT = Decimal(50000)
UPPER_LIMIT = Decimal(250000)
MARGINAL_FRACTION = Decimal(3) / Decimal(200)      # standard fraction F, FY2023 onwards
FIRST_MR_FINANCIAL_YEAR = 2023


def D(x) -> Decimal:
    if x is None or x == "":
        return Decimal(0)
    return x if isinstance(x, Decimal) else Decimal(str(x))


def pence(x) -> Decimal:
    return D(x).quantize(PENCE, rounding=ROUND_HALF_UP)


def add_months(d: dt.date, n: int) -> dt.date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    m += 1
    nxt = dt.date(y + (m == 12), (m % 12) + 1, 1)
    last = (nxt - dt.timedelta(days=1)).day
    return dt.date(y, m, min(d.day, last))


def filing_deadline(period_end: dt.date) -> dt.date:
    """CT600 filing deadline: 12 months after the end of the accounting period."""
    return add_months(period_end, 12)


def amendment_deadline(period_end: dt.date) -> dt.date:
    """An amendment must normally reach HMRC within 12 months of the filing deadline (not of the submission)."""
    return add_months(period_end, 24)


def period_days(start: dt.date, end: dt.date) -> int:
    return (end - start).days + 1


# ----------------------------------------------------------------------------- marginal relief

def limits(start: dt.date, end: dt.date, associated: int):
    """(lower, upper) profit limits for the period: divided by 1 + associated companies, and reduced in
    proportion (days / 365) when the period is shorter than a year."""
    factor = min(Decimal(1), Decimal(period_days(start, end)) / Decimal(365))
    div = Decimal(1 + int(associated))
    return LOWER_LIMIT / div * factor, UPPER_LIMIT / div * factor


def marginal_relief(start: dt.date, end: dt.date, profits, augmented, associated: int) -> Decimal:
    """Marginal relief = F x (U - A) x N / A, when lower < A < upper.
    profits = profits chargeable to corporation tax (N), augmented = N + exempt distributions (A).
    Apportioning N, A and the limits between two financial years by days gives the same total, so one
    calculation over the whole period is enough. Valid for financial years from 2023."""
    N, A = D(profits), D(augmented)
    lower, upper = limits(start, end, associated)
    if N <= 0 or A <= lower or A >= upper:
        return Decimal(0)
    return pence(MARGINAL_FRACTION * (upper - A) * N / A)


def expected_first_rate(start: dt.date, end: dt.date, augmented, associated: int):
    """19 at or below the lower limit, 25 at or above the upper limit, None in between (marginal relief)."""
    lower, upper = limits(start, end, associated)
    A = D(augmented)
    if A <= lower:
        return 19
    if A >= upper:
        return 25
    return None


# ----------------------------------------------------------------------------- trading loss pool

def pool_before(periods: dict, start: dt.date) -> Decimal:
    """Trading losses available to carry forward at the start of a period.
    periods: {'YYYY-MM-DD' (period end): {'arising','carried_back','used'}}. Only periods ending before start count."""
    pool = Decimal(0)
    for end in sorted(periods):
        if dt.date.fromisoformat(end) >= start:
            continue
        p = periods[end]
        pool += D(p.get("arising")) - D(p.get("carried_back")) - D(p.get("used"))
        if pool < 0:
            raise ValueError(f"loss pool goes negative after the period ending {end} ({pool}); "
                             "check the figures recorded for that period")
    return pool


def losses_brought_forward_used(pool, trading_profit) -> Decimal:
    """Brought-forward trading losses set against this period's trading profits (box 160): the lesser of the
    pool and the profit. Deductions-allowance restriction (profits over GBP 5m) is not implemented."""
    p = D(trading_profit)
    return min(D(pool), p) if p > 0 and D(pool) > 0 else Decimal(0)
