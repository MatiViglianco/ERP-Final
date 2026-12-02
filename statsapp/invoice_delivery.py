"""Envio de comprobantes al cliente por correo (PDF adjunto) o WhatsApp (link al PDF).

WhatsApp se abre desde el navegador (api.whatsapp.com o WhatsApp Web): el ERP arma el mensaje y el link
publico al PDF, y el envio lo confirma la persona en su WhatsApp. Cada envio queda
registrado en ``invoice.meta['sent']``.
"""

import re

from django.conf import settings
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.db import transaction as db_transaction
from django.urls import reverse
from django.utils import timezone

from .arca_services import invoice_receiver
from .fiscal_receivers import voucher_letter
from .invoice_pdf import VOUCHER_NAMES, pdf_filename, public_pdf_token, render_invoice_pdf
from .models import Invoice


class DeliveryError(ValueError):
    pass


def voucher_label(invoice):
    name = VOUCHER_NAMES.get(invoice.voucher_type, 'Comprobante').capitalize()
    letter = voucher_letter(invoice.voucher_type)
    return f"{name} {letter} {invoice.point_of_sale:05d}-{(invoice.voucher_number or 0):08d}".replace('  ', ' ')


def _require_authorized(invoice):
    if invoice.status not in (Invoice.Status.AUTHORIZED, Invoice.Status.CANCELLED) or not invoice.cae:
        raise DeliveryError('Solo se pueden enviar comprobantes autorizados por ARCA')


def public_pdf_url(invoice, request=None):
    path = reverse('billing_invoice_public_pdf', args=[public_pdf_token(invoice)])
    base = getattr(settings, 'PUBLIC_API_BASE_URL', '')
    if base:
        # PUBLIC_API_BASE_URL apunta a la raiz publica (https://api.dominio), sin /api.
        return f"{base.rstrip('/')}{path}"
    if request is not None:
        return request.build_absolute_uri(path)
    return path


def whatsapp_phone(raw_phone):
    digits = re.sub(r'\D', '', raw_phone or '')
    if not digits:
        return ''
    return digits if digits.startswith('54') else f'54{digits}'


def _record(invoice, channel, to, user):
    with db_transaction.atomic():
        locked = Invoice.objects.select_for_update().get(pk=invoice.pk)
        meta = dict(locked.meta or {})
        sent = list(meta.get('sent') or [])
        sent.append({
            'channel': channel,
            'to': to,
            'at': timezone.now().isoformat(),
            'by': getattr(user, 'username', '') if user else '',
        })
        meta['sent'] = sent[-20:]
        locked.meta = meta
        locked.save(update_fields=['meta', 'updated_at'])
        invoice.meta = meta
    return invoice


def email_configured():
    """SMTP necesita EMAIL_HOST; otros backends (tests, consola) no."""
    backend = getattr(settings, 'EMAIL_BACKEND', '')
    if backend.endswith('smtp.EmailBackend'):
        return bool(getattr(settings, 'EMAIL_HOST', ''))
    return True


def _format_amount(value):
    return f'{value:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')


def _greeting_name(invoice):
    receiver = invoice_receiver(invoice)
    if invoice.client and (invoice.client.first_name or invoice.client.last_name):
        return invoice.client.first_name or invoice.client.full_name
    return receiver.get('name') or ''


def send_invoice_email(invoice, to=None, user=None):
    _require_authorized(invoice)
    address = (to or invoice_receiver(invoice).get('email') or (invoice.client.email if invoice.client else '') or '').strip()
    if not address:
        raise DeliveryError('El cliente no tiene correo cargado')
    try:
        validate_email(address)
    except ValidationError as exc:
        raise DeliveryError('El correo no es valido') from exc
    if not email_configured():
        raise DeliveryError('Falta configurar el correo saliente (EMAIL_HOST)')

    label = voucher_label(invoice)
    issuer = getattr(settings, 'ARCA_ISSUER_NAME', '') or 'nuestro negocio'
    name = _greeting_name(invoice)
    body = (
        f"Hola{(' ' + name) if name else ''},\n\n"
        f"Te enviamos la {label} por $ {_format_amount(invoice.total_amount)}"
        f" emitida el {invoice.issue_date.strftime('%d/%m/%Y')}.\n"
        "El comprobante va adjunto en PDF.\n\n"
        f"Saludos,\n{issuer}\n"
    )
    reply_to = [value for value in [getattr(settings, 'INVOICE_EMAIL_REPLY_TO', '')] if value]
    message = EmailMessage(
        subject=f'{label} - {issuer}',
        body=body,
        from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None),
        to=[address],
        reply_to=reply_to or None,
    )
    message.attach(pdf_filename(invoice), render_invoice_pdf(invoice), 'application/pdf')
    try:
        message.send(fail_silently=False)
    except Exception as exc:  # noqa: BLE001 - SMTP puede fallar de muchas formas
        raise DeliveryError(f'No se pudo enviar el correo: {exc}') from exc
    _record(invoice, 'email', address, user)
    return {'to': address}


def whatsapp_share(invoice, request=None, user=None):
    _require_authorized(invoice)
    phone = whatsapp_phone(invoice.client.phone if invoice.client else '')
    if not phone:
        raise DeliveryError('El cliente no tiene un telefono de WhatsApp cargado')
    label = voucher_label(invoice)
    issuer = getattr(settings, 'ARCA_ISSUER_NAME', '')
    name = _greeting_name(invoice)
    url = public_pdf_url(invoice, request)
    text = (
        f"Hola{(' ' + name) if name else ''}! Te enviamos la {label} por $ {_format_amount(invoice.total_amount)}.\n"
        f"Podes descargarla aca: {url}"
        + (f"\n{issuer}" if issuer else '')
    )
    _record(invoice, 'whatsapp', phone, user)
    return {'phone': phone, 'text': text, 'pdf_url': url}
