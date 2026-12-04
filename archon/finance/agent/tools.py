"""Tools the finance agent calls. Each is a thin, deterministic wrapper over the service layer.

The business comes from the run config, never from model arguments, so the LLM cannot reach
another tenant's books. Approval tokens go to `config["configurable"]["approval_sink"]` for the
channel layer; the model only sees the request id and summary.
"""

from collections.abc import Callable
from datetime import date
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from archon.core.db import session_scope
from archon.finance import (
    approvals,
    catalog,
    expenses,
    gst,
    gst_returns,
    insights,
    invoices,
    ledger,
    reports,
    serialize,
)
from archon.finance.errors import FinanceError
from archon.finance.invoices import LineInput
from archon.finance.models import Business
from archon.finance.money import D, fy_start
from archon.finance.serialize import json_safe
from archon.finance.tds import SECTIONS


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise FinanceError(f"Date {value!r} must be YYYY-MM-DD") from None


def _run(config: RunnableConfig, fn: Callable[[Session, Business], object]):
    try:
        with session_scope() as session:
            business = catalog.get_business(session, config["configurable"]["business_id"])
            return json_safe(fn(session, business))
    except FinanceError as exc:
        return {"error": str(exc)}


def _request(config: RunnableConfig, fn: Callable[[Session, Business], tuple]):
    def go(session: Session, business: Business):
        action, token = fn(session, business)
        sink = config["configurable"].get("approval_sink")
        if sink is not None:
            sink.append({"id": action.id, "token": token, "action_type": action.action_type,
                         "summary": action.summary})
        return {"approval_id": action.id, "status": "awaiting_owner_confirmation", "summary": action.summary}

    return _run(config, go)


@tool
def get_finance_snapshot(config: RunnableConfig) -> dict:
    """Current financial health: cash, month/year-to-date profit, receivables, dues, runway and alerts."""
    return _run(config, lambda s, b: insights.snapshot(s, b))


@tool
def check_affordability(amount: float, purpose: str, config: RunnableConfig) -> dict:
    """Whether the business can spend `amount` rupees now without touching tax dues or its cash reserve."""
    return _run(config, lambda s, b: insights.affordability(s, b, D(amount), purpose))


@tool
def calculate_gst(amount: float, hsn_code: str, config: RunnableConfig,
                  place_of_supply_state_code: str | None = None) -> dict:
    """Exact GST on a taxable amount for an HSN/SAC code. Place of supply defaults to the business's state."""
    def go(s: Session, b: Business):
        rate = catalog.get_hsn_rate(s, b.id, hsn_code).rate
        pos = gst.validate_state_code(place_of_supply_state_code or b.state_code)
        tax = gst.compute_tax(D(amount), rate, inter_state=pos != b.state_code)
        return {"taxable_value": tax.taxable_value, "rate": tax.rate, "cgst": tax.cgst, "sgst": tax.sgst,
                "igst": tax.igst, "total_tax": tax.total_tax, "total": tax.total}
    return _run(config, go)


@tool
def list_tax_rates(config: RunnableConfig) -> list | dict:
    """GST rates the owner has confirmed, per HSN/SAC code. Only these can be invoiced."""
    return _run(config, lambda s, b: [serialize.hsn_rate(r) for r in catalog.list_hsn_rates(s, b.id)])


@tool
def propose_tax_rate(hsn_code: str, rate: float, description: str, config: RunnableConfig) -> dict:
    """Ask the owner to confirm saving a GST rate for an HSN/SAC code. Use only with a rate the owner stated."""
    return _request(config, lambda s, b: approvals.request_hsn_rate(s, b, hsn_code, D(rate), description))


@tool
def find_customers(name_query: str, config: RunnableConfig) -> list | dict:
    """Search customers by (part of) name. Use an empty string to list all."""
    return _run(config, lambda s, b: [serialize.customer(c) for c in catalog.search_customers(s, b.id, name_query)])


@tool
def add_customer(name: str, config: RunnableConfig, gstin: str | None = None, state_code: str | None = None,
                 email: str | None = None, address: str = "") -> dict:
    """Add a customer. Registered businesses need their GSTIN; otherwise give the 2-digit state code."""
    return _run(config, lambda s, b: serialize.customer(catalog.create_customer(
        s, b.id, name=name, gstin=gstin, state_code=state_code, email=email, address=address)))


class InvoiceItem(BaseModel):
    description: str
    hsn_code: str = Field(description="HSN (goods) or SAC (services) code")
    quantity: float = Field(gt=0)
    unit_price: float = Field(ge=0, description="Price per unit in rupees, before GST")
    unit: str = "NOS"
    discount: float = Field(0, ge=0, description="Rupee discount on the line")


@tool
def create_invoice_draft(customer_id: int, items: list[InvoiceItem], config: RunnableConfig,
                         due_days: int = 15, notes: str = "", issue_date: str | None = None) -> dict:
    """Create a priced draft invoice (GST computed from confirmed rates). It is not issued or sent yet."""
    lines = [LineInput(i.description, i.hsn_code, D(i.quantity), D(i.unit_price), i.unit, D(i.discount))
             for i in items]
    return _run(config, lambda s, b: serialize.invoice(invoices.create_draft(
        s, b, customer_id=customer_id, lines=lines, due_days=due_days, notes=notes,
        issue_date=_date(issue_date))))


