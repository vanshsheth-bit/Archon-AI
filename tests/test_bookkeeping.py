from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from archon.core.config import get_settings
from archon.finance import approvals, catalog, expenses, gst_returns, insights, invoices, ledger, reports
from archon.finance.errors import ApprovalError, FinanceError, UnknownHSNError
from archon.finance.invoices import LineInput
from archon.finance.models import PendingAction
from tests.conftest import make_gstin

D = Decimal
NOV = date(2026, 11, 10)


def it_services(qty="2", price="50000"):
    return [LineInput("Website development", "998314", D(qty), D(price))]


def issued(session, business, customer, lines=None, when=NOV):
    inv = invoices.create_draft(session, business, customer_id=customer.id, lines=lines or it_services(),
                                issue_date=when)
    return invoices.issue(session, business, inv)


def assert_books_balance(session, business, as_of=date(2027, 3, 31)):
    tb = reports.trial_balance(session, business.id, as_of)
    assert tb["total_debit"] == tb["total_credit"]
    assert reports.balance_sheet(session, business.id, as_of)["balanced"]


def test_intra_state_invoice_totals_and_ledger(session, business, local_customer):
    inv = issued(session, business, local_customer)
    assert inv.number == "INV/26-27/0001"
    assert (inv.taxable_total, inv.cgst_total, inv.sgst_total, inv.igst_total) == (
        D("100000.00"), D("9000.00"), D("9000.00"), D("0.00"))
    assert inv.grand_total == D("118000.00") and not inv.is_inter_state
    bals = ledger.balances(session, business.id)
    assert bals[ledger.RECEIVABLES] == D("118000.00")
    assert bals[ledger.SALES] == D("100000.00")
    assert bals[ledger.OUTPUT_CGST] == bals[ledger.OUTPUT_SGST] == D("9000.00")
    assert_books_balance(session, business)


def test_inter_state_invoice_rounds_off_to_rupee(session, business, interstate_customer):
    inv = issued(session, business, interstate_customer, it_services("1", "33333.33"))
    assert inv.is_inter_state and inv.igst_total == D("6000.00")
    assert (inv.grand_total, inv.round_off) == (D("39333.00"), D("-0.33"))
    assert ledger.balances(session, business.id)[ledger.ROUND_OFF] == D("-0.33")
    assert_books_balance(session, business)


def test_unknown_hsn_is_refused_never_guessed(session, business, local_customer):
    with pytest.raises(UnknownHSNError):
        invoices.create_draft(session, business, customer_id=local_customer.id,
                              lines=[LineInput("Consulting", "998311", D("1"), D("1000"))])


def test_numbering_is_consecutive_and_resets_each_financial_year(session, business, local_customer):
    numbers = [issued(session, business, local_customer, when=d).number
               for d in (NOV, date(2027, 3, 31), date(2027, 4, 1))]
    assert numbers == ["INV/26-27/0001", "INV/26-27/0002", "INV/27-28/0001"]


def test_unregistered_business_issues_bill_of_supply_without_tax(session):
    shop = catalog.create_business(session, name="Small Shop", state_code="07")
    customer = catalog.create_customer(session, shop.id, name="Walk-in", state_code="07")
    inv = invoices.create_draft(session, shop, customer_id=customer.id,
                                lines=[LineInput("Notebook", "4820", D("10"), D("45"))])
    assert inv.total_tax == 0 and inv.grand_total == D("450.00")


def test_payment_with_customer_tds_closes_invoice(session, business, local_customer):
    inv = issued(session, business, local_customer)
    with pytest.raises(FinanceError, match="exceeds balance"):
        invoices.record_payment(session, business, inv, amount="118000.01", when=NOV)
    invoices.record_payment(session, business, inv, amount="50000", when=NOV)
    assert inv.status == "partially_paid" and inv.balance_due == D("68000.00")
    invoices.record_payment(session, business, inv, amount="58000", tds_amount="10000", when=date(2026, 11, 20))
    assert inv.status == "paid" and inv.balance_due == 0
    bals = ledger.balances(session, business.id)
    assert bals[ledger.BANK] == D("108000.00") and bals[ledger.TDS_RECEIVABLE] == D("10000.00")
    assert bals[ledger.RECEIVABLES] == 0
    assert_books_balance(session, business)


