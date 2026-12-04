from decimal import Decimal

import pytest

from archon.marketing.errors import ChannelConstraintError, MarketingError
from archon.marketing.metrics import (
    build_utm_url,
    clean_hashtags,
    compute_campaign_metrics,
    validate_content_for_channel,
)


def test_compute_campaign_metrics_exact_decimal():
    summary = compute_campaign_metrics(
        spend=Decimal("25000"),
        impressions=100000,
        clicks=2500,
        leads=125,
        conversions=25,
        revenue=Decimal("100000"),
        days_elapsed=10,
        budget=Decimal("50000"),
    )
    assert summary.ctr_percent == Decimal("2.50")
    assert summary.cpc == Decimal("10.00")
    assert summary.cpl == Decimal("200.00")
    assert summary.cpa == Decimal("1000.00")
    assert summary.conversion_rate_percent == Decimal("1.00")
    assert summary.roas == Decimal("4.00")
    assert summary.roi_percent == Decimal("300.00")
    assert summary.daily_burn == Decimal("2500.00")
    assert summary.budget_utilization_percent == Decimal("50.00")


def test_compute_campaign_metrics_zero_denominators():
    summary = compute_campaign_metrics(
        spend=Decimal("0"),
        impressions=0,
        clicks=0,
        leads=0,
        conversions=0,
        revenue=Decimal("0"),
    )
    assert summary.ctr_percent is None
    assert summary.cpc is None
    assert summary.roas is None
    assert summary.roi_percent is None


def test_compute_campaign_metrics_rejects_clicks_above_impressions():
    with pytest.raises(MarketingError):
        compute_campaign_metrics(
            spend=100, impressions=10, clicks=20, leads=0, conversions=0, revenue=0
        )


def test_validate_content_blocks_pdf_and_enforces_limits():
    with pytest.raises(ChannelConstraintError, match="PDF"):
        validate_content_for_channel("whatsapp", "Diwali Sale!", media_format="pdf")

    with pytest.raises(ChannelConstraintError, match="hashtags"):
        validate_content_for_channel(
            "whatsapp",
            "Diwali Sale!",
            hashtags=["#a", "#b", "#c", "#d", "#e", "#f"],
        )

    ch, body, tags, fmt = validate_content_for_channel(
        "instagram",
        " Festive offer live now! ",
        hashtags=["Diwali", "#diwali", " Pune Deals "],
        media_format="png",
    )
    assert ch == "instagram"
    assert body == "Festive offer live now!"
    assert tags == ["#Diwali", "#PuneDeals"]
    assert fmt == "png"


def test_clean_hashtags_and_utm_builder():
    assert clean_hashtags(["sale", "#Sale", "  diwali offer  "]) == ["#sale", "#diwalioffer"]
    url = build_utm_url(
        "https://sharmatech.in/store?ref=home",
        source="whatsapp",
        medium="organic",
        campaign="Diwali Dhamaka",
        content="Hero Banner",
    )
    assert "ref=home" in url
    assert "utm_source=whatsapp" in url
    assert "utm_campaign=diwali_dhamaka" in url
    assert "utm_content=hero_banner" in url

    with pytest.raises(MarketingError):
        build_utm_url("sharmatech.in", source="whatsapp", medium="organic", campaign="test")
