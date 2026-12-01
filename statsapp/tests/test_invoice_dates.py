from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from statsapp import arca_services
from statsapp.invoice_dates import IssueDateError, parse_requested_date
from statsapp.models import ArcaAccessTicket, GetnetTerminal, Invoice, Payment
from statsapp.tests.test_arca_wsfe import CUIT, FakeTransport, cae_response, consult_response, last_authorized_response


def days_ago(days):
    return timezone.localdate() - timedelta(days=days)


class ParseRequestedDateTests(TestCase):
    def test_today_means_no_backdating(self):
        self.assertIsNone(parse_requested_date(timezone.localdate().isoformat()))
        self.assertIsNone(parse_requested_date(''))

    def test_accepts_up_to_five_days_back(self):
        self.assertEqual(parse_requested_date(days_ago(5).isoformat()), days_ago(5))

    def test_rejects_older_than_five_days_and_future(self):
        with self.assertRaises(IssueDateError):
            parse_requested_date(days_ago(6).isoformat())
        with self.assertRaises(IssueDateError):
            parse_requested_date((timezone.localdate() + timedelta(days=1)).isoformat())
        with self.assertRaises(IssueDateError):
            parse_requested_date('31/11/2026')


@override_settings(ARCA_PROVIDER='mock', ARCA_DEFAULT_POINT_OF_SALE=4, ARCA_GETNET_VOUCHER_TYPE=6)
class BackdatedInvoicesMockTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username='admin', password='x', is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(user)
        self.terminal = GetnetTerminal.objects.create(code='AR002R9R')

    def manual(self, issue_date):
        return self.api.post(
            '/api/billing/manual-invoices/',
            {'items': [{'amount': '1000'}], 'vat_rate': '10.5', 'issue_date': issue_date},
            format='json',
        )

    def coupon(self, external_id, date):
        return Payment.objects.create(
            source=Payment.Source.GETNET, status=Payment.Status.RECONCILED, date=date,
            amount=Decimal('500.00'), external_id=external_id, idempotency_key=f'getnet:{external_id}',
            terminal=self.terminal,
        )

    def test_manual_invoice_can_be_backdated(self):
        response = self.manual(days_ago(3).isoformat())

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['authorized'], 1)
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.issue_date, days_ago(3))
        self.assertEqual(invoice.meta['requested_issue_date'], days_ago(3).isoformat())

    def test_manual_invoice_cannot_go_before_the_last_voucher(self):
        self.assertEqual(self.manual(days_ago(1).isoformat()).data['authorized'], 1)

        response = self.manual(days_ago(3).isoformat())

        self.assertEqual(response.status_code, 400)
        self.assertIn('ultimo comprobante', response.data['detail'])
        self.assertEqual(Invoice.objects.count(), 1)

    def test_manual_invoice_rejects_more_than_five_days(self):
        response = self.manual(days_ago(8).isoformat())
        self.assertEqual(response.status_code, 400)
        self.assertIn('5 dias', response.data['detail'])

    def test_coupons_use_their_sale_date_moved_to_the_oldest_allowed(self):
        old = self.coupon('old', days_ago(12))
        recent = self.coupon('recent', days_ago(2))

        response = self.api.post(
            '/api/billing/getnet/invoices/',
            {'payment_ids': [str(old.id), str(recent.id)], 'date_mode': 'coupon'},
            format='json',
        )

        self.assertEqual(response.data['authorized'], 2, response.data)
        old.refresh_from_db()
        recent.refresh_from_db()
        self.assertEqual(old.invoice.issue_date, days_ago(5))
        self.assertEqual(recent.invoice.issue_date, days_ago(2))
        self.assertLess(old.invoice.voucher_number, recent.invoice.voucher_number)

    def test_coupons_default_to_today(self):
        coupon = self.coupon('c1', days_ago(3))
        self.api.post('/api/billing/getnet/invoices/', {'payment_ids': [str(coupon.id)]}, format='json')
        coupon.refresh_from_db()
        self.assertEqual(coupon.invoice.issue_date, timezone.localdate())

    def test_date_limits_endpoint(self):
        self.manual(days_ago(2).isoformat())

        response = self.api.get('/api/billing/arca/date-limits/', {'point_of_sale': 4, 'voucher_type': 6})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['min_date'], days_ago(2).isoformat())
        self.assertEqual(response.data['max_date'], timezone.localdate().isoformat())
        self.assertEqual(response.data['last_number'], 1)
        self.assertIn('ultimo comprobante', response.data['reason'])


@override_settings(ARCA_PROVIDER='wsfe', ARCA_ENVIRONMENT='homologacion', ARCA_CUIT=CUIT, ARCA_DEFAULT_POINT_OF_SALE=4)
class BackdatedInvoicesWsfeTests(TestCase):
    def setUp(self):
        ArcaAccessTicket.objects.create(
            environment='homologacion', service='wsfe', cuit=CUIT, token='TOKEN', sign='SIGN',
            generated_at=timezone.now(), expires_at=timezone.now() + timedelta(hours=10),
        )

    def invoice(self, requested, policy='strict'):
        return Invoice.objects.create(
            source=Invoice.Source.MANUAL, point_of_sale=4, voucher_type=6,
            total_amount=Decimal('1000.00'), idempotency_key=f'backdated-{requested}-{policy}',
            meta={'vat_rate': '10.5', 'requested_issue_date': requested.isoformat(), 'date_policy': policy},
        )

    def use(self, transport):
        arca_services.set_transport_factory(lambda: transport)
        self.addCleanup(arca_services.set_transport_factory, None)

    def test_sends_the_requested_date_when_arca_allows_it(self):
        transport = FakeTransport({
            'FECompUltimoAutorizado': [last_authorized_response(510), last_authorized_response(510)],
            'FECompConsultar': [consult_response(510, '45000.00', days_ago(4))],
            'FECAESolicitar': [cae_response('A')],
        })
        self.use(transport)

        invoice = arca_services.authorize_invoice_wsfe(self.invoice(days_ago(3)))

        self.assertEqual(invoice.issue_date, days_ago(3))
        self.assertIn(f"<ar:CbteFch>{days_ago(3).strftime('%Y%m%d')}</ar:CbteFch>", transport.body('FECAESolicitar'))

    def test_strict_date_before_last_voucher_is_not_sent(self):
        transport = FakeTransport({
            'FECompUltimoAutorizado': [last_authorized_response(510)],
            'FECompConsultar': [consult_response(510, '45000.00', days_ago(1))],
        })
        self.use(transport)
        invoice = self.invoice(days_ago(3))

        with self.assertRaises(arca_services.ArcaConfigurationError):
            arca_services.authorize_invoice_wsfe(invoice)

        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.ERROR)
        self.assertIn('ultimo comprobante', invoice.error_message)
        self.assertEqual(transport.count('FECAESolicitar'), 0)

    def test_adjust_policy_moves_to_last_voucher_date(self):
        transport = FakeTransport({
            'FECompUltimoAutorizado': [last_authorized_response(510), last_authorized_response(510)],
            'FECompConsultar': [consult_response(510, '45000.00', days_ago(1))],
            'FECAESolicitar': [cae_response('A')],
        })
        self.use(transport)

        invoice = arca_services.authorize_invoice_wsfe(self.invoice(days_ago(4), policy='adjust'))

        self.assertEqual(invoice.issue_date, days_ago(1))
