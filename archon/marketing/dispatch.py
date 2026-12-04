"""Outbound marketing dispatch (local outbox for social/WhatsApp + shared email dispatch).

Only approvals.py calls these functions, after a human confirms the pending action.
"""

import json
import time
import uuid

from archon.core.config import get_settings
from archon.finance import dispatch as finance_dispatch
from archon.marketing.models import ContentAsset


def publish_to_outbox(asset: ContentAsset) -> dict:
    """Write a copy-paste-ready social/WhatsApp payload to MARKETING_OUTBOX_DIR."""
    settings = get_settings()
    settings.marketing_outbox_dir.mkdir(parents=True, exist_ok=True)
    slug = f"{time.strftime('%Y%m%d-%H%M%S')}-{asset.channel}-{uuid.uuid4().hex[:8]}"
    path = settings.marketing_outbox_dir / f"{slug}.json"
    caption_parts = [p for p in (asset.headline, asset.body, asset.cta, " ".join(asset.hashtags)) if p]
    payload = {
        "asset_id": asset.id,
        "campaign_id": asset.campaign_id,
        "channel": asset.channel,
        "language": asset.language,
        "headline": asset.headline,
        "body": asset.body,
        "hashtags": asset.hashtags,
        "cta": asset.cta,
        "ready_to_copy_text": "\n\n".join(caption_parts),
        "media_path": asset.media_path,
        "media_format": asset.media_format,
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"backend": "marketing_outbox", "channel": asset.channel, "path": str(path)}


def publish_asset(asset: ContentAsset, *, to_email: str | None = None) -> dict:
    if asset.channel == "email" and to_email:
        subject = asset.headline or "Campaign update"
        body = asset.body + (f"\n\n{asset.cta}" if asset.cta else "")
        return finance_dispatch.send_email(
            finance_dispatch.OutgoingEmail(to=to_email, subject=subject, body=body)
        )
    return publish_to_outbox(asset)
