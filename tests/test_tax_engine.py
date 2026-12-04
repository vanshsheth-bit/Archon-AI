from decimal import Decimal

import pytest

from archon.finance.errors import FinanceError
from archon.finance.gst import compute_tax, validate_gstin
from archon.finance.gst_returns import set_off
from archon.finance.money import amount_in_words, fy_label, indian_grouping, inr
from archon.finance.tds import compute_tds
from datetime import date

D = Decimal


def test_intra_state_splits_into_equal_cgst_sgst():
    tax = compute_tax("100000", 18, inter_state=False)
    assert (tax.cgst, tax.sgst, tax.igst, tax.total) == (D("9000.00"), D("9000.00"), D("0.00"), D("118000.00"))


def test_inter_state_levies_igst_only():
    tax = compute_tax("33333.33", 18, inter_state=True)
    assert (tax.cgst, tax.sgst, tax.igst) == (D("0.00"), D("0.00"), D("6000.00"))


def test_halves_rounded_individually_so_they_always_sum_to_the_total():
    tax = compute_tax("100.05", 5, inter_state=False)  # 2.5% of 100.05 = 2.50125
    assert tax.cgst == tax.sgst == D("2.50")
    assert tax.total_tax == D("5.00")


def test_float_inputs_do_not_leak_binary_noise():
    assert compute_tax(0.1 + 0.2, 18, inter_state=True).taxable_value == D("0.30")


@pytest.mark.parametrize("rate", ["17", "81", "-5"])
def test_non_slab_rates_are_rejected(rate):
    with pytest.raises(FinanceError):
        compute_tax("100", rate, inter_state=False)


def test_gstin_checksum():
    assert validate_gstin(" 27aapfu0939f1zv ") == "27AAPFU0939F1ZV"
    with pytest.raises(FinanceError, match="checksum"):
        validate_gstin("27AAPFU0939F1ZW")
    with pytest.raises(FinanceError, match="state code"):
        validate_gstin("99AAPFU0939F1ZV")


def test_indian_formatting_and_words():
    assert inr("12345678.5") == "1,23,45,678.50"
    assert inr("-100000") == "-1,00,000.00"
    assert amount_in_words("118000.50") == "Rupees One Lakh Eighteen Thousand and Fifty Paise Only"
    assert fy_label(date(2027, 3, 31)) == "26-27" and fy_label(date(2027, 4, 1)) == "27-28"


def test_rupee_amounts_in_text_get_indian_grouping():
    text = "Total ₹118,000.00, cash ₹ 300000, dues ₹1,18,000, budget ₹1.5 lakh, rate 18%, FY 2026"
    assert indian_grouping(text) == (
        "Total ₹1,18,000.00, cash ₹ 3,00,000, dues ₹1,18,000, budget ₹1.5 lakh, rate 18%, FY 2026")
    assert indian_grouping("₹12,345,678.5 and ₹999") == "₹1,23,45,678.5 and ₹999"


def test_tds_194c_catches_up_on_backlog_when_annual_limit_is_crossed():
    kwargs = dict(payee_is_individual=False, payee_has_pan=True)
    assert not compute_tds("194C", "25000", paid_this_fy="75000", untaxed_this_fy="75000", **kwargs).applicable
    crossing = compute_tds("194C", "10000", paid_this_fy="100000", untaxed_this_fy="100000", **kwargs)
    assert (crossing.base, crossing.amount) == (D("110000.00"), D("2200.00"))
    after = compute_tds("194C", "5000", paid_this_fy="110000", untaxed_this_fy="0", **kwargs)
    assert (after.base, after.amount) == (D("5000.00"), D("100.00"))


def test_tds_single_payment_threshold_and_no_pan_rate():
    big = compute_tds("194C", "40000", payee_is_individual=True, payee_has_pan=False)
    assert big.rate == D("20") and big.amount == D("8000.00")
    assert not compute_tds("194J", "50000", payee_is_individual=True, payee_has_pan=True).applicable
    assert compute_tds("194J", "50001", payee_is_individual=True, payee_has_pan=True).amount == D("5000.00")


def test_set_off_follows_rule_88a_order():
    z = D("0")
    result = set_off({"igst": D("1000"), "cgst": D("5000"), "sgst": D("5000")},
                     {"igst": D("4000"), "cgst": D("1000"), "sgst": z})
    # IGST credit: 1000 vs IGST, 3000 vs CGST. CGST credit then covers 1000 more of CGST.
    assert result["cash_payable"] == {"igst": z, "cgst": D("1000"), "sgst": D("5000")}
    assert result["credit_carried_forward"] == {"igst": z, "cgst": z, "sgst": z}


def test_cgst_credit_never_pays_sgst():
    z = D("0")
    result = set_off({"igst": z, "cgst": z, "sgst": D("500")}, {"igst": z, "cgst": D("800"), "sgst": z})
    assert result["cash_payable"]["sgst"] == D("500")
    assert result["credit_carried_forward"]["cgst"] == D("800")