def test_cancel_reverses_ledger_and_keeps_number(session, business, local_customer):
    inv = issued(session, business, local_customer)
    invoices.cancel(session, business, inv, when=NOV)
    assert inv.status == "cancelled" and inv.number == "INV/26-27/0001"
    assert all(v == 0 for v in ledger.balances(session, business.id).values())
    assert issued(session, business, local_customer).number == "INV/26-27/0002"


def test_rent_expense_with_itc_and_tds(session, business):
    landlord = catalog.create_vendor(session, business.id, name="Kulkarni Estates",
                                     gstin=make_gstin("27", "AAFFK4321K"))
    # Exactly 50,000/month does not exceed the threshold.
    at_limit = expenses.record_expense(session, business, category="rent", taxable_amount="50000",
                                       vendor_id=landlord.id, tds_section="194I-LB", when=date(2026, 10, 1))
    assert at_limit.tds_amount == 0
    exp = expenses.record_expense(session, business, category="rent", taxable_amount="60000", gst_rate=18,
                                  vendor_id=landlord.id, tds_section="194I-LB", when=NOV)
    assert exp.itc_eligible and (exp.cgst, exp.sgst) == (D("5400.00"), D("5400.00"))
    # TDS is on rent excluding GST: 10% of 60,000.
    assert exp.tds_amount == D("6000.00") and exp.net_payable == D("64800.00")
    bals = ledger.balances(session, business.id)
    assert bals["5010"] == D("110000.00")
    assert bals[ledger.INPUT_CGST] == D("5400.00") and bals[ledger.TDS_PAYABLE] == D("6000.00")
    assert bals[ledger.BANK] == D("-114800.00")
    assert_books_balance(session, business)


def test_unregistered_vendor_gst_becomes_cost(session, business):
    exp = expenses.record_expense(session, business, category="office_supplies", taxable_amount="1000",
                                  gst_rate=18, when=NOV)
    assert not exp.itc_eligible
    assert ledger.balances(session, business.id)["5090"] == D("1180.00")


def test_contractor_tds_tracks_yearly_backlog(session, business):
    vendor = catalog.create_vendor(session, business.id, name="BuildRight Contractors",
                                   gstin=make_gstin("27", "AACCB5678B"))
    record = lambda amt, day: expenses.record_expense(  # noqa: E731
        session, business, category="contractors", taxable_amount=amt, vendor_id=vendor.id,
        tds_section="194C", when=date(2026, 11, day))
    assert [record("25000", d).tds_amount for d in (1, 2, 3, 4)] == [D("0.00")] * 4
    assert record("10000", 5).tds_amount == D("2200.00")  # 2% of the whole 1,10,000
    assert record("5000", 6).tds_amount == D("100.00")


def test_unpaid_bill_then_payment(session, business):
    exp = expenses.record_expense(session, business, category="software", taxable_amount="2000",
                                  paid_via="unpaid", when=NOV)
    assert ledger.balances(session, business.id)[ledger.PAYABLES] == D("2000.00")
    expenses.pay_expense(session, business, exp, via="bank", when=NOV)
    bals = ledger.balances(session, business.id)
    assert bals[ledger.PAYABLES] == 0 and bals[ledger.BANK] == D("-2000.00")


def _november_activity(session, business, local_customer, interstate_customer):
    expenses.add_capital(session, business, amount="500000", when=date(2026, 9, 1))
    issued(session, business, local_customer)  # CGST 9000 + SGST 9000
    issued(session, business, interstate_customer, it_services("1", "33333.33"))  # IGST 6000
    landlord = catalog.create_vendor(session, business.id, name="Kulkarni Estates",
                                     gstin=make_gstin("27", "AAFFK4321K"))
    expenses.record_expense(session, business, category="rent", taxable_amount="50000", gst_rate=18,
                            vendor_id=landlord.id, when=NOV)  # ITC CGST 4500 + SGST 4500


