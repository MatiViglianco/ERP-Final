"""Importa el CSV de pagos del portal de Clover (Transacciones > Pagos > Exportar)."""
import csv
import io
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .getnet_services import (
    GetnetImportError,
    _decode_csv,
    _normalize,
    _parse_decimal,
    import_getnet_csv,
    terminal_payload,
)
from .models import GetnetTerminal, Invoice, Payment


# Encabezados normalizados (sin acentos ni mayusculas): el portal los exporta en castellano.
REQUIRED_HEADERS = {
    'fecha del pago',
    'id del pago',
    'medio de pago',
    'moneda',
    'importe',
    'resultado',
    'dispositivo',
}
MAX_ROWS = 50000
STATUS_BY_RESULT = {
    'success': Payment.Status.APPROVED,
    'fail': Payment.Status.REJECTED,
}
MONTHS = {
    'jan': 1, 'ene': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'abr': 4, 'may': 5, 'jun': 6, 'jul': 7,
    'aug': 8, 'ago': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12, 'dic': 12,
}
DATE_PATTERN = re.compile(r'^(\d{1,2})-([a-z]{3})[a-z]*\.?-(\d{4}) (\d{1,2}):(\d{2})(?: ([ap])\.? ?m\.?)?(?: [a-z]+)?$')
QR_COUPON_PATTERN = re.compile(r'cupon:\s*(\d+)')


class CloverImportError(GetnetImportError):
    pass


def _header_key(value):
    return _normalize(str(value or '').replace('º', '').replace('°', '').replace('ª', ''))


def _delimiter(text):
    first_line = text.split('\n', 1)[0]
    return ';' if first_line.count(';') > first_line.count(',') else ','


def _headers(text):
    first_row = next(csv.reader(io.StringIO(text, newline=''), delimiter=_delimiter(text)), [])
    return [_header_key(header) for header in first_row]


def _parse_payment_date(value):
    """'24-Dec-2026 10:26 AM ART': el mes puede venir en ingles o castellano."""
    match = DATE_PATTERN.match(' '.join(_normalize(value).split()))
    if not match or match.group(2) not in MONTHS:
        raise CloverImportError(f'Fecha de pago invalida: {value}')
    day, month, year, hour, minute, meridiem = match.groups()
    hour = int(hour)
    if meridiem:
        hour = hour % 12 + (12 if meridiem == 'p' else 0)
    try:
        return datetime(int(year), MONTHS[month], int(day), hour, int(minute))
    except ValueError as exc:
        raise CloverImportError(f'Fecha de pago invalida: {value}') from exc


def _cell(row, header):
    return str(row.get(header) or '').strip()


def _coupon_number(row):
    receipt = _cell(row, 'num. de recibo')
    if receipt:
        return receipt
    # Los cobros con QR traen el cupon dentro de la nota.
    match = QR_COUPON_PATTERN.search(_normalize(_cell(row, 'nota')))
    return match.group(1) if match else ''


def _safe_metadata(row, filename, operation_datetime):
    # Sin nombre del cliente ni del empleado: no hacen falta para facturar.
    return {
        'source_file': filename,
        'operated_at': operation_datetime.isoformat(),
        'provider_status': _cell(row, 'resultado'),
        'tender': _cell(row, 'medio de pago'),
        'brand': _cell(row, 'marca de la tarjeta'),
        'card_last_four': _cell(row, 'numero de tarjeta')[-4:],
        'currency': _cell(row, 'moneda'),
        'gross_amount': _cell(row, 'importe'),
        'refunded_amount': _cell(row, 'importe de la devolucion'),
        'coupon_number': _coupon_number(row),
        'batch_number': _cell(row, 'num. de lote'),
        'authorization_code': _cell(row, 'codigo de autorizacion de la tarjeta'),
        'external_transaction_id': _cell(row, 'id de pago externo'),
        'order_id': _cell(row, 'id del pedido'),
        'terminal_id': _cell(row, 'id del terminal'),
        'installments': _cell(row, 'numero de cuotas'),
    }


def _amount_and_status(row):
    """Importe neto de devoluciones. Devuelto por completo = no hay nada que facturar."""
    gross = _parse_decimal(row.get('importe'), 'Importe')
    refunded = abs(_parse_decimal(row.get('importe de la devolucion'), 'Importe de la devolucion'))
    result = _cell(row, 'resultado')
    status = STATUS_BY_RESULT.get(result.lower(), Payment.Status.NEEDS_REVIEW)
    if status == Payment.Status.APPROVED and refunded:
        if refunded >= gross:
            return gross, Payment.Status.REJECTED, 'REFUNDED'
        return gross - refunded, status, 'PARTIALLY_REFUNDED'
    return gross, status, result


