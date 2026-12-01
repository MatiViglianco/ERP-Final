import base64
import json
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from statsapp import arca_services
from statsapp.arca_client import ArcaConnectionError
from statsapp.fiscal_receivers import (
    FACTURA_A,
    FACTURA_B,
    ReceiverError,
    normalize_tax_id,
    receiver_problems,
    valid_cuit,
    voucher_type_for_condition,
)
from statsapp.invoice_pdf import public_pdf_token, qr_url, render_invoice_pdf
from statsapp.models import AccountClient, AccountTransaction, ArcaAccessTicket, Invoice
from statsapp.tests.test_arca_wsfe import CUIT, FakeTransport, cae_response, last_authorized_response

RI_CUIT = '30500010912'

MOCK_SETTINGS = {
    'ARCA_PROVIDER': 'mock',
    'ARCA_DEFAULT_POINT_OF_SALE': 4,
    'ARCA_ACCOUNT_POINT_OF_SALE': 3,
    'ARCA_CUIT': CUIT,
    'ARCA_ISSUER_NAME': 'Carniceria de Prueba SH',
    'EMAIL_BACKEND': 'django.core.mail.backends.locmem.EmailBackend',
    'DEFAULT_FROM_EMAIL': 'facturas@example.com',
    'PUBLIC_API_BASE_URL': 'https://api.example.com',
}


class ReceiverRulesTests(TestCase):
    def test_cuit_checksum(self):
        self.assertTrue(valid_cuit('20111111112'))
        self.assertTrue(valid_cuit(RI_CUIT))
        self.assertFalse(valid_cuit('20111111113'))
        self.assertFalse(valid_cuit('2011111111'))

    def test_normalize_tax_id_guesses_type_and_validates(self):
        self.assertEqual(normalize_tax_id('', '30-50001091-2'), ('cuit', RI_CUIT))
        self.assertEqual(normalize_tax_id('', '12.345.678'), ('dni', '12345678'))
        self.assertEqual(normalize_tax_id('', ''), ('', ''))
        with self.assertRaises(ReceiverError):
            normalize_tax_id('cuit', '20111111113')
        with self.assertRaises(ReceiverError):
            normalize_tax_id('dni', '123')

    def test_letter_follows_arca_table(self):
        # Clase A segun FEParamGetCondicionIvaReceptor: RI y todos los monotributos.
        for condition in (1, 6, 13, 16):
            self.assertEqual(voucher_type_for_condition(condition), FACTURA_A)
        for condition in (4, 5, 7, 15):
            self.assertEqual(voucher_type_for_condition(condition), FACTURA_B)

    def test_receiver_problems(self):
        ri_without_cuit = {'name': 'Empresa', 'doc_type': 99, 'doc_number': 0, 'vat_condition': 1}
        self.assertTrue(receiver_problems(ri_without_cuit, FACTURA_A))
        ri = {'name': 'Empresa', 'doc_type': 80, 'doc_number': int(RI_CUIT), 'vat_condition': 1}
        self.assertEqual(receiver_problems(ri, FACTURA_A), [])
        exempt_with_dni = {'name': 'Ana', 'doc_type': 96, 'doc_number': 12345678, 'vat_condition': 4}
        self.assertTrue(receiver_problems(exempt_with_dni, FACTURA_B))
        consumer = {'name': 'Ana', 'doc_type': 99, 'doc_number': 0, 'vat_condition': 5}
        self.assertEqual(receiver_problems(consumer, FACTURA_B), [])


