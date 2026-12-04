"""One JSON shape for the API and the agent tools. Money is always an exact string, never a float."""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum

from archon.finance.gst import STATE_CODES
from archon.finance.models import Business, Customer, Expense, HsnRate, Invoice, PendingAction, Vendor


def json_safe(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return value


def business(b: Business) -> dict:
    return json_safe({
        "id": b.id, "name": b.name, "gstin": b.gstin, "pan": b.pan, "state_code": b.state_code,
        "state": STATE_CODES[b.state_code], "address": b.address, "email": b.email, "phone": b.phone,
        "invoice_prefix": b.invoice_prefix, "round_off_invoices": b.round_off_invoices,
        "bank_details": b.bank_details,
    })


def customer(c: Customer) -> dict:
    return {"id": c.id, "name": c.name, "gstin": c.gstin, "state_code": c.state_code,
            "address": c.address, "email": c.email, "phone": c.phone}


def vendor(v: Vendor) -> dict:
    return {"id": v.id, "name": v.name, "gstin": v.gstin, "pan": v.pan, "state_code": v.state_code,
            "is_individual": v.is_individual, "email": v.email}


def hsn_rate(r: HsnRate) -> dict:
    return json_safe({"code": r.code, "rate": r.rate, "description": r.description})


def invoice(inv: Invoice, *, with_lines: bool = True) -> dict:
    data = {
        "id": inv.id, "number": inv.number, "status": inv.status, "customer_id": inv.customer_id,
        "customer": inv.customer.name, "issue_date": inv.issue_date, "due_date": inv.due_date,
        "place_of_supply": inv.place_of_supply, "is_inter_state": inv.is_inter_state,
        "taxable_total": inv.taxable_total, "cgst_total": inv.cgst_total, "sgst_total": inv.sgst_total,
        "igst_total": inv.igst_total, "round_off": inv.round_off, "grand_total": inv.grand_total,
        "amount_paid": inv.amount_paid, "tds_deducted": inv.tds_deducted, "balance_due": inv.balance_due,
        "notes": inv.notes, "sent_at": inv.sent_at,
    }
    if with_lines:
        data["lines"] = [
            {"description": l.description, "hsn_code": l.hsn_code, "quantity": l.quantity, "unit": l.unit,
             "unit_price": l.unit_price, "discount": l.discount, "taxable_value": l.taxable_value,
             "gst_rate": l.gst_rate, "cgst": l.cgst, "sgst": l.sgst, "igst": l.igst, "total": l.total}
            for l in inv.lines
        ]
    return json_safe(data)


def expense(e: Expense) -> dict:
    return json_safe({
        "id": e.id, "date": e.date, "category": e.category, "description": e.description,
        "bill_number": e.bill_number, "vendor": e.vendor.name if e.vendor else None,
        "taxable_amount": e.taxable_amount, "gst_rate": e.gst_rate, "cgst": e.cgst, "sgst": e.sgst,
        "igst": e.igst, "total": e.total, "itc_eligible": e.itc_eligible, "tds_section": e.tds_section,
        "tds_amount": e.tds_amount, "net_payable": e.net_payable, "paid_via": e.paid_via, "paid_on": e.paid_on,
    })


def action(a: PendingAction) -> dict:
    return json_safe({
        "id": a.id, "action_type": a.action_type, "summary": a.summary, "status": a.status,
        "created_at": a.created_at, "expires_at": a.expires_at, "decided_at": a.decided_at, "result": a.result,
    })
