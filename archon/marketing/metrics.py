"""Deterministic marketing math, UTM builder, and channel constraint engine (no DB, no LLM)."""

from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from archon.finance.money import ZERO, D, q
from archon.marketing.errors import ChannelConstraintError, MarketingError

HUNDRED = Decimal("100")

# Channel specs: max copy chars, max hashtags, whether hashtags are supported, allowed image codecs.
CHANNEL_SPECS: dict[str, dict] = {
    "whatsapp": {
        "max_body_chars": 1024,
        "max_headline_chars": 60,
        "max_hashtags": 5,
        "allowed_media": ("none", "png", "jpg", "jpeg", "webp"),
    },
    "instagram": {
        "max_body_chars": 2200,
        "max_headline_chars": 100,
        "max_hashtags": 30,
        "allowed_media": ("none", "png", "jpg", "jpeg"),
    },
    "facebook": {
        "max_body_chars": 2000,
        "max_headline_chars": 120,
        "max_hashtags": 10,
        "allowed_media": ("none", "png", "jpg", "jpeg"),
    },
    "linkedin": {
        "max_body_chars": 3000,
        "max_headline_chars": 150,
        "max_hashtags": 10,
        "allowed_media": ("none", "png", "jpg", "jpeg"),
    },
    "google_ads": {
        "max_body_chars": 90,
        "max_headline_chars": 30,
        "max_hashtags": 0,
        "allowed_media": ("none", "png", "jpg", "jpeg"),
    },
    "email": {
        "max_body_chars": 10000,
        "max_headline_chars": 150,
        "max_hashtags": 0,
        "allowed_media": ("none", "png", "jpg", "jpeg"),
    },
}

DISALLOWED_MEDIA_FORMATS = {"pdf", "docx", "doc"}


@dataclass(frozen=True)
class MetricSummary:
    spend: Decimal
    impressions: int
    clicks: int
    leads: int
    conversions: int
    revenue: Decimal
    ctr_percent: Decimal | None
    cpc: Decimal | None
    cpl: Decimal | None
    cpa: Decimal | None
    conversion_rate_percent: Decimal | None
    roas: Decimal | None
    roi_percent: Decimal | None
    daily_burn: Decimal | None
    budget_utilization_percent: Decimal | None


def validate_channel(channel: str) -> str:
    value = channel.strip().lower()
    if value not in CHANNEL_SPECS:
        allowed = ", ".join(sorted(CHANNEL_SPECS))
        raise MarketingError(f"Unsupported channel {channel!r}. Expected one of: {allowed}")
    return value


def clean_hashtags(hashtags: list[str] | None) -> list[str]:
    if not hashtags:
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in hashtags:
        tag = raw.strip()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = f"#{tag}"
        tag = "#" + "".join(tag[1:].split())
        key = tag.lower()
        if len(tag) > 1 and key not in seen:
            seen.add(key)
            cleaned.append(tag)
    return cleaned


def validate_content_for_channel(
    channel: str,
    body: str,
    *,
    headline: str = "",
    hashtags: list[str] | None = None,
    media_format: str = "none",
) -> tuple[str, str, list[str], str]:
    """Enforce channel limits and ensure social/ad copy is never packaged as a PDF."""
    ch = validate_channel(channel)
    spec = CHANNEL_SPECS[ch]
    body_text = body.strip()
    headline_text = headline.strip()
    if not body_text:
        raise ChannelConstraintError("Content body cannot be empty")
    if len(body_text) > spec["max_body_chars"]:
        raise ChannelConstraintError(
            f"{ch} body exceeds {spec['max_body_chars']} characters (got {len(body_text)})"
        )
    if headline_text and len(headline_text) > spec["max_headline_chars"]:
        raise ChannelConstraintError(
            f"{ch} headline exceeds {spec['max_headline_chars']} characters (got {len(headline_text)})"
        )

    tags = clean_hashtags(hashtags)
    if len(tags) > spec["max_hashtags"]:
        raise ChannelConstraintError(
            f"{ch} allows at most {spec['max_hashtags']} hashtags (got {len(tags)})"
        )

    fmt = (media_format or "none").strip().lower().lstrip(".")
    if fmt in DISALLOWED_MEDIA_FORMATS:
        raise ChannelConstraintError(
            f"Media format {fmt!r} is not allowed for marketing content; use raw text and PNG/JPG assets instead of PDF"
        )
    if fmt not in spec["allowed_media"]:
        allowed = ", ".join(spec["allowed_media"])
        raise ChannelConstraintError(f"{ch} does not support media format {fmt!r} (allowed: {allowed})")

    return ch, body_text, tags, fmt


def build_utm_url(
    base_url: str,
    *,
    source: str,
    medium: str,
    campaign: str,
    content: str | None = None,
) -> str:
    """Attach deterministic UTM query parameters to a landing URL."""
    url = base_url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise MarketingError(f"Invalid landing URL {base_url!r}; must start with http:// or https://")
    def _slug(value: str) -> str:
        return "_".join(value.strip().lower().split())

    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    params["utm_source"] = _slug(source)
    params["utm_medium"] = _slug(medium)
    params["utm_campaign"] = _slug(campaign)
    if content and content.strip():
        params["utm_content"] = _slug(content)
    return urlunparse(parsed._replace(query=urlencode(params)))


def compute_campaign_metrics(
    *,
    spend,
    impressions: int,
    clicks: int,
    leads: int,
    conversions: int,
    revenue,
    days_elapsed: int | None = None,
    budget=None,
) -> MetricSummary:
    """Compute exact marketing KPIs with Decimal arithmetic."""
    spend_d = q(spend)
    revenue_d = q(revenue)
    for name, val in (("impressions", impressions), ("clicks", clicks), ("leads", leads), ("conversions", conversions)):
        if val < 0:
            raise MarketingError(f"{name} cannot be negative")
    if spend_d < ZERO or revenue_d < ZERO:
        raise MarketingError("Spend and revenue cannot be negative")
    if clicks > impressions and impressions > 0:
        raise MarketingError("Clicks cannot exceed impressions")

    ctr = q((D(clicks) / D(impressions)) * HUNDRED) if impressions > 0 else None
    cpc = q(spend_d / D(clicks)) if clicks > 0 else None
    cpl = q(spend_d / D(leads)) if leads > 0 else None
    cpa = q(spend_d / D(conversions)) if conversions > 0 else None
    conv_rate = q((D(conversions) / D(clicks)) * HUNDRED) if clicks > 0 else None
    roas = q(revenue_d / spend_d) if spend_d > ZERO else None
    roi = q(((revenue_d - spend_d) / spend_d) * HUNDRED) if spend_d > ZERO else None
    daily_burn = q(spend_d / D(days_elapsed)) if days_elapsed and days_elapsed > 0 else None

    utilization = None
    if budget is not None:
        budget_d = q(budget)
        if budget_d > ZERO:
            utilization = q((spend_d / budget_d) * HUNDRED)

    return MetricSummary(
        spend=spend_d,
        impressions=impressions,
        clicks=clicks,
        leads=leads,
        conversions=conversions,
        revenue=revenue_d,
        ctr_percent=ctr,
        cpc=cpc,
        cpl=cpl,
        cpa=cpa,
        conversion_rate_percent=conv_rate,
        roas=roas,
        roi_percent=roi,
        daily_burn=daily_burn,
        budget_utilization_percent=utilization,
    )
