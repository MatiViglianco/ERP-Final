"""Mide el emparejamiento OCR -> cliente reproduciendo el historial de vales en orden.

Cada vale se empareja solo con lo aprendido de los vales anteriores y se compara con el
cliente con el que quedo cargado. Sirve para recalibrar los umbrales de
``statsapp/vales_matching.py`` cuando cambie la forma de cargar.

Nota: los alias confirmados se usan tal como estan hoy (incluyen lo aprendido despues),
asi que el resultado es levemente optimista respecto de ese aporte.
"""

from django.core.management.base import BaseCommand

from statsapp import vales_services
from statsapp.models import ValeImportItem
from statsapp.vales_matching import MatchMemory, match_client


class Command(BaseCommand):
    help = 'Mide cuantos vales empareja bien, mal o deja para revisar, usando el historial real.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=0, help='Solo los primeros N vales')
        parser.add_argument('--legacy', action='store_true', help='Medir el emparejamiento anterior (sin historial)')

    def handle(self, *args, **options):
        rows = list(
            ValeImportItem.objects
            .filter(client__isnull=False)
            .exclude(client_raw='')
            .order_by('created_at', 'id')
            .values_list('client_raw', 'client_id')
        )
        if options['limit']:
            rows = rows[:options['limit']]
        memory = MatchMemory()
        stats = {'total': 0, 'auto_ok': 0, 'auto_mal': 0, 'revisar': 0, 'revisar_primera_ok': 0, 'revisar_en_lista': 0}
        for raw, client_id in rows:
            truth = str(client_id)
            if options['legacy']:
                result = vales_services._legacy_match_client_for_ocr(raw, limit=4)
            else:
                result = match_client(raw, memory=memory, limit=4)
            suggestions = [str((item.get('cliente') or {}).get('id')) for item in result.get('suggestions') or []]
            stats['total'] += 1
            if result.get('client'):
                stats['auto_ok' if str(result['client'].id) == truth else 'auto_mal'] += 1
            else:
                stats['revisar'] += 1
                stats['revisar_primera_ok'] += suggestions[:1] == [truth]
                stats['revisar_en_lista'] += truth in suggestions
            memory.add(raw, truth)

        total = stats['total'] or 1
        self.stdout.write(
            f"Vales: {stats['total']}\n"
            f"Asignados solos y bien: {stats['auto_ok']} ({stats['auto_ok'] / total:.1%})\n"
            f"Asignados solos y mal: {stats['auto_mal']} ({stats['auto_mal'] / total:.1%})\n"
            f"Para revisar: {stats['revisar']} (primera sugerencia correcta: {stats['revisar_primera_ok']}, "
            f"en la lista: {stats['revisar_en_lista']})"
        )
