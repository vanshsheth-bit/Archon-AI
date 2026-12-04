"""Outbound email. Only approvals.py calls this, after a human has confirmed the action."""

import base64
import smtplib
import time
import uuid
from dataclasses import dataclass, field
from email.message import EmailMessage

import httpx

from archon.core.config import Settings, get_settings


@dataclass
class Attachment:
    filename: str
    content: bytes
    mime: str = "application/pdf"


@dataclass
class OutgoingEmail:
    to: str
    subject: str
    body: str
    attachments: list[Attachment] = field(default_factory=list)


def _build(mail: OutgoingEmail, sender: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, mail.to, mail.subject
    msg["Message-ID"] = f"<{uuid.uuid4()}@archon.ai>"
    msg.set_content(mail.body)
    for att in mail.attachments:
        maintype, subtype = att.mime.split("/", 1)
        msg.add_attachment(att.content, maintype=maintype, subtype=subtype, filename=att.filename)
    return msg


def _send_outbox(msg: EmailMessage, settings: Settings) -> dict:
    """Development backend: writes .eml files you can open in any mail client."""
    settings.outbox_dir.mkdir(parents=True, exist_ok=True)
    path = settings.outbox_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.eml"
    path.write_bytes(msg.as_bytes())
    return {"backend": "outbox", "path": str(path)}


def _send_smtp(msg: EmailMessage, settings: Settings) -> dict:
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
        smtp.starttls()
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password or "")
        smtp.send_message(msg)
    return {"backend": "smtp", "message_id": msg["Message-ID"]}


_gmail_token: dict = {"value": None, "expires_at": 0.0}


def _gmail_access_token(settings: Settings, client: httpx.Client) -> str:
    """Exchange the stored refresh token for an access token, cached until a minute before expiry."""
    if _gmail_token["value"] and time.time() < _gmail_token["expires_at"]:
        return _gmail_token["value"]
    resp = client.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": settings.gmail_client_id,
            "client_secret": settings.gmail_client_secret,
            "refresh_token": settings.gmail_refresh_token,
            "grant_type": "refresh_token",
        },
    )
    resp.raise_for_status()
    data = resp.json()
    _gmail_token.update(value=data["access_token"], expires_at=time.time() + data.get("expires_in", 3600) - 60)
    return _gmail_token["value"]


def _send_gmail(msg: EmailMessage, settings: Settings, client: httpx.Client | None = None) -> dict:
    with client or httpx.Client(timeout=30) as http:
        token = _gmail_access_token(settings, http)
        resp = http.post(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            headers={"Authorization": f"Bearer {token}"},
            json={"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()},
        )
        resp.raise_for_status()
        return {"backend": "gmail", "message_id": resp.json().get("id")}


def send_email(mail: OutgoingEmail) -> dict:
    settings = get_settings()
    msg = _build(mail, settings.email_from)
    if settings.email_backend == "smtp":
        return _send_smtp(msg, settings)
    if settings.email_backend == "gmail":
        return _send_gmail(msg, settings)
    return _send_outbox(msg, settings)
