"""Campaign lifecycle, content asset drafting, and performance metric logging."""

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from archon.finance import ledger
from archon.finance.models import Business, JournalEntry
from archon.finance.money import ZERO, q
from archon.marketing import brand, insights, metrics
from archon.marketing.errors import MarketingError, NotFound
from archon.marketing.models import (
    AssetStatus,
    Campaign,
    CampaignMetric,
    CampaignStatus,
    ContentAsset,
)


def create_campaign(
    session: Session,
    business: Business,
    *,
    name: str,
    channel: str,
    objective: str = "leads",
    budget=ZERO,
    daily_cap=ZERO,
    start_date: dt.date | None = None,
    end_date: dt.date | None = None,
    offer_id: int | None = None,
    target_segment: str = "",
    landing_url: str | None = None,
    notes: str = "",
) -> Campaign:
    ch = metrics.validate_channel(channel)
    budget_d = q(budget)
    daily_cap_d = q(daily_cap)
    if budget_d < ZERO or daily_cap_d < ZERO:
        raise MarketingError("Budget and daily_cap cannot be negative")
    if daily_cap_d > budget_d:
        raise MarketingError("Daily cap cannot exceed total campaign budget")
    start = start_date or dt.date.today()
    if end_date and end_date < start:
        raise MarketingError("end_date cannot be earlier than start_date")
    if offer_id is not None:
        offer = brand.get_offer(session, business.id, offer_id)
        if offer.valid_until and offer.valid_until < start:
            raise MarketingError(f"Offer '{offer.name}' ended on {offer.valid_until}, before the campaign starts")

    profile = brand.get_brand_profile_or_none(session, business.id)
    base_url = landing_url or (profile.website_url if profile else None)
    utm_url = (
        metrics.build_utm_url(base_url, source=ch, medium="paid" if budget_d > ZERO else "organic", campaign=name)
        if base_url
        else None
    )

    verdict = None
    if budget_d > ZERO:
        verdict = insights.plan_campaign_budget(session, business, budget_d, f"Campaign: {name}")["verdict"]

    campaign = Campaign(
        business_id=business.id,
        offer_id=offer_id,
        name=name.strip(),
        objective=objective.strip() or "leads",
        channel=ch,
        status=CampaignStatus.DRAFT.value,
        budget=budget_d,
        daily_cap=daily_cap_d,
        start_date=start,
        end_date=end_date,
        target_segment=target_segment.strip(),
        utm_url=utm_url,
        affordability_verdict=verdict,
        notes=notes.strip(),
    )
    session.add(campaign)
    session.flush()
    return campaign


def get_campaign(session: Session, business_id: int, campaign_id: int) -> Campaign:
    campaign = session.get(Campaign, campaign_id)
    if campaign is None or campaign.business_id != business_id:
        raise NotFound(f"Campaign {campaign_id} not found")
    return campaign


def list_campaigns(
    session: Session,
    business_id: int,
    *,
    status: str | None = None,
    channel: str | None = None,
) -> list[Campaign]:
    stmt = select(Campaign).where(Campaign.business_id == business_id).order_by(Campaign.id.desc())
    if status:
        stmt = stmt.where(Campaign.status == status)
    if channel:
        stmt = stmt.where(Campaign.channel == metrics.validate_channel(channel))
    return list(session.scalars(stmt))


def activate_campaign(session: Session, campaign: Campaign) -> Campaign:
    """Only called by approvals.py after owner confirmation."""
    if campaign.status not in (CampaignStatus.DRAFT.value, CampaignStatus.PAUSED.value):
        raise MarketingError(f"Campaign is {campaign.status} and cannot be launched")
    campaign.status = CampaignStatus.ACTIVE.value
    if campaign.launched_at is None:
        campaign.launched_at = dt.datetime.now(dt.timezone.utc)
    session.flush()
    return campaign


def pause_campaign(session: Session, campaign: Campaign) -> Campaign:
    if campaign.status != CampaignStatus.ACTIVE.value:
        raise MarketingError(f"Only active campaigns can be paused (currently {campaign.status})")
    campaign.status = CampaignStatus.PAUSED.value
    session.flush()
    return campaign


def complete_campaign(session: Session, campaign: Campaign) -> Campaign:
    if campaign.status not in (CampaignStatus.ACTIVE.value, CampaignStatus.PAUSED.value):
        raise MarketingError(f"Campaign is {campaign.status} and cannot be marked completed")
    campaign.status = CampaignStatus.COMPLETED.value
    session.flush()
    return campaign


def create_content_draft(
    session: Session,
    business_id: int,
    *,
    channel: str,
    body: str,
    headline: str = "",
    hashtags: list[str] | None = None,
    cta: str = "",
    language: str = "en",
    campaign_id: int | None = None,
    media_path: str | None = None,
    media_format: str = "none",
) -> ContentAsset:
    if campaign_id is not None:
        get_campaign(session, business_id, campaign_id)
    ch, clean_body, clean_tags, clean_fmt = metrics.validate_content_for_channel(
        channel, body, headline=headline, hashtags=hashtags, media_format=media_format
    )
    asset = ContentAsset(
        business_id=business_id,
        campaign_id=campaign_id,
        channel=ch,
        language=language.strip() or "en",
        headline=headline.strip(),
        body=clean_body,
        hashtags=clean_tags,
        cta=cta.strip(),
        media_path=media_path.strip() if media_path else None,
        media_format=clean_fmt,
        status=AssetStatus.DRAFT.value,
    )
    session.add(asset)
    session.flush()
    return asset


