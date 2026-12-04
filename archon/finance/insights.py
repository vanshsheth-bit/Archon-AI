"""Signals the CEO agent consumes: a finance snapshot with alerts, and spend affordability checks."""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from archon.core.config import get_settings
from archon.finance import gst_returns, ledger, reports
from archon.finance.errors import FinanceError
from archon.finance.models import Business
from archon.finance.money import ZERO, fy_start, inr, q


def _avg_monthly_expenses(session: Session, business_id: int, as_of: date, months: int = 3) -> Decimal:
    start = (as_of.replace(day=1) - timedelta(days=1)).replace(day=1)
    for _ in range(months - 1):
        start = (start - timedelta(days=1)).replace(day=1)
    end = as_of.replace(day=1) - timedelta(days=1)
    total = reports.profit_and_loss(session, business_id, start, end)["total_expenses"]
    return q(total / months)


def _obligations(session: Session, business_id: int) -> dict[str, Decimal]:
    """Cash already spoken for: net GST owed, TDS to deposit, unpaid vendor bills."""
    bals = ledger.balances(session, business_id)
    gst_out = sum((bals[a] for a in gst_returns.OUTPUT_ACCOUNTS.values()), ZERO)
    gst_in = sum((bals[a] for a in gst_returns.INPUT_ACCOUNTS.values()), ZERO)
    return {
        "gst_payable": max(gst_out - gst_in, ZERO),
        "tds_payable": bals[ledger.TDS_PAYABLE],
        "vendor_bills_payable": bals[ledger.PAYABLES],
    }


def snapshot(session: Session, business: Business, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    month_start = as_of.replace(day=1)
    mtd = reports.profit_and_loss(session, business.id, month_start, as_of)
    ytd = reports.profit_and_loss(session, business.id, fy_start(as_of), as_of)
    cash = reports.cash_balance(session, business.id, as_of)
    aging = reports.receivables_aging(session, business.id, as_of)
    obligations = _obligations(session, business.id)
    burn = _avg_monthly_expenses(session, business.id, as_of)
    runway = q(cash / burn) if burn > 0 else None
    due = gst_returns.next_due_dates(as_of)

    alerts = []
    if cash < 0:
        alerts.append({"level": "critical", "message": f"Cash and bank balance is negative (INR {inr(cash)})"})
    if runway is not None and runway < 3:
        alerts.append({"level": "warning", "message": f"Cash covers only {runway} months of average expenses"})
    if aging["overdue_total"] > 0:
        count = sum(1 for row in aging["invoices"] if row["days_overdue"] > 0)
        alerts.append({"level": "warning",
                       "message": f"{count} invoice(s) overdue, INR {inr(aging['overdue_total'])} outstanding"})
    committed = sum(obligations.values(), ZERO)
    if committed > cash:
        alerts.append({"level": "critical",
                       "message": f"Obligations INR {inr(committed)} exceed cash INR {inr(cash)}"})
    for name, deadline in (("GSTR-3B", due["gstr3b"]), ("GSTR-1", due["gstr1"]), ("TDS deposit", due["tds_deposit"])):
        if 0 <= (deadline - as_of).days <= 5:
            alerts.append({"level": "info", "message": f"{name} for {due['period']} is due on {deadline}"})

    return {
        "business": business.name,
        "as_of": as_of,
        "cash_and_bank": cash,
        "month_to_date": {k: mtd[k] for k in ("total_income", "total_expenses", "net_profit")},
        "year_to_date": {k: ytd[k] for k in ("total_income", "total_expenses", "net_profit")},
        "receivables": aging["total"],
        "overdue_receivables": aging["overdue_total"],
        "obligations": obligations,
        # Pre-summed so the LLM never has to add figures itself.
        "total_obligations": committed,
        "avg_monthly_expenses": burn,
        "runway_months": runway,
        "upcoming_deadlines": due,
        "alerts": alerts,
    }


def affordability(session: Session, business: Business, amount, purpose: str = "", as_of: date | None = None,
                  other_commitments: dict[str, Decimal] | None = None) -> dict:
    """Can the business spend `amount` now? Keeps statutory dues and an expense reserve untouched.

    `other_commitments` lets other departments add cash they have already promised (e.g. the unspent
    budget of live ad campaigns), so two requests can't each be approved against the same rupees.
    """
    as_of = as_of or date.today()
    amount = q(amount)
    if amount <= 0:
        raise FinanceError("Amount to check must be positive")
    cash = reports.cash_balance(session, business.id, as_of)
    obligations = {**_obligations(session, business.id), **(other_commitments or {})}
    committed = sum(obligations.values(), ZERO)
    reserve_months = get_settings().cash_reserve_months
    reserve = _avg_monthly_expenses(session, business.id, as_of) * reserve_months
    free_cash = cash - committed - reserve

    if amount <= free_cash:
        verdict, reason = "affordable", "Fits within free cash after dues and reserve."
    elif amount <= cash - committed:
        verdict, reason = "risky", f"Would eat into the {reserve_months}-month expense reserve."
    else:
        verdict, reason = "not_affordable", "Would leave too little cash for dues already committed."
    return {
        "purpose": purpose,
        "amount": amount,
        "verdict": verdict,
        "reason": reason,
        "cash_and_bank": cash,
        "committed_obligations": obligations,
        "total_committed": committed,
        "expense_reserve": reserve,
        "free_cash": free_cash,
        "free_cash_after_spend": free_cash - amount,
        "cash_after_spend": cash - amount,
    }
