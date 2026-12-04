"""REST interface of the Finance & Tax department: /api/v1/finance/..."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from archon.core.db import get_session, session_scope
from archon.finance import (
    approvals,
    catalog,
    expenses,
    gst,
    gst_returns,
    insights,
    invoices,
    pdf,
    reports,
    schemas,
    serialize,
)
from archon.finance.invoices import LineInput
from archon.finance.money import fy_start
from archon.finance.models import Business
from archon.finance.serialize import json_safe

router = APIRouter(prefix="/api/v1/finance", tags=["finance"])
# Commit before the response is sent (FastAPI's default runs yield-cleanup afterwards), so a client
# never sees success for a transaction that then fails, and an immediate re-read sees the change.
DB = Depends(get_session, scope="function")
scoped = APIRouter(prefix="/businesses/{business_id}")


def current_business(business_id: int, session: Session = DB) -> Business:
    return catalog.get_business(session, business_id)


def _approval_response(action, token: str) -> dict:
    """The token is returned only here, to the channel that will ask the human; it is never stored in plaintext."""
    return {**serialize.action(action), "token": token}


# --- Business & master data ------------------------------------------------------------------

@router.post("/businesses", status_code=201)
def create_business(body: schemas.BusinessIn, session: Session = DB):
    return serialize.business(catalog.create_business(session, **body.model_dump()))


@scoped.get("")
def get_business(business: Business = Depends(current_business)):
    return serialize.business(business)


@scoped.post("/customers", status_code=201)
def create_customer(body: schemas.CustomerIn, business: Business = Depends(current_business),
                    session: Session = DB):
    return serialize.customer(catalog.create_customer(session, business.id, **body.model_dump()))


@scoped.get("/customers")
def list_customers(q: str = "", business: Business = Depends(current_business),
                   session: Session = DB):
    return [serialize.customer(c) for c in catalog.search_customers(session, business.id, q)]


@scoped.post("/vendors", status_code=201)
def create_vendor(body: schemas.VendorIn, business: Business = Depends(current_business),
                  session: Session = DB):
    return serialize.vendor(catalog.create_vendor(session, business.id, **body.model_dump()))


@scoped.get("/vendors")
def list_vendors(q: str = "", business: Business = Depends(current_business),
                 session: Session = DB):
    return [serialize.vendor(v) for v in catalog.search_vendors(session, business.id, q)]


@scoped.get("/tax-rates")
def list_tax_rates(business: Business = Depends(current_business), session: Session = DB):
    return [serialize.hsn_rate(r) for r in catalog.list_hsn_rates(session, business.id)]


@scoped.put("/tax-rates/{hsn_code}")
def set_tax_rate(hsn_code: str, body: schemas.HsnRateIn, business: Business = Depends(current_business),
                 session: Session = DB):
    """Direct owner action from the UI. The agent cannot reach this; it must go through approvals."""
    return serialize.hsn_rate(catalog.set_hsn_rate(session, business.id, hsn_code, body.rate, body.description))


@scoped.post("/gst/calculate")
def calculate_gst(body: schemas.GstCalcIn, business: Business = Depends(current_business),
                  session: Session = DB):
    """Deterministic tax for an amount: the PRD's audit-math endpoint."""
    rate = catalog.get_hsn_rate(session, business.id, body.hsn_code).rate
    pos = gst.validate_state_code(body.place_of_supply or business.state_code)
    tax = gst.compute_tax(body.amount, rate, inter_state=pos != business.state_code)
    return json_safe({"taxable_value": tax.taxable_value, "rate": tax.rate, "cgst": tax.cgst, "sgst": tax.sgst,
                      "igst": tax.igst, "total_tax": tax.total_tax, "total": tax.total,
                      "supply": "inter-state" if tax.igst else "intra-state"})


# --- Invoices ---------------------------------------------------------------------------------

@scoped.post("/invoices", status_code=201)
def create_invoice(body: schemas.InvoiceIn, business: Business = Depends(current_business),
                   session: Session = DB):
    lines = [LineInput(**line.model_dump()) for line in body.lines]
    inv = invoices.create_draft(session, business, customer_id=body.customer_id, lines=lines,
                                issue_date=body.issue_date, due_days=body.due_days,
                                place_of_supply=body.place_of_supply, notes=body.notes)
    return serialize.invoice(inv)


