"""Human confirmation gate for the Marketing department.

Campaign launches, content publishing, and brand-master edits create a MarketingPendingAction
with a hashed single-use token. The plaintext token goes only to the caller/channel layer and
never into the LLM context. Execution runs inside a DB savepoint.
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from archon.core.config import get_settings
from archon.finance.models import ApprovalStatus, Business
from archon.finance.money import ZERO, inr, q
from archon.finance.serialize import json_safe
from archon.marketing import brand, campaigns, dispatch, insights
from archon.marketing.errors import ApprovalError, MarketingError, NotFound
from archon.marketing.models import Campaign, ContentAsset, MarketingPendingAction


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _create(
    session: Session,
    business: Business,
    action_type: str,
    payload: dict,
    summary: str,
) -> tuple[MarketingPendingAction, str]:
    token = secrets.token_urlsafe(24)
    action = MarketingPendingAction(
        business_id=business.id,
        action_type=action_type,
        payload=payload,
        summary=summary,
        token_hash=_hash(token),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=get_settings().approval_ttl_minutes),
    )
    session.add(action)
    session.flush()
    return action, token


def request_campaign_launch(
    session: Session,
    business: Business,
    campaign: Campaign,
) -> tuple[MarketingPendingAction, str]:
    if campaign.status not in ("draft", "paused"):
        raise MarketingError(f"Campaign is {campaign.status}; cannot request launch")
    affordability_note = "no paid ad spend"
    check = _affordability_gate(session, business, campaign)
    if check:
        affordability_note = (
            f"remaining budget INR {inr(check['amount'])} (Finance verdict: {check['verdict']}, "
            f"free cash after spend INR {inr(check['free_cash_after_spend'])})"
        )
    summary = (
        f"Launch {campaign.channel} campaign '{campaign.name}' ({campaign.objective}) "
        f"starting {campaign.start_date:%d-%m-%Y}, {affordability_note}."
    )
    return _create(session, business, "launch_campaign", {"campaign_id": campaign.id}, summary)


def request_content_publish(
    session: Session,
    business: Business,
    asset: ContentAsset,
    *,
    to_email: str | None = None,
) -> tuple[MarketingPendingAction, str]:
    if asset.status == "published":
        raise MarketingError("Content asset is already published")
    if asset.channel == "email" and not to_email:
        raise MarketingError("Email content requires a recipient address (`to_email`) to publish")
    preview = asset.body[:80] + ("..." if len(asset.body) > 80 else "")
    target = f" to {to_email}" if to_email else ""
    summary = f"Publish {asset.channel} ({asset.language}) asset #{asset.id}{target}: {preview!r}"
    return _create(
        session,
        business,
        "publish_content",
        {"asset_id": asset.id, "to_email": to_email},
        summary,
    )


def request_brand_update(
    session: Session,
    business: Business,
    **fields,
) -> tuple[MarketingPendingAction, str]:
    clean = {k: v for k, v in fields.items() if v is not None}
    if not clean:
        raise MarketingError("Provide at least one brand profile field to update")
    changed = ", ".join(sorted(clean))
    summary = f"Update brand profile for {business.name}: {changed}."
    return _create(session, business, "update_brand_profile", clean, summary)


def request_offer(session: Session, business: Business, **fields) -> tuple[MarketingPendingAction, str]:
    """Prices and promo codes reach customers, so a new offer needs the owner's confirmation."""
    if fields.get("price") is not None and q(fields["price"]) < ZERO:
        raise MarketingError("Offer price cannot be negative")
    clean = {k: v for k, v in fields.items() if v not in (None, "")}
    deal = f" ({clean['discount_text']})" if clean.get("discount_text") else ""
    code = f", code {clean['promo_code']}" if clean.get("promo_code") else ""
    until = f", valid until {clean['valid_until']}" if clean.get("valid_until") else ""
    summary = f"Add offer '{clean['name']}' at INR {inr(clean.get('price', ZERO))}{deal}{code}{until}."
    return _create(session, business, "create_offer", json_safe(clean), summary)


def _exec_create_offer(session: Session, business: Business, payload: dict) -> dict:
    data = dict(payload)
    if data.get("valid_until"):
        data["valid_until"] = date.fromisoformat(data["valid_until"])
    offer = brand.create_offer(session, business.id, **data)
    return {"offer_id": offer.id, "name": offer.name, "price": str(offer.price)}