def _read_rows(raw_bytes):
    if not raw_bytes:
        raise CloverImportError('El archivo Clover esta vacio')
    text = _decode_csv(raw_bytes)
    headers = _headers(text)
    missing = sorted(REQUIRED_HEADERS - set(headers))
    if missing:
        raise CloverImportError(f'Faltan columnas obligatorias: {", ".join(missing)}')
    reader = csv.DictReader(io.StringIO(text, newline=''), fieldnames=headers, delimiter=_delimiter(text))
    next(reader, None)
    rows = list(reader)
    if not rows:
        raise CloverImportError('El CSV de Clover no contiene pagos')
    if len(rows) > MAX_ROWS:
        raise CloverImportError('El CSV de Clover supera el limite de 50.000 pagos')
    payment_ids = set()
    for row_number, row in enumerate(rows, start=1):
        payment_id = _cell(row, 'id del pago')
        if not payment_id:
            raise CloverImportError(f'Pago {row_number}: falta el ID del pago')
        if payment_id in payment_ids:
            raise CloverImportError(f'El CSV contiene el pago {payment_id} repetido')
        if not _cell(row, 'dispositivo'):
            raise CloverImportError(f'Pago {row_number}: falta el dispositivo')
        if _cell(row, 'moneda').upper() != 'ARS':
            raise CloverImportError(f'Pago {row_number}: moneda no soportada ({_cell(row, "moneda")})')
        payment_ids.add(payment_id)
    return rows


def _terminals_for(rows, default_branch):
    # Se identifica por el dispositivo: los cobros con QR no informan el ID del terminal.
    codes = sorted({_cell(row, 'dispositivo') for row in rows})
    if default_branch and len(codes) != 1:
        raise CloverImportError('El archivo contiene varias terminales; asigna cada una desde Facturacion')
    terminals = {}
    for code in codes:
        terminal, _ = GetnetTerminal.objects.select_for_update().get_or_create(
            code=code,
            defaults={'branch': default_branch},
        )
        if default_branch and terminal.branch_id not in (None, default_branch.id):
            raise CloverImportError(f'La terminal {code} ya esta asignada a {terminal.branch.name}')
        device_rows = [row for row in rows if _cell(row, 'dispositivo') == code]
        terminal_id = next((_cell(row, 'id del terminal') for row in device_rows if _cell(row, 'id del terminal')), '')
        merchant = next((_cell(row, 'num. de comercio') for row in device_rows if _cell(row, 'num. de comercio')), '')
        terminal.branch = default_branch or terminal.branch
        terminal.establishment_number = merchant or terminal.establishment_number
        if terminal_id or not terminal.establishment_name:
            terminal.establishment_name = f'Clover {terminal_id}'.strip()
        terminal.last_seen_at = timezone.now()
        terminal.save(update_fields=[
            'branch', 'establishment_number', 'establishment_name', 'last_seen_at', 'updated_at',
        ])
        terminals[code] = terminal
    return terminals


@transaction.atomic
def import_clover_csv(uploaded_file, default_branch=None):
    rows = _read_rows(uploaded_file.read())
    terminals = _terminals_for(rows, default_branch)
    filename = str(getattr(uploaded_file, 'name', '') or '')[:255]
    created_count = 0
    updated_count = 0
    refunded_after_invoice = []
    totals = defaultdict(lambda: {'rows': 0, 'gross_total': Decimal('0.00')})

    for row in rows:
        payment_id = _cell(row, 'id del pago')
        terminal = terminals[_cell(row, 'dispositivo')]
        operated_at = _parse_payment_date(row.get('fecha del pago'))
        amount, status, provider_status = _amount_and_status(row)
        key = f'clover:{payment_id}'
        existing = Payment.objects.select_related('invoice').filter(idempotency_key=key).first()
        meta = dict(existing.meta or {}) if existing else {}
        meta['clover_csv'] = _safe_metadata(row, filename, operated_at)
        defaults = {
            'source': Payment.Source.CLOVER,
            'status': status,
            'provider_status': provider_status,
            'date': operated_at.date(),
            'amount': amount,
            'external_id': payment_id,
            'terminal': terminal,
            'branch': terminal.branch,
            'meta': meta,
        }
        if existing and existing.invoice and existing.invoice.status == Invoice.Status.AUTHORIZED:
            if existing.amount != amount or existing.status != status:
                # Ya se facturo por el total: se corrige con una nota de credito, no pisando el cobro.
                refunded_after_invoice.append(payment_id)
                defaults.pop('amount')
                defaults.pop('status')
        _, created = Payment.objects.update_or_create(idempotency_key=key, defaults=defaults)
        created_count += created
        updated_count += not created
        if status == Payment.Status.APPROVED:
            totals[terminal.code]['rows'] += 1
            totals[terminal.code]['gross_total'] += amount

    return {
        'detail': 'Importacion Clover completada',
        'provider': 'clover',
        'rows': len(rows),
        'created': created_count,
        'updated': updated_count,
        'refunded_after_invoice': refunded_after_invoice,
        'terminals': [
            {
                **terminal_payload(terminals[code]),
                'rows': totals[code]['rows'],
                'gross_total': float(totals[code]['gross_total']),
            }
            for code in sorted(terminals)
        ],
        'unassigned_terminals': [
            terminal_payload(terminal) for terminal in terminals.values() if not terminal.branch_id
        ],
    }


def import_pos_csv(uploaded_file, default_branch=None):
    """Detecta por los encabezados si el CSV es de Clover o de Getnet y lo importa."""
    raw_bytes = uploaded_file.read()
    uploaded_file.seek(0)
    if not raw_bytes:
        raise GetnetImportError('El archivo esta vacio')
    headers = set(_headers(_decode_csv(raw_bytes)))
    if 'id del pago' in headers:
        return import_clover_csv(uploaded_file, default_branch=default_branch)
    if 'cod. de transaccion' in headers:
        return {**import_getnet_csv(uploaded_file, default_branch=default_branch), 'provider': 'getnet'}
    raise GetnetImportError('No es un CSV de pagos de Clover ni de transacciones de Getnet')
