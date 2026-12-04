"""Business expenses and vendor bills: input GST credit (ITC), TDS deduction, payables, owner capital."""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from archon.finance import catalog, gst, ledger
from archon.finance.errors import FinanceError, NotFound
from archon.finance.models import Business, Expense, ExpensePaidVia, Vendor
from archon.finance.money import ZERO, fy_start, q
from archon.finance.tds import TdsResult, compute_tds

_PAY_ACCOUNT = {ExpensePaidVia.BANK.value: ledger.BANK, ExpensePaidVia.CASH.value: ledger.CASH,
                ExpensePaidVia.UNPAID.value: ledger.PAYABLES}


def _fy_totals(session: Session, business_id: int, vendor_id: int, section: str, when: date) -> tuple[Decimal, Decimal]:
    """(paid so far this FY, part of it not yet covered by a TDS deduction) for one vendor and section."""
    paid, covered = session.execute(
        select(func.sum(Expense.taxable_amount), func.sum(Expense.tds_base)).where(
            Expense.business_id == business_id,
            Expense.vendor_id == vendor_id,
            Expense.tds_section == section,
            Expense.date >= fy_start(when),
            Expense.date <= when,
        )
    ).one()
    paid, covered = paid or ZERO, covered or ZERO
    return paid, paid - covered


def preview_tds(session: Session, business: Business, vendor: Vendor, section: str, amount,
                when: date | None = None) -> TdsResult:
    when = when or date.today()
    paid, untaxed = _fy_totals(session, business.id, vendor.id, section, when)
    return compute_tds(
        section,
        amount,
        payee_is_individual=vendor.is_individual,
        payee_has_pan=bool(vendor.pan),
        paid_this_fy=paid,
        untaxed_this_fy=untaxed,
    )


def record_expense(
    session: Session,
    business: Business,
    *,
    category: str,
    taxable_amount,
    gst_rate=ZERO,
    vendor_id: int | None = None,
    description: str = "",
    bill_number: str = "",
    when: date | None = None,
    paid_via: str = ExpensePaidVia.BANK.value,
    tds_section: str | None = None,
    itc_eligible: bool | None = None,
) -> Expense:
    """`gst_rate` is what the vendor charged on their bill. ITC defaults to eligible only when both
    sides are GST-registered; pass itc_eligible=False for blocked credits (food, personal use...)."""
    if category not in ledger.EXPENSE_ACCOUNTS:
        raise FinanceError(f"Unknown expense category {category!r}; use one of {sorted(ledger.EXPENSE_ACCOUNTS)}")
    paid_via = ExpensePaidVia(paid_via).value
    when = when or date.today()
    taxable_amount = q(taxable_amount)
    if taxable_amount <= 0:
        raise FinanceError("Expense amount must be positive")
    vendor = catalog.get_vendor(session, business.id, vendor_id) if vendor_id else None
    if tds_section and vendor is None:
        raise FinanceError("TDS needs a vendor (for PAN and yearly totals)")

    vendor_state = (vendor.state_code if vendor else None) or business.state_code
    tax = gst.compute_tax(taxable_amount, gst_rate, inter_state=vendor_state != business.state_code)
    if itc_eligible is None:
        itc_eligible = bool(business.gstin and vendor and vendor.gstin and tax.total_tax)
    tds = preview_tds(session, business, vendor, tds_section, taxable_amount, when) if tds_section else None

    expense = Expense(
        business_id=business.id,
        vendor_id=vendor.id if vendor else None,
        date=when,
        category=category,
        description=description,
        bill_number=bill_number,
        taxable_amount=taxable_amount,
        gst_rate=tax.rate,
        cgst=tax.cgst,
        sgst=tax.sgst,
        igst=tax.igst,
        itc_eligible=itc_eligible,
        tds_section=tds_section,
        tds_base=tds.base if tds else ZERO,
        tds_amount=tds.amount if tds else ZERO,
        paid_via=paid_via,
        paid_on=None if paid_via == ExpensePaidVia.UNPAID else when,
    )
    session.add(expense)
    session.flush()

    expense_account = ledger.EXPENSE_ACCOUNTS[category][0]
    # Without ITC the GST is simply part of the cost.
    cost = taxable_amount if itc_eligible else expense.total
    ledger.post(
        session,
        business.id,
        when,
        f"Expense: {description or category}" + (f" ({vendor.name})" if vendor else ""),
        "expense",
        expense.id,
        [
            (expense_account, cost, ZERO),
            (ledger.INPUT_CGST, tax.cgst if itc_eligible else ZERO, ZERO),
            (ledger.INPUT_SGST, tax.sgst if itc_eligible else ZERO, ZERO),
            (ledger.INPUT_IGST, tax.igst if itc_eligible else ZERO, ZERO),
            (ledger.TDS_PAYABLE, ZERO, expense.tds_amount),
            (_PAY_ACCOUNT[paid_via], ZERO, expense.net_payable),
        ],
    )
    return expense


