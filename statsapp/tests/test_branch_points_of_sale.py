from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from statsapp.fiscal_services import create_manual_invoices
from statsapp.invoice_pdf import _issuer_address
from statsapp.models import AccountClient, AccountTransaction, Branch, GetnetTerminal, Invoice, Payment
from statsapp.tests.test_client_invoicing import MOCK_SETTINGS, RI_CUIT


@override_settings(**MOCK_SETTINGS, ARCA_GETNET_VOUCHER_TYPE=6, ARCA_ISSUER_ADDRESS='Domicilio fiscal')
class BranchPointOfSaleTests(TestCase):
    """Cada local factura con su punto de venta: el numero dice de que local es la factura."""

    def setUp(self):
        user = get_user_model().objects.create_user(username='admin', password='x', is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(user)
        Branch.objects.all().delete()
        self.old = Branch.objects.create(name='Sucursal 1', slug='sucursal-1', point_of_sale=3,
                                         fiscal_address='Local viejo 100')
        self.new = Branch.objects.create(name='Sucursal 2', slug='sucursal-2', point_of_sale=4,
                                         fiscal_address='Local nuevo 200')
        self.client_ri = AccountClient.objects.create(
            external_id='C-RI', first_name='Juan', last_name='Perez', business_name='Restaurante SRL',
            tax_id_type='cuit', tax_id=RI_CUIT, vat_condition=1, fiscal_address='San Martin 123',
        )

    def _coupon(self, terminal, external_id):
        return Payment.objects.create(
            source=Payment.Source.GETNET, status=Payment.Status.RECONCILED, date=timezone.localdate(),
            amount=Decimal('1000'), external_id=external_id, idempotency_key=f'getnet:{external_id}',
            terminal=terminal, branch=terminal.branch,
        )

    def _invoice_coupon(self, payment):
        response = self.api.post(
            '/api/billing/getnet/invoices/', {'payment_ids': [str(payment.id)], 'vat_rate': '10.5'}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        return response.data['results'][0]

    def _tx(self, external_id, branch):
        return AccountTransaction.objects.create(
            client=self.client_ri, branch=branch, external_id=external_id, description='Compra',
            date=date(2026, 11, 20), original_amount=Decimal('12100'), paid_amount=Decimal('0'),
            status=AccountTransaction.Status.ACTIVE,
        )

    def test_coupons_use_the_point_of_sale_of_their_terminal_branch(self):
        old_pos = self._coupon(GetnetTerminal.objects.create(code='VIEJO', branch=self.old), 'g-1')
        new_pos = self._coupon(GetnetTerminal.objects.create(code='NUEVO', branch=self.new), 'g-2')

        self.assertTrue(self._invoice_coupon(old_pos)['ok'])
        self.assertTrue(self._invoice_coupon(new_pos)['ok'])

        old_pos.refresh_from_db()
        new_pos.refresh_from_db()
        self.assertEqual((old_pos.invoice.point_of_sale, old_pos.invoice.branch), (3, self.old))
        self.assertEqual((new_pos.invoice.point_of_sale, new_pos.invoice.branch), (4, self.new))

    def test_coupon_without_branch_is_not_invoiced_until_its_terminal_is_assigned(self):
        terminal = GetnetTerminal.objects.create(code='SUELTA')
        payment = self._coupon(terminal, 'g-3')

        result = self._invoice_coupon(payment)

        self.assertFalse(result['ok'])
        self.assertIn('SUELTA no tiene sucursal', result['detail'])
        self.assertFalse(Invoice.objects.exists())

        self.api.patch(f'/api/billing/getnet/terminals/{terminal.id}/', {'branch_id': self.old.id}, format='json')
        payment.refresh_from_db()
        self.assertTrue(self._invoice_coupon(payment)['ok'])
        payment.refresh_from_db()
        self.assertEqual(payment.invoice.point_of_sale, 3)

    def test_retry_of_a_failed_coupon_moves_it_to_its_branch_point_of_sale(self):
        terminal = GetnetTerminal.objects.create(code='VIEJO', branch=self.old)
        payment = self._coupon(terminal, 'g-4')
        failed = Invoice.objects.create(
            branch=None, source=Invoice.Source.GETNET, status=Invoice.Status.ERROR, issue_date=timezone.localdate(),
            point_of_sale=4, voucher_type=6, total_amount=Decimal('1000'), net_amount=Decimal('1000'),
            idempotency_key='getnet-invoice:old',
        )
        payment.invoice = failed
        payment.save(update_fields=['invoice'])

        self.assertTrue(self._invoice_coupon(payment)['ok'])

        failed.refresh_from_db()
        self.assertEqual((failed.point_of_sale, failed.branch), (3, self.old))

    def test_manual_invoices_need_a_branch_and_use_its_point_of_sale(self):
        missing = self.api.post(
            '/api/billing/manual-invoices/', {'items': [{'amount': '500'}], 'vat_rate': '10.5'}, format='json',
        )
        self.assertEqual(missing.status_code, 400)
        self.assertIn('sucursal', missing.data['detail'])

        results = create_manual_invoices([{'amount': '500'}], vat_rate='10.5', branch=self.new)
        self.assertTrue(results[0]['ok'], results)
        self.assertEqual(Invoice.objects.get().point_of_sale, 4)

    def test_account_invoice_uses_the_branch_of_its_movements(self):
        self._tx('tx-viejo', self.old)
        self._tx('tx-nuevo', self.new)

        preview = self.api.get(f'/api/billing/accounts/{self.client_ri.id}/preview/', {'branch_id': self.new.id})
        self.assertEqual(preview.data['invoice_plan']['point_of_sale'], 4)

        for tx_id, branch_id, expected in (('tx-viejo', self.old.id, 3), ('tx-nuevo', None, 4)):
            response = self.api.post(
                f'/api/billing/accounts/{self.client_ri.id}/invoices/',
                {'transaction_ids': [tx_id], 'authorize': True, 'vat_rate': '21', 'branch_id': branch_id},
                format='json',
            )
            self.assertEqual(response.status_code, 201, response.data)
            invoice = Invoice.objects.get(pk=response.data['id'])
            self.assertEqual(invoice.point_of_sale, expected)
            self.assertEqual(invoice.voucher_type, 1)

    def test_branch_without_point_of_sale_cannot_invoice(self):
        third = Branch.objects.create(name='Sucursal 3', slug='sucursal-3')

        response = self.api.post(
            '/api/billing/manual-invoices/',
            {'items': [{'amount': '500'}], 'vat_rate': '10.5', 'branch_id': third.id},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('Sucursal 3 no tiene punto de venta', response.data['detail'])

    def test_pdf_prints_the_address_of_the_branch_point_of_sale(self):
        invoice = Invoice(branch=self.new, point_of_sale=4)
        self.assertEqual(_issuer_address(invoice), 'Local nuevo 200')
        # Factura vieja emitida en otro punto de venta: se imprime el domicilio general.
        self.assertEqual(_issuer_address(Invoice(branch=self.new, point_of_sale=3)), 'Domicilio fiscal')

    def test_branch_point_of_sale_is_edited_from_the_api(self):
        response = self.api.patch(f'/api/branches/{self.new.id}/', {'point_of_sale': '5', 'fiscal_address': ' Calle 1 '},
                                  format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data['point_of_sale'], response.data['fiscal_address']), (5, 'Calle 1'))

        bad = self.api.patch(f'/api/branches/{self.new.id}/', {'point_of_sale': '0'}, format='json')
        self.assertEqual(bad.status_code, 400)

        status = self.api.get('/api/billing/arca/status/')
        self.assertEqual(
            [(row['name'], row['point_of_sale']) for row in status.data['branch_points_of_sale']],
            [('Sucursal 1', 3), ('Sucursal 2', 5)],
        )


@override_settings(**MOCK_SETTINGS, ARCA_GETNET_VOUCHER_TYPE=6)
class WithoutBranchPointsOfSaleTests(TestCase):
    def test_settings_points_of_sale_are_used_when_no_branch_has_one(self):
        Branch.objects.all().delete()
        Branch.objects.create(name='Sucursal 1', slug='sucursal-1')

        results = create_manual_invoices([{'amount': '500'}], vat_rate='10.5')

        self.assertTrue(results[0]['ok'], results)
        self.assertEqual(Invoice.objects.get().point_of_sale, 4)
