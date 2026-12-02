from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from statsapp.models import AccountClient, AccountTransaction, Branch, Invoice, InvoiceAccountTransaction
from statsapp.tests.test_client_invoicing import MOCK_SETTINGS, RI_CUIT


@override_settings(**MOCK_SETTINGS)
class ClientStandaloneInvoiceTests(TestCase):
    """Factura A/B a un cliente cargado con importes libres, sin tocar su cuenta corriente."""

    def setUp(self):
        user = get_user_model().objects.create_user(username='admin', password='x', is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(user)
        Branch.objects.all().delete()
        self.old = Branch.objects.create(name='Sucursal 1', slug='sucursal-1', point_of_sale=3)
        self.new = Branch.objects.create(name='Sucursal 2', slug='sucursal-2', point_of_sale=4)
        self.client_ri = AccountClient.objects.create(
            external_id='husky-0024', first_name='Empresa', last_name='LA HORTENSIA S.R.L.',
            business_name='LA HORTENSIA S.R.L.', tax_id_type='cuit', tax_id=RI_CUIT, vat_condition=1,
            fiscal_address='Dean Funes 1170',
        )
        self.debt = AccountTransaction.objects.create(
            client=self.client_ri, branch=self.old, external_id='tx-1', description='Compra',
            date=date(2026, 11, 20), original_amount=Decimal('50000'), paid_amount=Decimal('0'),
            status=AccountTransaction.Status.ACTIVE,
        )

    def _issue(self, client, body):
        return self.api.post(f'/api/billing/clients/{client.id}/invoices/', body, format='json')

    def test_issues_factura_a_with_free_amounts_and_leaves_the_account_untouched(self):
        response = self._issue(self.client_ri, {
            'items': [{'amount': '30.000,50', 'description': 'Media res'}, {'amount': '12000'}],
            'vat_rate': '10.5',
            'branch_id': self.old.id,
        })

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['status'], 'authorized')
        self.assertEqual(response.data['letter'], 'A')
        invoice = Invoice.objects.get(pk=response.data['id'])
        self.assertEqual((invoice.voucher_type, invoice.point_of_sale, invoice.branch), (1, 3, self.old))
        self.assertEqual(invoice.client, self.client_ri)
        self.assertEqual(invoice.total_amount, Decimal('42000.50'))
        self.assertEqual(str(invoice.meta['receiver']['doc_number']), RI_CUIT)
        self.assertEqual(
            list(invoice.lines.order_by('id').values_list('description', 'total')),
            [('Media res', Decimal('30000.50')), ('Venta', Decimal('12000.00'))],
        )
        # La deuda sigue pendiente de facturar: la factura suelta no se vincula a movimientos.
        self.assertFalse(InvoiceAccountTransaction.objects.exists())
        preview = self.api.get(f'/api/billing/accounts/{self.client_ri.id}/preview/', {'branch_id': self.old.id})
        self.assertEqual(preview.data['total_pending_to_invoice'], 50000.0)

    def test_final_consumer_client_gets_factura_b_on_the_branch_point_of_sale(self):
        consumer = AccountClient.objects.create(external_id='C-CF', first_name='Ana', last_name='Gomez')

        response = self._issue(consumer, {'items': [{'amount': '5000'}], 'branch_id': self.new.id})

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data['letter'], response.data['point_of_sale']), ('B', 4))

    def test_needs_a_branch_and_valid_amounts(self):
        no_branch = self._issue(self.client_ri, {'items': [{'amount': '100'}]})
        self.assertEqual(no_branch.status_code, 400)
        self.assertIn('sucursal', no_branch.data['detail'])

        bad_amount = self._issue(self.client_ri, {'items': [{'amount': '0'}], 'branch_id': self.old.id})
        self.assertEqual(bad_amount.status_code, 400)
        self.assertIn('Renglon 1', bad_amount.data['detail'])

        empty = self._issue(self.client_ri, {'items': [], 'branch_id': self.old.id})
        self.assertEqual(empty.status_code, 400)
        self.assertFalse(Invoice.objects.exists())

    def test_factura_a_needs_the_client_fiscal_data(self):
        self.client_ri.tax_id = ''
        self.client_ri.tax_id_type = ''
        self.client_ri.save()

        response = self._issue(self.client_ri, {'items': [{'amount': '100'}], 'branch_id': self.old.id})

        self.assertEqual(response.status_code, 400)
        self.assertIn('datos fiscales', response.data['detail'])
        self.assertFalse(Invoice.objects.exists())

    def test_plan_says_letter_and_point_of_sale(self):
        response = self.api.get(f'/api/billing/clients/{self.client_ri.id}/invoice-plan/', {'branch_id': self.new.id})

        self.assertEqual(response.status_code, 200)
        plan = response.data['invoice_plan']
        self.assertEqual((plan['letter'], plan['point_of_sale'], plan['problems']), ('A', 4, []))

        without_branch = self.api.get(f'/api/billing/clients/{self.client_ri.id}/invoice-plan/')
        self.assertTrue(without_branch.data['invoice_plan']['point_of_sale_error'])

    def test_credit_note_cancels_a_standalone_invoice(self):
        response = self._issue(self.client_ri, {'items': [{'amount': '1000'}], 'branch_id': self.old.id})

        credit = self.api.post(f'/api/billing/invoices/{response.data["id"]}/credit-note/', {'reason': 'Error'}, format='json')

        self.assertEqual(credit.status_code, 201, credit.data)
        self.assertEqual((credit.data['letter'], credit.data['voucher_type']), ('A', 3))
        self.assertEqual(Invoice.objects.get(pk=response.data['id']).status, Invoice.Status.CANCELLED)
