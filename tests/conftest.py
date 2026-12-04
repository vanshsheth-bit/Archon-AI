import pytest

from archon.core import db
from archon.core.config import get_settings
from archon.finance import catalog
from archon.finance.gst import gstin_checksum


def make_gstin(state: str, pan: str) -> str:
    body = f"{state}{pan}1Z"
    return body + gstin_checksum(body)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "pdf_dir", tmp_path / "invoices")
    monkeypatch.setattr(settings, "outbox_dir", tmp_path / "outbox")
    monkeypatch.setattr(settings, "marketing_outbox_dir", tmp_path / "marketing_outbox")
    monkeypatch.setattr(settings, "email_backend", "outbox")
    monkeypatch.setattr(settings, "api_key", None)
    db.configure("sqlite://")


@pytest.fixture
def session():
    with db.session_scope() as s:
        yield s


@pytest.fixture
def business(session):
    """GST-registered business in Maharashtra (27) with two confirmed rates."""
    b = catalog.create_business(
        session,
        name="Sharma Tech Solutions",
        gstin="27AAPFU0939F1ZV",
        address="12 MG Road\nPune 411001",
        email="accounts@sharmatech.in",
        bank_details="HDFC Bank, A/c 50100123456789, IFSC HDFC0000123",
    )
    catalog.set_hsn_rate(session, b.id, "998314", 18, "IT design and development services")
    catalog.set_hsn_rate(session, b.id, "4820", 5, "Registers and notebooks")
    return b


@pytest.fixture
def local_customer(session, business):
    return catalog.create_customer(session, business.id, name="Patil Retail Pvt Ltd",
                                   gstin=make_gstin("27", "AABCP1234C"), email="ap@patilretail.in")


@pytest.fixture
def interstate_customer(session, business):
    return catalog.create_customer(session, business.id, name="Bangalore Foods LLP",
                                   gstin="29AAGCB7383J1Z4", email="finance@blrfoods.in")
