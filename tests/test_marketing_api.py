import pytest
from fastapi.testclient import TestClient

from archon.core.config import get_settings
from main import app

FINANCE_PREFIX = "/api/v1/finance"
MARKETING_PREFIX = "/api/v1/marketing"


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def biz_id(client):
    r = client.post(
        f"{FINANCE_PREFIX}/businesses",
        json={"name": "Sharma Tech Solutions", "gstin": "27AAPFU0939F1ZV", "email": "accounts@sharmatech.in"},
    )
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    cap = client.post(f"{FINANCE_PREFIX}/businesses/{bid}/capital", json={"amount": "200000"})
    assert cap.status_code == 201, cap.text
    return bid


def test_marketing_campaign_and_approval_flow_over_http(client, biz_id):
    base = f"{MARKETING_PREFIX}/businesses/{biz_id}"

    assert client.get(f"{base}/brand").status_code == 422

    brand_resp = client.put(
        f"{base}/brand",
        json={
            "tagline": "Built for Indian MSMEs",
            "tone": "practical, warm",
            "target_audience": "Retail owners",
            "website_url": "https://sharmatech.in",
        },
    )
    assert brand_resp.status_code == 200
    assert brand_resp.json()["tone"] == "practical, warm"

    offer_resp = client.post(
        f"{base}/offers",
        json={"name": "Website Starter", "price": "25000", "promo_code": "START25"},
    )
    assert offer_resp.status_code == 201
    assert offer_resp.json()["price"] == "25000.00"

    camp_resp = client.post(
        f"{base}/campaigns",
        json={
            "name": "Winter Leads",
            "channel": "instagram",
            "budget": "15000",
            "start_date": "2026-11-10",
            "offer_id": offer_resp.json()["id"],
        },
    )
    assert camp_resp.status_code == 201
    camp = camp_resp.json()
    assert camp["status"] == "draft"
    assert camp["affordability_verdict"] == "affordable"

    launch_req = client.post(f"{base}/campaigns/{camp['id']}/launch")
    assert launch_req.status_code == 202
    approval = launch_req.json()
    assert approval["status"] == "pending" and approval["token"]

    listed = client.get(f"{base}/approvals", params={"status": "pending"}).json()
    assert [a["id"] for a in listed] == [approval["id"]] and "token" not in listed[0]

    assert client.post(f"{base}/approvals/{approval['id']}/approve", json={"token": "bad"}).status_code == 403
    done = client.post(f"{base}/approvals/{approval['id']}/approve", json={"token": approval["token"]})
    assert done.status_code == 200
    assert done.json()["status"] == "executed"
    assert done.json()["result"]["status"] == "active"

    # Reject PDF format on content endpoint
    bad_pdf = client.post(
        f"{base}/content",
        json={"channel": "whatsapp", "body": "Promo", "media_format": "pdf"},
    )
    assert bad_pdf.status_code == 422

    content_resp = client.post(
        f"{base}/content",
        json={
            "campaign_id": camp["id"],
            "channel": "whatsapp",
            "body": "Get Website Starter at Rs 25,000!",
            "hashtags": ["MSME", "Website"],
        },
    )
    assert content_resp.status_code == 201
    asset_id = content_resp.json()["id"]

    pub_req = client.post(f"{base}/content/{asset_id}/publish", json={})
    assert pub_req.status_code == 202
    pub_app = pub_req.json()
    pub_done = client.post(f"{base}/approvals/{pub_app['id']}/approve", json={"token": pub_app["token"]})
    assert pub_done.status_code == 200 and pub_done.json()["status"] == "executed"
    assert len(list(get_settings().marketing_outbox_dir.glob("*.json"))) == 1

    m = client.post(
        f"{base}/campaigns/{camp['id']}/metrics",
        json={
            "date": "2026-11-12",
            "impressions": 10000,
            "clicks": 500,
            "leads": 25,
            "conversions": 5,
            "spend": "5000",
            "revenue_attributed": "125000",
        },
    )
    assert m.status_code == 201
    perf = client.get(f"{base}/campaigns/{camp['id']}/performance").json()
    assert perf["roas"] == "25.00" and perf["cpl"] == "200.00"

    budget_check = client.post(f"{base}/budget-check", json={"amount": "15000", "purpose": "Ad boost"})
    assert budget_check.status_code == 200
    assert budget_check.json()["verdict"] == "affordable"
