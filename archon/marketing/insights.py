"""Marketing insights for the CEO agent and cross-department finance affordability checks."""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from archon.finance import insights as finance_insights
from archon.finance.models import Business
from archon.finance.money import ZERO, q
from archon.marketing import brand, metrics
from archon.marketing.models import Campaign, CampaignMetric, CampaignStatus, Offer


LIVE_STATUSES = (CampaignStatus.ACTIVE.value, CampaignStatus.PAUSED.value)


def remaining_budget(campaign: Campaign) -> Decimal:
    """Budget not yet spent. Spent rupees are already out of cash (see campaigns.record_metrics)."""
    spent = sum((r.spend for r in campaign.metrics), ZERO)
    return max(campaign.budget - spent, ZERO)


def committed_campaign_budgets(session: Session, business_id: int, exclude_campaign_id: int | None = None) -> Decimal:
    """Unspent budget of active and paused campaigns: cash Marketing has already promised away."""
    live = session.scalars(
        select(Campaign).where(Campaign.business_id == business_id, Campaign.status.in_(LIVE_STATUSES))
    )
    return sum((remaining_budget(c) for c in live if c.id != exclude_campaign_id), ZERO)


def plan_campaign_budget(
    session: Session,
    business: Business,
    amount,
    purpose: str = "Marketing campaign",
    as_of: date | None = None,
    exclude_campaign_id: int | None = None,
) -> dict:
    """Delegate spend feasibility to Finance, counting budgets already promised to live campaigns."""
    committed = committed_campaign_budgets(session, business.id, exclude_campaign_id)
    return finance_insights.affordability(
        session, business, amount, purpose, as_of, other_commitments={"live_campaign_budgets": committed}
    )


def channel_breakdown(
    session: Session,
    business_id: int,
    start: date,
    end: date,
) -> list[dict]:
    stmt = (
        select(CampaignMetric, Campaign.channel)
        .join(Campaign, CampaignMetric.campaign_id == Campaign.id)
        .where(
            CampaignMetric.business_id == business_id,
            CampaignMetric.date >= start,
            CampaignMetric.date <= end,
        )
    )
    buckets: dict[str, dict] = {}
    for row, ch in session.execute(stmt):
        b = buckets.setdefault(
            ch,
            {"spend": ZERO, "impressions": 0, "clicks": 0, "leads": 0, "conversions": 0, "revenue": ZERO},
        )
        b["spend"] += row.spend
        b["impressions"] += row.impressions
        b["clicks"] += row.clicks
        b["leads"] += row.leads
        b["conversions"] += row.conversions
        b["revenue"] += row.revenue_attributed

    result = []
    for ch, totals in sorted(buckets.items()):
        summary = metrics.compute_campaign_metrics(**totals)
        result.append({"channel": ch, **vars(summary)})
    return result


def snapshot(session: Session, business: Business, as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    month_start = as_of.replace(day=1)

    all_campaigns = list(session.scalars(select(Campaign).where(Campaign.business_id == business.id)))
    active_campaigns = [c for c in all_campaigns if c.status == CampaignStatus.ACTIVE.value]
    draft_campaigns = [c for c in all_campaigns if c.status == CampaignStatus.DRAFT.value]

    mtd_rows = list(
        session.scalars(
            select(CampaignMetric).where(
                CampaignMetric.business_id == business.id,
                CampaignMetric.date >= month_start,
                CampaignMetric.date <= as_of,
            )
        )
    )
    mtd_summary = metrics.compute_campaign_metrics(
        spend=sum((r.spend for r in mtd_rows), ZERO),
        impressions=sum(r.impressions for r in mtd_rows),
        clicks=sum(r.clicks for r in mtd_rows),
        leads=sum(r.leads for r in mtd_rows),
        conversions=sum(r.conversions for r in mtd_rows),
        revenue=sum((r.revenue_attributed for r in mtd_rows), ZERO),
        budget=sum((c.budget for c in active_campaigns), ZERO),
    )

    channels = channel_breakdown(session, business.id, month_start, as_of)
    top_channel = max(
        channels,
        key=lambda c: (c["roas"] if c["roas"] is not None else ZERO, c["leads"]),
        default=None,
    )

    alerts = []
    if brand.get_brand_profile_or_none(session, business.id) is None:
        alerts.append({"level": "info", "message": "Brand profile not set up yet (tone, audience, languages)."})

    for c in active_campaigns:
        c_spend = sum((r.spend for r in c.metrics), ZERO)
        if c.budget > ZERO and c_spend > c.budget:
            alerts.append({"level": "critical", "message": f"Campaign '{c.name}' exceeded budget ({c_spend} > {c.budget})."})
        if c.affordability_verdict == "not_affordable":
            alerts.append({"level": "warning", "message": f"Active campaign '{c.name}' was flagged not_affordable by Finance."})

    if mtd_summary.roas is not None and mtd_summary.roas < q("1.00"):
        alerts.append({"level": "warning", "message": f"Month-to-date ROAS is {mtd_summary.roas}x (below 1.00x break-even)."})

    soon = as_of + timedelta(days=5)
    offers = list(session.scalars(select(Offer).where(Offer.business_id == business.id, Offer.is_active.is_(True))))
    for offer in offers:
        if offer.valid_until and as_of <= offer.valid_until <= soon:
            alerts.append({"level": "info", "message": f"Offer '{offer.name}' expires on {offer.valid_until}."})

    return {
        "business": business.name,
        "as_of": as_of,
        "active_campaigns": len(active_campaigns),
        "draft_campaigns": len(draft_campaigns),
        "active_budget_total": sum((c.budget for c in active_campaigns), ZERO),
        "month_to_date": vars(mtd_summary),
        "channel_breakdown": channels,
        "top_channel": top_channel["channel"] if top_channel else None,
        "alerts": alerts,
    }
