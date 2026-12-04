"""Exact rupee arithmetic and Indian-style formatting."""

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

PAISA = Decimal("0.01")
ZERO = Decimal("0.00")


def D(value) -> Decimal:
    """Convert to Decimal without inheriting binary-float noise (0.1 -> 0.1, not 0.1000000000000000055)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(str(value).replace(",", "").strip())


def q(value) -> Decimal:
    return D(value).quantize(PAISA, rounding=ROUND_HALF_UP)


def round_rupee(value) -> Decimal:
    return D(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP).quantize(PAISA)


def fy_start(d: date) -> date:
    """Indian financial year runs April to March."""
    return date(d.year if d.month >= 4 else d.year - 1, 4, 1)


def fy_label(d: date) -> str:
    start = fy_start(d).year
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def inr(value) -> str:
    """Format with Indian digit grouping: 1234567.5 -> '12,34,567.50'."""
    amount = q(value)
    sign = "-" if amount < 0 else ""
    whole, frac = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"{sign}{whole}.{frac}"


# A rupee amount large enough to need grouping: "₹118,000", "₹ 1,18,000.00", "₹300000.5".
_RUPEE_AMOUNT = re.compile(r"₹(\s?)(\d{1,3}(?:,\d{2,3})+|\d{4,})(\.\d{1,2})?(?!\d|,\d)")


def indian_grouping(text: str) -> str:
    """Rewrite ₹ amounts in free text into lakh/crore grouping, keeping the digits exactly."""
    def fix(match: re.Match) -> str:
        space, whole, frac = match.group(1), match.group(2).replace(",", ""), match.group(3) or ""
        grouped = inr(whole).rsplit(".", 1)[0]
        return f"₹{space}{grouped}{frac}"

    return _RUPEE_AMOUNT.sub(fix, text)


_ONES = (
    "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen "
    "Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen"
).split()
_TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_thousand(n: int) -> str:
    words = []
    if n >= 100:
        words.append(f"{_ONES[n // 100]} Hundred")
        n %= 100
    if n >= 20:
        words.append(_TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else ""))
    elif n:
        words.append(_ONES[n])
    return " ".join(words)


def _integer_words(n: int) -> str:
    if n == 0:
        return "Zero"
    parts = []
    for size, name in ((10**7, "Crore"), (10**5, "Lakh"), (10**3, "Thousand")):
        if n >= size:
            # Above 99 crore the crore count itself is spelled recursively.
            count = n // size
            parts.append(f"{_integer_words(count) if count >= 1000 else _below_thousand(count)} {name}")
            n %= size
    if n:
        parts.append(_below_thousand(n))
    return " ".join(parts)


def amount_in_words(value) -> str:
    amount = q(value)
    rupees = int(amount)
    paise = int((amount - rupees) * 100)
    text = f"Rupees {_integer_words(rupees)}"
    if paise:
        text += f" and {_integer_words(paise)} Paise"
    return text + " Only"
