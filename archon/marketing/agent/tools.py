"""Tools the marketing agent calls. Thin, deterministic wrappers over the marketing service layer.

The business comes from `config["configurable"]["business_id"]`, never from LLM arguments.
Approval tokens go to `config["configurable"]["approval_sink"]`; the model only sees approval_id and summary.
"""

from collections.abc import Callable
from datetime import date
from typing import Literal

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from sqlalchemy.orm import Session

from archon.core.db import session_scope
from archon.finance.errors import FinanceError
from archon.finance.models import Business
from archon.finance.money import D
from archon.finance.serialize import json_safe
from archon.marketing import approvals, brand, campaigns, insights, metrics, serialize
from archon.marketing.errors import MarketingError

ChannelArg = Literal["whatsapp", "instagram", "facebook", "linkedin", "google_ads", "email"]


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise MarketingError(f"Date {value!r} must be YYYY-MM-DD") from None


def _run(config: RunnableConfig, fn: Callable[[Session, Business], object]):
    try:
        with session_scope() as session:
            business = brand.get_business(session, config["configurable"]["business_id"])
            return json_safe(fn(session, business))
    except (MarketingError, FinanceError) as exc:  # Finance raises its own errors on affordability/ledger checks
        return {"error": str(exc)}


def _request(config: RunnableConfig, fn: Callable[[Session, Business], tuple]):
    def go(session: Session, business: Business):
        action, token = fn(session, business)
        sink = config["configurable"].get("approval_sink")
        if sink is not None:
            sink.append({
                "id": action.id,
                "token": token,
                "action_type": action.action_type,
                "summary": action.summary,
            })
        return {"approval_id": action.id, "status": "awaiting_owner_confirmation", "summary": action.summary}

    return _run(config, go)


@tool
def get_marketing_snapshot(config: RunnableConfig) -> dict:
    """Current marketing health: active campaigns, MTD spend, leads, ROAS, top channel, and alerts."""
    return _run(config, lambda s, b: insights.snapshot(s, b))


@tool
def check_campaign_affordability(amount: float, purpose: str, config: RunnableConfig) -> dict:
    """Check with Finance whether the business can afford `amount` rupees for a campaign right now."""
    return _run(config, lambda s, b: insights.plan_campaign_budget(s, b, D(amount), purpose))


@tool
def get_brand_and_offers(config: RunnableConfig) -> dict:
    """Read the owner-confirmed brand voice, target audience, languages, prohibited claims, and active offers."""
    def go(s: Session, b: Business):
        profile = brand.get_brand_profile_or_none(s, b.id)
        offers = [serialize.offer(o) for o in brand.list_offers(s, b.id, active_only=True)]
        return {
            "brand_profile": serialize.brand_profile(profile) if profile else None,
            "active_offers": offers,
        }
    return _run(config, go)


@tool
def propose_brand_update(
    config: RunnableConfig,
    tagline: str | None = None,
    tone: str | None = None,
    target_audience: str | None = None,
    languages: list[str] | None = None,
    prohibited_claims: str | None = None,
    website_url: str | None = None,
    whatsapp_handle: str | None = None,
    instagram_handle: str | None = None,
) -> dict:
    """Ask the owner to confirm saving or updating the brand profile."""
    return _request(
        config,
        lambda s, b: approvals.request_brand_update(
            s,
            b,
            tagline=tagline,
            tone=tone,
            target_audience=target_audience,
            languages=languages,
            prohibited_claims=prohibited_claims,
            website_url=website_url,
            whatsapp_handle=whatsapp_handle,
            instagram_handle=instagram_handle,
        ),
    )


@tool
def propose_offer(
    name: str,
    price: float,
    config: RunnableConfig,
    description: str = "",
    discount_text: str = "",
    promo_code: str | None = None,
    valid_until: str | None = None,
) -> dict:
    """Ask the owner to confirm a new product/service offer (price, discount, promo code) before it can be used."""
    return _request(
        config,
        lambda s, b: approvals.request_offer(
            s,
            b,
            name=name,
            price=D(price),
            description=description,
            discount_text=discount_text,
            promo_code=promo_code,
            valid_until=_date(valid_until),
        ),
    )


