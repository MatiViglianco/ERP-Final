"""Fecha de emision de un comprobante: facturar hacia atras dentro de lo que ARCA permite.

Reglas de WSFEv1 (manual del desarrollador, validacion 10016) para Concepto 1 (productos):
- La fecha (CbteFch) debe estar entre N-5 y N+5, siendo N el dia en que se pide el CAE,
  sin pasarse del mes de presentacion. Las notas de credito tambien, hasta N-5.
- Debe ser mayor o igual a la del ultimo comprobante emitido para ese tipo y punto de
  venta (aunque lo haya emitido otro sistema que comparte el punto de venta).

El ERP solo factura hoy o hacia atras (no a futuro). La fecha pedida se guarda en
``meta['requested_issue_date']`` y se resuelve al pedir el CAE:
- ``meta['date_policy'] == 'strict'``: si ya no se puede usar, la factura falla con el motivo.
- ``'adjust'`` (cupones con la fecha de la venta): se corre a la fecha mas antigua permitida.
"""

from datetime import date, timedelta

from django.conf import settings
from django.utils import timezone

from .models import Invoice

BACKDATE_DAYS = 5
STRICT = 'strict'
ADJUST = 'adjust'


class IssueDateError(ValueError):
    pass


def _today():
    return timezone.localdate()


def parse_requested_date(value):
    """Valida la fecha pedida por la persona. None = hoy."""
    if value in (None, ''):
        return None
    if isinstance(value, date):
        requested = value
    else:
        try:
            requested = date.fromisoformat(str(value)[:10])
        except ValueError as exc:
            raise IssueDateError('Fecha de factura invalida') from exc
    today = _today()
    if requested > today:
        raise IssueDateError('No se puede facturar con fecha futura')
    earliest = today - timedelta(days=BACKDATE_DAYS)
    if requested < earliest:
        raise IssueDateError(
            f'ARCA permite facturar hasta {BACKDATE_DAYS} dias atras: la fecha mas antigua posible '
            f'hoy es el {earliest.strftime("%d/%m/%Y")}'
        )
    return None if requested == today else requested


def request_date(meta, requested, policy=STRICT):
    """Agrega la fecha pedida a ``meta`` (o la quita si es hoy). Devuelve meta."""
    meta = dict(meta or {})
    if requested:
        meta['requested_issue_date'] = requested.isoformat()
        meta['date_policy'] = policy
    else:
        meta.pop('requested_issue_date', None)
        meta.pop('date_policy', None)
    return meta


def _last_voucher_wsfe(client, point_of_sale, voucher_type):
    number = client.last_authorized(point_of_sale, voucher_type)
    if not number:
        return 0, None
    found = client.get_voucher(point_of_sale, voucher_type, number) or {}
    return number, found.get('date')


def _last_voucher_local(point_of_sale, voucher_type):
    last = (
        Invoice.objects
        .filter(point_of_sale=point_of_sale, voucher_type=voucher_type, voucher_number__isnull=False)
        .order_by('-voucher_number')
        .values_list('voucher_number', 'issue_date')
        .first()
    )
    return last if last else (0, None)


def issue_date_limits(point_of_sale, voucher_type, client=None):
    """Rango de fechas que ARCA acepta hoy para ese punto de venta y tipo de comprobante."""
    today = _today()
    provider = (getattr(settings, 'ARCA_PROVIDER', 'mock') or 'mock').lower()
    if provider == 'wsfe':
        if client is None:
            from .arca_services import wsfe_client

            client = wsfe_client()
        last_number, last_date = _last_voucher_wsfe(client, point_of_sale, voucher_type)
    else:
        last_number, last_date = _last_voucher_local(point_of_sale, voucher_type)
    earliest = today - timedelta(days=BACKDATE_DAYS)
    if last_date and last_date > earliest:
        earliest = min(last_date, today)
    return {
        'today': today,
        'min_date': earliest,
        'max_date': today,
        'last_number': last_number,
        'last_date': last_date,
        'point_of_sale': int(point_of_sale),
        'voucher_type': int(voucher_type),
    }


def limits_payload(limits):
    return {
        key: (value.isoformat() if isinstance(value, date) else value)
        for key, value in limits.items()
    }


def limits_reason(limits):
    reason = f'hasta {BACKDATE_DAYS} dias atras'
    if limits['last_date'] and limits['min_date'] == limits['last_date']:
        reason = (
            f"no antes del ultimo comprobante de este tipo y punto de venta, "
            f"el n.{limits['last_number']} del {limits['last_date'].strftime('%d/%m/%Y')}"
        )
    return reason


def resolve_issue_date(invoice, client=None):
    """Fecha con la que se pide el CAE. Lanza IssueDateError si la pedida ya no es valida."""
    today = _today()
    meta = invoice.meta or {}
    raw = meta.get('requested_issue_date')
    if not raw:
        return today
    requested = date.fromisoformat(raw)
    if requested > today:
        raise IssueDateError('No se puede facturar con fecha futura')
    if requested == today:
        return today
    limits = issue_date_limits(invoice.point_of_sale, invoice.voucher_type, client=client)
    if requested >= limits['min_date']:
        return requested
    if meta.get('date_policy') == ADJUST:
        return limits['min_date']
    raise IssueDateError(
        f"ARCA no permite facturar con fecha {requested.strftime('%d/%m/%Y')}: la mas antigua posible es "
        f"el {limits['min_date'].strftime('%d/%m/%Y')} ({limits_reason(limits)})"
    )
