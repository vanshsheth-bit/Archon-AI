"""GSTR-1 / GSTR-3B summaries and monthly settlement (ITC set-off + cash payment)."""

import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from archon.finance import ledger
from archon.finance.errors import FinanceError
from archon.finance.gst import STATE_CODES
from archon.finance.models import Business, Expense, GstSettlement, Invoice, InvoiceStatus
from archon.finance.money import D, ZERO

HEADS = ("igst", "cgst", "sgst")
OUTPUT_ACCOUNTS = {"igst": ledger.OUTPUT_IGST, "cgst": ledger.OUTPUT_CGST, "sgst": ledger.OUTPUT_SGST}
INPUT_ACCOUNTS = {"igst": ledger.INPUT_IGST, "cgst": ledger.INPUT_CGST, "sgst": ledger.INPUT_SGST}
# Unregistered inter-state invoices above this go to GSTR-1 table 5 (B2CL) instead of B2CS.
B2CL_LIMIT = D("100000")
# Rule 88A order: IGST credit is exhausted first; CGST and SGST credit can never cross over.
SET_OFF_ORDER = (("igst", ("igst", "cgst", "sgst")), ("cgst", ("cgst", "igst")), ("sgst", ("sgst", "igst")))


def period_bounds(period: str) -> tuple[date, date]:
    try:
        year, month = (int(p) for p in period.split("-"))
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    except (ValueError, TypeError):
        raise FinanceError(f"Period {period!r} must look like YYYY-MM") from None


def _following_month(month_start: date, day: int) -> date:
    return (month_start + timedelta(days=32)).replace(day=day)


def _heads(**values) -> dict[str, Decimal]:
    return {h: values.get(h, ZERO) for h in HEADS}


def set_off(liability: dict[str, Decimal], credit: dict[str, Decimal]) -> dict:
    liability, credit = dict(liability), dict(credit)
    utilised = []
    for source, targets in SET_OFF_ORDER:
        for target in targets:
            amount = min(credit[source], liability[target])
            if amount > 0:
                credit[source] -= amount
                liability[target] -= amount
                utilised.append({"credit": source, "against": target, "amount": amount})
    return {"utilised": utilised, "cash_payable": liability, "credit_carried_forward": credit}


def _period_invoices(session: Session, business_id: int, start: date, end: date) -> list[Invoice]:
    return list(session.scalars(
        select(Invoice)
        .where(Invoice.business_id == business_id, Invoice.number.is_not(None),
               Invoice.issue_date >= start, Invoice.issue_date <= end)
        .options(selectinload(Invoice.lines), selectinload(Invoice.customer))
        .order_by(Invoice.number)
    ))


def gstr1(session: Session, business: Business, period: str) -> dict:
    start, end = period_bounds(period)
    invoices = _period_invoices(session, business.id, start, end)
    live = [inv for inv in invoices if inv.status != InvoiceStatus.CANCELLED]

    b2b, b2cl = [], []
    b2cs: dict[tuple, dict] = defaultdict(lambda: {"taxable_value": ZERO, **_heads()})
    hsn: dict[tuple, dict] = defaultdict(lambda: {"quantity": ZERO, "taxable_value": ZERO, **_heads()})
    for inv in live:
        rate_rows: dict[Decimal, dict] = defaultdict(lambda: {"taxable_value": ZERO, **_heads()})
        for line in inv.lines:
            for bucket in (rate_rows[line.gst_rate], hsn[(line.hsn_code, line.gst_rate)]):
                bucket["taxable_value"] += line.taxable_value
                bucket["igst"] += line.igst
                bucket["cgst"] += line.cgst
                bucket["sgst"] += line.sgst
            hsn[(line.hsn_code, line.gst_rate)]["quantity"] += line.quantity
        doc = {
            "number": inv.number,
            "date": inv.issue_date,
            "customer": inv.customer.name,
            "invoice_value": inv.grand_total,
            "place_of_supply": f"{inv.place_of_supply}-{STATE_CODES[inv.place_of_supply]}",
            "rates": [{"rate": r, **v} for r, v in sorted(rate_rows.items())],
        }
        if inv.customer.gstin:
            b2b.append({"gstin": inv.customer.gstin, **doc})
        elif inv.is_inter_state and inv.grand_total > B2CL_LIMIT:
            b2cl.append(doc)
        else:
            for rate, values in rate_rows.items():
                row = b2cs[(inv.place_of_supply, rate)]
                for key, amount in values.items():
                    row[key] += amount

    return {
        "period": period,
        "due_date": _following_month(start, 11),
        "b2b": b2b,
        "b2cl": b2cl,
        "b2cs": [{"place_of_supply": pos, "rate": rate, **v} for (pos, rate), v in sorted(b2cs.items())],
        "hsn_summary": [{"hsn": code, "rate": rate, **v} for (code, rate), v in sorted(hsn.items())],
        "documents": {
            "from": invoices[0].number if invoices else None,
            "to": invoices[-1].number if invoices else None,
            "total": len(invoices),
            "cancelled": len(invoices) - len(live),
        },
    }


