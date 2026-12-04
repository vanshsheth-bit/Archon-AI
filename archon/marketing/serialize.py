"""JSON serialization for Marketing API responses and agent tool outputs."""

from archon.finance.serialize import json_safe
from archon.marketing.models import (
    BrandProfile,
    Campaign,
    CampaignMetric,
    ContentAsset,
    MarketingPendingAction,
    Offer,
)


def brand_profile(p: BrandProfile) -> dict:
    return json_safe({
        "id": p.id,
        "business_id": p.business_id,
        "tagline": p.tagline,
        "tone": p.tone,
        "target_audience": p.target_audience,
        "languages": p.languages,
        "prohibited_claims": p.prohibited_claims,
        "website_url": p.website_url,
        "whatsapp_handle": p.whatsapp_handle,
        "instagram_handle": p.instagram_handle,
    })


def offer(o: Offer) -> dict:
    return json_safe({
        "id": o.id,
        "name": o.name,
        "description": o.description,
        "price": o.price,
        "discount_text": o.discount_text,
        "promo_code": o.promo_code,
        "valid_from": o.valid_from,
        "valid_until": o.valid_until,
        "is_active": o.is_active,
    })


def campaign(c: Campaign) -> dict:
    return json_safe({
        "id": c.id,
        "name": c.name,
        "objective": c.objective,
        "channel": c.channel,
        "status": c.status,
        "offer_id": c.offer_id,
        "budget": c.budget,
        "daily_cap": c.daily_cap,
        "start_date": c.start_date,
        "end_date": c.end_date,
        "target_segment": c.target_segment,
        "utm_url": c.utm_url,
        "affordability_verdict": c.affordability_verdict,
        "notes": c.notes,
        "launched_at": c.launched_at,
    })


def content_asset(a: ContentAsset) -> dict:
    return json_safe({
        "id": a.id,
        "campaign_id": a.campaign_id,
        "channel": a.channel,
        "language": a.language,
        "headline": a.headline,
        "body": a.body,
        "hashtags": a.hashtags,
        "cta": a.cta,
        "media_path": a.media_path,
        "media_format": a.media_format,
        "status": a.status,
        "published_at": a.published_at,
    })


def metric(m: CampaignMetric) -> dict:
    return json_safe({
        "id": m.id,
        "campaign_id": m.campaign_id,
        "date": m.date,
        "impressions": m.impressions,
        "clicks": m.clicks,
        "leads": m.leads,
        "conversions": m.conversions,
        "spend": m.spend,
        "revenue_attributed": m.revenue_attributed,
    })


def action(a: MarketingPendingAction) -> dict:
    return json_safe({
        "id": a.id,
        "action_type": a.action_type,
        "summary": a.summary,
        "status": a.status,
        "created_at": a.created_at,
        "expires_at": a.expires_at,
        "decided_at": a.decided_at,
        "result": a.result,
    })
