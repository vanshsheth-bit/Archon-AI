import datetime as dt
import uuid
from decimal import Decimal
from enum import Enum

from sqlalchemy import JSON, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from archon.core.db import Base, Money
from archon.finance.models import ApprovalStatus, utcnow
from archon.finance.money import ZERO


class CampaignStatus(str, Enum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class AssetStatus(str, Enum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"


class BrandProfile(Base):
    """Owner-confirmed brand voice, audience, and prohibited claims per business."""

    __tablename__ = "marketing_brand_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), unique=True, index=True)
    tagline: Mapped[str] = mapped_column(String(200), default="")
    tone: Mapped[str] = mapped_column(String(120), default="warm, practical, trustworthy")
    target_audience: Mapped[str] = mapped_column(Text, default="")
    languages: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["en", "hinglish"])
    prohibited_claims: Mapped[str] = mapped_column(Text, default="")
    website_url: Mapped[str | None] = mapped_column(String(300))
    whatsapp_handle: Mapped[str | None] = mapped_column(String(60))
    instagram_handle: Mapped[str | None] = mapped_column(String(60))
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Offer(Base):
    """Verified products, prices, and promotional offers the agent may reference."""

    __tablename__ = "marketing_offers"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    price: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    discount_text: Mapped[str] = mapped_column(String(120), default="")
    promo_code: Mapped[str | None] = mapped_column(String(40))
    valid_from: Mapped[dt.date | None] = mapped_column(Date)
    valid_until: Mapped[dt.date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Campaign(Base):
    """A marketing campaign scoped to one business, gated by budget affordability & owner approval."""

    __tablename__ = "marketing_campaigns"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    offer_id: Mapped[int | None] = mapped_column(ForeignKey("marketing_offers.id"))
    name: Mapped[str] = mapped_column(String(200))
    objective: Mapped[str] = mapped_column(String(120), default="leads")
    channel: Mapped[str] = mapped_column(String(30))
    status: Mapped[CampaignStatus] = mapped_column(String(20), default=CampaignStatus.DRAFT.value)
    budget: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    daily_cap: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    start_date: Mapped[dt.date] = mapped_column(Date)
    end_date: Mapped[dt.date | None] = mapped_column(Date)
    target_segment: Mapped[str] = mapped_column(String(300), default="")
    utm_url: Mapped[str | None] = mapped_column(String(500))
    affordability_verdict: Mapped[str | None] = mapped_column(String(30))
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    launched_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    offer: Mapped[Offer | None] = relationship()
    assets: Mapped[list["ContentAsset"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan", order_by="ContentAsset.id"
    )
    metrics: Mapped[list["CampaignMetric"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan", order_by="CampaignMetric.date"
    )


class ContentAsset(Base):
    """Copy-pasteable social/WhatsApp/email content + optional image creative (never a PDF)."""

    __tablename__ = "marketing_content_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("marketing_campaigns.id"), index=True)
    channel: Mapped[str] = mapped_column(String(30))
    language: Mapped[str] = mapped_column(String(30), default="en")
    headline: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(Text)
    hashtags: Mapped[list[str]] = mapped_column(JSON, default=list)
    cta: Mapped[str] = mapped_column(String(150), default="")
    media_path: Mapped[str | None] = mapped_column(String(500))
    media_format: Mapped[str] = mapped_column(String(16), default="none")
    status: Mapped[AssetStatus] = mapped_column(String(20), default=AssetStatus.DRAFT.value)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

    campaign: Mapped[Campaign | None] = relationship(back_populates="assets")


class CampaignMetric(Base):
    """Daily performance snapshot for a campaign."""

    __tablename__ = "marketing_campaign_metrics"
    __table_args__ = (UniqueConstraint("campaign_id", "date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("marketing_campaigns.id"), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    leads: Mapped[int] = mapped_column(Integer, default=0)
    conversions: Mapped[int] = mapped_column(Integer, default=0)
    spend: Mapped[Decimal] = mapped_column(Money, default=ZERO)
    revenue_attributed: Mapped[Decimal] = mapped_column(Money, default=ZERO)

    campaign: Mapped[Campaign] = relationship(back_populates="metrics")


class MarketingPendingAction(Base):
    """External publish, campaign launch, or brand-master update waiting on human confirmation."""

    __tablename__ = "marketing_pending_actions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    business_id: Mapped[int] = mapped_column(ForeignKey("businesses.id"), index=True)
    action_type: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON)
    summary: Mapped[str] = mapped_column(Text)
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[ApprovalStatus] = mapped_column(String(10), default=ApprovalStatus.PENDING.value)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSON)
