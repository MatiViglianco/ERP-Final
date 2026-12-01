"""Datos del receptor de un comprobante (a quien se le factura).

ARCA define que letra de comprobante corresponde a cada condicion frente al IVA del
receptor (FEParamGetCondicionIvaReceptor, consultado en produccion el 2026-12-01):

- Clase A: 1 Responsable Inscripto, 6 Monotributo, 13 Monotributista Social,
  16 Monotributo Trabajador Independiente Promovido.
- Clase B: 4 Exento, 5 Consumidor Final, 7 No Categorizado, 8/9 exterior,
  10 IVA Liberado, 15 IVA No Alcanzado.

La factura guarda una copia del receptor en ``meta['receiver']`` al crearse, asi el
comprobante (y su PDF) no cambia si despues se editan los datos del cliente.
"""

from .models import AccountClient

FACTURA_A = 1
NOTA_CREDITO_A = 3
FACTURA_B = 6
NOTA_CREDITO_B = 8

DOC_TYPE_CUIT = 80
DOC_TYPE_DNI = 96
DOC_TYPE_ANONYMOUS = 99

CLASS_A_VAT_CONDITIONS = {1, 6, 13, 16}
CONSUMER_FINAL = AccountClient.VatCondition.CONSUMIDOR_FINAL
VAT_CONDITION_LABELS = dict(AccountClient.VatCondition.choices)
DOC_TYPE_LABELS = {DOC_TYPE_CUIT: 'CUIT', DOC_TYPE_DNI: 'DNI', DOC_TYPE_ANONYMOUS: 'Sin identificar'}

ANONYMOUS_RECEIVER = {
    'name': 'Consumidor final',
    'doc_type': DOC_TYPE_ANONYMOUS,
    'doc_number': 0,
    'vat_condition': int(CONSUMER_FINAL),
    'vat_condition_label': VAT_CONDITION_LABELS[CONSUMER_FINAL],
    'address': '',
    'email': '',
}


class ReceiverError(ValueError):
    pass


def valid_cuit(number):
    digits = str(number or '')
    if len(digits) != 11 or not digits.isdigit():
        return False
    weights = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
    total = sum(int(digit) * weight for digit, weight in zip(digits[:10], weights))
    check = 11 - (total % 11)
    if check == 11:
        check = 0
    elif check == 10:
        return False
    return check == int(digits[10])


def normalize_tax_id(tax_id_type, value):
    """Devuelve (tipo, numero) limpios. Un numero de 11 digitos se toma como CUIT."""
    digits = ''.join(char for char in str(value or '') if char.isdigit())
    kind = (tax_id_type or '').strip().lower()
    if not digits:
        return '', ''
    if not kind:
        kind = AccountClient.TaxIdType.CUIT if len(digits) == 11 else AccountClient.TaxIdType.DNI
    if kind == AccountClient.TaxIdType.CUIT:
        if not valid_cuit(digits):
            raise ReceiverError('El CUIT no es valido (revisa los 11 digitos)')
    elif kind == AccountClient.TaxIdType.DNI:
        if not 7 <= len(digits) <= 8:
            raise ReceiverError('El DNI debe tener 7 u 8 digitos')
    else:
        raise ReceiverError('Tipo de documento invalido')
    return kind, digits


def normalize_vat_condition(value):
    try:
        condition = int(value)
    except (TypeError, ValueError) as exc:
        raise ReceiverError('Condicion frente al IVA invalida') from exc
    if condition not in VAT_CONDITION_LABELS:
        raise ReceiverError('Condicion frente al IVA invalida')
    return condition


def voucher_type_for_condition(vat_condition):
    """Factura A o B segun la condicion frente al IVA del receptor."""
    return FACTURA_A if int(vat_condition) in CLASS_A_VAT_CONDITIONS else FACTURA_B


def voucher_letter(voucher_type):
    return {1: 'A', 3: 'A', 6: 'B', 7: 'B', 8: 'B', 11: 'C', 13: 'C'}.get(int(voucher_type or 0), '')


def client_receiver(client):
    """Arma el receptor a partir de los datos fiscales del cliente."""
    condition = int(client.vat_condition or CONSUMER_FINAL)
    if client.tax_id_type == AccountClient.TaxIdType.CUIT and client.tax_id:
        doc_type, doc_number = DOC_TYPE_CUIT, int(client.tax_id)
    elif client.tax_id_type == AccountClient.TaxIdType.DNI and client.tax_id:
        doc_type, doc_number = DOC_TYPE_DNI, int(client.tax_id)
    else:
        doc_type, doc_number = DOC_TYPE_ANONYMOUS, 0
    return {
        'name': (client.business_name or client.full_name or '').strip()[:255],
        'doc_type': doc_type,
        'doc_number': doc_number,
        'vat_condition': condition,
        'vat_condition_label': VAT_CONDITION_LABELS.get(condition, ''),
        'address': (client.fiscal_address or '').strip()[:255],
        'email': (client.email or '').strip(),
    }


def receiver_problems(receiver, voucher_type):
    """Lo que falta para poder emitir el comprobante a este receptor (lista vacia = ok)."""
    problems = []
    condition = int(receiver.get('vat_condition') or CONSUMER_FINAL)
    doc_type = int(receiver.get('doc_type') or DOC_TYPE_ANONYMOUS)
    letter = voucher_letter(voucher_type)
    if letter == 'A':
        if condition not in CLASS_A_VAT_CONDITIONS:
            problems.append('La condicion de IVA del cliente no corresponde a Factura A')
        if doc_type != DOC_TYPE_CUIT or not valid_cuit(str(receiver.get('doc_number') or '')):
            problems.append('Para Factura A el cliente necesita un CUIT valido')
        if not (receiver.get('name') or '').strip():
            problems.append('Falta la razon social del cliente')
    elif letter == 'B':
        if condition in CLASS_A_VAT_CONDITIONS:
            problems.append('A un cliente con esta condicion de IVA le corresponde Factura A')
        if condition != CONSUMER_FINAL and doc_type != DOC_TYPE_CUIT:
            problems.append('Para un cliente que no es consumidor final hace falta su CUIT')
    return problems


def receiver_payload(receiver):
    receiver = receiver or ANONYMOUS_RECEIVER
    doc_type = int(receiver.get('doc_type') or DOC_TYPE_ANONYMOUS)
    return {
        **receiver,
        'doc_type_label': DOC_TYPE_LABELS.get(doc_type, str(doc_type)),
        'doc_number_label': format_doc_number(doc_type, receiver.get('doc_number')),
    }


def format_doc_number(doc_type, number):
    digits = str(number or '')
    if int(doc_type or 0) == DOC_TYPE_CUIT and len(digits) == 11:
        return f'{digits[:2]}-{digits[2:10]}-{digits[10]}'
    if int(doc_type or 0) == DOC_TYPE_ANONYMOUS:
        return ''
    return digits