def test_gstr3b_set_off_and_settlement(session, business, local_customer, interstate_customer):
    _november_activity(session, business, local_customer, interstate_customer)
    summary = gst_returns.gstr3b(session, business, "2026-11")
    assert summary["outward_taxable_supplies"]["taxable_value"] == D("133333.33")
    assert summary["itc_available"] == {"igst": 0, "cgst": D("4500.00"), "sgst": D("4500.00")}
    assert summary["set_off"]["cash_payable"] == {"igst": D("6000.00"), "cgst": D("4500.00"), "sgst": D("4500.00")}
    assert summary["net_cash_payable"] == D("15000.00")
    assert summary["due_date"] == date(2026, 12, 20)

    with pytest.raises(FinanceError, match="after that month"):
        gst_returns.settle(session, business, "2026-11", paid_on=date(2026, 11, 30))
    gst_returns.settle(session, business, "2026-11", paid_on=date(2026, 12, 18))
    bals = ledger.balances(session, business.id)
    for code in (*gst_returns.OUTPUT_ACCOUNTS.values(), *gst_returns.INPUT_ACCOUNTS.values()):
        assert bals[code] == 0
    with pytest.raises(FinanceError, match="in order"):
        gst_returns.settle(session, business, "2026-11", paid_on=date(2026, 12, 19))
    assert_books_balance(session, business)


def test_late_settlement_is_not_charged_again_next_month(session, business, local_customer, interstate_customer):
    _november_activity(session, business, local_customer, interstate_customer)
    gst_returns.settle(session, business, "2026-11", paid_on=date(2027, 1, 5))  # paid after December ended
    december = gst_returns.gstr3b(session, business, "2026-12")
    assert december["net_cash_payable"] == 0


def test_gstr1_classifies_b2b_b2cl_b2cs(session, business, local_customer):
    walk_in = catalog.create_customer(session, business.id, name="Walk-in Delhi", state_code="07")
    issued(session, business, local_customer)
    issued(session, business, walk_in)  # unregistered, inter-state, 1,18,000 > 1 lakh -> B2CL
    issued(session, business, walk_in, [LineInput("Notebooks", "4820", D("100"), D("40"))])  # small -> B2CS
    report = gst_returns.gstr1(session, business, "2026-11")
    assert [row["customer"] for row in report["b2b"]] == ["Patil Retail Pvt Ltd"]
    assert len(report["b2cl"]) == 1
    assert report["b2cs"] == [{"place_of_supply": "07", "rate": D("5.00"), "taxable_value": D("4000.00"),
                               "igst": D("200.00"), "cgst": 0, "sgst": 0}]
    assert report["documents"]["total"] == 3
    assert {(r["hsn"], r["taxable_value"]) for r in report["hsn_summary"]} == {
        ("998314", D("200000.00")), ("4820", D("4000.00"))}


def test_statements_agree(session, business, local_customer, interstate_customer):
    _november_activity(session, business, local_customer, interstate_customer)
    pnl = reports.profit_and_loss(session, business.id, date(2026, 11, 1), date(2026, 11, 30))
    # Sales 1,33,333.33 + round off -0.33 ; rent 50,000.
    assert pnl["total_income"] == D("133333.00") and pnl["total_expenses"] == D("50000.00")
    assert pnl["net_profit"] == D("83333.00")
    flow = reports.cash_flow(session, business.id, date(2026, 11, 1), date(2026, 11, 30))
    assert flow["opening_balance"] == D("500000.00")
    assert flow["outflows"] == {"Payments for expenses": D("59000.00")}
    assert flow["closing_balance"] == D("441000.00")
    aging = reports.receivables_aging(session, business.id, date(2026, 12, 10))
    assert aging["total"] == D("157333.00")
    assert aging["buckets"]["1-30"] == D("157333.00")  # due 25 Nov, 15 days late
    assert_books_balance(session, business)


