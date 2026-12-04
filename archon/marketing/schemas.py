"""Request bodies for the marketing API."""

import datetime as dt
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

Money = Decimal
ChannelName = Literal["whatsapp", "instagram", "facebook", "linkedin", "google_ads", "email"]


class BrandProfileIn(BaseModel):
    tagline: str | None = None
    tone: str | None = None
    target_audience: str | None = None
    languages: list[str] | None = None
    prohibited_claims: str | None = None
    website_url: str | None = None
    whatsapp_handle: str | None = None
    instagram_handle: str | None = None


class OfferIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    price: Money = Field(Decimal(0), ge=0)
    discount_text: str = ""
    promo_code: str | None = None
    valid_from: dt.date | None = None
    valid_until: dt.date | None = None


class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    channel: ChannelName
    objective: str = "leads"
    budget: Money = Field(Decimal(0), ge=0)
    daily_cap: Money = Field(Decimal(0), ge=0)
    start_date: dt.date | None = None
    end_date: dt.date | None = None
    offer_id: int | None = None
    target_segment: str = ""
    landing_url: str | None = None
    notes: str = ""


class ContentDraftIn(BaseModel):
    channel: ChannelName
    body: str = Field(min_length=1)
    headline: str = ""
    hashtags: list[str] = Field(default_factory=list)
    cta: str = ""
    language: str = "en"
    campaign_id: int | None = None
    media_path: str | None = None
    media_format: str = "none"


class PublishIn(BaseModel):
    to_email: str | None = Field(None, description="Required when publishing an email asset")


class MetricIn(BaseModel):
    date: dt.date | None = None
    impressions: int = Field(0, ge=0)
    clicks: int = Field(0, ge=0)
    leads: int = Field(0, ge=0)
    conversions: int = Field(0, ge=0)
    spend: Money = Field(Decimal(0), ge=0)
    revenue_attributed: Money = Field(Decimal(0), ge=0)


class BudgetCheckIn(BaseModel):
    amount: Money = Field(gt=0)
    purpose: str = "Marketing campaign"


class DecisionIn(BaseModel):
    token: str


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    thread_id: str | None = None
