import os
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from statsapp import vales_services
from statsapp.models import AccountClient, ValeImportBatch, ValeImportItem
from statsapp.vales_matching import MatchMemory, build_ocr_client_hints, match_client


class ValeMatchingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='carni', password='x', is_staff=True, is_superuser=True)
        self.batch = ValeImportBatch.objects.create(lote_id='lote-test', date=date(2026, 11, 20), uploaded_by=self.user)
        self.natalia = AccountClient.objects.create(external_id='C1', first_name='Natalia', last_name='Viglianco')
        self.naty_marquez = AccountClient.objects.create(external_id='C2', first_name='', last_name='Marquez naty')
        self.luis = AccountClient.objects.create(external_id='C3', first_name='Luis', last_name='Coschiza')
        self.dani = AccountClient.objects.create(external_id='C4', first_name='Dani', last_name='Chirino')
        self.damian = AccountClient.objects.create(external_id='C5', first_name='Damian', last_name='Viglianco')

    def history(self, raw, client, times=1):
        for _ in range(times):
            ValeImportItem.objects.create(
                batch=self.batch, date=date(2026, 11, 20), amount=Decimal('1000'), client=client, client_raw=raw,
            )

    def test_history_beats_a_homonym_with_the_exact_name(self):
        # "Naty" coincide exacto con "Marquez naty", pero en las hojas siempre fue Natalia Viglianco.
        self.history('Naty', self.natalia, times=3)

        result = match_client('Naty')

        self.assertEqual(result['client'], self.natalia)
        self.assertEqual(result['match']['motivo'], 'historial')

    def test_single_name_without_history_is_left_for_review(self):
        result = match_client('Naty')

        self.assertIsNone(result['client'])
        self.assertTrue(result['suggestions'])

    def test_similar_history_finds_ocr_variants(self):
        self.history('Luis Cosettizo', self.luis, times=2)
        self.history('Caschito Luis', self.luis)

        result = match_client('Luis Cescariza')

        self.assertEqual(result['suggestions'][0]['cliente']['id'], str(self.luis.id))

    def test_history_conflict_goes_first_but_is_reviewed(self):
        # "Dani" fue casi siempre Damian, pero hay un cliente que se llama exactamente Dani.
        self.history('Dani', self.damian, times=4)
        self.history('Dani', self.dani)

        result = match_client('Dani')

        self.assertEqual(result['suggestions'][0]['cliente']['id'], str(self.damian.id))

    def test_ai_pick_alone_is_only_a_suggestion(self):
        result = match_client('Xyzw', ai_client_id=self.luis.id)

        self.assertIsNone(result['client'])
        self.assertEqual(result['suggestions'][0]['cliente']['id'], str(self.luis.id))
        self.assertEqual(result['suggestions'][0]['motivo'], 'ia')

    def test_ai_disagreeing_with_name_match_blocks_auto(self):
        luis_only = match_client('Luis Coschiza')
        self.assertEqual(luis_only['client'], self.luis)

        disputed = match_client('Luis Coschiza', ai_client_id=self.damian.id)

        self.assertIsNone(disputed['client'])

    def test_hints_list_frequent_clients_with_how_they_are_written(self):
        self.history('Naty', self.natalia, times=3)
        self.history('Luis Cosettizo', self.luis)

        hints = build_ocr_client_hints(MatchMemory.load())

        self.assertEqual(hints['codes']['C1'], str(self.natalia.id))
        self.assertIn('C1: Viglianco, Natalia (se escribe: Naty)', hints['text'])
        self.assertIn('C2: Coschiza, Luis', hints['text'])

    def test_ocr_prompt_includes_hints_and_schema_has_client_code(self):
        prompt = vales_services._ocr_prompt('C1: Viglianco, Natalia')
        self.assertIn('C1: Viglianco, Natalia', prompt)
        schema = vales_services._ocr_response_schema()
        self.assertIn('cliente_codigo', schema['properties']['vales']['items']['required'])

    @mock.patch('statsapp.vales_views.process_ocr_uploads')
    def test_ocr_endpoint_uses_history_and_ai_code(self, process_ocr_mock):
        self.history('Naty', self.natalia, times=3)
        process_ocr_mock.return_value = {
            'fecha_detectada': '2026-11-20',
            'vales': [
                {'importe': 1000, 'cliente_raw': 'Naty', 'cliente_codigo': '', 'detalle': '', 'confianza': 0.9,
                 'source_index': 0},
                {'importe': 2000, 'cliente_raw': 'Nnty V', 'cliente_codigo': 'C1', 'detalle': '', 'confianza': 0.5,
                 'source_index': 0},
            ],
        }
        api = APIClient()
        api.force_authenticate(self.user)
        upload = SimpleUploadedFile('hoja.jpeg', b'fake', content_type='image/jpeg')

        response = api.post('/api/ocr/procesar/', {'fotos': [upload]}, format='multipart')

        self.assertEqual(response.status_code, 200)
        hints_text = process_ocr_mock.call_args.kwargs['hints_text']
        self.assertIn('Viglianco, Natalia', hints_text)
        first, second = response.data['vales']
        self.assertEqual(first['cliente_id'], str(self.natalia.id))
        self.assertEqual(second['sugerencias'][0]['cliente']['id'], str(self.natalia.id))
        # El codigo de la IA no pisa el codigo de cliente que usa la app.
        self.assertNotEqual(second.get('cliente_codigo'), 'C1')


@mock.patch.dict(os.environ, {'OCR_PROVIDER': 'mock'}, clear=False)
class LegacyComparisonTests(TestCase):
    def test_legacy_matcher_is_still_available_for_evaluation(self):
        AccountClient.objects.create(external_id='C1', first_name='Valeria', last_name='Gomez')
        result = vales_services._legacy_match_client_for_ocr('Valeria Gomez')
        self.assertIsNotNone(result['client'])