@scoped.get("/invoices")
def list_invoices(status: str | None = None, customer_id: int | None = None,
                  business: Business = Depends(current_business), session: Session = DB):
    rows = invoices.list_invoices(session, business.id, status=status, customer_id=customer_id)
    return [serialize.invoice(i, with_lines=False) for i in rows]


@scoped.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int, business: Business = Depends(current_business),
                session: Session = DB):
    return serialize.invoice(invoices.get_invoice(session, business.id, invoice_id))


@scoped.get("/invoices/{invoice_id}/pdf")
def invoice_pdf(invoice_id: int, business: Business = Depends(current_business),
                session: Session = DB):
    inv = invoices.get_invoice(session, business.id, invoice_id)
    return Response(pdf.render_invoice_pdf(business, inv), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{pdf.invoice_filename(inv)}"'})


@scoped.post("/invoices/{invoice_id}/issue")
def issue_invoice(invoice_id: int, business: Business = Depends(current_business),
                  session: Session = DB):
    """Owner finalises a draft from the UI without emailing it."""
    inv = invoices.get_invoice(session, business.id, invoice_id)
    return serialize.invoice(invoices.issue(session, business, inv))


@scoped.post("/invoices/{invoice_id}/cancel")
def cancel_invoice(invoice_id: int, business: Business = Depends(current_business),
                   session: Session = DB):
    inv = invoices.get_invoice(session, business.id, invoice_id)
    return serialize.invoice(invoices.cancel(session, business, inv))


@scoped.post("/invoices/{invoice_id}/send", status_code=202)
def send_invoice(invoice_id: int, body: schemas.SendIn, business: Business = Depends(current_business),
                 session: Session = DB):
    """Creates an approval request; nothing is sent until POST /approvals/{id}/approve."""
    inv = invoices.get_invoice(session, business.id, invoice_id)
    return _approval_response(*approvals.request_send_invoice(session, business, inv, body.to))


@scoped.post("/invoices/{invoice_id}/remind", status_code=202)
def remind_invoice(invoice_id: int, body: schemas.SendIn, business: Business = Depends(current_business),
                   session: Session = DB):
    inv = invoices.get_invoice(session, business.id, invoice_id)
    return _approval_response(*approvals.request_payment_reminder(session, business, inv, body.to))


@scoped.post("/invoices/{invoice_id}/payments", status_code=201)
def record_payment(invoice_id: int, body: schemas.PaymentIn, business: Business = Depends(current_business),
                   session: Session = DB):
    inv = invoices.get_invoice(session, business.id, invoice_id)
    invoices.record_payment(session, business, inv, amount=body.amount, tds_amount=body.tds_amount,
                            mode=body.mode, when=body.date, reference=body.reference)
    return serialize.invoice(inv)


# --- Expenses, TDS, capital -------------------------------------------------------------------

@scoped.post("/expenses", status_code=201)
def create_expense(body: schemas.ExpenseIn, business: Business = Depends(current_business),
                   session: Session = DB):
    data = body.model_dump()
    data["when"] = data.pop("date")
    return serialize.expense(expenses.record_expense(session, business, **data))


@scoped.get("/expenses")
def list_expenses(start: date | None = None, end: date | None = None, unpaid_only: bool = False,
                  business: Business = Depends(current_business), session: Session = DB):
    rows = expenses.list_expenses(session, business.id, start=start, end=end, unpaid_only=unpaid_only)
    return [serialize.expense(e) for e in rows]


@scoped.post("/expenses/{expense_id}/pay")
def pay_expense(expense_id: int, body: schemas.PayExpenseIn, business: Business = Depends(current_business),
                session: Session = DB):
    exp = expenses.get_expense(session, business.id, expense_id)
    return serialize.expense(expenses.pay_expense(session, business, exp, via=body.via, when=body.date))


@scoped.post("/tds/preview")
def preview_tds(body: schemas.TdsPreviewIn, business: Business = Depends(current_business),
                session: Session = DB):
    vendor = catalog.get_vendor(session, business.id, body.vendor_id)
    return json_safe(vars(expenses.preview_tds(session, business, vendor, body.section, body.amount, body.date)))


@scoped.post("/tds/deposit", status_code=201)
def deposit_tds(body: schemas.TdsDepositIn, business: Business = Depends(current_business),
                session: Session = DB):
    expenses.deposit_tds(session, business, amount=body.amount, via=body.via, when=body.date, challan=body.challan)
    return {"status": "recorded"}


@scoped.post("/capital", status_code=201)
def add_capital(body: schemas.CapitalIn, business: Business = Depends(current_business),
                session: Session = DB):
    expenses.add_capital(session, business, amount=body.amount, via=body.via, when=body.date, memo=body.memo)
    return {"status": "recorded"}


# --- Reports & GST returns --------------------------------------------------------------------

def _range(start: date | None, end: date | None) -> tuple[date, date]:
    end = end or date.today()
    return start or fy_start(end), end


@scoped.get("/reports/profit-and-loss")
def profit_and_loss(start: date | None = None, end: date | None = None,
                    business: Business = Depends(current_business), session: Session = DB):
    return json_safe(reports.profit_and_loss(session, business.id, *_range(start, end)))


@scoped.get("/reports/balance-sheet")
def balance_sheet(as_of: date | None = None, business: Business = Depends(current_business),
                  session: Session = DB):
    return json_safe(reports.balance_sheet(session, business.id, as_of or date.today()))


@scoped.get("/reports/trial-balance")
def trial_balance(as_of: date | None = None, business: Business = Depends(current_business),
                  session: Session = DB):
    return json_safe(reports.trial_balance(session, business.id, as_of or date.today()))


@scoped.get("/reports/cash-flow")
def cash_flow(start: date | None = None, end: date | None = None,
              business: Business = Depends(current_business), session: Session = DB):
    return json_safe(reports.cash_flow(session, business.id, *_range(start, end)))


@scoped.get("/reports/receivables")
def receivables(as_of: date | None = None, business: Business = Depends(current_business),
                session: Session = DB):
    return json_safe(reports.receivables_aging(session, business.id, as_of or date.today()))


@scoped.get("/gst/{period}/gstr1")
def gstr1(period: str, business: Business = Depends(current_business), session: Session = DB):
    return json_safe(gst_returns.gstr1(session, business, period))


@scoped.get("/gst/{period}/gstr3b")
def gstr3b(period: str, business: Business = Depends(current_business), session: Session = DB):
    return json_safe(gst_returns.gstr3b(session, business, period))


@scoped.post("/gst/{period}/settle", status_code=201)
def settle_gst(period: str, body: schemas.SettleIn, business: Business = Depends(current_business),
               session: Session = DB):
    record = gst_returns.settle(session, business, period, paid_on=body.paid_on, via=body.via)
    return json_safe({"period": record.period, "paid_on": record.paid_on, **record.details})


# --- CEO-facing insights ----------------------------------------------------------------------

@scoped.get("/snapshot")
def snapshot(as_of: date | None = None, business: Business = Depends(current_business),
             session: Session = DB):
    return json_safe(insights.snapshot(session, business, as_of))


@scoped.post("/affordability")
def affordability(body: schemas.AffordabilityIn, business: Business = Depends(current_business),
                  session: Session = DB):
    return json_safe(insights.affordability(session, business, body.amount, body.purpose))


# --- Human confirmation gate ------------------------------------------------------------------

@scoped.get("/approvals")
def list_approvals(status: str | None = Query(None, pattern="^(pending|executed|rejected|failed)$"),
                   business: Business = Depends(current_business), session: Session = DB):
    return [serialize.action(a) for a in approvals.list_actions(session, business.id, status)]


@scoped.post("/approvals/{action_id}/approve")
def approve(action_id: str, body: schemas.DecisionIn, business: Business = Depends(current_business),
            session: Session = DB):
    return serialize.action(approvals.approve(session, business, action_id, body.token))


@scoped.post("/approvals/{action_id}/reject")
def reject(action_id: str, body: schemas.DecisionIn, business: Business = Depends(current_business),
           session: Session = DB):
    return serialize.action(approvals.reject(session, business, action_id, body.token))


# --- Conversational agent ---------------------------------------------------------------------

@scoped.post("/agent/chat")
def chat(business_id: int, body: schemas.ChatIn):
    """Talk to the finance agent. Approval tokens come back in `pending_approvals`, outside the LLM's view.

    Holds no request-wide session: the agent's tools write in their own transactions during the LLM call.
    """
    from archon.finance.agent import graph
    from archon.finance.agent.llm import LLMNotConfigured

    with session_scope() as session:
        catalog.get_business(session, business_id)
    from litellm.exceptions import RateLimitError

    try:
        return graph.chat(business_id, body.message, body.thread_id)
    except LLMNotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(429, "The LLM provider's rate limit was hit; wait a minute and retry.") from exc


router.include_router(scoped)