@tool
def create_campaign_draft(
    name: str,
    channel: ChannelArg,
    config: RunnableConfig,
    objective: str = "leads",
    budget: float = 0,
    daily_cap: float = 0,
    start_date: str | None = None,
    end_date: str | None = None,
    offer_id: int | None = None,
    target_segment: str = "",
    landing_url: str | None = None,
) -> dict:
    """Create a campaign draft (checks Finance affordability if budget > 0). Not launched until approved."""
    return _run(
        config,
        lambda s, b: serialize.campaign(
            campaigns.create_campaign(
                s,
                b,
                name=name,
                channel=channel,
                objective=objective,
                budget=D(budget),
                daily_cap=D(daily_cap),
                start_date=_date(start_date),
                end_date=_date(end_date),
                offer_id=offer_id,
                target_segment=target_segment,
                landing_url=landing_url,
            )
        ),
    )


@tool
def list_campaigns(
    config: RunnableConfig,
    status: Literal["draft", "active", "paused", "completed", "cancelled"] | None = None,
    channel: ChannelArg | None = None,
) -> list | dict:
    """List campaigns for this business, optionally filtered by status or channel."""
    return _run(
        config,
        lambda s, b: [serialize.campaign(c) for c in campaigns.list_campaigns(s, b.id, status=status, channel=channel)],
    )


@tool
def get_campaign_performance(campaign_id: int, config: RunnableConfig) -> dict:
    """Deterministic KPI breakdown (CTR, CPC, CPL, CPA, ROAS, ROI, budget utilization) for a campaign."""
    return _run(config, lambda s, b: campaigns.campaign_performance(s, b.id, campaign_id))


@tool
def record_campaign_metrics(
    campaign_id: int,
    config: RunnableConfig,
    impressions: int = 0,
    clicks: int = 0,
    leads: int = 0,
    conversions: int = 0,
    spend: float = 0,
    revenue_attributed: float = 0,
    metric_date: str | None = None,
) -> dict:
    """Record or update daily campaign performance metrics."""
    return _run(
        config,
        lambda s, b: serialize.metric(
            campaigns.record_metrics(
                s,
                b.id,
                campaign_id,
                when=_date(metric_date),
                impressions=impressions,
                clicks=clicks,
                leads=leads,
                conversions=conversions,
                spend=D(spend),
                revenue_attributed=D(revenue_attributed),
            )
        ),
    )


@tool
def request_campaign_launch(campaign_id: int, config: RunnableConfig) -> dict:
    """Ask the owner to confirm launching a draft or paused campaign."""
    return _request(
        config,
        lambda s, b: approvals.request_campaign_launch(s, b, campaigns.get_campaign(s, b.id, campaign_id)),
    )


@tool
def create_content_draft(
    channel: ChannelArg,
    body: str,
    config: RunnableConfig,
    headline: str = "",
    hashtags: list[str] | None = None,
    cta: str = "",
    language: str = "en",
    campaign_id: int | None = None,
    media_format: str = "none",
) -> dict:
    """Save copy-pasteable text + hashtags (never PDFs) for a channel, validating length and hashtag rules."""
    return _run(
        config,
        lambda s, b: serialize.content_asset(
            campaigns.create_content_draft(
                s,
                b.id,
                channel=channel,
                body=body,
                headline=headline,
                hashtags=hashtags,
                cta=cta,
                language=language,
                campaign_id=campaign_id,
                media_format=media_format,
            )
        ),
    )


@tool
def request_content_publish(
    asset_id: int,
    config: RunnableConfig,
    to_email: str | None = None,
) -> dict:
    """Ask the owner to confirm publishing a drafted content asset to its channel."""
    return _request(
        config,
        lambda s, b: approvals.request_content_publish(
            s, b, campaigns.get_content_asset(s, b.id, asset_id), to_email=to_email
        ),
    )


@tool
def calculate_campaign_metrics(
    spend: float,
    impressions: int,
    clicks: int,
    leads: int,
    conversions: int,
    revenue: float,
    config: RunnableConfig,
    budget: float | None = None,
) -> dict:
    """Calculate exact CTR, CPC, CPL, CPA, ROAS, ROI, and budget utilization in Python."""
    def go(_s: Session, _b: Business):
        return vars(
            metrics.compute_campaign_metrics(
                spend=D(spend),
                impressions=impressions,
                clicks=clicks,
                leads=leads,
                conversions=conversions,
                revenue=D(revenue),
                budget=D(budget) if budget is not None else None,
            )
        )
    return _run(config, go)


TOOLS = [
    get_marketing_snapshot,
    check_campaign_affordability,
    get_brand_and_offers,
    propose_brand_update,
    propose_offer,
    create_campaign_draft,
    list_campaigns,
    get_campaign_performance,
    record_campaign_metrics,
    request_campaign_launch,
    create_content_draft,
    request_content_publish,
    calculate_campaign_metrics,
]
