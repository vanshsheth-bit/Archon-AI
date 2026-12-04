"""Sales invoices: draft -> issued (numbered, posted to ledger) -> paid, or cancelled by reversal."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from archon.finance import catalog, gst, ledger
from archon.finance.errors import FinanceError, NotFound
from archon.finance.models import (
    Business,
    Invoice,
    InvoiceLine,
    InvoiceStatus,
    JournalEntry,
    Payment,
    PaymentMode,
)
from archon.finance.money import D, ZERO, fy_label, q, round_rupee

OPEN_STATUSES = (InvoiceStatus.ISSUED.value, InvoiceStatus.PARTIALLY_PAID.value)


@dataclass
class LineInput:
    description: str
    hsn_code: str
    quantity: Decimal
    unit_price: Decimal
    unit: str = "NOS"
    discount: Decimal = ZERO


def create_draft(
    session: Session,
    business: Business,
    *,
    customer_id: int,
    lines: list[LineInput],
    issue_date: date | None = None,
    due_days: int = 15,
    place_of_supply: str | None = None,
    notes: str = "",
) -> Invoice:
    """Price a draft. GST rates come only from the HSN master, so an unknown code stops here."""
    if not lines:
        raise FinanceError("An invoice needs at least one line")
    if due_days < 0:
        raise FinanceError("due_days cannot be negative")
    customer = catalog.get_customer(session, business.id, customer_id)
    issue_date = issue_date or date.today()
    # Place of supply defaults to the customer's state (B2B services/goods delivered there).
    pos = gst.validate_state_code(place_of_supply or customer.state_code or business.state_code)
    inter_state = pos != business.state_code

    invoice = Invoice(
        business_id=business.id,
        customer_id=customer.id,
        issue_date=issue_date,
        due_date=issue_date + timedelta(days=due_days),
        place_of_supply=pos,
        is_inter_state=inter_state,
        notes=notes,
    )
    for item in lines:
        quantity, unit_price, discount = D(item.quantity), q(item.unit_price), q(item.discount)
        if quantity <= 0 or unit_price < 0 or discount < 0:
            raise FinanceError(f"Line {item.description!r}: quantity must be positive and amounts non-negative")
        taxable = q(quantity * unit_price) - discount
        if taxable < 0:
            raise FinanceError(f"Line {item.description!r}: discount exceeds line value")
        # An unregistered business issues a bill of supply and cannot charge GST.
        rate = catalog.get_hsn_rate(session, business.id, item.hsn_code).rate if business.gstin else ZERO
        tax = gst.compute_tax(taxable, rate, inter_state)
        invoice.lines.append(
            InvoiceLine(
                description=item.description.strip(),
                hsn_code=gst.validate_hsn(item.hsn_code),
                quantity=quantity,
                unit=item.unit,
                unit_price=unit_price,
                discount=discount,
                taxable_value=tax.taxable_value,
                gst_rate=tax.rate,
                cgst=tax.cgst,
                sgst=tax.sgst,
                igst=tax.igst,
            )
        )
    _total(invoice, business.round_off_invoices)
    session.add(invoice)
    session.flush()
    return invoice


def _total(invoice: Invoice, round_off: bool) -> None:
    invoice.taxable_total = sum((line.taxable_value for line in invoice.lines), ZERO)
    invoice.cgst_total = sum((line.cgst for line in invoice.lines), ZERO)
    invoice.sgst_total = sum((line.sgst for line in invoice.lines), ZERO)
    invoice.igst_total = sum((line.igst for line in invoice.lines), ZERO)
    exact = invoice.taxable_total + invoice.cgst_total + invoice.sgst_total + invoice.igst_total
    invoice.grand_total = round_rupee(exact) if round_off else exact
    invoice.round_off = invoice.grand_total - exact


def get_invoice(session: Session, business_id: int, invoice_id: int) -> Invoice:
    invoice = session.get(Invoice, invoice_id)
    if invoice is None or invoice.business_id != business_id:
        raise NotFound(f"Invoice {invoice_id} not found")
    return invoice


def find_by_number(session: Session, business_id: int, number: str) -> Invoice:
    invoice = session.scalar(select(Invoice).where(Invoice.business_id == business_id, Invoice.number == number))
    if invoice is None:
        raise NotFound(f"Invoice {number} not found")
    return invoice


def list_invoices(session: Session, business_id: int, *, status: str | None = None,
                  customer_id: int | None = None) -> list[Invoice]:
    stmt = select(Invoice).where(Invoice.business_id == business_id).order_by(Invoice.issue_date.desc(), Invoice.id.desc())
    if status:
        stmt = stmt.where(Invoice.status == status)
    if customer_id:
        stmt = stmt.where(Invoice.customer_id == customer_id)
    return list(session.scalars(stmt))


def _next_number(session: Session, business: Business, when: date) -> str:
    """Consecutive per financial year, e.g. INV/26-27/0007 (GST: unique per FY, max 16 chars)."""
    prefix = f"{business.invoice_prefix}/{fy_label(when)}/"
    numbers = session.scalars(
        select(Invoice.number).where(Invoice.business_id == business.id, Invoice.number.like(f"{prefix}%"))
    )
    last = max((int(n.rsplit("/", 1)[1]) for n in numbers), default=0)
    return f"{prefix}{last + 1:04d}"


def issue(session: Session, business: Business, invoice: Invoice) -> Invoice:
    """Assign the legal invoice number and post: Dr Receivables / Cr Sales, Output GST, Round off."""
    if invoice.status != InvoiceStatus.DRAFT:
        raise FinanceError(f"Invoice {invoice.number or invoice.id} is {invoice.status}, not a draft")
    invoice.number = _next_number(session, business, invoice.issue_date)
    invoice.status = InvoiceStatus.ISSUED.value
    round_off = invoice.round_off
    ledger.post(
        session,
        business.id,
        invoice.issue_date,
        f"Sales invoice {invoice.number} to {invoice.customer.name}",
        "invoice",
        invoice.id,
        [
            (ledger.RECEIVABLES, invoice.grand_total, ZERO),
            (ledger.SALES, ZERO, invoice.taxable_total),
            (ledger.OUTPUT_CGST, ZERO, invoice.cgst_total),
            (ledger.OUTPUT_SGST, ZERO, invoice.sgst_total),
            (ledger.OUTPUT_IGST, ZERO, invoice.igst_total),
            (ledger.ROUND_OFF, max(-round_off, ZERO), max(round_off, ZERO)),
        ],
    )
    return invoice


def cancel(session: Session, business: Business, invoice: Invoice, when: date | None = None) -> Invoice:
    """Drafts are simply voided. Issued invoices keep their number (GST series) and get a reversing entry."""
    if invoice.status == InvoiceStatus.CANCELLED:
        raise FinanceError("Invoice is already cancelled")
    if invoice.amount_paid or invoice.tds_deducted:
        raise FinanceError("Invoice has payments recorded; issue a credit note instead of cancelling")
    if invoice.status != InvoiceStatus.DRAFT:
        entry = session.scalar(
            select(JournalEntry).where(
                JournalEntry.business_id == business.id,
                JournalEntry.source_type == "invoice",
                JournalEntry.source_id == str(invoice.id),
            )
        )
        ledger.reverse(session, entry, when or date.today(), f"Cancellation of invoice {invoice.number}")
    invoice.status = InvoiceStatus.CANCELLED.value
    return invoice


def record_payment(
    session: Session,
    business: Business,
    invoice: Invoice,
    *,
    amount,
    tds_amount=ZERO,
    mode: str = PaymentMode.BANK.value,
    when: date | None = None,
    reference: str = "",
) -> Payment:
    """Customer paid `amount` and withheld `tds_amount` (claimable against our income tax)."""
    if invoice.status not in OPEN_STATUSES:
        raise FinanceError(f"Invoice {invoice.number or invoice.id} is {invoice.status}; it cannot take payments")
    amount, tds_amount = q(amount), q(tds_amount)
    mode = PaymentMode(mode).value
    if amount < 0 or tds_amount < 0 or amount + tds_amount == 0:
        raise FinanceError("Payment amount must be positive")
    if amount + tds_amount > invoice.balance_due:
        raise FinanceError(
            f"Payment {amount + tds_amount} exceeds balance due {invoice.balance_due} on {invoice.number}"
        )
    when = when or date.today()
    if when < invoice.issue_date:
        raise FinanceError("Payment date is before the invoice date")

    payment = Payment(business_id=business.id, invoice_id=invoice.id, date=when, amount=amount,
                      tds_amount=tds_amount, mode=mode, reference=reference)
    session.add(payment)
    session.flush()
    ledger.post(
        session,
        business.id,
        when,
        f"Payment for {invoice.number} from {invoice.customer.name}",
        "payment",
        payment.id,
        [
            (ledger.BANK if mode == PaymentMode.BANK else ledger.CASH, amount, ZERO),
            (ledger.TDS_RECEIVABLE, tds_amount, ZERO),
            (ledger.RECEIVABLES, ZERO, amount + tds_amount),
        ],
    )
    invoice.amount_paid += amount
    invoice.tds_deducted += tds_amount
    invoice.status = (InvoiceStatus.PAID if invoice.balance_due == 0 else InvoiceStatus.PARTIALLY_PAID).value
    return payment


def mark_sent(invoice: Invoice) -> None:
    invoice.sent_at = datetime.now(timezone.utc)
