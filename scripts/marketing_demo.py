"""Seed a demo business with brand profile, offers, campaign, content, and metrics.

    uv run python scripts/marketing_demo.py
"""

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from archon.core import db  # noqa: E402
from archon.finance import catalog, expenses  # noqa: E402
from archon.finance.serialize import json_safe  # noqa: E402
from archon.marketing import approvals, brand, campaigns, insights  # noqa: E402


def show(title: str, data) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(json_safe(data), indent=2))


def main() -> None:
    db_path = Path("var/marketing_demo.db")
    db_path.parent.mkdir(exist_ok=True)
    db_path.unlink(missing_ok=True)
    db.configure(f"sqlite:///{db_path}")

    with db.session_scope() as s:
        biz = catalog.create_business(
            s,
            name="Sharma Tech Solutions",
            gstin="27AAPFU0939F1ZV",
            address="Office 4, Baner Road\nPune, Maharashtra 411045",
            email="accounts@sharmatech.in",
        )
        expenses.add_capital(s, biz, amount="300000", when=date(2026, 10, 1), memo="Opening balance")

        brand.upsert_brand_profile(
            s,
            biz.id,
            tagline="Smart billing & websites for Indian retail",
            tone="warm, practical, Hinglish-friendly",
            target_audience="Pune retail & D2C store owners",
            languages=["en", "hinglish"],
            prohibited_claims="No guaranteed 10x ROI promises",
            website_url="https://sharmatech.in",
            instagram_handle="@sharmatech.in",
        )
        offer = brand.create_offer(
            s,
            biz.id,
            name="Festive Storefront Website",
            description="Complete e-commerce setup with GST billing",
            price="25000",
            discount_text="Free 1-month support",
            promo_code="FESTIVE26",
            valid_until=date(2026, 12, 20),
        )

        show("Finance affordability check for Rs 40,000 campaign", insights.plan_campaign_budget(s, biz, "40000", "Festive Ads"))

        camp = campaigns.create_campaign(
            s,
            biz,
            name="Festive Retail Push",
            channel="instagram",
            objective="leads",
            budget="40000",
            daily_cap="2000",
            start_date=date(2026, 11, 20),
            offer_id=offer.id,
            target_segment="Pune retail MSMEs",
        )
        launch_act, launch_tok = approvals.request_campaign_launch(s, biz, camp)
        approvals.approve(s, biz, launch_act.id, launch_tok)

        asset = campaigns.create_content_draft(
            s,
            biz.id,
            campaign_id=camp.id,
            channel="whatsapp",
            language="hinglish",
            headline="Festive Storefront Offer",
            body="Apni dukaan ko online laayein sirf Rs 25,000 mein! Use code FESTIVE26 for 1 month free support.",
            hashtags=["#PuneBusiness", "#DigitalDukaan"],
            cta="Reply DEMO to book a 10-min call",
        )
        pub_act, pub_tok = approvals.request_content_publish(s, biz, asset)
        pub_res = approvals.approve(s, biz, pub_act.id, pub_tok)
        print(f"Published asset -> {pub_res.status}: {json.dumps(pub_res.result, indent=2)}")

        campaigns.record_metrics(
            s,
            biz.id,
            camp.id,
            when=date(2026, 12, 2),
            impressions=28000,
            clicks=840,
            leads=42,
            conversions=7,
            spend="12000",
            revenue_attributed="175000",
        )
        show("Campaign performance", campaigns.campaign_performance(s, biz.id, camp.id))
        show("Marketing snapshot (for CEO agent)", insights.snapshot(s, biz, date(2026, 12, 4)))


if __name__ == "__main__":
    main()