def test_snapshot_and_affordability(session, business, local_customer, interstate_customer):
    _november_activity(session, business, local_customer, interstate_customer)
    snap = insights.snapshot(session, business, as_of=date(2026, 12, 16))
    assert snap["cash_and_bank"] == D("441000.00")
    assert snap["obligations"]["gst_payable"] == D("15000.00")
    assert snap["avg_monthly_expenses"] == D("16666.67")
    assert any("overdue" in a["message"] for a in snap["alerts"])
    assert any("GSTR-3B" in a["message"] for a in snap["alerts"])

    # Reserve = 2 x 16,666.67; free cash = 4,41,000 - 15,000 - 33,333.34 = 3,92,666.66
    ok = insights.affordability(session, business, "300000", "Diwali ad campaign", as_of=date(2026, 12, 16))
    assert ok["verdict"] == "affordable" and ok["free_cash"] == D("392666.66")
    assert insights.affordability(session, business, "400000", as_of=date(2026, 12, 16))["verdict"] == "risky"
    assert insights.affordability(session, business, "430000", as_of=date(2026, 12, 16))["verdict"] == "not_affordable"
    with pytest.raises(FinanceError, match="positive"):
        insights.affordability(session, business, "-5")
    promised = insights.affordability(session, business, "300000", as_of=date(2026, 12, 16),
                                      other_commitments={"live_campaign_budgets": D("100000")})
    assert promised["verdict"] == "risky" and promised["total_committed"] == D("115000.00")


def test_send_invoice_requires_human_token(session, business, local_customer):
    draft = invoices.create_draft(session, business, customer_id=local_customer.id, lines=it_services(),
                                  issue_date=NOV)
    action, token = approvals.request_send_invoice(session, business, draft)
    assert draft.status == "draft" and "1,18,000.00" in action.summary
    with pytest.raises(ApprovalError, match="Invalid"):
        approvals.approve(session, business, action.id, "guess")

    done = approvals.approve(session, business, action.id, token)
    assert done.status == "executed", done.result
    assert draft.status == "issued" and draft.sent_at is not None
    outbox = list(get_settings().outbox_dir.glob("*.eml"))
    assert len(outbox) == 1
    eml = outbox[0].read_bytes()
    assert b"ap@patilretail.in" in eml and b"INV_26-27_0001.pdf" in eml
    with pytest.raises(ApprovalError, match="already executed"):
        approvals.approve(session, business, action.id, token)


def test_failed_action_rolls_back_its_effects(session, business, local_customer, monkeypatch):
    draft = invoices.create_draft(session, business, customer_id=local_customer.id, lines=it_services(),
                                  issue_date=NOV)
    action, token = approvals.request_send_invoice(session, business, draft)

    def smtp_down(_):
        raise ConnectionError("SMTP unreachable")

    monkeypatch.setattr(approvals.dispatch, "send_email", smtp_down)
    result = approvals.approve(session, business, action.id, token)
    assert result.status == "failed" and "SMTP" in result.result["error"]
    assert invoices.get_invoice(session, business.id, draft.id).status == "draft"
    assert all(v == 0 for v in ledger.balances(session, business.id).values())


def test_expired_and_rejected_approvals(session, business):
    action, token = approvals.request_hsn_rate(session, business, "998311", 18, "Management consulting")
    session.get(PendingAction, action.id).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(ApprovalError, match="expired"):
        approvals.approve(session, business, action.id, token)

    action, token = approvals.request_hsn_rate(session, business, "998311", 18)
    approvals.reject(session, business, action.id, token)
    with pytest.raises(UnknownHSNError):
        catalog.get_hsn_rate(session, business.id, "998311")

    action, token = approvals.request_hsn_rate(session, business, "998311", 18)
    approvals.approve(session, business, action.id, token)
    assert catalog.get_hsn_rate(session, business.id, "998311").rate == D("18.00")
