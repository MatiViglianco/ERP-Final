from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from statsapp.models import Branch, GetnetTerminal, Invoice, Payment

HEADERS = [
    'Fecha del pago', 'ID del pago', 'ID de pago externo', 'Factura N.º/Pedido N.º',
    'Código de autorización de la tarjeta', 'Núm. de transacción', 'Nota', 'Medio de pago',
    'Marca de la tarjeta', 'Número de tarjeta', 'Moneda', 'Importe', 'Nombre del cliente',
    'Núm. de comercio', 'ID del terminal', 'Núm. de recibo', 'Resultado', 'Dispositivo',
    'Núm. de devoluciones', 'Importe de la devolución',
]
DEVICE_1 = 'C000LT00000001'
DEVICE_2 = 'C000LT00000002'


def payment_row(payment_id, **overrides):
    return {
        'Fecha del pago': '24-Dec-2026 10:26 AM ART',
        'ID del pago': payment_id,
        'Código de autorización de la tarjeta': '521880',
        'Medio de pago': 'Tarjeta de débito',
        'Marca de la tarjeta': 'MC DEBIT',
        'Número de tarjeta': '9004',
        'Moneda': 'ARS',
        'Importe': '25300.00',
        'Nombre del cliente': 'CLIENTE PRIVADO',
        'Núm. de comercio': '1000',
        'ID del terminal': '69000001',
        'Núm. de recibo': '0357',
        'Resultado': 'SUCCESS',
        'Dispositivo': DEVICE_1,
        **overrides,
    }


def qr_row(payment_id, **overrides):
    return payment_row(payment_id, **{
        'Nota': 'ID QR: 1,\nID Autorización: 5700,\nLote: 022,\nCupón: 0162,\nBilletera: MERCADO PAGO,',
        'Medio de pago': 'QR PosNet',
        'Marca de la tarjeta': 'MERCADO PAGO Transferencia',
        'Número de tarjeta': '',
        'Núm. de comercio': '',
        'ID del terminal': '',
        'Núm. de recibo': '',
        **overrides,
    })


def clover_csv(*rows):
    lines = [';'.join(HEADERS)]
    for row in rows:
        lines.append(';'.join(
            f'"{row[header]}"' if '\n' in row.get(header, '') else row.get(header, '') for header in HEADERS
        ))
    return SimpleUploadedFile('Payments.csv', ('\r\n'.join(lines) + '\r\n').encode('utf-8'), content_type='text/csv')