def get_content_asset(session: Session, business_id: int, asset_id: int) -> ContentAsset:
    asset = session.get(ContentAsset, asset_id)
    if asset is None or asset.business_id != business_id:
        raise NotFound(f"Content asset {asset_id} not found")
    return asset


def list_content_assets(
    session: Session,
    business_id: int,
    *,
    campaign_id: int | None = None,
    channel: str | None = None,
    status: str | None = None,
) -> list[ContentAsset]:
    stmt = select(ContentAsset).where(ContentAsset.business_id == business_id).order_by(ContentAsset.id.desc())
    if campaign_id is not None:
        stmt = stmt.where(ContentAsset.campaign_id == campaign_id)
    if channel:
        stmt = stmt.where(ContentAsset.channel == metrics.validate_channel(channel))
    if status:
        stmt = stmt.where(ContentAsset.status == status)
    return list(session.scalars(stmt))


def mark_published(session: Session, asset: ContentAsset) -> ContentAsset:
    asset.status = AssetStatus.PUBLISHED.value
    asset.published_at = dt.datetime.now(dt.timezone.utc)
    session.flush()
    return asset


def record_metrics(
    session: Session,
    business_id: int,
    campaign_id: int,
    *,
    when: dt.date | None = None,
    impressions: int = 0,
    clicks: int = 0,
    leads: int = 0,
    conversions: int = 0,
    spend=ZERO,
    revenue_attributed=ZERO,
) -> CampaignMetric:
    campaign = get_campaign(session, business_id, campaign_id)
    day = when or dt.date.today()
    metrics.compute_campaign_metrics(
        spend=spend,
        impressions=impressions,
        clicks=clicks,
        leads=leads,
        conversions=conversions,
        revenue=revenue_attributed,
    )
    row = session.scalar(
        select(CampaignMetric).where(CampaignMetric.campaign_id == campaign.id, CampaignMetric.date == day)
    )
    if row is None:
        row = CampaignMetric(business_id=business_id, date=day)
        campaign.metrics.append(row)  # keeps an already-loaded campaign.metrics in sync
    row.impressions = impressions
    row.clicks = clicks
    row.leads = leads
    row.conversions = conversions
    row.spend = q(spend)
    row.revenue_attributed = q(revenue_attributed)
    session.flush()
    _book_ad_spend(session, campaign, row)
    return row


AD_SPEND_SOURCE = "ad_spend"


def _book_ad_spend(session: Session, campaign: Campaign, row: CampaignMetric) -> None:
    """Mirror the day's ad spend into Finance's books (Marketing & Advertising, paid from bank),
    so cash, P&L and affordability see it. Spend is taken as charged; no GST credit is claimed.

    Re-recording a day replaces its figures, so the earlier entry is reversed before the new one posts.
    """
    previous = session.scalar(
        select(JournalEntry)
        .where(
            JournalEntry.business_id == row.business_id,
            JournalEntry.source_type == AD_SPEND_SOURCE,
            JournalEntry.source_id == str(row.id),
        )
        .order_by(JournalEntry.id.desc())
    )
    if previous is not None:
        reversed_already = session.scalar(
            select(JournalEntry.id).where(
                JournalEntry.source_type == "reversal", JournalEntry.source_id == str(previous.id)
            )
        )
        if reversed_already is not None:
            previous = None
    booked = sum((line.debit for line in previous.lines), ZERO) if previous else ZERO
    if booked == row.spend:
        return
    if previous is not None:
        ledger.reverse(session, previous, row.date, f"Correction: ad spend {campaign.name} {row.date}")
    if row.spend > ZERO:
        ledger.post(
            session,
            row.business_id,
            row.date,
            f"Ad spend: {campaign.name} ({campaign.channel})",
            AD_SPEND_SOURCE,
            row.id,
            [(ledger.EXPENSE_ACCOUNTS["marketing"][0], row.spend, ZERO), (ledger.BANK, ZERO, row.spend)],
        )


def campaign_performance(session: Session, business_id: int, campaign_id: int) -> dict:
    campaign = get_campaign(session, business_id, campaign_id)
    rows = campaign.metrics
    summary = metrics.compute_campaign_metrics(
        spend=sum((r.spend for r in rows), ZERO),
        impressions=sum(r.impressions for r in rows),
        clicks=sum(r.clicks for r in rows),
        leads=sum(r.leads for r in rows),
        conversions=sum(r.conversions for r in rows),
        revenue=sum((r.revenue_attributed for r in rows), ZERO),
        days_elapsed=len(rows) or None,
        budget=campaign.budget,
    )
    return {
        "campaign_id": campaign.id,
        "name": campaign.name,
        "channel": campaign.channel,
        "status": campaign.status,
        "budget": campaign.budget,
        "days_reported": len(rows),
        **vars(summary),
    }
