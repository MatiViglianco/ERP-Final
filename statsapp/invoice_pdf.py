"""PDF de un comprobante autorizado, con el codigo QR que exige ARCA (RG 4892).

El QR apunta a https://www.afip.gob.ar/fe/qr/?p=<json en base64> con los datos del
comprobante, para que cualquiera pueda verificarlo en ARCA.
"""

import base64
import io
import json
from decimal import Decimal

from django.conf import settings
from django.core import signing
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from .arca_services import arca_cuit, invoice_receiver
from .fiscal_receivers import DOC_TYPE_ANONYMOUS, format_doc_number, voucher_letter

QR_BASE_URL = 'https://www.afip.gob.ar/fe/qr/?p='
PUBLIC_PDF_SALT = 'statsapp.invoice-pdf'

VOUCHER_NAMES = {
    1: 'FACTURA', 3: 'NOTA DE CREDITO', 6: 'FACTURA', 7: 'NOTA DE DEBITO', 8: 'NOTA DE CREDITO',
    11: 'FACTURA', 13: 'NOTA DE CREDITO',
}


def public_pdf_token(invoice):
    return signing.dumps(str(invoice.id), salt=PUBLIC_PDF_SALT)


def invoice_from_public_token(token):
    """Devuelve el id de factura del token, o None si es invalido."""
    try:
        return signing.loads(token, salt=PUBLIC_PDF_SALT)
    except signing.BadSignature:
        return None


def pdf_filename(invoice):
    letter = voucher_letter(invoice.voucher_type) or ''
    name = VOUCHER_NAMES.get(invoice.voucher_type, 'COMPROBANTE').title().replace(' ', '')
    number = f'{invoice.point_of_sale:05d}-{(invoice.voucher_number or 0):08d}'
    return f'{name}{letter}_{number}.pdf'


def qr_url(invoice):
    receiver = invoice_receiver(invoice)
    payload = {
        'ver': 1,
        'fecha': invoice.issue_date.isoformat(),
        'cuit': int(arca_cuit() or 0),
        'ptoVta': int(invoice.point_of_sale),
        'tipoCmp': int(invoice.voucher_type),
        'nroCmp': int(invoice.voucher_number or 0),
        'importe': float(invoice.total_amount),
        'moneda': 'PES',
        'ctz': 1,
        'tipoDocRec': int(receiver['doc_type']),
        'nroDocRec': int(receiver['doc_number']),
        'tipoCodAut': 'E',
        'codAut': int(invoice.cae) if (invoice.cae or '').isdigit() else 0,
    }
    encoded = base64.b64encode(json.dumps(payload, separators=(',', ':')).encode('utf-8')).decode('ascii')
    return QR_BASE_URL + encoded


def _issuer_address(invoice):
    """Domicilio comercial del local que emitio la factura (el de su punto de venta)."""
    branch = invoice.branch
    if branch is not None and branch.fiscal_address and branch.point_of_sale == invoice.point_of_sale:
        return branch.fiscal_address
    return getattr(settings, 'ARCA_ISSUER_ADDRESS', '')


def _money(value):
    number = Decimal(value or 0).quantize(Decimal('0.01'))
    text = f'{number:,.2f}'
    return '$ ' + text.replace(',', 'X').replace('.', ',').replace('X', '.')


def _date(value):
    return value.strftime('%d/%m/%Y') if value else '-'


def _format_cuit(value):
    digits = ''.join(char for char in str(value or '') if char.isdigit())
    return f'{digits[:2]}-{digits[2:10]}-{digits[10:]}' if len(digits) == 11 else digits


def _wrap(pdf, text, width, font='Helvetica', size=9):
    words = str(text or '').split()
    lines, current = [], ''
    for word in words:
        candidate = f'{current} {word}'.strip()
        if pdf.stringWidth(candidate, font, size) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or ['']


