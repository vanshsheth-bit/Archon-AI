"""TDS the business must deduct when paying vendors.

Rates and thresholds follow the Budget 2025 amendments (effective 1 April 2025) and use the
section numbers still used in practice. The Income-tax Act 2025 renumbers these provisions,
so have a CA confirm this table each financial year. It is data, not logic.
"""

from dataclasses import dataclass
from decimal import Decimal

from archon.finance.errors import FinanceError
from archon.finance.money import D, ZERO, q, round_rupee

NO_PAN_RATE = D("20")  # Section 206AA


@dataclass(frozen=True)
class TdsSection:
    code: str
    nature: str
    rate_individual: Decimal
    rate_other: Decimal
    single_threshold: Decimal | None  # deduct when one payment exceeds this
    annual_threshold: Decimal | None  # ...or when the financial-year total exceeds this


SECTIONS = {
    s.code: s
    for s in (
        TdsSection("194C", "Payments to contractors", D("1"), D("2"), D("30000"), D("100000")),
        TdsSection("194J", "Professional fees", D("10"), D("10"), None, D("50000")),
        TdsSection("194J-FTS", "Fees for technical services", D("2"), D("2"), None, D("50000")),
        TdsSection("194H", "Commission or brokerage", D("2"), D("2"), None, D("20000")),
        TdsSection("194I-LB", "Rent of land or building (monthly rent)", D("10"), D("10"), D("50000"), None),
        TdsSection("194I-PM", "Rent of plant or machinery (monthly rent)", D("2"), D("2"), D("50000"), None),
    )
}


@dataclass(frozen=True)
class TdsResult:
    section: str
    applicable: bool
    rate: Decimal
    base: Decimal
    amount: Decimal
    reason: str


def compute_tds(
    section: str,
    amount,
    *,
    payee_is_individual: bool,
    payee_has_pan: bool,
    paid_this_fy=ZERO,
    untaxed_this_fy=ZERO,
) -> TdsResult:
    """TDS on one payment. `amount` excludes GST when GST is shown separately on the bill.

    `paid_this_fy` is everything already paid to this payee under the section this FY;
    `untaxed_this_fy` is the part of it no TDS was deducted on. Once the annual threshold
    is crossed, TDS applies to that untaxed backlog as well.
    """
    spec = SECTIONS.get(section)
    if spec is None:
        raise FinanceError(f"Unknown TDS section {section!r}; known: {sorted(SECTIONS)}")
    amount, paid, backlog = q(amount), q(paid_this_fy), q(untaxed_this_fy)
    rate = spec.rate_individual if payee_is_individual else spec.rate_other
    if not payee_has_pan:
        rate = max(rate, NO_PAN_RATE)

    over_single = spec.single_threshold is not None and amount > spec.single_threshold
    over_annual = spec.annual_threshold is not None and amount + paid > spec.annual_threshold
    if over_annual:
        base, reason = amount + backlog, f"FY total {amount + paid} exceeds {spec.annual_threshold}"
    elif over_single:
        base, reason = amount, f"payment exceeds {spec.single_threshold}"
    else:
        return TdsResult(section, False, rate, ZERO, ZERO, "below threshold")
    if not payee_has_pan:
        reason += "; no PAN so 20% under section 206AA"
    return TdsResult(section, True, rate, base, round_rupee(base * rate / 100), reason)