def gstr3b(session: Session, business: Business, period: str) -> dict:
    start, end = period_bounds(period)
    outward = {"taxable_value": ZERO, **_heads()}
    nil_rated = ZERO
    for inv in _period_invoices(session, business.id, start, end):
        if inv.status == InvoiceStatus.CANCELLED:
            continue
        for line in inv.lines:
            if line.gst_rate == 0:
                nil_rated += line.taxable_value
                continue
            outward["taxable_value"] += line.taxable_value
            outward["igst"] += line.igst
            outward["cgst"] += line.cgst
            outward["sgst"] += line.sgst

    itc, itc_ineligible = _heads(), _heads()
    for exp in session.scalars(select(Expense).where(
        Expense.business_id == business.id, Expense.date >= start, Expense.date <= end
    )):
        target = itc if exp.itc_eligible else itc_ineligible
        target["igst"] += exp.igst
        target["cgst"] += exp.cgst
        target["sgst"] += exp.sgst

    # Set-off uses ledger balances at period end, so unused credit and unpaid tax carry forward.
    # Earlier settlements count even when paid late (dated after this period ended).
    bals = ledger.balances(session, business.id, end=end, sources_any_date=("gst_settlement",))
    liability = {h: max(bals[OUTPUT_ACCOUNTS[h]], ZERO) for h in HEADS}
    credit = {h: max(bals[INPUT_ACCOUNTS[h]], ZERO) for h in HEADS}
    settlement = set_off(liability, credit)
    settled = session.scalar(
        select(GstSettlement).where(GstSettlement.business_id == business.id, GstSettlement.period == period)
    )
    return {
        "period": period,
        "due_date": _following_month(start, 20),
        "outward_taxable_supplies": outward,
        "nil_rated_supplies": nil_rated,
        "itc_available": itc,
        "itc_ineligible": itc_ineligible,
        "liability_to_settle": liability,
        "credit_to_use": credit,
        "set_off": settlement,
        "net_cash_payable": sum(settlement["cash_payable"].values(), ZERO),
        "settled_on": settled.paid_on if settled else None,
    }


def settle(session: Session, business: Business, period: str, *, paid_on: date | None = None,
           via: str = "bank") -> GstSettlement:
    """Record that GSTR-3B for `period` was filed: ITC set off, the balance paid in cash."""
    start, end = period_bounds(period)
    paid_on = paid_on or date.today()
    if paid_on <= end:
        raise FinanceError("GST for a month can only be paid after that month ends")
    if via not in ("bank", "cash"):
        raise FinanceError("GST is paid from bank or cash")
    latest = session.scalar(
        select(GstSettlement.period).where(GstSettlement.business_id == business.id)
        .order_by(GstSettlement.period.desc()).limit(1)
    )
    if latest and latest >= period:
        raise FinanceError(f"Periods must be settled in order; {latest} is already settled")

    summary = gstr3b(session, business, period)
    result = summary["set_off"]
    lines = [(OUTPUT_ACCOUNTS[h], summary["liability_to_settle"][h], ZERO) for h in HEADS]
    used = defaultdict(lambda: ZERO)
    for row in result["utilised"]:
        used[row["credit"]] += row["amount"]
    lines += [(INPUT_ACCOUNTS[h], ZERO, used[h]) for h in HEADS]
    lines.append((ledger.BANK if via == "bank" else ledger.CASH, ZERO, summary["net_cash_payable"]))
    if not any(dr for _, dr, _ in lines):
        raise FinanceError(f"No GST liability to settle for {period}")
    entry = ledger.post(session, business.id, paid_on, f"GSTR-3B settlement for {period}", "gst_settlement",
                        period, lines)
    record = GstSettlement(
        business_id=business.id,
        period=period,
        paid_on=paid_on,
        journal_entry_id=entry.id,
        details={
            "cash_paid": {h: str(v) for h, v in result["cash_payable"].items()},
            "credit_used": {h: str(used[h]) for h in HEADS},
        },
    )
    session.add(record)
    session.flush()
    return record


def next_due_dates(today: date) -> dict:
    """Monthly filer deadlines for the return period that ended most recently."""
    this_month = today.replace(day=1)
    return {
        "period": (this_month - timedelta(days=1)).strftime("%Y-%m"),
        "gstr1": this_month.replace(day=11),
        "gstr3b": this_month.replace(day=20),
        "tds_deposit": this_month.replace(day=7),
    }
