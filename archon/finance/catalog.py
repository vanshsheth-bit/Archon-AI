"""Businesses, customers, vendors and the owner-confirmed HSN/SAC rate master."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from archon.finance import gst, ledger
from archon.finance.errors import FinanceError, NotFound, UnknownHSNError
from archon.finance.models import Business, Customer, HsnRate, Vendor


def _clean_pan(pan: str | None) -> str | None:
    if not pan:
        return None
    pan = pan.strip().upper()
    if len(pan) != 10 or not (pan[:5].isalpha() and pan[5:9].isdigit() and pan[9].isalpha()):
        raise FinanceError(f"PAN {pan!r} is not in the AAAAA9999A format")
    return pan


def _state_from(gstin: str | None, state_code: str | None) -> str | None:
    """A GSTIN fixes the state; an explicit state code must agree with it."""
    if gstin:
        if state_code and gst.validate_state_code(state_code) != gstin[:2]:
            raise FinanceError(f"State code {state_code} does not match GSTIN state {gstin[:2]}")
        return gstin[:2]
    return gst.validate_state_code(state_code) if state_code else None


def create_business(session: Session, *, name: str, state_code: str | None = None, gstin: str | None = None,
                    pan: str | None = None, **fields) -> Business:
    gstin = gst.validate_gstin(gstin) if gstin else None
    state = _state_from(gstin, state_code)
    if state is None:
        raise FinanceError("A business needs a GSTIN or a state code")
    pan = _clean_pan(pan) or (gstin[2:12] if gstin else None)
    business = Business(name=name.strip(), gstin=gstin, pan=pan, state_code=state, **fields)
    session.add(business)
    session.flush()
    ledger.seed_chart(session, business.id)
    return business


def get_business(session: Session, business_id: int) -> Business:
    business = session.get(Business, business_id)
    if business is None:
        raise NotFound(f"Business {business_id} not found")
    return business


def create_customer(session: Session, business_id: int, *, name: str, gstin: str | None = None,
                    state_code: str | None = None, **fields) -> Customer:
    gstin = gst.validate_gstin(gstin) if gstin else None
    customer = Customer(business_id=business_id, name=name.strip(), gstin=gstin,
                        state_code=_state_from(gstin, state_code), **fields)
    session.add(customer)
    session.flush()
    return customer


def get_customer(session: Session, business_id: int, customer_id: int) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None or customer.business_id != business_id:
        raise NotFound(f"Customer {customer_id} not found")
    return customer


def search_customers(session: Session, business_id: int, query: str = "") -> list[Customer]:
    stmt = select(Customer).where(Customer.business_id == business_id).order_by(Customer.name)
    if query:
        stmt = stmt.where(func.lower(Customer.name).contains(query.strip().lower()))
    return list(session.scalars(stmt))


def create_vendor(session: Session, business_id: int, *, name: str, gstin: str | None = None,
                  pan: str | None = None, state_code: str | None = None, **fields) -> Vendor:
    gstin = gst.validate_gstin(gstin) if gstin else None
    vendor = Vendor(business_id=business_id, name=name.strip(), gstin=gstin,
                    pan=_clean_pan(pan) or (gstin[2:12] if gstin else None),
                    state_code=_state_from(gstin, state_code), **fields)
    session.add(vendor)
    session.flush()
    return vendor


def get_vendor(session: Session, business_id: int, vendor_id: int) -> Vendor:
    vendor = session.get(Vendor, vendor_id)
    if vendor is None or vendor.business_id != business_id:
        raise NotFound(f"Vendor {vendor_id} not found")
    return vendor


def search_vendors(session: Session, business_id: int, query: str = "") -> list[Vendor]:
    stmt = select(Vendor).where(Vendor.business_id == business_id).order_by(Vendor.name)
    if query:
        stmt = stmt.where(func.lower(Vendor.name).contains(query.strip().lower()))
    return list(session.scalars(stmt))


def get_hsn_rate(session: Session, business_id: int, code: str) -> HsnRate:
    code = gst.validate_hsn(code)
    row = session.scalar(select(HsnRate).where(HsnRate.business_id == business_id, HsnRate.code == code))
    if row is None:
        raise UnknownHSNError(code)
    return row


def list_hsn_rates(session: Session, business_id: int) -> list[HsnRate]:
    return list(session.scalars(select(HsnRate).where(HsnRate.business_id == business_id).order_by(HsnRate.code)))


def set_hsn_rate(session: Session, business_id: int, code: str, rate, description: str = "") -> HsnRate:
    """Must only be reached from a human action (UI call or approved agent proposal)."""
    code, rate = gst.validate_hsn(code), gst.validate_rate(rate)
    row = session.scalar(select(HsnRate).where(HsnRate.business_id == business_id, HsnRate.code == code))
    if row is None:
        row = HsnRate(business_id=business_id, code=code)
        session.add(row)
    row.rate = rate
    if description:
        row.description = description
    session.flush()
    return row