@override_settings(ARCA_PROVIDER='mock')
class CloverImportTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user('admin', password='x', is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(user)
        self.branch_1 = Branch.objects.create(name='Local 1', slug='local-1', point_of_sale=3)
        self.branch_2 = Branch.objects.create(name='Local 2', slug='local-2', point_of_sale=4)

    def upload(self, *rows, **data):
        return self.api.post('/api/billing/pos/import/', {'file': clover_csv(*rows), **data}, format='multipart')

    def test_imports_cards_and_qr_and_is_idempotent(self):
        rows = [payment_row('CARD1'), qr_row('QR1', Importe='21600.00')]
        response = self.upload(*rows, branch_id=self.branch_1.id)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data['provider'], response.data['created']), ('clover', 2))
        self.assertEqual(response.data['terminals'][0]['gross_total'], 46900.0)

        card = Payment.objects.get(idempotency_key='clover:CARD1')
        self.assertEqual(card.source, Payment.Source.CLOVER)
        self.assertEqual((card.status, card.amount, card.date), ('approved', Decimal('25300.00'), date(2026, 12, 24)))
        self.assertEqual(card.branch, self.branch_1)
        self.assertEqual(card.meta['clover_csv']['operated_at'], '2026-12-24T10:26:00')
        self.assertNotIn('CLIENTE PRIVADO', str(card.meta))
        qr = Payment.objects.get(idempotency_key='clover:QR1')
        self.assertEqual(qr.meta['clover_csv']['coupon_number'], '0162')
        self.assertEqual(qr.terminal, card.terminal)
        self.assertEqual(card.terminal.establishment_name, 'Clover 69000001')

        response = self.upload(*rows)
        self.assertEqual((response.data['created'], response.data['updated']), (0, 2))
        self.assertEqual(Payment.objects.count(), 2)

    def test_each_merchant_keeps_its_own_branch_and_point_of_sale(self):
        self.upload(payment_row('A1'), branch_id=self.branch_1.id)
        self.upload(payment_row('B1', Dispositivo=DEVICE_2), branch_id=self.branch_2.id)
        # Las siguientes importaciones ya no necesitan elegir la sucursal.
        response = self.upload(payment_row('A2'), payment_row('B2', Dispositivo=DEVICE_2))
        self.assertEqual(response.data['unassigned_terminals'], [])

        candidates = self.api.get('/api/billing/getnet/invoiceable/?start_date=2026-12-01&end_date=2026-12-31').data
        self.assertEqual(len(candidates), 4)
        ids = {item['external_id']: item['id'] for item in candidates}
        response = self.api.post(
            '/api/billing/getnet/invoices/', {'payment_ids': [ids['A2'], ids['B2']]}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        points = {
            payment.external_id: (payment.invoice.point_of_sale, payment.invoice.source)
            for payment in Payment.objects.filter(invoice__isnull=False).select_related('invoice')
        }
        self.assertEqual(points, {'A2': (3, 'clover'), 'B2': (4, 'clover')})

    def test_unknown_device_is_reported_without_branch(self):
        response = self.upload(payment_row('A1'))
        self.assertEqual([item['code'] for item in response.data['unassigned_terminals']], [DEVICE_1])
        self.assertIsNone(Payment.objects.get().branch)

    def test_failed_and_refunded_payments_are_not_invoiceable(self):
        self.upload(
            payment_row('FAILED', Resultado='FAIL'),
            payment_row('FULL', **{'Importe': '10.00', 'Importe de la devolución': '10.00'}),
            payment_row('PARTIAL', **{'Importe': '1000.00', 'Importe de la devolución': '400.00'}),
            payment_row('ODD', Resultado='OTHER'),
        )
        candidates = self.api.get('/api/billing/getnet/invoiceable/?start_date=2026-12-01&end_date=2026-12-31').data
        self.assertEqual([(item['external_id'], item['amount']) for item in candidates], [('PARTIAL', 600.0)])
        self.assertEqual(Payment.objects.get(external_id='ODD').status, Payment.Status.NEEDS_REVIEW)

    def test_refund_after_invoicing_is_reported_and_keeps_the_invoiced_amount(self):
        self.upload(payment_row('A1'), branch_id=self.branch_1.id)
        payment = Payment.objects.get()
        payment.invoice = Invoice.objects.create(idempotency_key='i1', status=Invoice.Status.AUTHORIZED)
        payment.save()
        response = self.upload(payment_row('A1', **{'Importe de la devolución': '25300.00'}))
        self.assertEqual(response.data['refunded_after_invoice'], ['A1'])
        payment.refresh_from_db()
        self.assertEqual((payment.amount, payment.status), (Decimal('25300.00'), 'approved'))

    def test_dates_accept_spanish_months_and_noon(self):
        self.upload(
            payment_row('NOON', **{'Fecha del pago': '03-Dic-2026 12:05 PM ART'}),
            payment_row('MIDNIGHT', **{'Fecha del pago': '03-Dec-2026 12:05 AM ART'}),
        )
        times = {p.external_id: p.meta['clover_csv']['operated_at'] for p in Payment.objects.all()}
        self.assertEqual(times, {'NOON': '2026-12-03T12:05:00', 'MIDNIGHT': '2026-12-03T00:05:00'})

    def test_rejects_invalid_files_without_saving(self):
        for rows in (
            [payment_row('A1'), payment_row('A1')],
            [payment_row('A1', Moneda='USD')],
            [payment_row('A1'), payment_row('A2', **{'Fecha del pago': 'ayer'})],
            [payment_row('A1', Dispositivo='')],
        ):
            self.assertEqual(self.upload(*rows).status_code, 400)
        other = SimpleUploadedFile('x.csv', b'a,b\r\n1,2\r\n')
        response = self.api.post('/api/billing/pos/import/', {'file': other}, format='multipart')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(GetnetTerminal.objects.exists())

    def getnet_import(self, *sales):
        content = (
            'Nro de Establecimiento,Nombre Establecimiento,Fecha de Operación,Tipo de Transacción,Canal,'
            'Código del POS,Estado,Cód. de Transacción,Moneda,Monto Bruto Transacción,Monto Neto Transacción\n'
        ) + ''.join(
            f'1,LOCAL,03/12/2026 20:43:44,Venta,pos,AR01,{status},{sale_id},ARS,{amount},{amount}\n'
            for sale_id, status, amount in sales
        )
        file = SimpleUploadedFile('getnet.csv', content.encode('utf-8'))
        return self.api.post('/api/billing/pos/import/', {'file': file}, format='multipart')

    def test_pos_endpoint_still_accepts_getnet(self):
        response = self.getnet_import(('tx1', 'Liquidado', 6400))
        self.assertEqual((response.status_code, response.data['provider']), (200, 'getnet'))

    def test_getnet_keeps_the_settled_row_of_a_retried_settlement(self):
        response = self.getnet_import(
            ('tx1', 'Liquidado', 6400), ('tx1', 'Rechazado', 6400),
            ('tx2', 'Rechazado', 100), ('tx2', 'Liquidado', 100),
        )
        self.assertEqual((response.status_code, response.data['created']), (200, 2), response.data)
        self.assertEqual(set(Payment.objects.values_list('status', flat=True)), {'reconciled'})

    def test_getnet_rejects_a_repeated_id_with_another_amount(self):
        response = self.getnet_import(('tx1', 'Liquidado', 6400), ('tx1', 'Liquidado', 9999))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.exists())

    def test_summary_separates_clover_and_filters_by_terminal(self):
        self.upload(payment_row('A1'), payment_row('B1', Importe='100.00', Dispositivo=DEVICE_2))
        terminal = GetnetTerminal.objects.get(code=DEVICE_2)
        url = '/api/billing/summary/?start_date=2026-12-01&end_date=2026-12-31'
        self.assertEqual(self.api.get(url).data['collections']['clover'], 25400.0)
        self.assertEqual(self.api.get(f'{url}&terminal_id={terminal.id}').data['collections']['clover'], 100.0)
        self.assertEqual(self.api.get(url).data['collections']['getnet'], 0.0)