def render_invoice_pdf(invoice):
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    margin = 15 * mm
    letter = voucher_letter(invoice.voucher_type) or '-'
    receiver = invoice_receiver(invoice)
    vat_rate = (invoice.meta or {}).get('vat_rate') or getattr(settings, 'ARCA_DEFAULT_VAT_RATE', '10.5')
    title = VOUCHER_NAMES.get(invoice.voucher_type, 'COMPROBANTE')
    pdf.setTitle(f'{title} {letter} {invoice.point_of_sale:05d}-{(invoice.voucher_number or 0):08d}')

    # Encabezado: emisor a la izquierda, letra al centro, datos del comprobante a la derecha.
    top = height - margin
    header_height = 42 * mm
    pdf.setStrokeColor(colors.black)
    pdf.rect(margin, top - header_height, width - 2 * margin, header_height)
    middle = width / 2
    box = 14 * mm
    pdf.line(middle, top - header_height, middle, top - box - 5 * mm)
    pdf.rect(middle - box / 2, top - box, box, box, fill=0)
    pdf.setFont('Helvetica-Bold', 26)
    pdf.drawCentredString(middle, top - 10 * mm, letter)
    pdf.setFont('Helvetica', 6)
    pdf.drawCentredString(middle, top - box - 3 * mm, f'COD. {int(invoice.voucher_type):02d}')

    issuer_name = getattr(settings, 'ARCA_ISSUER_NAME', '') or 'Emisor'
    name_width = middle - margin - 12 * mm
    # Una razon social larga (sociedades) se achica para entrar completa en el encabezado.
    for size, max_lines in ((12, 2), (10, 3), (8.5, 4)):
        name_lines = _wrap(pdf, issuer_name, name_width, 'Helvetica-Bold', size)
        if len(name_lines) <= max_lines:
            break
    name_lines = name_lines[:max_lines]
    pdf.setFont('Helvetica-Bold', size)
    y = top - 9 * mm
    for line in name_lines:
        pdf.drawString(margin + 4 * mm, y, line)
        y -= size * 0.42 * mm
    y -= 1 * mm
    pdf.setFont('Helvetica', 8.5)
    for line in [
        *(_wrap(pdf, _issuer_address(invoice), middle - margin - 12 * mm, 'Helvetica', 8.5)[:2]),
        getattr(settings, 'ARCA_ISSUER_VAT_CONDITION', 'IVA Responsable Inscripto'),
    ]:
        if line:
            pdf.drawString(margin + 4 * mm, y, line)
            y -= 4.2 * mm

    right = middle + 10 * mm
    pdf.setFont('Helvetica-Bold', 13)
    pdf.drawString(right, top - 9 * mm, title)
    pdf.setFont('Helvetica', 8.5)
    details = [
        ('Punto de venta', f'{invoice.point_of_sale:05d}'),
        ('Comp. Nro', f'{(invoice.voucher_number or 0):08d}'),
        ('Fecha de emision', _date(invoice.issue_date)),
        ('CUIT', _format_cuit(arca_cuit())),
        ('Ingresos Brutos', getattr(settings, 'ARCA_ISSUER_GROSS_INCOME', '') or '-'),
        ('Inicio de actividades', getattr(settings, 'ARCA_ISSUER_START_DATE', '') or '-'),
    ]
    y = top - 15 * mm
    for label, value in details:
        pdf.drawString(right, y, f'{label}:')
        pdf.drawRightString(width - margin - 4 * mm, y, value)
        y -= 4.3 * mm

    # Receptor.
    block_top = top - header_height - 3 * mm
    block_height = 22 * mm
    pdf.rect(margin, block_top - block_height, width - 2 * margin, block_height)
    pdf.setFont('Helvetica', 8.5)
    doc_type = int(receiver['doc_type'])
    doc_label = {80: 'CUIT', 96: 'DNI'}.get(doc_type, 'Documento')
    doc_value = format_doc_number(doc_type, receiver['doc_number']) if doc_type != DOC_TYPE_ANONYMOUS else '-'
    sale_condition = 'Cuenta corriente' if invoice.source == 'account' else 'Contado'
    rows = [
        (f'{doc_label}:', doc_value, 'Condicion frente al IVA:', receiver.get('vat_condition_label') or '-'),
        ('Apellido y nombre / Razon social:', receiver.get('name') or 'Consumidor final', '', ''),
        ('Domicilio:', receiver.get('address') or '-', 'Condicion de venta:', sale_condition),
    ]
    y = block_top - 6 * mm
    for label, value, label2, value2 in rows:
        pdf.setFont('Helvetica-Bold', 8.5)
        pdf.drawString(margin + 4 * mm, y, label)
        pdf.setFont('Helvetica', 8.5)
        pdf.drawString(margin + 4 * mm + pdf.stringWidth(label, 'Helvetica-Bold', 8.5) + 2 * mm, y, str(value)[:70])
        if label2:
            pdf.setFont('Helvetica-Bold', 8.5)
            pdf.drawString(middle + 10 * mm, y, label2)
            pdf.setFont('Helvetica', 8.5)
            pdf.drawString(middle + 10 * mm + pdf.stringWidth(label2, 'Helvetica-Bold', 8.5) + 2 * mm, y, str(value2)[:40])
        y -= 6 * mm

    # Detalle.
    table_top = block_top - block_height - 4 * mm
    columns = [margin + 2 * mm, width - margin - 72 * mm, width - margin - 46 * mm, width - margin - 2 * mm]
    pdf.setFillColor(colors.HexColor('#eeeeee'))
    pdf.rect(margin, table_top - 7 * mm, width - 2 * margin, 7 * mm, fill=1, stroke=1)
    pdf.setFillColor(colors.black)
    pdf.setFont('Helvetica-Bold', 8.5)
    pdf.drawString(columns[0], table_top - 5 * mm, 'Descripcion')
    pdf.drawRightString(columns[1] + 14 * mm, table_top - 5 * mm, 'Cantidad')
    pdf.drawRightString(columns[2] + 20 * mm, table_top - 5 * mm, 'Alic. IVA')
    pdf.drawRightString(columns[3], table_top - 5 * mm, 'Subtotal c/IVA' if letter == 'A' else 'Subtotal')
    y = table_top - 12 * mm
    pdf.setFont('Helvetica', 8.5)
    rate_label = f"{str(vat_rate).replace('.', ',')}%"
    for line in invoice.lines.all().order_by('id'):
        for index, text in enumerate(_wrap(pdf, line.description, columns[1] - columns[0] - 4 * mm)):
            pdf.drawString(columns[0], y, text)
            if index == 0:
                quantity = Decimal(line.quantity).normalize()
                pdf.drawRightString(columns[1] + 14 * mm, y, f'{quantity:f}'.replace('.', ','))
                pdf.drawRightString(columns[2] + 20 * mm, y, rate_label)
                pdf.drawRightString(columns[3], y, _money(line.total))
            y -= 5 * mm
        if y < 80 * mm:
            pdf.showPage()
            y = height - margin
            pdf.setFont('Helvetica', 8.5)

    # Totales.
    totals_top = 72 * mm
    pdf.line(margin, totals_top + 4 * mm, width - margin, totals_top + 4 * mm)
    y = totals_top
    label_x = width - margin - 60 * mm
    if letter == 'A':
        totals = [
            ('Importe neto gravado', invoice.net_amount),
            (f'IVA {rate_label}', invoice.vat_amount),
        ]
    else:
        totals = []
    for label, value in totals:
        pdf.setFont('Helvetica', 9)
        pdf.drawString(label_x, y, f'{label}:')
        pdf.drawRightString(width - margin - 2 * mm, y, _money(value))
        y -= 5 * mm
    pdf.setFont('Helvetica-Bold', 11)
    pdf.drawString(label_x, y, 'Importe total:')
    pdf.drawRightString(width - margin - 2 * mm, y, _money(invoice.total_amount))
    if letter == 'B':
        # Regimen de Transparencia Fiscal al Consumidor (Ley 27.743).
        pdf.setFont('Helvetica', 8)
        pdf.drawString(margin + 2 * mm, totals_top, 'Regimen de Transparencia Fiscal al Consumidor (Ley 27.743)')
        pdf.drawString(margin + 2 * mm, totals_top - 4.5 * mm, f'IVA contenido: {_money(invoice.vat_amount)}')

    # Pie: QR, CAE y vencimiento.
    if invoice.cae:
        size = 32 * mm
        widget = QrCodeWidget(qr_url(invoice))
        x1, y1, x2, y2 = widget.getBounds()
        drawing = Drawing(size, size, transform=[size / (x2 - x1), 0, 0, size / (y2 - y1), 0, 0])
        drawing.add(widget)
        renderPDF.draw(drawing, pdf, margin, margin)
        pdf.setFont('Helvetica-Bold', 9)
        pdf.drawString(margin + size + 6 * mm, margin + 22 * mm, 'Comprobante autorizado por ARCA')
        pdf.setFont('Helvetica', 9)
        pdf.drawString(margin + size + 6 * mm, margin + 16 * mm, f'CAE: {invoice.cae}')
        pdf.drawString(margin + size + 6 * mm, margin + 11 * mm, f'Vencimiento del CAE: {_date(invoice.cae_due_date)}')
        if (invoice.provider_result or {}).get('provider') == 'mock':
            pdf.setFont('Helvetica-Bold', 9)
            pdf.setFillColor(colors.red)
            pdf.drawString(margin + size + 6 * mm, margin + 5 * mm, 'SIMULADO: sin validez fiscal')
            pdf.setFillColor(colors.black)

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
