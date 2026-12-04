"""REST interface of the Marketing & Copy department: /api/v1/marketing/..."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from archon.core.db import get_session, session_scope
from archon.finance.models import Business
from archon.finance.serialize import json_safe
from archon.marketing import approvals, brand, campaigns, insights, schemas, serialize

router = APIRouter(prefix="/api/v1/marketing", tags=["marketing"])
DB = Depends(get_session, scope="function")
scoped = APIRouter(prefix="/businesses/{business_id}")


def current_business(business_id: int, session: Session = DB) -> Business:
    return brand.get_business(session, business_id)


def _approval_response(action, token: str) -> dict:
    return {**serialize.action(action), "token": token}


# --- Brand & verified offers ------------------------------------------------------------------


@scoped.get("/brand")
def get_brand(business: Business = Depends(current_business), session: Session = DB):
    return serialize.brand_profile(brand.get_brand_profile(session, business.id))


@scoped.put("/brand")
def put_brand(body: schemas.BrandProfileIn, business: Business = Depends(current_business), session: Session = DB):
    """Direct owner action from the UI. The agent must go through approvals."""
    profile = brand.upsert_brand_profile(session, business.id, **body.model_dump())
    return serialize.brand_profile(profile)


@scoped.post("/offers", status_code=201)
def create_offer(body: schemas.OfferIn, business: Business = Depends(current_business), session: Session = DB):
    return serialize.offer(brand.create_offer(session, business.id, **body.model_dump()))


@scoped.get("/offers")
def list_offers(active_only: bool = False, business: Business = Depends(current_business), session: Session = DB):
    return [serialize.offer(o) for o in brand.list_offers(session, business.id, active_only=active_only)]


# --- Campaigns & metrics ----------------------------------------------------------------------


@scoped.post("/campaigns", status_code=201)
def create_campaign(body: schemas.CampaignIn, business: Business = Depends(current_business), session: Session = DB):
    return serialize.campaign(campaigns.create_campaign(session, business, **body.model_dump()))


@scoped.get("/campaigns")
def list_campaigns(
    status: str | None = None,
    channel: str | None = None,
    business: Business = Depends(current_business),
    session: Session = DB,
):
    return [
        serialize.campaign(c)
        for c in campaigns.list_campaigns(session, business.id, status=status, channel=channel)
    ]


@scoped.get("/campaigns/{campaign_id}")
def get_campaign(campaign_id: int, business: Business = Depends(current_business), session: Session = DB):
    return serialize.campaign(campaigns.get_campaign(session, business.id, campaign_id))


@scoped.get("/campaigns/{campaign_id}/performance")
def campaign_performance(campaign_id: int, business: Business = Depends(current_business), session: Session = DB):
    return json_safe(campaigns.campaign_performance(session, business.id, campaign_id))


@scoped.post("/campaigns/{campaign_id}/launch", status_code=202)
def launch_campaign(campaign_id: int, business: Business = Depends(current_business), session: Session = DB):
    """Creates an approval request; campaign becomes active only after POST /approvals/{id}/approve."""
    camp = campaigns.get_campaign(session, business.id, campaign_id)
    return _approval_response(*approvals.request_campaign_launch(session, business, camp))


@scoped.post("/campaigns/{campaign_id}/pause")
def pause_campaign(campaign_id: int, business: Business = Depends(current_business), session: Session = DB):
    camp = campaigns.get_campaign(session, business.id, campaign_id)
    return serialize.campaign(campaigns.pause_campaign(session, camp))


@scoped.post("/campaigns/{campaign_id}/metrics", status_code=201)
def record_metrics(
    campaign_id: int,
    body: schemas.MetricIn,
    business: Business = Depends(current_business),
    session: Session = DB,
):
    data = body.model_dump()
    data["when"] = data.pop("date")
    return serialize.metric(campaigns.record_metrics(session, business.id, campaign_id, **data))


# --- Content assets ---------------------------------------------------------------------------


@scoped.post("/content", status_code=201)
def create_content(
    body: schemas.ContentDraftIn,
    business: Business = Depends(current_business),
    session: Session = DB,
):
    return serialize.content_asset(campaigns.create_content_draft(session, business.id, **body.model_dump()))


@scoped.get("/content")
def list_content(
    campaign_id: int | None = None,
    channel: str | None = None,
    status: str | None = None,
    business: Business = Depends(current_business),
    session: Session = DB,
):
    rows = campaigns.list_content_assets(
        session, business.id, campaign_id=campaign_id, channel=channel, status=status
    )
    return [serialize.content_asset(a) for a in rows]


@scoped.post("/content/{asset_id}/publish", status_code=202)
def publish_content(
    asset_id: int,
    body: schemas.PublishIn,
    business: Business = Depends(current_business),
    session: Session = DB,
):
    """Creates an approval request; nothing is dispatched until POST /approvals/{id}/approve."""
    asset = campaigns.get_content_asset(session, business.id, asset_id)
    return _approval_response(*approvals.request_content_publish(session, business, asset, to_email=body.to_email))


# --- Cross-department budget check & CEO snapshot ---------------------------------------------


@scoped.post("/budget-check")
def budget_check(body: schemas.BudgetCheckIn, business: Business = Depends(current_business), session: Session = DB):
    return json_safe(insights.plan_campaign_budget(session, business, body.amount, body.purpose))


@scoped.get("/snapshot")
def snapshot(as_of: date | None = None, business: Business = Depends(current_business), session: Session = DB):
    return json_safe(insights.snapshot(session, business, as_of))


# --- Human confirmation gate ------------------------------------------------------------------


@scoped.get("/approvals")
def list_approvals(
    status: str | None = Query(None, pattern="^(pending|executed|rejected|failed)$"),
    business: Business = Depends(current_business),
    session: Session = DB,
):
    return [serialize.action(a) for a in approvals.list_actions(session, business.id, status)]


@scoped.post("/approvals/{action_id}/approve")
def approve(
    action_id: str,
    body: schemas.DecisionIn,
    business: Business = Depends(current_business),
    session: Session = DB,
):
    return serialize.action(approvals.approve(session, business, action_id, body.token))


@scoped.post("/approvals/{action_id}/reject")
def reject(
    action_id: str,
    body: schemas.DecisionIn,
    business: Business = Depends(current_business),
    session: Session = DB,
):
    return serialize.action(approvals.reject(session, business, action_id, body.token))


# --- Conversational agent ---------------------------------------------------------------------


@scoped.post("/agent/chat")
def chat(business_id: int, body: schemas.ChatIn):
    """Talk to the marketing agent. Approval tokens return in `pending_approvals`, outside LLM context."""
    from archon.finance.agent.llm import LLMNotConfigured
    from archon.marketing.agent import graph

    with session_scope() as session:
        brand.get_business(session, business_id)
    from litellm.exceptions import RateLimitError

    try:
        return graph.chat(business_id, body.message, body.thread_id)
    except LLMNotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except RateLimitError as exc:
        raise HTTPException(429, "The LLM provider's rate limit was hit; wait a minute and retry.") from exc


router.include_router(scoped)
