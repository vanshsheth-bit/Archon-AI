"""Brand profile and verified offer catalog for the Marketing department."""

import datetime as dt

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from archon.finance.models import Business
from archon.finance.money import ZERO, q
from archon.marketing.errors import BrandProfileMissingError, MarketingError, NotFound
from archon.marketing.models import BrandProfile, Offer


def get_business(session: Session, business_id: int) -> Business:
    business = session.get(Business, business_id)
    if business is None:
        raise NotFound(f"Business {business_id} not found")
    return business


def get_brand_profile_or_none(session: Session, business_id: int) -> BrandProfile | None:
    return session.scalar(select(BrandProfile).where(BrandProfile.business_id == business_id))


def get_brand_profile(session: Session, business_id: int) -> BrandProfile:
    profile = get_brand_profile_or_none(session, business_id)
    if profile is None:
        raise BrandProfileMissingError(
            "No brand profile is configured yet. Ask the owner for tone, target audience, and preferred languages."
        )
    return profile


def upsert_brand_profile(
    session: Session,
    business_id: int,
    *,
    tagline: str | None = None,
    tone: str | None = None,
    target_audience: str | None = None,
    languages: list[str] | None = None,
    prohibited_claims: str | None = None,
    website_url: str | None = None,
    whatsapp_handle: str | None = None,
    instagram_handle: str | None = None,
) -> BrandProfile:
    profile = get_brand_profile_or_none(session, business_id)
    if profile is None:
        profile = BrandProfile(business_id=business_id)
        session.add(profile)
    updates = {
        "tagline": tagline,
        "tone": tone,
        "target_audience": target_audience,
        "languages": languages,
        "prohibited_claims": prohibited_claims,
        "website_url": website_url,
        "whatsapp_handle": whatsapp_handle,
        "instagram_handle": instagram_handle,
    }
    for key, value in updates.items():
        if value is not None:
            setattr(profile, key, value.strip() if isinstance(value, str) else value)
    session.flush()
    return profile


def create_offer(
    session: Session,
    business_id: int,
    *,
    name: str,
    description: str = "",
    price=ZERO,
    discount_text: str = "",
    promo_code: str | None = None,
    valid_from: dt.date | None = None,
    valid_until: dt.date | None = None,
) -> Offer:
    price_d = q(price)
    if price_d < ZERO:
        raise MarketingError("Offer price cannot be negative")
    if valid_from and valid_until and valid_until < valid_from:
        raise MarketingError("Offer valid_until cannot be earlier than valid_from")
    offer = Offer(
        business_id=business_id,
        name=name.strip(),
        description=description.strip(),
        price=price_d,
        discount_text=discount_text.strip(),
        promo_code=promo_code.strip().upper() if promo_code else None,
        valid_from=valid_from,
        valid_until=valid_until,
        is_active=True,
    )
    session.add(offer)
    session.flush()
    return offer


def get_offer(session: Session, business_id: int, offer_id: int) -> Offer:
    offer = session.get(Offer, offer_id)
    if offer is None or offer.business_id != business_id:
        raise NotFound(f"Offer {offer_id} not found")
    return offer


def list_offers(
    session: Session, business_id: int, *, active_only: bool = False, as_of: dt.date | None = None
) -> list[Offer]:
    """`active_only` also drops offers whose valid_until has passed, so the agent never promotes them."""
    stmt = select(Offer).where(Offer.business_id == business_id).order_by(Offer.id.desc())
    if active_only:
        today = as_of or dt.date.today()
        stmt = stmt.where(Offer.is_active.is_(True), or_(Offer.valid_until.is_(None), Offer.valid_until >= today))
    return list(session.scalars(stmt))