def get_expense(session: Session, business_id: int, expense_id: int) -> Expense:
    expense = session.get(Expense, expense_id)
    if expense is None or expense.business_id != business_id:
        raise NotFound(f"Expense {expense_id} not found")
    return expense


def list_expenses(session: Session, business_id: int, *, start: date | None = None, end: date | None = None,
                  unpaid_only: bool = False) -> list[Expense]:
    stmt = select(Expense).where(Expense.business_id == business_id).order_by(Expense.date.desc(), Expense.id.desc())
    if start:
        stmt = stmt.where(Expense.date >= start)
    if end:
        stmt = stmt.where(Expense.date <= end)
    if unpaid_only:
        stmt = stmt.where(Expense.paid_via == ExpensePaidVia.UNPAID.value)
    return list(session.scalars(stmt))


def pay_expense(session: Session, business: Business, expense: Expense, *, via: str = "bank",
                when: date | None = None) -> Expense:
    if expense.paid_via != ExpensePaidVia.UNPAID:
        raise FinanceError(f"Expense {expense.id} is already paid")
    via = ExpensePaidVia(via).value
    if via == ExpensePaidVia.UNPAID:
        raise FinanceError("Choose bank or cash to pay a bill")
    when = when or date.today()
    ledger.post(session, business.id, when, f"Paid bill {expense.bill_number or expense.id}", "expense_payment",
                expense.id, [(ledger.PAYABLES, expense.net_payable, ZERO), (_PAY_ACCOUNT[via], ZERO, expense.net_payable)])
    expense.paid_via, expense.paid_on = via, when
    return expense


def deposit_tds(session: Session, business: Business, *, amount, via: str = "bank", when: date | None = None,
                challan: str = "") -> None:
    """Deposit TDS withheld from vendors with the government (due by the 7th of the next month)."""
    amount = q(amount)
    outstanding = ledger.balances(session, business.id)[ledger.TDS_PAYABLE]
    if amount <= 0 or amount > outstanding:
        raise FinanceError(f"TDS deposit must be between 0 and the outstanding {outstanding}")
    ledger.post(session, business.id, when or date.today(), f"TDS deposit {challan}".strip(), "tds_deposit", challan or None,
                [(ledger.TDS_PAYABLE, amount, ZERO), (_PAY_ACCOUNT[ExpensePaidVia(via).value], ZERO, amount)])


def add_capital(session: Session, business: Business, *, amount, via: str = "bank", when: date | None = None,
                memo: str = "Owner's capital") -> None:
    """Opening balances and owner top-ups."""
    amount = q(amount)
    if amount <= 0:
        raise FinanceError("Capital amount must be positive")
    if via not in (ExpensePaidVia.BANK.value, ExpensePaidVia.CASH.value):
        raise FinanceError("Capital goes into bank or cash")
    ledger.post(session, business.id, when or date.today(), memo, "capital", None,
                [(_PAY_ACCOUNT[via], amount, ZERO), (ledger.CAPITAL, ZERO, amount)])
