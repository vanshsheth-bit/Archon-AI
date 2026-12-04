"""Double-entry ledger. Every financial event posts one balanced journal entry; reports read only from here."""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from archon.finance.errors import FinanceError
from archon.finance.models import Account, AccountType, JournalEntry, JournalLine
from archon.finance.money import ZERO, q

CASH = "1000"
BANK = "1010"
RECEIVABLES = "1100"
INPUT_CGST = "1200"
INPUT_SGST = "1201"
INPUT_IGST = "1202"
TDS_RECEIVABLE = "1300"
PAYABLES = "2000"
OUTPUT_CGST = "2100"
OUTPUT_SGST = "2101"
OUTPUT_IGST = "2102"
TDS_PAYABLE = "2200"
CAPITAL = "3000"
SALES = "4000"
ROUND_OFF = "4900"

# Expense category (what the agent and API accept) -> ledger account.
EXPENSE_ACCOUNTS = {
    "purchases": ("5000", "Purchases / Cost of Goods"),
    "rent": ("5010", "Rent"),
    "salaries": ("5020", "Salaries & Wages"),
    "utilities": ("5030", "Electricity, Internet & Utilities"),
    "marketing": ("5040", "Marketing & Advertising"),
    "professional_fees": ("5050", "Professional & Legal Fees"),
    "contractors": ("5060", "Contractor Services"),
    "software": ("5070", "Software & Subscriptions"),
    "travel": ("5080", "Travel & Conveyance"),
    "office_supplies": ("5090", "Office Supplies"),
    "bank_charges": ("5100", "Bank Charges"),
    "commission": ("5110", "Commission & Brokerage"),
    "repairs": ("5120", "Repairs & Maintenance"),
    "miscellaneous": ("5900", "Miscellaneous Expenses"),
}

CHART_OF_ACCOUNTS = [
    (CASH, "Cash in Hand", AccountType.ASSET),
    (BANK, "Bank Account", AccountType.ASSET),
    (RECEIVABLES, "Accounts Receivable", AccountType.ASSET),
    (INPUT_CGST, "Input CGST (ITC)", AccountType.ASSET),
    (INPUT_SGST, "Input SGST/UTGST (ITC)", AccountType.ASSET),
    (INPUT_IGST, "Input IGST (ITC)", AccountType.ASSET),
    (TDS_RECEIVABLE, "TDS Receivable", AccountType.ASSET),
    (PAYABLES, "Accounts Payable", AccountType.LIABILITY),
    (OUTPUT_CGST, "Output CGST", AccountType.LIABILITY),
    (OUTPUT_SGST, "Output SGST/UTGST", AccountType.LIABILITY),
    (OUTPUT_IGST, "Output IGST", AccountType.LIABILITY),
    (TDS_PAYABLE, "TDS Payable", AccountType.LIABILITY),
    (CAPITAL, "Owner's Capital", AccountType.EQUITY),
    (SALES, "Sales Revenue", AccountType.INCOME),
    (ROUND_OFF, "Round Off", AccountType.INCOME),
    *((code, name, AccountType.EXPENSE) for code, name in EXPENSE_ACCOUNTS.values()),
]

# Accounts whose natural balance is a credit; their balances are reported credit-minus-debit.
# Stored as plain strings: a str-Enum member hashes by name, so it would never match a loaded column value.
CREDIT_NORMAL = {AccountType.LIABILITY.value, AccountType.EQUITY.value, AccountType.INCOME.value}


def seed_chart(session: Session, business_id: int) -> None:
    for code, name, kind in CHART_OF_ACCOUNTS:
        session.add(Account(business_id=business_id, code=code, name=name, type=kind.value))
    session.flush()


def post(
    session: Session,
    business_id: int,
    when: date,
    memo: str,
    source_type: str,
    source_id,
    lines: list[tuple[str, Decimal, Decimal]],
) -> JournalEntry:
    """Post (account_code, debit, credit) lines. Rejects anything unbalanced; drops zero lines."""
    lines = [(code, q(dr), q(cr)) for code, dr, cr in lines if q(dr) or q(cr)]
    if not lines:
        raise FinanceError("Journal entry has no amounts")
    if any(dr < 0 or cr < 0 or (dr and cr) for _, dr, cr in lines):
        raise FinanceError("Each journal line must be a single non-negative debit or credit")
    debits = sum((dr for _, dr, _ in lines), ZERO)
    credits = sum((cr for _, _, cr in lines), ZERO)
    if debits != credits:
        raise FinanceError(f"Unbalanced journal entry: debits {debits} != credits {credits}")

    accounts = {
        a.code: a
        for a in session.scalars(
            select(Account).where(Account.business_id == business_id, Account.code.in_({c for c, _, _ in lines}))
        )
    }
    entry = JournalEntry(
        business_id=business_id,
        date=when,
        memo=memo,
        source_type=source_type,
        source_id=str(source_id) if source_id is not None else None,
    )
    for code, dr, cr in lines:
        if code not in accounts:
            raise FinanceError(f"Account {code} does not exist for this business")
        entry.lines.append(JournalLine(account=accounts[code], debit=dr, credit=cr))
    session.add(entry)
    session.flush()
    return entry


def reverse(session: Session, entry: JournalEntry, when: date, memo: str) -> JournalEntry:
    return post(
        session,
        entry.business_id,
        when,
        memo,
        "reversal",
        entry.id,
        [(line.account.code, line.credit, line.debit) for line in entry.lines],
    )


def balances(
    session: Session,
    business_id: int,
    *,
    start: date | None = None,
    end: date | None = None,
    sources_any_date: tuple[str, ...] = (),
) -> dict[str, Decimal]:
    """Signed balance per account code within [start, end], in each account's natural direction.

    Entries whose source_type is in `sources_any_date` count regardless of `end`.
    """
    stmt = (
        select(Account.code, Account.type, func.sum(JournalLine.debit), func.sum(JournalLine.credit))
        .join(JournalLine, JournalLine.account_id == Account.id)
        .join(JournalEntry, JournalEntry.id == JournalLine.entry_id)
        .where(Account.business_id == business_id)
        .group_by(Account.code, Account.type)
    )
    if start:
        stmt = stmt.where(JournalEntry.date >= start)
    if end and sources_any_date:
        stmt = stmt.where(or_(JournalEntry.date <= end, JournalEntry.source_type.in_(sources_any_date)))
    elif end:
        stmt = stmt.where(JournalEntry.date <= end)
    result: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for code, kind, debit, credit in session.execute(stmt):
        debit, credit = debit or ZERO, credit or ZERO
        result[code] = credit - debit if kind in CREDIT_NORMAL else debit - credit
    return result


def accounts_by_code(session: Session, business_id: int) -> dict[str, Account]:
    return {a.code: a for a in session.scalars(select(Account).where(Account.business_id == business_id))}
