"""Deterministic GST engine. LLMs never compute tax; they call into this module."""

import re
from dataclasses import dataclass
from decimal import Decimal

from archon.finance.errors import FinanceError
from archon.finance.money import D, q

STATE_CODES = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
}

# Union territories without a legislature levy UTGST in place of SGST on intra-state supplies.
UTGST_STATES = {"04", "26", "31", "35", "38", "97"}

# Every slab GST has used, including legacy 12%/28% (pre GST 2.0) and the 40% slab added in Sept 2025.
VALID_RATES = {D(r) for r in ("0", "0.1", "0.25", "1", "1.5", "3", "5", "6", "7.5", "12", "18", "28", "40")}

_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_HSN_RE = re.compile(r"^(\d{4}|\d{6}|\d{8})$")


def gstin_checksum(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        product = _GSTIN_CHARS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _GSTIN_CHARS[(36 - total % 36) % 36]


def validate_gstin(gstin: str) -> str:
    value = gstin.strip().upper()
    if not _GSTIN_RE.match(value):
        raise FinanceError(f"GSTIN {gstin!r} is not in the 15-character GSTIN format")
    if value[:2] not in STATE_CODES:
        raise FinanceError(f"GSTIN {gstin!r} has unknown state code {value[:2]}")
    if gstin_checksum(value[:14]) != value[14]:
        raise FinanceError(f"GSTIN {gstin!r} fails the checksum; check for a typo")
    return value


def validate_state_code(code: str) -> str:
    code = code.strip().zfill(2)
    if code not in STATE_CODES:
        raise FinanceError(f"Unknown GST state code {code!r}")
    return code


def validate_hsn(code: str) -> str:
    code = code.strip().replace(" ", "")
    if not _HSN_RE.match(code):
        raise FinanceError(f"HSN/SAC {code!r} must be 4, 6 or 8 digits")
    return code


def validate_rate(rate) -> Decimal:
    value = D(rate)
    if value not in VALID_RATES:
        raise FinanceError(f"{rate}% is not a GST slab; valid slabs are {sorted(VALID_RATES)}")
    return value.quantize(Decimal("0.01"))


def second_tax_label(state_code: str) -> str:
    return "UTGST" if state_code in UTGST_STATES else "SGST"


@dataclass(frozen=True)
class TaxBreakup:
    taxable_value: Decimal
    rate: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal

    @property
    def total_tax(self) -> Decimal:
        return self.cgst + self.sgst + self.igst

    @property
    def total(self) -> Decimal:
        return self.taxable_value + self.total_tax


def compute_tax(taxable_value, rate, inter_state: bool) -> TaxBreakup:
    """Intra-state supply splits the rate equally into CGST + SGST/UTGST; inter-state levies IGST.

    The two halves are rounded individually and the total is their sum, so CGST + SGST
    always equals the tax shown, with no stray paisa.
    """
    taxable = q(taxable_value)
    rate = validate_rate(rate)
    if taxable < 0:
        raise FinanceError("Taxable value cannot be negative")
    if inter_state:
        return TaxBreakup(taxable, rate, q(0), q(0), q(taxable * rate / 100))
    half = q(taxable * rate / 200)
    return TaxBreakup(taxable, rate, half, half, q(0))