def _affordability_gate(session: Session, business: Business, campaign: Campaign) -> dict | None:
    """Ask Finance about the campaign's unspent budget; refuse anything it calls not_affordable."""
    remaining = insights.remaining_budget(campaign)
    if remaining <= ZERO:
        return None
    check = insights.plan_campaign_budget(
        session, business, remaining, f"Launch {campaign.name}", exclude_campaign_id=campaign.id
    )
    campaign.affordability_verdict = check["verdict"]
    if check["verdict"] == "not_affordable":
        raise MarketingError(
            f"Finance says INR {inr(remaining)} for '{campaign.name}' is not affordable "
            f"(free cash INR {inr(check['free_cash'])} after dues, reserve and live campaigns). "
            "Lower the budget or add funds first."
        )
    return check


def _exec_launch_campaign(session: Session, business: Business, payload: dict) -> dict:
    campaign = campaigns.get_campaign(session, business.id, payload["campaign_id"])
    # Cash may have changed since the request was made, so Finance is asked again at approval time.
    _affordability_gate(session, business, campaign)
    campaigns.activate_campaign(session, campaign)
    return {"campaign_id": campaign.id, "name": campaign.name, "status": campaign.status}


def _exec_publish_content(session: Session, business: Business, payload: dict) -> dict:
    asset = campaigns.get_content_asset(session, business.id, payload["asset_id"])
    sent = dispatch.publish_asset(asset, to_email=payload.get("to_email"))
    campaigns.mark_published(session, asset)
    return {"asset_id": asset.id, "channel": asset.channel, "status": asset.status, "dispatch": sent}


def _exec_update_brand_profile(session: Session, business: Business, payload: dict) -> dict:
    profile = brand.upsert_brand_profile(session, business.id, **payload)
    return {"brand_profile_id": profile.id, "tone": profile.tone, "languages": profile.languages}


HANDLERS: dict[str, Callable[[Session, Business, dict], dict]] = {
    "launch_campaign": _exec_launch_campaign,
    "publish_content": _exec_publish_content,
    "update_brand_profile": _exec_update_brand_profile,
    "create_offer": _exec_create_offer,
}


def get_action(session: Session, business_id: int, action_id: str) -> MarketingPendingAction:
    action = session.get(MarketingPendingAction, action_id)
    if action is None or action.business_id != business_id:
        raise NotFound(f"Approval request {action_id} not found")
    return action


def list_actions(
    session: Session,
    business_id: int,
    status: str | None = None,
) -> list[MarketingPendingAction]:
    stmt = (
        select(MarketingPendingAction)
        .where(MarketingPendingAction.business_id == business_id)
        .order_by(MarketingPendingAction.created_at.desc())
    )
    if status:
        stmt = stmt.where(MarketingPendingAction.status == status)
    return list(session.scalars(stmt))


def _check(action: MarketingPendingAction, token: str) -> None:
    if action.status != ApprovalStatus.PENDING.value:
        raise ApprovalError(f"Request is already {action.status}")
    if not hmac.compare_digest(action.token_hash, _hash(token)):
        raise ApprovalError("Invalid approval token")
    if datetime.now(timezone.utc) > _aware(action.expires_at):
        raise ApprovalError("Approval request has expired; ask the agent again")


def approve(session: Session, business: Business, action_id: str, token: str) -> MarketingPendingAction:
    """Execute the approved marketing action inside a savepoint."""
    action = get_action(session, business.id, action_id)
    _check(action, token)
    try:
        with session.begin_nested():
            result = HANDLERS[action.action_type](session, business, action.payload)
        action.status, action.result = ApprovalStatus.EXECUTED.value, result
    except Exception as exc:  # noqa: BLE001
        action.status, action.result = ApprovalStatus.FAILED.value, {"error": str(exc)}
    action.decided_at = datetime.now(timezone.utc)
    session.flush()
    return action


def reject(session: Session, business: Business, action_id: str, token: str) -> MarketingPendingAction:
    action = get_action(session, business.id, action_id)
    _check(action, token)
    action.status = ApprovalStatus.REJECTED.value
    action.decided_at = datetime.now(timezone.utc)
    session.flush()
    return action
