from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from statsapp.models import AccountClient, AccountTransaction, Branch, ValeImportBatch


class ValeBranchApiTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username='carni', password='x', is_staff=True, is_superuser=True)
        self.api = APIClient()
        self.api.force_authenticate(user)
        Branch.objects.all().delete()
        self.branch1 = Branch.objects.create(name='Sucursal 1', slug='sucursal-1')
        self.client_a = AccountClient.objects.create(external_id='C1', first_name='Ana', last_name='Lopez')

    def load(self, sucursal=None, amounts=(1000, 2000, 3000, 4000), fecha='2026-12-01'):
        payload = {
            'fecha': fecha,
            'vales': [{'importe': amount, 'cliente_id': str(self.client_a.id), 'cliente_raw': 'Ana'} for amount in amounts],
        }
        if sucursal is not None:
            payload['sucursal'] = sucursal
        return self.api.post('/api/vales/cargar/', payload, format='json')

    def test_branches_get_sequential_numbers(self):
        branch2 = Branch.objects.create(name='Sucursal 2', slug='sucursal-2')
        self.assertEqual(self.branch1.number, 1)
        self.assertEqual(branch2.number, 2)
        response = self.api.get('/api/branches/')
        self.assertEqual([item['number'] for item in response.data], [1, 2])

    def test_single_branch_is_used_by_default(self):
        response = self.load()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['sucursal']['numero'], 1)
        batch = ValeImportBatch.objects.get()
        self.assertEqual(batch.branch, self.branch1)
        self.assertEqual(set(AccountTransaction.objects.values_list('branch_id', flat=True)), {self.branch1.id})

    def test_two_branches_require_choosing_one(self):
        branch2 = Branch.objects.create(name='Sucursal 2', slug='sucursal-2')

        missing = self.load()
        self.assertEqual(missing.status_code, 400)
        self.assertIn('sucursal', missing.data['detail'].lower())

        response = self.load(sucursal=branch2.id)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['sucursal']['numero'], 2)
        self.assertTrue(AccountTransaction.objects.filter(branch=branch2).exists())
        self.assertFalse(AccountTransaction.objects.filter(branch=self.branch1).exists())

    def test_history_shows_and_filters_by_branch(self):
        branch2 = Branch.objects.create(name='Sucursal 2', slug='sucursal-2')
        self.load(sucursal=self.branch1.id, amounts=(10,))
        self.load(sucursal=branch2.id, amounts=(20,))

        all_batches = self.api.get('/api/vales/lotes/')
        only2 = self.api.get('/api/vales/lotes/', {'sucursal': branch2.id})

        self.assertEqual(all_batches.data['count'], 2)
        self.assertEqual(only2.data['count'], 1)
        self.assertEqual(only2.data['results'][0]['sucursal']['numero'], 2)

    def test_same_sheet_in_other_branch_is_not_a_duplicate(self):
        branch2 = Branch.objects.create(name='Sucursal 2', slug='sucursal-2')
        self.assertEqual(self.load(sucursal=self.branch1.id).status_code, 201)

        other_branch = self.load(sucursal=branch2.id)
        same_branch = self.load(sucursal=branch2.id)

        self.assertEqual(other_branch.status_code, 201)
        self.assertEqual(same_branch.status_code, 409)

    def test_resolving_a_pending_vale_keeps_the_batch_branch(self):
        branch2 = Branch.objects.create(name='Sucursal 2', slug='sucursal-2')
        payload = {'fecha': '2026-12-01', 'sucursal': branch2.id, 'vales': [{'importe': 500, 'cliente_raw': 'Desconocido'}]}
        self.api.post('/api/vales/cargar/', payload, format='json')
        item = ValeImportBatch.objects.get().items.get()

        response = self.api.post(f'/api/vales/items/{item.id}/resolver/', {'cliente_id': str(self.client_a.id)}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(AccountTransaction.objects.get().branch, branch2)


class BranchBackfillMigrationTests(TransactionTestCase):
    migrate_from = ('statsapp', '0027_branch_number_vale_batch_branch')
    migrate_to = ('statsapp', '0028_assign_branch_numbers_and_backfill')

    def setUp(self):
        super().setUp()
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_from])
        apps = executor.loader.project_state([self.migrate_from]).apps
        Branch = apps.get_model('statsapp', 'Branch')
        User = apps.get_model('auth', 'User')
        AccountClient = apps.get_model('statsapp', 'AccountClient')
        AccountTransaction = apps.get_model('statsapp', 'AccountTransaction')
        ValeImportBatch = apps.get_model('statsapp', 'ValeImportBatch')

        Branch.objects.all().delete()
        Branch.objects.create(name='Sucursal Primaria', slug='sucursal-primaria')
        user = User.objects.create(username='carni')
        client = AccountClient.objects.create(external_id='C1', last_name='Lopez')
        AccountTransaction.objects.create(
            client=client, external_id='vale-1', date=date(2026, 11, 20),
            original_amount=Decimal('1000'), paid_amount=Decimal('0'), status='activo',
        )
        ValeImportBatch.objects.create(lote_id='lote-viejo', date=date(2026, 11, 20), uploaded_by=user)

    def tearDown(self):
        MigrationExecutor(connection).migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
        super().tearDown()

    def test_existing_loads_move_to_branch_one(self):
        executor = MigrationExecutor(connection)
        executor.migrate([self.migrate_to])
        apps = executor.loader.project_state([self.migrate_to]).apps
        Branch = apps.get_model('statsapp', 'Branch')
        AccountTransaction = apps.get_model('statsapp', 'AccountTransaction')
        ValeImportBatch = apps.get_model('statsapp', 'ValeImportBatch')

        branch = Branch.objects.get(slug='sucursal-primaria')
        self.assertEqual(branch.number, 1)
        self.assertEqual(branch.name, 'Sucursal 1')
        self.assertEqual(AccountTransaction.objects.get().branch_id, branch.id)
        self.assertEqual(ValeImportBatch.objects.get().branch_id, branch.id)
