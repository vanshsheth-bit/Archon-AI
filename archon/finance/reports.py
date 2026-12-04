"""Financial statements, all derived from the ledger so they always agree with each other."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from archon.finance import ledger
from archon.finance.models import AccountType, Invoice, JournalEntry, JournalLine
from archon.finance.money import ZERO

CASH_ACCOUNTS = (ledger.CASH, ledger.BANK)

# Journal source -> cash-flow line it belongs to.
CASH_FLOW_LINES = {
    "payment": "Receipts from customers",
    "expense": "Payments for expenses",
    "ad_spend": "Payments for expenses",
    "expense_payment": "Payments to vendors",
    "gst_settlement": "GST paid",
    "tds_deposit": "TDS deposited",
    "capital": "Owner's capital",
    "reversal": "Reversals",
}


def _grouped(session: Session, business_id: int, kind: AccountType, bals: dict[str, Decimal]) -> list[dict]:
    accounts = ledger.accounts_by_code(session, business_id)
    return [
        {"code": code, "name": accounts[code].name, "amount": bals[code]}
        for code in sorted(bals)
        if accounts[code].type == kind and bals[code]
    ]


def profit_and_loss(session: Session, business_id: int, start: date, end: date) -> dict:
    bals = ledger.balances(session, business_id, start=start, end=end)
    income = _grouped(session, business_id, AccountType.INCOME, bals)
    expenses = _grouped(session, business_id, AccountType.EXPENSE, bals)
    total_income = sum((row["amount"] for row in income), ZERO)
    total_expenses = sum((row["amount"] for row in expenses), ZERO)
    return {
        "start": start,
        "end": end,
        "income": income,
        "total_income": total_income,
        "expenses": expenses,
        "total_expenses": total_expenses,
        "net_profit": total_income - total_expenses,
    }


def balance_sheet(session: Session, business_id: int, as_of: date) -> dict:
    bals = ledger.balances(session, business_id, end=as_of)
    assets = _grouped(session, business_id, AccountType.ASSET, bals)
    liabilities = _grouped(session, business_id, AccountType.LIABILITY, bals)
    equity = _grouped(session, business_id, AccountType.EQUITY, bals)
    accounts = ledger.accounts_by_code(session, business_id)
    retained = sum(
        (amt if accounts[code].type == AccountType.INCOME else -amt)
        for code, amt in bals.items()
        if accounts[code].type in (AccountType.INCOME, AccountType.EXPENSE)
    )
    equity.append({"code": "-", "name": "Retained earnings (accumulated profit)", "amount": retained})
    total_assets = sum((r["amount"] for r in assets), ZERO)
    total_liabilities = sum((r["amount"] for r in liabilities), ZERO)
    total_equity = sum((r["amount"] for r in equity), ZERO)
    return {
        "as_of": as_of,
        "assets": assets,
        "total_assets": total_assets,
        "liabilities": liabilities,
        "total_liabilities": total_liabilities,
        "equity": equity,
        "total_equity": total_equity,
        "balanced": total_assets == total_liabilities + total_equity,
    }


def trial_balance(session: Session, business_id: int, as_of: date) -> dict:
    accounts = ledger.accounts_by_code(session, business_id)
    rows, total_dr, total_cr = [], ZERO, ZERO
    for code, amount in sorted(ledger.balances(session, business_id, end=as_of).items()):
        if not amount:
            continue
        # Flip back to debit/credit columns from the natural-direction balance.
        credit_normal = accounts[code].type in ledger.CREDIT_NORMAL
        debit = amount if (amount > 0) != credit_normal else ZERO
        credit = abs(amount) if not debit else ZERO
        debit = abs(debit)
        rows.append({"code": code, "name": accounts[code].name, "debit": debit, "credit": credit})
        total_dr += debit
        total_cr += credit
    return {"as_of": as_of, "rows": rows, "total_debit": total_dr, "total_credit": total_cr}


def cash_balance(session: Session, business_id: int, as_of: date | None = None) -> Decimal:
    bals = ledger.balances(session, business_id, end=as_of)
    return sum((bals[c] for c in CASH_ACCOUNTS), ZERO)


def cash_flow(session: Session, business_id: int, start: date, end: date) -> dict:
    """Direct-method cash flow: every movement in cash/bank, grouped by what caused it."""
    opening = cash_balance(session, business_id, start - timedelta(days=1))
    entries = session.scalars(
        select(JournalEntry)
        .where(JournalEntry.business_id == business_id, JournalEntry.date >= start, JournalEntry.date <= end)
        .options(selectinload(JournalEntry.lines).selectinload(JournalLine.account))
    )
    lines: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for entry in entries:
        movement = sum(
            (line.debit - line.credit for line in entry.lines if line.account.code in CASH_ACCOUNTS), ZERO
        )
        if movement:
            lines[CASH_FLOW_LINES.get(entry.source_type, "Other")] += movement
    net = sum(lines.values(), ZERO)
    return {
        "start": start,
        "end": end,
        "opening_balance": opening,
        "inflows": {k: v for k, v in lines.items() if v > 0},
        "outflows": {k: -v for k, v in lines.items() if v < 0},
        "net_change": net,
        "closing_balance": opening + net,
    }


AGING_BUCKETS = (("current", None, 0), ("1-30", 1, 30), ("31-60", 31, 60), ("61-90", 61, 90), ("90+", 91, None))


def receivables_aging(session: Session, business_id: int, as_of: date) -> dict:
    """Unpaid invoice balances by days past due date."""
    open_invoices = session.scalars(
        select(Invoice)
        .where(
            Invoice.business_id == business_id,
            Invoice.status.in_(("issued", "partially_paid")),
            Invoice.issue_date <= as_of,
        )
        .options(selectinload(Invoice.customer))
        .order_by(Invoice.due_date)
    )
    buckets = {name: ZERO for name, _, _ in AGING_BUCKETS}
    rows = []
    for inv in open_invoices:
        overdue = (as_of - inv.due_date).days
        bucket = next(
            name for name, lo, hi in AGING_BUCKETS
            if (lo is None or overdue >= lo) and (hi is None or overdue <= hi)
        )
        buckets[bucket] += inv.balance_due
        rows.append({
            "invoice_id": inv.id,
            "number": inv.number,
            "customer": inv.customer.name,
            "due_date": inv.due_date,
            "days_overdue": max(overdue, 0),
            "balance_due": inv.balance_due,
            "bucket": bucket,
        })
    return {
        "as_of": as_of,
        "buckets": buckets,
        "total": sum(buckets.values(), ZERO),
        "overdue_total": sum((v for k, v in buckets.items() if k != "current"), ZERO),
        "invoices": rows,
    }
