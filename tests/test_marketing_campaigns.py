from datetime import date
from decimal import Decimal

import pytest

from archon.core.config import get_settings
from archon.finance import catalog, expenses, reports
from archon.marketing import approvals, brand, campaigns, insights
from archon.marketing.errors import BrandProfileMissingError, MarketingError, NotFound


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


def _launch(session, business, camp):
    action, token = approvals.request_campaign_launch(session, business, camp)
    return approvals.approve(session, business, action.id, token)


def test_unaffordable_campaign_cannot_launch(session, business):
    expenses.add_capital(session, business, amount="300000")
    camp = campaigns.create_campaign(session, business, name="Huge", channel="google_ads", budget="900000")
    assert camp.affordability_verdict == "not_affordable"
    with pytest.raises(MarketingError, match="not affordable"):
        approvals.request_campaign_launch(session, business, camp)
    assert camp.status == "draft"


def test_launch_is_rechecked_at_approval_time(session, business):
    expenses.add_capital(session, business, amount="300000")
    first = campaigns.create_campaign(session, business, name="A", channel="instagram", budget="200000")
    second = campaigns.create_campaign(session, business, name="B", channel="facebook", budget="200000")
    pending = approvals.request_campaign_launch(session, business, second)  # fine while A is a draft
    assert _launch(session, business, first).status == "executed"

    result = approvals.approve(session, business, pending[0].id, pending[1])
    assert result.status == "failed" and "not affordable" in result.result["error"]
    assert second.status == "draft"


def test_live_campaign_budgets_count_as_committed_cash(session, business):
    expenses.add_capital(session, business, amount="300000")
    first = campaigns.create_campaign(session, business, name="A", channel="instagram", budget="150000")
    _launch(session, business, first)
    check = insights.plan_campaign_budget(session, business, "200000")
    assert check["committed_obligations"]["live_campaign_budgets"] == Decimal("150000.00")
    assert check["verdict"] == "not_affordable"


def test_ad_spend_reaches_the_books_and_corrections_replace_it(session, business):
    expenses.add_capital(session, business, amount="300000")
    camp = campaigns.create_campaign(session, business, name="A", channel="instagram", budget="150000")
    _launch(session, business, camp)
    day = date.today()

    campaigns.record_metrics(session, business.id, camp.id, when=day, impressions=1000, clicks=50, spend="80000")
    assert reports.cash_balance(session, business.id) == Decimal("220000.00")
    assert insights.committed_campaign_budgets(session, business.id) == Decimal("70000.00")

    campaigns.record_metrics(session, business.id, camp.id, when=day, impressions=1000, clicks=50, spend="60000")
    assert reports.cash_balance(session, business.id) == Decimal("240000.00")
    campaigns.record_metrics(session, business.id, camp.id, when=day, spend="0")
    campaigns.record_metrics(session, business.id, camp.id, when=day, spend="10000")
    assert reports.cash_balance(session, business.id) == Decimal("290000.00")
    pnl = reports.profit_and_loss(session, business.id, day.replace(day=1), day)
    assert pnl["total_expenses"] == Decimal("10000.00")


def test_expired_offers_are_not_offered_or_attachable(session, business):
    old = brand.create_offer(session, business.id, name="Old Diwali", price="999", valid_until=date(2025, 11, 1))
    brand.create_offer(session, business.id, name="Evergreen", price="499")
    assert [o.name for o in brand.list_offers(session, business.id, active_only=True)] == ["Evergreen"]
    with pytest.raises(MarketingError, match="ended"):
        campaigns.create_campaign(session, business, name="Late", channel="whatsapp", offer_id=old.id)


def test_new_offers_need_owner_confirmation(session, business):
    action, token = approvals.request_offer(
        session, business, name="Annual Care", price=Decimal("12000"), valid_until=date(2027, 3, 31)
    )
    assert brand.list_offers(session, business.id) == []
    assert approvals.approve(session, business, action.id, token).status == "executed"
    [offer] = brand.list_offers(session, business.id, active_only=True)
    assert (offer.price, offer.valid_until) == (Decimal("12000.00"), date(2027, 3, 31))


def test_tenant_isolation_between_businesses(session, business):
    other = catalog.create_business(session, name="Other Biz", state_code="29")
    camp = campaigns.create_campaign(
        session, business, name="Private Campaign", channel="whatsapp", start_date=date(2026, 11, 1)
    )
    with pytest.raises(NotFound):
        campaigns.get_campaign(session, other.id, camp.id)