@override_settings(**MOCK_SETTINGS)
class ClientInvoicingApiTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username='admin', password='admin123', is_staff=True, is_superuser=True,
        )
        self.api = APIClient()
        self.api.force_authenticate(user)
        self.client_ri = AccountClient.objects.create(
            external_id='C-RI', first_name='Juan', last_name='Perez', phone='3511234567',
            business_name='Restaurante El Buen Corte SRL', tax_id_type='cuit', tax_id=RI_CUIT,
            vat_condition=1, fiscal_address='San Martin 123, Cordoba', email='compras@example.com',
        )
        self.client_cf = AccountClient.objects.create(external_id='C-CF', first_name='Ana', last_name='Lopez')
        self.tx_ri = self._tx(self.client_ri, 'tx-ri', '12100')
        self.tx_cf = self._tx(self.client_cf, 'tx-cf', '5000')

    def _tx(self, client, external_id, amount):
        return AccountTransaction.objects.create(
            client=client, external_id=external_id, description='Compra de carne',
            date=date(2026, 11, 20), original_amount=Decimal(amount), paid_amount=Decimal('0'),
            status=AccountTransaction.Status.ACTIVE,
        )

    def _invoice(self, client, tx_ids, vat_rate='21'):
        return self.api.post(
            f'/api/billing/accounts/{client.id}/invoices/',
            {'transaction_ids': tx_ids, 'authorize': True, 'vat_rate': vat_rate},
            format='json',
        )

    def test_patch_client_fiscal_data_validates_cuit(self):
        bad = self.api.patch(f'/api/accounts/clients/{self.client_cf.id}/', {'tax_id': '20111111113'}, format='json')
        self.assertEqual(bad.status_code, 400)
        ok = self.api.patch(
            f'/api/accounts/clients/{self.client_cf.id}/',
            {'tax_id': '20-11111111-2', 'vat_condition': 6, 'business_name': 'Ana Lopez', 'email': 'ana@example.com'},
            format='json',
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.data['tax_id'], '20111111112')
        self.assertEqual(ok.data['tax_id_type'], 'cuit')
        self.assertEqual(ok.data['invoice_letter'], 'A')

    def test_preview_tells_which_voucher_applies(self):
        response = self.api.get(f'/api/billing/accounts/{self.client_ri.id}/preview/')
        plan = response.data['invoice_plan']
        self.assertEqual(plan['letter'], 'A')
        self.assertEqual(plan['point_of_sale'], 3)
        self.assertEqual(plan['problems'], [])
        self.assertEqual(plan['receiver']['doc_number_label'], '30-50001091-2')

    def test_responsable_inscripto_gets_factura_a_on_account_point_of_sale(self):
        response = self._invoice(self.client_ri, ['tx-ri'])

        self.assertEqual(response.status_code, 201, response.data)
        invoice = Invoice.objects.get(pk=response.data['id'])
        self.assertEqual(invoice.voucher_type, FACTURA_A)
        self.assertEqual(invoice.point_of_sale, 3)
        self.assertEqual(invoice.status, Invoice.Status.AUTHORIZED)
        self.assertEqual(invoice.meta['receiver']['doc_number'], int(RI_CUIT))
        self.assertEqual(invoice.meta['vat_rate'], '21')
        self.assertEqual(invoice.net_amount + invoice.vat_amount, Decimal('12100.00'))
        self.assertEqual(invoice.net_amount, Decimal('10000.00'))
        self.assertEqual(response.data['letter'], 'A')

    def test_consumer_final_gets_factura_b(self):
        response = self._invoice(self.client_cf, ['tx-cf'], vat_rate='10.5')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['voucher_type'], FACTURA_B)
        self.assertEqual(response.data['point_of_sale'], 3)

    def test_responsable_inscripto_without_cuit_is_rejected(self):
        self.client_ri.tax_id = ''
        self.client_ri.tax_id_type = ''
        self.client_ri.save()
        response = self._invoice(self.client_ri, ['tx-ri'])
        self.assertEqual(response.status_code, 400)
        self.assertIn('CUIT', response.data['detail'])
        self.assertFalse(Invoice.objects.exists())

    def test_credit_note_a_keeps_receiver_and_frees_the_movements(self):
        invoice_id = self._invoice(self.client_ri, ['tx-ri']).data['id']

        response = self.api.post(f'/api/billing/invoices/{invoice_id}/credit-note/', {'reason': 'Error'}, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        credit_note = Invoice.objects.get(pk=response.data['id'])
        self.assertEqual(credit_note.voucher_type, 3)
        self.assertEqual(credit_note.point_of_sale, 3)
        self.assertEqual(credit_note.meta['receiver']['doc_number'], int(RI_CUIT))
        preview = self.api.get(f'/api/billing/accounts/{self.client_ri.id}/preview/')
        self.assertEqual([tx['id'] for tx in preview.data['transactions']], ['tx-ri'])

    def test_pdf_has_arca_qr_with_receiver(self):
        invoice = Invoice.objects.get(pk=self._invoice(self.client_ri, ['tx-ri']).data['id'])

        pdf = render_invoice_pdf(invoice)
        self.assertTrue(pdf.startswith(b'%PDF'))
        payload = json.loads(base64.b64decode(parse_qs(urlparse(qr_url(invoice)).query)['p'][0]))
        self.assertEqual(payload['ptoVta'], 3)
        self.assertEqual(payload['tipoCmp'], 1)
        self.assertEqual(payload['tipoDocRec'], 80)
        self.assertEqual(payload['nroDocRec'], int(RI_CUIT))
        self.assertEqual(payload['cuit'], int(CUIT))
        self.assertEqual(payload['importe'], 12100.0)

        admin_pdf = self.api.get(f'/api/billing/invoices/{invoice.id}/pdf/')
        self.assertEqual(admin_pdf.status_code, 200)
        self.assertEqual(admin_pdf['Content-Type'], 'application/pdf')

    def test_public_pdf_link_needs_a_valid_signature(self):
        invoice = Invoice.objects.get(pk=self._invoice(self.client_ri, ['tx-ri']).data['id'])
        anonymous = APIClient()

        ok = anonymous.get(f'/api/billing/public/invoices/{public_pdf_token(invoice)}/')
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok['Content-Type'], 'application/pdf')
        forged = anonymous.get(f'/api/billing/public/invoices/{invoice.id}:abc/')
        self.assertEqual(forged.status_code, 404)

    def test_send_email_attaches_pdf_and_records_it(self):
        invoice_id = self._invoice(self.client_ri, ['tx-ri']).data['id']

        response = self.api.post(f'/api/billing/invoices/{invoice_id}/send-email/', {}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ['compras@example.com'])
        self.assertIn('Factura A 00003-', message.subject)
        self.assertEqual(message.attachments[0][2], 'application/pdf')
        self.assertEqual(response.data['invoice']['sent'][0]['channel'], 'email')

    def test_send_email_without_smtp_configured_fails_instead_of_faking_it(self):
        invoice_id = self._invoice(self.client_ri, ['tx-ri']).data['id']
        with self.settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend', EMAIL_HOST=''):
            response = self.api.post(f'/api/billing/invoices/{invoice_id}/send-email/', {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('EMAIL_HOST', response.data['detail'])
        self.assertFalse(Invoice.objects.get(pk=invoice_id).meta.get('sent'))

    def test_send_email_without_address_fails(self):
        invoice_id = self._invoice(self.client_cf, ['tx-cf']).data['id']
        response = self.api.post(f'/api/billing/invoices/{invoice_id}/send-email/', {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_whatsapp_share_builds_message_with_pdf_link(self):
        invoice_id = self._invoice(self.client_ri, ['tx-ri']).data['id']

        response = self.api.post(f'/api/billing/invoices/{invoice_id}/whatsapp/', {}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['phone'], '543511234567')
        self.assertTrue(response.data['pdf_url'].startswith('https://api.example.com/api/billing/public/invoices/'))
        self.assertIn(response.data['pdf_url'], response.data['text'])
        no_phone = self._invoice(self.client_cf, ['tx-cf']).data['id']
        self.assertEqual(self.api.post(f'/api/billing/invoices/{no_phone}/whatsapp/').status_code, 400)


@override_settings(
    ARCA_PROVIDER='wsfe', ARCA_ENVIRONMENT='homologacion', ARCA_CUIT=CUIT,
    ARCA_DEFAULT_POINT_OF_SALE=4, ARCA_ACCOUNT_POINT_OF_SALE=3,
)
class WsfeFacturaATests(TestCase):
    def setUp(self):
        ArcaAccessTicket.objects.create(
            environment='homologacion', service='wsfe', cuit=CUIT, token='TOKEN', sign='SIGN',
            generated_at=timezone.now(), expires_at=timezone.now() + timedelta(hours=10),
        )

    def test_factura_a_sends_cuit_and_vat_condition(self):
        invoice = Invoice.objects.create(
            source=Invoice.Source.ACCOUNT,
            point_of_sale=3,
            voucher_type=FACTURA_A,
            total_amount=Decimal('12100.00'),
            net_amount=Decimal('12100.00'),
            idempotency_key='factura-a-1',
            meta={
                'vat_rate': '21',
                'receiver': {'name': 'Empresa SRL', 'doc_type': 80, 'doc_number': int(RI_CUIT), 'vat_condition': 1},
            },
        )
        transport = FakeTransport({
            'FECompUltimoAutorizado': [last_authorized_response(19298)],
            'FECAESolicitar': [cae_response('A', cae='76111222333444')],
        })
        arca_services.set_transport_factory(lambda: transport)
        self.addCleanup(arca_services.set_transport_factory, None)

        invoice = arca_services.authorize_invoice_wsfe(invoice)

        self.assertEqual(invoice.voucher_number, 19299)
        body = transport.body('FECAESolicitar')
        self.assertIn('<ar:PtoVta>3</ar:PtoVta><ar:CbteTipo>1</ar:CbteTipo>', body)
        self.assertIn('<ar:DocTipo>80</ar:DocTipo>', body)
        self.assertIn(f'<ar:DocNro>{RI_CUIT}</ar:DocNro>', body)
        self.assertIn('<ar:CondicionIVAReceptorId>1</ar:CondicionIVAReceptorId>', body)
        self.assertIn('<ar:ImpNeto>10000.00</ar:ImpNeto>', body)
        self.assertIn('<ar:ImpIVA>2100.00</ar:ImpIVA>', body)

    def test_account_invoice_survives_a_network_error_after_sending(self):
        user = get_user_model().objects.create_user(username='admin', password='x', is_staff=True, is_superuser=True)
        api = APIClient()
        api.force_authenticate(user)
        client = AccountClient.objects.create(
            external_id='C-RI', last_name='Empresa SRL', tax_id_type='cuit', tax_id=RI_CUIT, vat_condition=1,
        )
        AccountTransaction.objects.create(
            client=client, external_id='tx-1', date=date(2026, 11, 20),
            original_amount=Decimal('1210'), paid_amount=Decimal('0'), status=AccountTransaction.Status.ACTIVE,
        )
        transport = FakeTransport({
            'FECompUltimoAutorizado': [last_authorized_response(19298)],
            'FECAESolicitar': [ArcaConnectionError('No se pudo conectar con ARCA: timeout')],
        })
        arca_services.set_transport_factory(lambda: transport)
        self.addCleanup(arca_services.set_transport_factory, None)

        response = api.post(
            f'/api/billing/accounts/{client.id}/invoices/',
            {'transaction_ids': ['tx-1'], 'authorize': True, 'vat_rate': '21'},
            format='json',
        )

        # La factura queda guardada en error con el numero en duda, lista para recuperarse.
        self.assertEqual(response.status_code, 201, response.data)
        invoice = Invoice.objects.get(pk=response.data['id'])
        self.assertEqual(invoice.status, Invoice.Status.ERROR)
        self.assertEqual(invoice.meta['arca_pending_number'], 19299)
        self.assertTrue(invoice.meta['arca_retry'])
        self.assertTrue(invoice.account_links.exists())

    def test_factura_a_without_cuit_is_not_sent(self):
        invoice = Invoice.objects.create(
            source=Invoice.Source.ACCOUNT, point_of_sale=3, voucher_type=FACTURA_A,
            total_amount=Decimal('1000.00'), idempotency_key='factura-a-2',
            meta={'receiver': {'name': 'Empresa', 'doc_type': 99, 'doc_number': 0, 'vat_condition': 1}},
        )
        transport = FakeTransport({})
        arca_services.set_transport_factory(lambda: transport)
        self.addCleanup(arca_services.set_transport_factory, None)

        with self.assertRaises(arca_services.ArcaConfigurationError):
            arca_services.authorize_invoice_wsfe(invoice)
        self.assertEqual(transport.calls, [])
