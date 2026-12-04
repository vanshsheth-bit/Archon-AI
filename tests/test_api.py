import pytest
from fastapi.testclient import TestClient

from archon.core.config import get_settings
from main import app
from tests.conftest import make_gstin

PREFIX = "/api/v1/finance"


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def biz(client):
    r = client.post(f"{PREFIX}/businesses", json={
        "name": "Sharma Tech Solutions", "gstin": "27AAPFU0939F1ZV", "email": "accounts@sharmatech.in",
    })
    assert r.status_code == 201, r.text
    base = f"{PREFIX}/businesses/{r.json()['id']}"
    assert client.put(f"{base}/tax-rates/998314", json={"rate": "18", "description": "IT services"}).status_code == 200
    return base


@pytest.fixture
def customer_id(client, biz):
    r = client.post(f"{biz}/customers", json={"name": "Bangalore Foods LLP", "gstin": "29AAGCB7383J1Z4",
                                              "email": "finance@blrfoods.in"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def draft(client, biz, customer_id, hsn="998314"):
    return client.post(f"{biz}/invoices", json={
        "customer_id": customer_id, "issue_date": "2026-11-10",
        "lines": [{"description": "Mobile app", "hsn_code": hsn, "quantity": 1, "unit_price": "250000"}],
    })


def test_invoice_lifecycle_over_http(client, biz, customer_id):
    r = draft(client, biz, customer_id)
    assert r.status_code == 201, r.text
    inv = r.json()
    assert (inv["status"], inv["igst_total"], inv["grand_total"]) == ("draft", "45000.00", "295000.00")

    pdf = client.get(f"{biz}/invoices/{inv['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    req = client.post(f"{biz}/invoices/{inv['id']}/send", json={})
    assert req.status_code == 202
    approval = req.json()
    assert approval["status"] == "pending" and approval["token"]
    listed = client.get(f"{biz}/approvals", params={"status": "pending"}).json()
    assert [a["id"] for a in listed] == [approval["id"]] and "token" not in listed[0]

    assert client.post(f"{biz}/approvals/{approval['id']}/approve", json={"token": "nope"}).status_code == 403
    done = client.post(f"{biz}/approvals/{approval['id']}/approve", json={"token": approval["token"]}).json()
    assert done["status"] == "executed" and done["result"]["invoice_number"] == "INV/26-27/0001"
    assert len(list(get_settings().outbox_dir.glob("*.eml"))) == 1

    paid = client.post(f"{biz}/invoices/{inv['id']}/payments",
                       json={"amount": "270000", "tds_amount": "25000", "date": "2026-11-28"}).json()
    assert paid["status"] == "paid" and paid["balance_due"] == "0.00"

    pnl = client.get(f"{biz}/reports/profit-and-loss", params={"start": "2026-11-01", "end": "2026-11-30"}).json()
    assert pnl["net_profit"] == "250000.00"
    gstr3b = client.get(f"{biz}/gst/2026-11/gstr3b").json()
    assert gstr3b["net_cash_payable"] == "45000.00"
    settle = client.post(f"{biz}/gst/2026-11/settle", json={"paid_on": "2026-12-15"})
    assert settle.status_code == 201 and settle.json()["cash_paid"]["igst"] == "45000.00"
    sheet = client.get(f"{biz}/reports/balance-sheet", params={"as_of": "2026-12-31"}).json()
    assert sheet["balanced"] is True


def test_audit_math_endpoint(client, biz):
    r = client.post(f"{biz}/gst/calculate", json={"amount": "1000", "hsn_code": "998314"})
    assert r.json() == {"taxable_value": "1000.00", "rate": "18.00", "cgst": "90.00", "sgst": "90.00",
                        "igst": "0.00", "total_tax": "180.00", "total": "1180.00", "supply": "intra-state"}
    inter = client.post(f"{biz}/gst/calculate", json={"amount": "1000", "hsn_code": "998314", "place_of_supply": "29"})
    assert inter.json()["igst"] == "180.00"


def test_errors_are_explicit(client, biz, customer_id):
    r = draft(client, biz, customer_id, hsn="998311")
    assert r.status_code == 422 and r.json()["error"] == "UnknownHSNError"
    bad = client.post(f"{biz}/customers", json={"name": "Typo Co", "gstin": "29AAGCB7383J1Z5"})
    assert bad.status_code == 400 and "checksum" in bad.json()["detail"]


def test_tenants_are_isolated(client, biz, customer_id):
    inv_id = draft(client, biz, customer_id).json()["id"]
    other = client.post(f"{PREFIX}/businesses", json={"name": "Other Co", "gstin": make_gstin("07", "AAACO1111O")})
    other_base = f"{PREFIX}/businesses/{other.json()['id']}"
    assert client.get(f"{other_base}/invoices/{inv_id}").status_code == 404
    assert draft(client, other_base, customer_id).status_code == 404  # customer belongs to the first business


def test_commit_failure_is_reported_not_hidden_behind_a_success(biz, monkeypatch):
    """The transaction must commit before the response is sent, so a failed commit can't return 201."""
    from sqlalchemy.orm import Session

    def broken_commit(self):
        raise RuntimeError("disk full")

    monkeypatch.setattr(Session, "commit", broken_commit)
    r = TestClient(app, raise_server_exceptions=False).post(f"{biz}/customers", json={"name": "Lost Co"})
    assert r.status_code == 500


def test_api_key_enforced_when_configured(client, biz, monkeypatch):
    monkeypatch.setattr(get_settings(), "api_key", "s3cret")
    assert client.get(biz).status_code == 401
    assert client.get(biz, headers={"X-API-Key": "s3cret"}).status_code == 200


def test_chat_without_llm_key_is_503(client, biz, monkeypatch):
    for var in ("GROQ_API_KEY",):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(get_settings(), "llm_api_key", None)
    monkeypatch.setattr(get_settings(), "llm_api_base", None)
    from archon.finance.agent import graph
    graph._default_graph.cache_clear()
    r = client.post(f"{biz}/agent/chat", json={"message": "How is cash?"})
    assert r.status_code == 503 and "LLM_API_KEY" in r.json()["detail"]
