"""Human confirmation gate.

Agents (and the API) can only *request* an external or tax-master action. The request stores a
hashed single-use token; the plaintext token goes to the channel layer (WhatsApp/UI), never into
the LLM context. Only `approve` with that token executes the action, so neither a model mistake
nor a prompt injection can send an email or change a GST rate on its own.
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from archon.core.config import get_settings
from archon.finance import catalog, dispatch, gst, invoices, pdf
from archon.finance.errors import ApprovalError, FinanceError, NotFound
from archon.finance.models import ApprovalStatus, Business, Invoice, InvoiceStatus, PendingAction
from archon.finance.money import inr


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(moment: datetime) -> datetime:
    # SQLite drops tzinfo on round-trip; values are always written in UTC.
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _create(session: Session, business: Business, action_type: str, payload: dict,
            summary: str) -> tuple[PendingAction, str]:
    token = secrets.token_urlsafe(24)
    action = PendingAction(
        business_id=business.id,
        action_type=action_type,
        payload=payload,
        summary=summary,
        token_hash=_hash(token),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=get_settings().approval_ttl_minutes),
    )
    session.add(action)
    session.flush()
    return action, token


def _invoice_email(business: Business, invoice: Invoice, *, reminder: bool) -> tuple[str, str]:
    if reminder:
        subject = f"Payment reminder: invoice {invoice.number} from {business.name}"
        body = (f"Dear {invoice.customer.name},\n\nThis is a reminder that invoice {invoice.number} dated "
                f"{invoice.issue_date:%d-%m-%Y} has a balance of INR {inr(invoice.balance_due)}, "
                f"due on {invoice.due_date:%d-%m-%Y}. The invoice is attached for reference.\n\n")
    else:
        subject = f"Invoice {invoice.number} from {business.name}"
        body = (f"Dear {invoice.customer.name},\n\nPlease find attached invoice {invoice.number} dated "
                f"{invoice.issue_date:%d-%m-%Y} for INR {inr(invoice.grand_total)}, "
                f"due on {invoice.due_date:%d-%m-%Y}.\n\n")
    if business.bank_details:
        body += f"Bank details:\n{business.bank_details}\n\n"
    return subject, body + f"Regards,\n{business.name}"


def request_send_invoice(session: Session, business: Business, invoice: Invoice,
                         to: str | None = None) -> tuple[PendingAction, str]:
    """Issue (if still a draft) and email an invoice once a human approves."""
    if invoice.status not in (InvoiceStatus.DRAFT, *invoices.OPEN_STATUSES):
        raise FinanceError(f"Invoice is {invoice.status}; nothing to send")
    to = to or invoice.customer.email
    if not to:
        raise FinanceError(f"No email address for {invoice.customer.name}; provide one")
    label = invoice.number or f"draft #{invoice.id} (number assigned on approval)"
    tax = (f"IGST {inr(invoice.igst_total)}" if invoice.is_inter_state
           else f"CGST {inr(invoice.cgst_total)} + {gst.second_tax_label(invoice.place_of_supply)} {inr(invoice.sgst_total)}")
    summary = (f"{'Issue and email' if invoice.status == InvoiceStatus.DRAFT else 'Email'} invoice {label} "
               f"to {invoice.customer.name} <{to}>: taxable INR {inr(invoice.taxable_total)} + {tax} "
               f"= total INR {inr(invoice.grand_total)}, due {invoice.due_date:%d-%m-%Y}.")
    return _create(session, business, "send_invoice", {"invoice_id": invoice.id, "to": to}, summary)


def request_payment_reminder(session: Session, business: Business, invoice: Invoice,
                             to: str | None = None) -> tuple[PendingAction, str]:
    if invoice.status not in invoices.OPEN_STATUSES:
        raise FinanceError(f"Invoice is {invoice.status}; no payment is outstanding")
    to = to or invoice.customer.email
    if not to:
        raise FinanceError(f"No email address for {invoice.customer.name}; provide one")
    summary = (f"Email a payment reminder for {invoice.number} to {invoice.customer.name} <{to}>: "
               f"INR {inr(invoice.balance_due)} outstanding, due {invoice.due_date:%d-%m-%Y}.")
    return _create(session, business, "send_payment_reminder", {"invoice_id": invoice.id, "to": to}, summary)


def request_hsn_rate(session: Session, business: Business, code: str, rate,
                     description: str = "") -> tuple[PendingAction, str]:
    code, rate = gst.validate_hsn(code), gst.validate_rate(rate)
    summary = f"Save GST rate {rate.normalize()}% for HSN/SAC {code}" + (f" ({description})" if description else "")
    return _create(session, business, "set_hsn_rate",
                   {"code": code, "rate": str(rate), "description": description}, summary)


def _exec_send_invoice(session: Session, business: Business, payload: dict, *, reminder: bool = False) -> dict:
    invoice = invoices.get_invoice(session, business.id, payload["invoice_id"])
    if invoice.status == InvoiceStatus.DRAFT and not reminder:
        invoices.issue(session, business, invoice)
    path = pdf.save_invoice_pdf(business, invoice)
    subject, body = _invoice_email(business, invoice, reminder=reminder)
    sent = dispatch.send_email(dispatch.OutgoingEmail(
        to=payload["to"], subject=subject, body=body,
        attachments=[dispatch.Attachment(pdf.invoice_filename(invoice), path.read_bytes())],
    ))
    if not reminder:
        invoices.mark_sent(invoice)
    return {"invoice_id": invoice.id, "invoice_number": invoice.number, "pdf_path": str(path), "email": sent}


def _exec_set_hsn_rate(session: Session, business: Business, payload: dict) -> dict:
    row = catalog.set_hsn_rate(session, business.id, payload["code"], payload["rate"], payload["description"])
    return {"code": row.code, "rate": str(row.rate)}


HANDLERS: dict[str, Callable[[Session, Business, dict], dict]] = {
    "send_invoice": _exec_send_invoice,
    "send_payment_reminder": lambda s, b, p: _exec_send_invoice(s, b, p, reminder=True),
    "set_hsn_rate": _exec_set_hsn_rate,
}


def get_action(session: Session, business_id: int, action_id: str) -> PendingAction:
    action = session.get(PendingAction, action_id)
    if action is None or action.business_id != business_id:
        raise NotFound(f"Approval request {action_id} not found")
    return action


def list_actions(session: Session, business_id: int, status: str | None = None) -> list[PendingAction]:
    stmt = (select(PendingAction).where(PendingAction.business_id == business_id)
            .order_by(PendingAction.created_at.desc()))
    if status:
        stmt = stmt.where(PendingAction.status == status)
    return list(session.scalars(stmt))


def _check(session: Session, action: PendingAction, token: str) -> None:
    if action.status != ApprovalStatus.PENDING:
        raise ApprovalError(f"Request is already {action.status}")
    if not hmac.compare_digest(action.token_hash, _hash(token)):
        raise ApprovalError("Invalid approval token")
    if datetime.now(timezone.utc) > _aware(action.expires_at):
        raise ApprovalError("Approval request has expired; ask the agent again")


def approve(session: Session, business: Business, action_id: str, token: str) -> PendingAction:
    """Execute the action. A failure rolls back its effects and marks the request failed (not retryable)."""
    action = get_action(session, business.id, action_id)
    _check(session, action, token)
    try:
        with session.begin_nested():
            result = HANDLERS[action.action_type](session, business, action.payload)
        action.status, action.result = ApprovalStatus.EXECUTED.value, result
    except Exception as exc:  # noqa: BLE001 - the savepoint undid any partial effects
        action.status, action.result = ApprovalStatus.FAILED.value, {"error": str(exc)}
    action.decided_at = datetime.now(timezone.utc)
    session.flush()
    return action


def reject(session: Session, business: Business, action_id: str, token: str) -> PendingAction:
    action = get_action(session, business.id, action_id)
    _check(session, action, token)
    action.status, action.decided_at = ApprovalStatus.REJECTED.value, datetime.now(timezone.utc)
    session.flush()
    return action
