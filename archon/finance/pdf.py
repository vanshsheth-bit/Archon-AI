"""Invoice HTML (Jinja2) -> PDF. WeasyPrint when its system libraries exist, xhtml2pdf otherwise."""

import io
import logging
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from archon.core.config import get_settings
from archon.finance.gst import STATE_CODES, second_tax_label
from archon.finance.models import Business, Invoice
from archon.finance.money import amount_in_words, inr

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(["html"]),
)
_env.filters["nl2br"] = lambda text: Markup("<br>").join(escape(line) for line in (text or "").splitlines())


def render_invoice_html(business: Business, invoice: Invoice) -> str:
    return _env.get_template("invoice.html").render(
        business=business,
        invoice=invoice,
        customer=invoice.customer,
        states=STATE_CODES,
        sgst_label=second_tax_label(invoice.place_of_supply),
        words=amount_in_words(invoice.grand_total),
        inr=inr,
    )


def html_to_pdf(html: str) -> bytes:
    try:
        from weasyprint import HTML  # needs Pango; missing on stock Windows
    except (ImportError, OSError):
        return _xhtml2pdf(html)
    return HTML(string=html).write_pdf()


def _xhtml2pdf(html: str) -> bytes:
    from xhtml2pdf import pisa

    # It warns about every CSS property it skips (e.g. border-collapse), which WeasyPrint does use.
    logging.getLogger("xhtml2pdf").setLevel(logging.ERROR)
    buffer = io.BytesIO()
    if pisa.CreatePDF(html, dest=buffer, encoding="utf-8").err:
        raise RuntimeError("PDF rendering failed")
    return buffer.getvalue()


def invoice_filename(invoice: Invoice) -> str:
    return re.sub(r"[^A-Za-z0-9-]+", "_", invoice.number or f"draft-{invoice.id}") + ".pdf"


def render_invoice_pdf(business: Business, invoice: Invoice) -> bytes:
    return html_to_pdf(render_invoice_html(business, invoice))


def save_invoice_pdf(business: Business, invoice: Invoice) -> Path:
    path = get_settings().pdf_dir / str(business.id) / invoice_filename(invoice)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_invoice_pdf(business, invoice))
    return path