@tool
def request_invoice_send(invoice_id: int, config: RunnableConfig, email: str | None = None) -> dict:
    """Ask the owner to confirm issuing (if draft) and emailing an invoice. Email defaults to the customer's."""
    return _request(config, lambda s, b: approvals.request_send_invoice(
        s, b, invoices.get_invoice(s, b.id, invoice_id), email))


@tool
def list_invoices(config: RunnableConfig,
                  status: Literal["draft", "issued", "partially_paid", "paid", "cancelled"] | None = None,
                  customer_name: str | None = None) -> list | dict:
    """List invoices, optionally filtered by status or customer name."""
    def go(s: Session, b: Business):
        rows = invoices.list_invoices(s, b.id, status=status)
        if customer_name:
            rows = [i for i in rows if customer_name.lower() in i.customer.name.lower()]
        return [serialize.invoice(i, with_lines=False) for i in rows[:25]]
    return _run(config, go)


@tool
def record_customer_payment(invoice_number: str, amount: float, config: RunnableConfig, tds_amount: float = 0,
                            mode: Literal["bank", "cash"] = "bank", payment_date: str | None = None,
                            reference: str = "") -> dict:
    """Record money received against an invoice. `tds_amount` is TDS the customer withheld, if any."""
    def go(s: Session, b: Business):
        inv = invoices.find_by_number(s, b.id, invoice_number)
        invoices.record_payment(s, b, inv, amount=D(amount), tds_amount=D(tds_amount), mode=mode,
                                when=_date(payment_date), reference=reference)
        return serialize.invoice(inv, with_lines=False)
    return _run(config, go)


@tool
def request_payment_reminder(invoice_number: str, config: RunnableConfig, email: str | None = None) -> dict:
    """Ask the owner to confirm emailing a payment reminder for an unpaid invoice."""
    return _request(config, lambda s, b: approvals.request_payment_reminder(
        s, b, invoices.find_by_number(s, b.id, invoice_number), email))


@tool
def find_vendors(name_query: str, config: RunnableConfig) -> list | dict:
    """Search vendors/suppliers by (part of) name. Use an empty string to list all."""
    return _run(config, lambda s, b: [serialize.vendor(v) for v in catalog.search_vendors(s, b.id, name_query)])


@tool
def add_vendor(name: str, config: RunnableConfig, gstin: str | None = None, pan: str | None = None,
               state_code: str | None = None, is_individual: bool = False) -> dict:
    """Add a vendor. PAN matters for TDS (no PAN means 20%); is_individual for individuals/HUFs."""
    return _run(config, lambda s, b: serialize.vendor(catalog.create_vendor(
        s, b.id, name=name, gstin=gstin, pan=pan, state_code=state_code, is_individual=is_individual)))


@tool
def record_expense(category: Literal[tuple(ledger.EXPENSE_ACCOUNTS)], amount_before_gst: float,  # type: ignore[valid-type]
                   config: RunnableConfig, gst_rate: float = 0, vendor_id: int | None = None,
                   description: str = "", bill_number: str = "", expense_date: str | None = None,
                   paid_via: Literal["bank", "cash", "unpaid"] = "bank",
                   tds_section: Literal[tuple(SECTIONS)] | None = None) -> dict:  # type: ignore[valid-type]
    """Record a business expense or vendor bill. `gst_rate` is the rate printed on the vendor's bill.
    Give tds_section when TDS applies (rent, contractors, professional fees, commission)."""
    return _run(config, lambda s, b: serialize.expense(expenses.record_expense(
        s, b, category=category, taxable_amount=D(amount_before_gst), gst_rate=D(gst_rate), vendor_id=vendor_id,
        description=description, bill_number=bill_number, when=_date(expense_date), paid_via=paid_via,
        tds_section=tds_section)))


@tool
def financial_report(report: Literal["profit_and_loss", "balance_sheet", "cash_flow", "receivables_aging",
                                     "trial_balance"],
                     config: RunnableConfig, start_date: str | None = None, end_date: str | None = None) -> dict:
    """Financial statements. Dates are YYYY-MM-DD; the range defaults to this financial year to date."""
    def go(s: Session, b: Business):
        end = _date(end_date) or date.today()
        start = _date(start_date) or fy_start(end)
        if report == "profit_and_loss":
            return reports.profit_and_loss(s, b.id, start, end)
        if report == "cash_flow":
            return reports.cash_flow(s, b.id, start, end)
        if report == "balance_sheet":
            return reports.balance_sheet(s, b.id, end)
        if report == "trial_balance":
            return reports.trial_balance(s, b.id, end)
        return reports.receivables_aging(s, b.id, end)
    return _run(config, go)


@tool
def gst_return_summary(period: str, form: Literal["GSTR-1", "GSTR-3B"], config: RunnableConfig) -> dict:
    """GSTR-1 (sales detail) or GSTR-3B (tax liability, ITC set-off, cash payable) for a month, period YYYY-MM."""
    return _run(config, lambda s, b: (gst_returns.gstr1 if form == "GSTR-1" else gst_returns.gstr3b)(s, b, period))


TOOLS = [
    get_finance_snapshot,
    check_affordability,
    calculate_gst,
    list_tax_rates,
    propose_tax_rate,
    find_customers,
    add_customer,
    create_invoice_draft,
    request_invoice_send,
    list_invoices,
    record_customer_payment,
    request_payment_reminder,
    find_vendors,
    add_vendor,
    record_expense,
    financial_report,
    gst_return_summary,
]
