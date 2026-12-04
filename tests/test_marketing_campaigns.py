from datetime import date
from decimal import Decimal

import pytest

from archon.core.config import get_settings
from archon.finance import catalog, expenses
from archon.marketing import approvals, brand, campaigns, insights
from archon.marketing.errors import BrandProfileMissingError, NotFound


def test_brand_profile_offers_and_campaign_lifecycle(session, business):
    with pytest.raises(BrandProfileMissingError):
        brand.get_brand_profile(session, business.id)

    profile = brand.upsert_brand_profile(
        session,
        business.id,
        tagline="Smart software for local retail",
        tone="friendly, crisp",
        target_audience="Pune retail store owners",
        languages=["en", "hinglish"],
        website_url="https://sharmatech.in",
    )
    assert profile.tone == "friendly, crisp"

    offer = brand.create_offer(
        session,
        business.id,
        name="POS Setup Bundle",
        price="15000",
        discount_text="10% Diwali off",
        promo_code="diwali10",
        valid_until=date(2026, 11, 20),
    )
    assert offer.promo_code == "DIWALI10"

    expenses.add_capital(session, business, amount="200000", when=date(2026, 11, 1))
    camp = campaigns.create_campaign(
        session,
        business,
        name="Diwali Retail Push",
        channel="instagram",
        budget="25000",
        daily_cap="2500",
        start_date=date(2026, 11, 5),
        offer_id=offer.id,
    )
    assert camp.status == "draft"
    assert camp.affordability_verdict == "affordable"
    assert "utm_campaign=diwali_retail_push" in camp.utm_url

    action, token = approvals.request_campaign_launch(session, business, camp)
    assert camp.status == "draft"
    approvals.approve(session, business, action.id, token)
    assert camp.status == "active"

    asset = campaigns.create_content_draft(
        session,
        business.id,
        campaign_id=camp.id,
        channel="whatsapp",
        language="hinglish",
        headline="Diwali Special",
        body="Apni dukaan ko smart banayein! POS Setup ab Rs 15,000 mein.",
        hashtags=["#PuneRetail", "#DiwaliOffer"],
        cta="Reply YES for demo",
    )
    pub_action, pub_token = approvals.request_content_publish(session, business, asset)
    approvals.approve(session, business, pub_action.id, pub_token)
    assert asset.status == "published"
    assert len(list(get_settings().marketing_outbox_dir.glob("*.json"))) == 1

    campaigns.record_metrics(
        session,
        business.id,
        camp.id,
        when=date(2026, 11, 10),
        impressions=20000,
        clicks=600,
        leads=30,
        conversions=5,
        spend="5000",
        revenue_attributed="75000",
    )
    perf = campaigns.campaign_performance(session, business.id, camp.id)
    assert perf["roas"] == Decimal("15.00")
    assert perf["ctr_percent"] == Decimal("3.00")

    snap = insights.snapshot(session, business, as_of=date(2026, 11, 16))
    assert snap["active_campaigns"] == 1
    assert snap["top_channel"] == "instagram"
    assert any("expires" in a["message"].lower() for a in snap["alerts"])


def test_tenant_isolation_between_businesses(session, business):
    other = catalog.create_business(session, name="Other Biz", state_code="29")
    camp = campaigns.create_campaign(
        session, business, name="Private Campaign", channel="whatsapp", start_date=date(2026, 11, 1)
    )
    with pytest.raises(NotFound):
        campaigns.get_campaign(session, other.id, camp.id)
