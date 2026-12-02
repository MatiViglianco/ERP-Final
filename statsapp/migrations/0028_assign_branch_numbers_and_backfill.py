"""Numera las sucursales y deja en la sucursal 1 todo lo cargado sin sucursal.

Hasta diciembre de 2026 habia un solo local: los lotes de vales y los movimientos de
cuenta corriente se cargaban sin sucursal. A partir de ahora hay dos; todo lo anterior
corresponde a la sucursal vieja, que pasa a ser la sucursal 1.
"""

from django.db import migrations


def forwards(apps, schema_editor):
    Branch = apps.get_model('statsapp', 'Branch')
    ValeImportBatch = apps.get_model('statsapp', 'ValeImportBatch')
    AccountTransaction = apps.get_model('statsapp', 'AccountTransaction')

    next_number = (Branch.objects.exclude(number__isnull=True).order_by('-number').values_list('number', flat=True).first() or 0)
    for branch in Branch.objects.filter(number__isnull=True).order_by('id'):
        next_number += 1
        branch.number = next_number
        branch.save(update_fields=['number'])

    primary = Branch.objects.filter(number=1).first()
    if primary is None:
        return
    if primary.slug == 'sucursal-primaria' and primary.name == 'Sucursal Primaria' \
            and not Branch.objects.filter(name='Sucursal 1').exists():
        primary.name = 'Sucursal 1'
        primary.save(update_fields=['name'])

    ValeImportBatch.objects.filter(branch__isnull=True).update(branch=primary)
    AccountTransaction.objects.filter(branch__isnull=True).update(branch=primary)


class Migration(migrations.Migration):

    dependencies = [
        ('statsapp', '0027_branch_number_vale_batch_branch'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
