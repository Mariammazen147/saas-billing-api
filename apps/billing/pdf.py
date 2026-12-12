"""Renders an invoice as a PDF with ReportLab."""

from decimal import Decimal
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .models import Invoice
from .money import MINOR_UNIT_EXPONENT, format_money, to_major


def format_unit_price(unit_amount: Decimal, currency: str) -> str:
    """Two decimals normally, more for fractional metered prices (0.25 piastres -> 0.0025)."""
    value = Decimal(unit_amount).scaleb(-MINOR_UNIT_EXPONENT[currency])
    cents = value.quantize(Decimal("0.01"))
    return f"{cents:,}" if value == cents else f"{value.normalize():f}"


def render_invoice_pdf(invoice: Invoice) -> bytes:
    styles = getSampleStyleSheet()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, title=f"Invoice {invoice}", leftMargin=20 * mm, rightMargin=20 * mm, topMargin=20 * mm
    )

    def date_or_dash(value):
        return value.strftime("%d %b %Y") if value else "-"

    header = [
        Paragraph(f"<b>{invoice.tenant.name}</b>", styles["Title"]),
        Paragraph(f"Invoice <b>{invoice.number or 'DRAFT'}</b> &nbsp; Status: {invoice.status.upper()}", styles["Normal"]),
        Paragraph(f"Issued: {date_or_dash(invoice.issued_at)} &nbsp; Due: {date_or_dash(invoice.due_date)}", styles["Normal"]),
        Spacer(1, 6 * mm),
        Paragraph("<b>Bill to</b>", styles["Normal"]),
        Paragraph(f"{invoice.customer.name}<br/>{invoice.customer.email}", styles["Normal"]),
        Spacer(1, 8 * mm),
    ]

    rows = [["Description", "Qty", "Unit price", f"Amount ({invoice.currency})"]]
    for line in invoice.lines.all():
        rows.append(
            [
                Paragraph(line.description, styles["Normal"]),
                str(line.quantity),
                format_unit_price(line.unit_amount, invoice.currency),
                f"{to_major(line.amount, invoice.currency):,}",
            ]
        )
    rows.append(["", "", "Total", format_money(invoice.total, invoice.currency)])

    table = Table(rows, colWidths=[85 * mm, 15 * mm, 30 * mm, 40 * mm], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 1), (-1, -2), 0.25, colors.lightgrey),
                ("FONTNAME", (2, -1), (-1, -1), "Helvetica-Bold"),
                ("LINEABOVE", (2, -1), (-1, -1), 1, colors.black),
            ]
        )
    )

    doc.build([*header, table])
    return buffer.getvalue()
