"""Seed a demo business with a month of activity and print what the finance agent would see.

    uv run python scripts/demo.py           # writes var/demo.db, an invoice PDF and an outbox email
"""

import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from archon.core import db  # noqa: E402
from archon.finance import approvals, catalog, expenses, gst_returns, insights, invoices, reports  # noqa: E402
from archon.finance.invoices import LineInput  # noqa: E402
from archon.finance.serialize import json_safe  # noqa: E402

D = Decimal


def show(title: str, data) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(json_safe(data), indent=2))


def main() -> None:
    db_path = Path("var/demo.db")
    db_path.parent.mkdir(exist_ok=True)
    db_path.unlink(missing_ok=True)
    db.configure(f"sqlite:///{db_path}")

    with db.session_scope() as s:
        biz = catalog.create_business(
            s, name="Sharma Tech Solutions", gstin="27AAPFU0939F1ZV",
            address="Office 4, Baner Road\nPune, Maharashtra 411045", email="accounts@sharmatech.in",
            phone="+91 98200 12345", bank_details="HDFC Bank | A/c 50100123456789 | IFSC HDFC0000123",
        )
        catalog.set_hsn_rate(s, biz.id, "998314", 18, "IT design and development services")
        catalog.set_hsn_rate(s, biz.id, "998313", 18, "IT consulting and support services")
        expenses.add_capital(s, biz, amount="300000", when=date(2026, 10, 1), memo="Opening bank balance")

        patil = catalog.create_customer(s, biz.id, name="Patil Retail Pvt Ltd", gstin="27AABCP1234C1Z0",
                                        address="Shop 7, FC Road\nPune 411004", email="ap@patilretail.in")
        blr = catalog.create_customer(s, biz.id, name="Bangalore Foods LLP", gstin="29AAGCB7383J1Z4",
                                      address="80 Feet Road, Koramangala\nBengaluru 560034",
                                      email="finance@blrfoods.in")
        landlord = catalog.create_vendor(s, biz.id, name="Kulkarni Estates", pan="AAFFK4321K", state_code="27")
        designer = catalog.create_vendor(s, biz.id, name="Anita Desai (freelance designer)", pan="ABCPD1234E",
                                         state_code="27", is_individual=True)

        inv1 = invoices.create_draft(s, biz, customer_id=patil.id, issue_date=date(2026, 11, 3), lines=[
            LineInput("E-commerce website build", "998314", D("1"), D("85000")),
            LineInput("Annual maintenance (12 months)", "998313", D("12"), D("2500"), unit="MON"),
        ], notes="Thank you for your business.")
        invoices.issue(s, biz, inv1)
        invoices.record_payment(s, biz, inv1, amount="124200", tds_amount="11500", when=date(2026, 11, 25),
                                reference="NEFT UTR 2611250001")

        inv2 = invoices.create_draft(s, biz, customer_id=blr.id, issue_date=date(2026, 11, 12), lines=[
            LineInput("Inventory app - phase 1", "998314", D("1"), D("140000.50"), discount=D("5000")),
        ])
        invoices.issue(s, biz, inv2)

        expenses.record_expense(s, biz, category="rent", taxable_amount="55000", vendor_id=landlord.id,
                                tds_section="194I-LB", description="November office rent", when=date(2026, 11, 1))
        expenses.record_expense(s, biz, category="professional_fees", taxable_amount="60000",
                                vendor_id=designer.id, tds_section="194J", description="UI design",
                                when=date(2026, 11, 20))
        expenses.record_expense(s, biz, category="software", taxable_amount="8000", gst_rate=18,
                                description="Cloud hosting", when=date(2026, 11, 5))

        draft = invoices.create_draft(s, biz, customer_id=blr.id, issue_date=date(2026, 12, 2), lines=[
            LineInput("Inventory app - phase 2", "998314", D("1"), D("90000")),
        ])
        action, token = approvals.request_send_invoice(s, biz, draft)
        print(f"Approval requested: {action.summary}")
        result = approvals.approve(s, biz, action.id, token)
        print(f"Owner approved -> {result.status}: {json.dumps(result.result, indent=2)}")

        as_of = date(2026, 12, 4)
        show("Finance snapshot (what the CEO agent sees)", insights.snapshot(s, biz, as_of))
        show("Affordability: Rs 1,50,000 Diwali ad campaign",
             insights.affordability(s, biz, "150000", "Diwali ad campaign", as_of))
        show("Profit & loss, November 2026",
             reports.profit_and_loss(s, biz.id, date(2026, 11, 1), date(2026, 11, 30)))
        show("GSTR-3B, November 2026", gst_returns.gstr3b(s, biz, "2026-11"))
        show("Receivables aging", reports.receivables_aging(s, biz.id, as_of))
        sheet = reports.balance_sheet(s, biz.id, as_of)
        print(f"\nBalance sheet balanced: {sheet['balanced']} (assets {sheet['total_assets']})")


if __name__ == "__main__":
    main()
