from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from statsapp.models import AccountClient, AccountTransaction, Branch


class AccountWhatsappListTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username='carni', password='x', is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(user)
        Branch.objects.all().delete()
        self.b1 = Branch.objects.create(name='Sucursal 1', slug='sucursal-1')
        self.b2 = Branch.objects.create(name='Sucursal 2', slug='sucursal-2')
        self.ana = AccountClient.objects.create(external_id='C1', first_name='Ana', last_name='Lopez')
        self.beto = AccountClient.objects.create(external_id='C2', first_name='Beto', last_name='Diaz')
        # Ana: mucha deuda vieja, poco consumo en noviembre. Beto: al reves.
        self.tx(self.ana, '50000', date(2026, 10, 5), self.b1)
        self.tx(self.ana, '1000', date(2026, 11, 3), self.b1)
        self.tx(self.beto, '8000', date(2026, 11, 10), self.b1)
        self.tx(self.beto, '2000', date(2026, 11, 20), self.b2)

    def tx(self, client, amount, day, branch):
        AccountTransaction.objects.create(
            client=client, branch=branch, external_id=f'tx-{client.external_id}-{amount}-{day}', date=day,
            original_amount=Decimal(amount), paid_amount=Decimal('0'), status='activo',
        )

    def test_orders_by_month_consumption(self):
        response = self.api.get('/api/accounts/clients/', {'month': '2026-11', 'ordering': 'consumption', 'limit': 10})

        rows = [(row['full_name'], row['month_consumption']) for row in response.data['results']]
        self.assertEqual(rows, [('Diaz, Beto', 10000.0), ('Lopez, Ana', 1000.0)])

    def test_month_consumption_respects_the_branch_filter(self):
        response = self.api.get('/api/accounts/clients/', {
            'month': '2026-11', 'ordering': 'consumption', 'branch_id': self.b1.id, 'limit': 10,
        })

        rows = {row['full_name']: (row['month_consumption'], row['branch_total_debt']) for row in response.data['results']}
        self.assertEqual(rows['Diaz, Beto'], (8000.0, 8000.0))
        self.assertEqual(rows['Lopez, Ana'], (1000.0, 51000.0))

    def test_without_month_the_field_is_absent(self):
        response = self.api.get('/api/accounts/clients/', {'limit': 10})
        self.assertIsNone(response.data['results'][0]['month_consumption'])

    def test_surcharge_flag_can_be_toggled(self):
        response = self.api.patch(f'/api/accounts/clients/{self.ana.id}/', {'whatsapp_surcharge': True}, format='json')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['whatsapp_surcharge'])
        self.ana.refresh_from_db()
        self.assertTrue(self.ana.whatsapp_surcharge)
        off = self.api.patch(f'/api/accounts/clients/{self.ana.id}/', {'whatsapp_surcharge': False}, format='json')
        self.assertFalse(off.data['whatsapp_surcharge'])
