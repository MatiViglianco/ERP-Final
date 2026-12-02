import json
from decimal import Decimal
from datetime import date, datetime, timedelta
from uuid import uuid4
from collections import Counter, OrderedDict, defaultdict
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction as db_transaction
from django.db.models import (
    Case,
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    Max,
    Min,
    OuterRef,
    Q,
    Subquery,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, ExtractYear, ExtractMonth, TruncDate
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework import status

from .utils import parse_csv_and_aggregate, parse_csv_rows, _to_float, aggregate_rows, _parse_units, parse_santander_csv, parse_bancon_file
from .models import (
    Branch,
    UploadBatch,
    Record,
    BankUploadBatch,
    BankTransaction,
    AccountClient,
    AccountTransaction,
    SalesManualEntry,
    ExpenseCategory,
    ExpenseSubcategory,
    ExpenseEntry,
    BankExpenseAssignment,
)
from .fiscal_receivers import (
    ReceiverError,
    normalize_tax_id,
    normalize_vat_condition,
    voucher_letter,
    voucher_type_for_condition,
)
from .text_utils import normalize_search_text

SPANISH_MONTHS = [
    'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio',
    'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'
]

SPANISH_WEEKDAYS = [
    'lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo'
]


def _serialize_branch(branch):
    if not branch:
        return None
    return {
        'id': branch.id,
        'number': branch.number,
        'name': branch.name,
        'slug': branch.slug,
        'active': branch.active,
        'point_of_sale': branch.point_of_sale,
        'fiscal_address': branch.fiscal_address,
    }


def _parse_branch_from_request(request):
    data = getattr(request, 'data', {}) or {}
    post = getattr(request, 'POST', {}) or {}
    query = getattr(request, 'query_params', None) or getattr(request, 'GET', {}) or {}
    branch_id = post.get('branch_id') or data.get('branch_id') or query.get('branch_id')
    branch_name = post.get('branch_name') or data.get('branch_name') or query.get('branch_name')
    if branch_id:
        return Branch.objects.filter(pk=branch_id, active=True).first()
    if branch_name:
        cleaned = str(branch_name).strip()
        if cleaned:
            slug = normalize_search_text(cleaned).replace(' ', '-')
            branch, _ = Branch.objects.get_or_create(slug=slug, defaults={'name': cleaned})
            return branch
    return None


def _branch_id_from_params(params):
    branch_id = (params.get('branch_id') or '').strip()
    return branch_id if branch_id and branch_id.lower() != 'all' else None


@api_view(['GET', 'POST'])
@permission_classes([IsAdminUser])
def branches(request):
    if request.method == 'POST':
        data = request.data or {}
        name = (data.get('name') or '').strip()
        if len(name) < 2:
            return Response({'detail': 'Nombre de sucursal requerido'}, status=status.HTTP_400_BAD_REQUEST)
        slug = (data.get('slug') or normalize_search_text(name).replace(' ', '-')).strip('-')
        branch, created = Branch.objects.get_or_create(slug=slug, defaults={'name': name})
        if not created and branch.name != name:
            branch.name = name
            branch.active = True
            branch.save(update_fields=['name', 'active', 'updated_at'])
        return Response(_serialize_branch(branch), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
    qs = Branch.objects.filter(active=True).order_by('number', 'name')
    return Response([_serialize_branch(branch) for branch in qs])


@api_view(['PATCH'])
@permission_classes([IsAdminUser])
def branch_detail(request, pk):
    """Punto de venta de ARCA y domicilio comercial con los que factura el local."""
    branch = get_object_or_404(Branch, pk=pk, active=True)
    data = request.data or {}
    fields = []
    if 'point_of_sale' in data:
        raw = data.get('point_of_sale')
        if raw in (None, ''):
            value = None
        else:
            try:
                value = int(str(raw).strip())
            except (TypeError, ValueError):
                value = 0
            if not 1 <= value <= 99998:
                return Response({'detail': 'El punto de venta debe ser un numero entre 1 y 99998'},
                                status=status.HTTP_400_BAD_REQUEST)
        branch.point_of_sale = value
        fields.append('point_of_sale')
    if 'fiscal_address' in data:
        branch.fiscal_address = str(data.get('fiscal_address') or '').strip()[:255]
        fields.append('fiscal_address')
    if fields:
        branch.save(update_fields=fields + ['updated_at'])
    return Response(_serialize_branch(branch))

def _format_spanish_month(date_obj):
    return f"{SPANISH_MONTHS[date_obj.month - 1]} de {date_obj.year}".capitalize()

def _format_spanish_day(date_obj):
    weekday = SPANISH_WEEKDAYS[date_obj.weekday()]
    month = SPANISH_MONTHS[date_obj.month - 1]
    return f"{weekday}, {date_obj.day} de {month} de {date_obj.year}".capitalize()


@api_view(['POST'])
@permission_classes([IsAdminUser])
def upload_csv(request):
    f = request.FILES.get('file')
    if not f:
        return Response({'detail': 'Falta el archivo "file"'}, status=status.HTTP_400_BAD_REQUEST)

    truthy = {'1', 'true', 'on', 'yes', 'si', 'sí', 's'}
    overwrite_requested = (request.POST.get('overwrite') or '').strip().lower() in truthy
    branch = _parse_branch_from_request(request)

    try:
        rows = parse_csv_rows(f.file)

        fecha_desde_str = (request.POST.get('fecha_desde') or '').strip() or None
        fecha_hasta_str = (request.POST.get('fecha_hasta') or '').strip() or None
        fecha_str = (request.POST.get('fecha') or '').strip() or None
        solo_hoy = (request.POST.get('solo_hoy') or '').strip().lower() in truthy

        def to_date(s):
            if not s:
                return None
            return date.fromisoformat(s)

        fecha_desde = to_date(fecha_desde_str)
        fecha_hasta = to_date(fecha_hasta_str)
        single_date_input = to_date(fecha_str)

        single_date_final = None
        if solo_hoy:
            single_date_final = date.today()
        elif single_date_input is not None:
            single_date_final = single_date_input
        elif (fecha_desde is not None) and (fecha_hasta is not None) and (fecha_desde == fecha_hasta):
            single_date_final = fecha_desde

        is_single = single_date_final is not None

        conflict_q = None
        if is_single:
            target = single_date_final or fecha_desde or fecha_hasta
            if target:
                conflict_q = (
                    Q(is_single_day=True, single_date=target) |
                    (Q(is_single_day=False, fecha_desde__lte=target) & Q(fecha_hasta__gte=target))
                )
        else:
            if fecha_desde and fecha_hasta:
                conflict_q = (
                    Q(is_single_day=True, single_date__range=[fecha_desde, fecha_hasta]) |
                    (Q(is_single_day=False, fecha_desde__lte=fecha_hasta) & Q(fecha_hasta__gte=fecha_desde))
                )

        if conflict_q is not None:
            conflicts = UploadBatch.objects.filter(conflict_q)
            conflicts = conflicts.filter(branch=branch) if branch else conflicts.filter(branch__isnull=True)
            if conflicts.exists():
                if not overwrite_requested:
                    conflict_info = [
                        {
                            'id': b.id,
                            'fecha': b.single_date.isoformat() if b.single_date else None,
                            'desde': b.fecha_desde.isoformat() if b.fecha_desde else None,
                            'hasta': b.fecha_hasta.isoformat() if b.fecha_hasta else None,
                            'branch': _serialize_branch(b.branch),
                        }
                        for b in conflicts
                    ]
                    return Response(
                        {
                            'detail': 'Ya existen datos cargados para ese período. ¿Deseás sobrescribirlos?',
                            'requires_overwrite': True,
                            'conflicts': conflict_info,
                        },
                        status=status.HTTP_409_CONFLICT,
                    )
                conflicts.delete()

        batch = UploadBatch.objects.create(
            original_filename=getattr(f, 'name', ''),
            branch=branch,
            fecha_desde=None if is_single else fecha_desde,
            fecha_hasta=None if is_single else fecha_hasta,
            single_date=single_date_final,
            is_single_day=is_single,
            is_only_today=solo_hoy,
        )

        objs = []
        for r in rows:
            units = _parse_units(r)
            objs.append(Record(
                batch=batch,
                cod_seccion=(r.get('CODSECCION') or '').strip(),
                dsc_seccion=(r.get('DSCSECCION') or '').strip(),
                cod_familia=(r.get('CODFAMILIA') or '').strip(),
                dsc_familia=(r.get('DSCFAMILIA') or '').strip(),
                nro_plu=(r.get('NROPLU') or '').strip(),
                nom_plu=(r.get('NOMPLU') or '').strip(),
                uni=(r.get('UNI') or '').strip(),
                peso=_to_float(r.get('PESO')),
                imp=_to_float(r.get('IMP')),
                units=units,
            ))
        if objs:
            Record.objects.bulk_create(objs, batch_size=1000)

        data = aggregate_rows(rows)
        data['period'] = {
            'fecha': single_date_final.isoformat() if single_date_final else None,
            'desde': fecha_desde.isoformat() if fecha_desde and not is_single else None,
            'hasta': fecha_hasta.isoformat() if fecha_hasta and not is_single else None,
            'branch': _serialize_branch(branch),
        }
        data['batch_id'] = batch.id
        return Response(data)
    except Exception as e:
        return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

def _filter_qs(params):
    qs = Record.objects.select_related('batch').all()
    desde_s = params.get('fecha_desde')
    hasta_s = params.get('fecha_hasta')
    seccion = params.get('seccion')
    familia = params.get('familia')
    producto = params.get('producto')
    only_today = (params.get('only_today') or '').lower() in ['1', 'true', 'on', 'yes', 'si', 'sí']
    batch_id = params.get('batch_id')
    branch_id = _branch_id_from_params(params)

    def to_date(s):
        try:
            return date.fromisoformat(s) if s else None
        except Exception:
            return None

    desde = to_date(desde_s)
    hasta = to_date(hasta_s)

    if batch_id:
        qs = qs.filter(batch_id=batch_id)
    else:
        q = Q()
        if only_today:
            q &= Q(batch__is_only_today=True) | Q(batch__single_date=date.today())
        if desde and hasta:
            # Batches de un día: entre rango; rangos: solapamiento
            q &= (
                Q(batch__single_date__range=[desde, hasta]) |
                (Q(batch__fecha_desde__lte=hasta) & Q(batch__fecha_hasta__gte=desde))
            )
        elif desde:
            q &= (Q(batch__single_date__gte=desde) | Q(batch__fecha_hasta__gte=desde))
        elif hasta:
            q &= (Q(batch__single_date__lte=hasta) | Q(batch__fecha_desde__lte=hasta))
        qs = qs.filter(q)
    if branch_id:
        qs = qs.filter(batch__branch_id=branch_id)

    if seccion:
        qs = qs.filter(dsc_seccion=seccion)
    if familia:
        qs = qs.filter(dsc_familia=familia)
    if producto:
        qs = qs.filter(nom_plu=producto)
    return qs


def _parse_query_date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@api_view(['GET'])
@permission_classes([IsAdminUser])
def stats(request):
    qs = _filter_qs(request.GET)

    totals = qs.aggregate(
        rows=Count('id'),
        peso=Sum('peso'),
        units=Sum('units'),
        imp=Sum('imp'),
    )

    period = qs.aggregate(
        start=Min(Coalesce('batch__single_date', 'batch__fecha_desde')),
        end=Max(Coalesce('batch__single_date', 'batch__fecha_hasta')),
    )

    by_seccion = (
        qs.values('dsc_seccion')
        .annotate(count=Count('id'), peso=Sum('peso'), units=Sum('units'), imp=Sum('imp'))
        .order_by('-imp')
    )
    by_producto = (
        qs.values('nom_plu')
        .annotate(count=Count('id'), peso=Sum('peso'), units=Sum('units'), imp=Sum('imp'))
        .order_by('-imp')[:20]
    )

    def _fmt_list(iterable, key):
        return [
            {
                'label': (row.get(key) or '').strip() or '(vacío)',
                'count': row['count'] or 0,
                'peso': round((row['peso'] or 0.0), 3),
                'units': round((row['units'] or 0.0), 3),
                'imp': round((row['imp'] or 0.0), 2),
            } for row in iterable
        ]

    return Response({
        'totals': {
            'rows': totals.get('rows') or 0,
            'peso': round((totals.get('peso') or 0.0), 3),
            'units': round((totals.get('units') or 0.0), 3),
            'imp': round((totals.get('imp') or 0.0), 2),
        },
        'by_seccion': _fmt_list(by_seccion, 'dsc_seccion'),
        'top_productos': _fmt_list(by_producto, 'nom_plu'),
        'period': {
            'desde': period.get('start').isoformat() if period.get('start') else None,
            'hasta': period.get('end').isoformat() if period.get('end') else None,
        }
    })


@api_view(['GET'])
@permission_classes([IsAdminUser])
def list_filters(request):
    qs = _filter_qs(request.GET)
    secciones = sorted(set(qs.values_list('dsc_seccion', flat=True)))
    familias = sorted(set(qs.values_list('dsc_familia', flat=True)))
    productos = sorted(set(qs.values_list('nom_plu', flat=True)))
    return Response({
        'secciones': [s for s in secciones if (s or '').strip() != ''],
        'familias': [f for f in familias if (f or '').strip() != ''],
        'productos': [p for p in productos if (p or '').strip() != ''],
    })


@api_view(['GET'])
@permission_classes([IsAdminUser])
def list_batches(request):
    batches = UploadBatch.objects.select_related('branch')
    branch_id = _branch_id_from_params(request.query_params)
    if branch_id:
        batches = batches.filter(branch_id=branch_id)
    batches = batches.order_by('-created_at')[:100]
    def to_dict(b):
        return {
            'id': b.id,
            'created_at': b.created_at.isoformat(),
            'filename': b.original_filename,
            'fecha': b.single_date.isoformat() if b.single_date else None,
            'desde': b.fecha_desde.isoformat() if b.fecha_desde else None,
            'hasta': b.fecha_hasta.isoformat() if b.fecha_hasta else None,
            'is_single_day': b.is_single_day,
            'is_only_today': b.is_only_today,
            'branch': _serialize_branch(b.branch),
        }
    return Response([to_dict(b) for b in batches])


@api_view(['GET'])
@permission_classes([IsAdminUser])
def sales_daily(request):
    branch_id = _branch_id_from_params(request.query_params)
    qs = Record.objects.select_related('batch').annotate(
        day=Coalesce('batch__single_date', 'batch__fecha_desde', 'batch__fecha_hasta'),
    ).exclude(day__isnull=True)
    batch_id = request.query_params.get('batch_id')
    if branch_id:
        qs = qs.filter(batch__branch_id=branch_id)

    all_years_qs = Record.objects.annotate(
        day=Coalesce('batch__single_date', 'batch__fecha_desde', 'batch__fecha_hasta')
    ).exclude(day__isnull=True)
    if branch_id:
        all_years_qs = all_years_qs.filter(batch__branch_id=branch_id)
    all_years = all_years_qs.annotate(year=ExtractYear('day')).values_list('year', flat=True).distinct()
    available_years = sorted([year for year in all_years if year])
    requested_year = _safe_int(request.query_params.get('year'), None)
    if not requested_year:
        requested_year = (available_years[-1] if available_years else date.today().year)
    qs = qs.filter(day__year=requested_year)
    annotated_for_months = qs.annotate(month=ExtractMonth('day'))
    available_months = sorted(annotated_for_months.values_list('month', flat=True).distinct())
    requested_month = _safe_int(request.query_params.get('month'), None)
    if requested_month:
        qs = qs.filter(day__month=requested_month)

    per_day = list(
        qs.values('batch_id', 'day')
        .annotate(
            ventas=Sum('imp'),
            peso=Sum('peso'),
            units=Sum('units'),
            registros=Count('id'),
        )
        .order_by('day')
    )

    batch_ids = {row['batch_id'] for row in per_day if row.get('batch_id')}
    batch_map = {b.id: b for b in UploadBatch.objects.filter(id__in=batch_ids)}
    manual_entries = SalesManualEntry.objects.filter(batch_id__in=batch_ids).filter(date__in=[row['day'] for row in per_day if row['day']])
    manual_map = {(entry.batch_id, entry.date): entry for entry in manual_entries}

    def _batch_label(batch):
        if not batch:
            return ''
        if batch.single_date:
            return batch.single_date.strftime('%d/%m/%Y')
        if batch.fecha_desde and batch.fecha_hasta:
            return f"{batch.fecha_desde.strftime('%d/%m/%Y')} al {batch.fecha_hasta.strftime('%d/%m/%Y')}"
        if batch.fecha_desde:
            return batch.fecha_desde.strftime('%d/%m/%Y')
        if batch.fecha_hasta:
            return batch.fecha_hasta.strftime('%d/%m/%Y')
        return f"Lote #{batch.id}"

    def _manual_field(entry, field):
        if not entry:
            return 0.0
        return float(getattr(entry, field) or 0)

    results = []
    totals = {'ventas': 0.0}
    sorted_rows = sorted(per_day, key=lambda r: r.get('day') or date.today())

    previous_fc_final = 0.0
    for idx, row in enumerate(sorted_rows):
        ventas = float(row.get('ventas') or 0.0)
        totals['ventas'] += ventas
        batch = batch_map.get(row.get('batch_id'))
        day_value = row.get('day')
        manual = manual_map.get((row.get('batch_id'), day_value))
        manual_values = {
            'anulado': _manual_field(manual, 'anulado'),
            'fcInicialManual': _manual_field(manual, 'fc_inicial'),
            'pagos': _manual_field(manual, 'pagos'),
            'debitos': _manual_field(manual, 'debitos'),
            'gastos': _manual_field(manual, 'gastos'),
            'vales': _manual_field(manual, 'vales'),
            'fcFinal': _manual_field(manual, 'fc_final'),
        }
        if idx == 0:
            fc_inicial_value = manual_values['fcInicialManual']
        else:
            fc_inicial_value = previous_fc_final
        previous_fc_final = manual_values['fcFinal']
        row_total = ventas + fc_inicial_value + manual_values['pagos'] - manual_values['fcFinal'] - manual_values['anulado'] - manual_values['debitos'] - manual_values['gastos'] - manual_values['vales']
        results.append({
            'batch_id': row.get('batch_id'),
            'date': day_value.isoformat() if day_value else None,
            'date_label': _format_spanish_day(day_value) if day_value else 'Sin fecha',
            'ventas': round(ventas, 2),
            'rows': row.get('registros') or 0,
            'dataset_label': _batch_label(batch),
            'source': getattr(batch, 'original_filename', '') if batch else '',
            'base_row': idx == 0,
            'fcInicialValue': round(fc_inicial_value, 2),
            'row_total': round(row_total, 2),
            **manual_values,
        })

    month_label = SPANISH_MONTHS[requested_month - 1].capitalize() if requested_month and 1 <= requested_month <= 12 else None
    dataset_info = None
    if batch_id:
        dataset_info = next((row for row in results if str(row.get('batch_id')) == str(batch_id)), None)

    week_summary = OrderedDict()
    stats = {'total_sales': 0.0, 'days': len(results), 'max_day': None}
    for row in results:
        if not row.get('date'):
            continue
        day_obj = date.fromisoformat(row['date'])
        week_key = day_obj.isocalendar()[:2]
        entry = week_summary.setdefault(week_key, {'start': day_obj, 'end': day_obj, 'total': 0.0})
        entry['start'] = min(entry['start'], day_obj)
        entry['end'] = max(entry['end'], day_obj)
        entry['total'] += row['row_total']
        stats['total_sales'] += row['row_total']
        if not stats.get('max_day') or row['row_total'] > stats['max_day']['total']:
            stats['max_day'] = {'date': row['date'], 'label': row['date_label'], 'total': row['row_total']}

    stats['average_daily'] = round(stats['total_sales'] / stats['days'], 2) if stats['days'] else 0.0
    stats['total_sales'] = round(stats['total_sales'], 2)

    formatted_weeks = []
    for (iso_year, iso_week), info in week_summary.items():
        formatted_weeks.append({
            'year': iso_year,
            'week': iso_week,
            'start': info['start'].isoformat(),
            'end': info['end'].isoformat(),
            'total': round(info['total'], 2),
        })

    return Response({
        'results': results,
        'filters': {
            'year': requested_year,
            'month': requested_month,
            'month_label': month_label,
            'batch_id': batch_id,
            'available_years': available_years,
            'available_months': available_months,
            'branch_id': branch_id,
        },
        'dataset': dataset_info,
        'stats': stats,
        'week_summary': formatted_weeks,
    })


@api_view(['POST'])
@permission_classes([IsAdminUser])
def sales_manual_entry(request):
    data = request.data or {}
    batch_id = data.get('batch_id')
    date_str = data.get('date')
    values = data.get('values') or {}
    if not batch_id or not date_str:
        return Response({'detail': 'batch_id y date son obligatorios'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        entry_date = date.fromisoformat(date_str)
    except ValueError:
        return Response({'detail': 'Fecha invalida'}, status=status.HTTP_400_BAD_REQUEST)
    batch = get_object_or_404(UploadBatch, pk=batch_id)

    def _to_decimal(key):
        raw = values.get(key)
        if raw in (None, ''):
            return Decimal('0')
        try:
            return Decimal(str(raw))
        except Exception:
            return Decimal('0')

    entry, _ = SalesManualEntry.objects.update_or_create(
        batch=batch,
        date=entry_date,
        defaults={
            'anulado': _to_decimal('anulado'),
            'fc_inicial': _to_decimal('fc_inicial'),
            'pagos': _to_decimal('pagos'),
            'debitos': _to_decimal('debitos'),
            'gastos': _to_decimal('gastos'),
            'vales': _to_decimal('vales'),
            'fc_final': _to_decimal('fc_final'),
            'total': _to_decimal('total'),
        },
    )
    return Response({
        'batch_id': batch_id,
        'date': entry.date.isoformat(),
        'values': {
            'anulado': float(entry.anulado),
            'fc_inicial': float(entry.fc_inicial),
            'pagos': float(entry.pagos),
            'debitos': float(entry.debitos),
            'gastos': float(entry.gastos),
            'vales': float(entry.vales),
            'fc_final': float(entry.fc_final),
            'total': float(entry.total),
        },
    })


@api_view(['GET'])
@permission_classes([IsAdminUser])
def product_trend(request):
    product = request.GET.get('product') or request.GET.get('producto') or ''
    product = product.strip()
    if not product:
        return Response({'detail': 'Falta el parámetro "product"'}, status=status.HTTP_400_BAD_REQUEST)

    qs = _filter_qs(request.GET).filter(nom_plu=product)
    qs = qs.annotate(day=Coalesce('batch__single_date', 'batch__fecha_desde', 'batch__fecha_hasta'))
    per_day = (
        qs.values('day')
        .annotate(imp=Sum('imp'), peso=Sum('peso'), units=Sum('units'))
        .order_by('day')
    )
    data = []
    for row in per_day:
        day = row.get('day')
        data.append({
            'date': day.isoformat() if day else None,
            'imp': round((row.get('imp') or 0.0), 2),
            'peso': round((row.get('peso') or 0.0), 3),
            'units': round((row.get('units') or 0.0), 3),
        })
    return Response({'product': product, 'series': data})


@api_view(['POST'])
@permission_classes([IsAdminUser])
def upload_bank_file(request):
    bank = (request.POST.get('bank') or '').strip().lower()
    if bank not in {'santander', 'bancon'}:
        return Response({'detail': 'Banco invalido. Use "santander" o "bancon"'}, status=status.HTTP_400_BAD_REQUEST)

    uploaded_files = request.FILES.getlist('file')
    if not uploaded_files:
        return Response({'detail': 'Falta el archivo a subir'}, status=status.HTTP_400_BAD_REQUEST)

    def _normalize_text(value):
        return ' '.join((value or '').strip().lower().split())

    def _tx_key(date_value, concept_value, description_value, amount_value):
        return (
            date_value,
            _normalize_text(concept_value),
            _normalize_text(description_value),
            round(float(amount_value or 0.0), 2),
        )

    # Several files may cover overlapping periods (e.g. Santander only exports ~15 days
    # at a time). Merge them as a multiset union: a movement present in two files counts
    # once, while identical movements repeated inside one file are all kept.
    parser = parse_santander_csv if bank == 'santander' else parse_bancon_file
    rows = []
    merged_counts = Counter()
    overlap_count = 0
    for uploaded in uploaded_files:
        try:
            file_rows = parser(uploaded)
        except Exception as exc:
            name = getattr(uploaded, 'name', '') or 'archivo'
            detail = f'{name}: {exc}' if len(uploaded_files) > 1 else str(exc)
            return Response({'detail': detail}, status=status.HTTP_400_BAD_REQUEST)
        file_counts = Counter()
        for row in file_rows:
            key = _tx_key(row.get('date'), row.get('concept'), row.get('description'), row.get('amount'))
            file_counts[key] += 1
            if file_counts[key] > merged_counts[key]:
                merged_counts[key] += 1
                rows.append(row)
            else:
                overlap_count += 1

    dates = sorted([row['date'] for row in rows if row.get('date')])
    if not dates:
        return Response({'detail': 'No se detectaron fechas validas en el archivo'}, status=status.HTTP_400_BAD_REQUEST)
    fecha_desde, fecha_hasta = dates[0], dates[-1]

    existing_by_key = defaultdict(list)
    existing_qs = BankTransaction.objects.filter(
        batch__bank=bank,
        date__gte=fecha_desde,
        date__lte=fecha_hasta,
    ).order_by('id')
    for transaction in existing_qs:
        key = _tx_key(transaction.date, transaction.concept, transaction.description, transaction.amount)
        existing_by_key[key].append(transaction)

    unique_rows = []
    duplicate_count = 0
    enriched_duplicates = []
    for row in rows:
        key = _tx_key(row.get('date'), row.get('concept'), row.get('description'), row.get('amount'))
        existing_transactions = existing_by_key.get(key) or []
        if existing_transactions:
            existing = existing_transactions.pop(0)
            raw_details = row.get('raw_details') or ''
            if raw_details and not existing.raw_details:
                existing.raw_details = raw_details
                enriched_duplicates.append(existing)
            duplicate_count += 1
            continue
        unique_rows.append(row)

    if enriched_duplicates:
        BankTransaction.objects.bulk_update(enriched_duplicates, ['raw_details'], batch_size=1000)

    if not unique_rows:
        return Response({
            'batch_id': None,
            'summary': {
                'ingresos': 0.0,
                'egresos': 0.0,
                'neto': 0.0,
                'desde': fecha_desde.isoformat(),
                'hasta': fecha_hasta.isoformat(),
                'movimientos': 0,
                'movimientos_total': len(rows),
                'duplicados': duplicate_count,
                'detalles_actualizados': len(enriched_duplicates),
                'archivos': len(uploaded_files),
                'solapados_entre_archivos': overlap_count,
            },
            'detail': 'No se encontraron movimientos nuevos. Se conservaron los existentes.',
        })

    unique_dates = sorted([row['date'] for row in unique_rows if row.get('date')])
    fecha_desde_new = unique_dates[0] if unique_dates else fecha_desde
    fecha_hasta_new = unique_dates[-1] if unique_dates else fecha_hasta

    batch = BankUploadBatch.objects.create(
        bank=bank,
        original_filename=', '.join(getattr(f, 'name', '') or '' for f in uploaded_files)[:255],
        fecha_desde=fecha_desde_new,
        fecha_hasta=fecha_hasta_new,
    )

    txs = [
        BankTransaction(
            batch=batch,
            date=row['date'],
            concept=row.get('concept') or '',
            description=row.get('description') or '',
            raw_details=row.get('raw_details') or '',
            amount=row.get('amount') or 0.0,
        )
        for row in unique_rows
    ]
    BankTransaction.objects.bulk_create(txs, batch_size=1000)

    ingresos = sum(row['amount'] for row in unique_rows if row['amount'] > 0)
    egresos = sum(row['amount'] for row in unique_rows if row['amount'] < 0)
    return Response({
        'batch_id': batch.id,
        'summary': {
            'ingresos': round(ingresos, 2),
            'egresos': round(abs(egresos), 2),
            'neto': round(ingresos + egresos, 2),
            'desde': batch.fecha_desde.isoformat(),
            'hasta': batch.fecha_hasta.isoformat(),
            'movimientos': len(unique_rows),
            'movimientos_total': len(rows),
            'duplicados': duplicate_count,
            'detalles_actualizados': len(enriched_duplicates),
            'archivos': len(uploaded_files),
            'solapados_entre_archivos': overlap_count,
        }
    })


@api_view(['GET'])
@permission_classes([IsAdminUser])
def bank_stats(request):
    base_qs = BankTransaction.objects.select_related('batch')
    selected_bank = (request.GET.get('bank') or '').strip().lower() or 'santander'
    desde = _parse_query_date(request.GET.get('fecha_desde'))
    hasta = _parse_query_date(request.GET.get('fecha_hasta'))
    year_qs = base_qs
    if selected_bank in {'santander', 'bancon'}:
        year_qs = year_qs.filter(batch__bank=selected_bank)
    available_years = sorted([
        year for year in (
            year_qs.exclude(date__isnull=True)
            .annotate(year=ExtractYear('date'))
            .values_list('year', flat=True)
            .distinct()
        )
        if year
    ])

    def apply_filters(queryset, bank_override=None):
        query = queryset
        bank_key = selected_bank if bank_override is None else bank_override
        if bank_key in {'santander', 'bancon'}:
            query = query.filter(batch__bank=bank_key)
        if desde:
            query = query.filter(date__gte=desde)
        if hasta:
            query = query.filter(date__lte=hasta)
        return query

    def summarize(queryset):
        totals = queryset.aggregate(
            ingresos=Sum('amount', filter=Q(amount__gt=0)),
            egresos=Sum('amount', filter=Q(amount__lt=0)),
            movimientos=Count('id'),
        )
        ingresos_total = round((totals.get('ingresos') or 0.0), 2)
        egresos_total = round(abs(totals.get('egresos') or 0.0), 2)

        per_day = queryset.values('date').annotate(
            ingresos=Sum('amount', filter=Q(amount__gt=0)),
            egresos=Sum('amount', filter=Q(amount__lt=0)),
        ).order_by('date')
        series = [
            {
                'date': row['date'].isoformat(),
                'ingresos': round(row.get('ingresos') or 0.0, 2),
                'egresos': round(abs(row.get('egresos') or 0.0), 2),
            } for row in per_day
        ]

        def _concept_list(filtro, kind):
            data = (
                queryset.filter(filtro)
                .values('concept')
                .annotate(total=Sum('amount'), count=Count('id'))
                .order_by('-total' if kind == 'income' else 'total')
            )
            results = []
            for row in data[:20]:
                amount = row['total'] or 0.0
                if kind == 'expense':
                    amount = abs(amount)
                results.append({
                    'label': (row['concept'] or '').strip() or '(sin concepto)',
                    'total': round(amount, 2),
                    'count': row['count'] or 0,
                })
            return results

        def _concept_entries(filtro, kind):
            rows = (
                queryset.filter(filtro)
                .order_by('-date')
                .values('concept', 'description', 'date', 'amount')
            )
            data = {}
            for row in rows:
                concept_label = (row['concept'] or '').strip() or '(sin concepto)'
                description_label = (row['description'] or '').strip() or '(sin descripcion)'
                amount = row['amount'] or 0.0
                if kind == 'expense':
                    amount = abs(amount)
                data.setdefault(concept_label, []).append({
                    'date': row['date'].isoformat() if row['date'] else None,
                    'description': description_label,
                    'amount': round(amount, 2),
                })
            return data

        return {
            'totals': {
                'ingresos': ingresos_total,
                'egresos': egresos_total,
                'neto': round(ingresos_total - egresos_total, 2),
                'movimientos': totals.get('movimientos') or 0,
            },
            'ingresos_por_concepto': _concept_list(Q(amount__gt=0), 'income'),
            'egresos_por_concepto': _concept_list(Q(amount__lt=0), 'expense'),
            'serie_diaria': series,
            'concept_entries': {
                'ingresos': _concept_entries(Q(amount__gt=0), 'income'),
                'egresos': _concept_entries(Q(amount__lt=0), 'expense'),
            },
        }

    main_qs = apply_filters(base_qs)
    summary = summarize(main_qs)

    bounds = main_qs.aggregate(
        start=Min('date'),
        end=Max('date'),
    )

    return Response({
        'filters': {
            'bank': selected_bank,
            'desde': desde.isoformat() if desde else bounds.get('start').isoformat() if bounds.get('start') else None,
            'hasta': hasta.isoformat() if hasta else bounds.get('end').isoformat() if bounds.get('end') else None,
            'available_years': available_years,
        },
        **summary,
    })


def _normalize_expense_label(value):
    return (value or '').strip().upper()


def _serialize_expense(entry):
    return {
        'id': str(entry.id),
        'external_id': entry.external_id,
        'branch': _serialize_branch(entry.branch),
        'date': entry.date.isoformat() if entry.date else None,
        'amount': float(entry.amount or 0),
        'method': entry.method,
        'category': entry.category or '',
        'subcategory': entry.subcategory or '',
        'description': entry.description or '',
        'source': 'manual',
    }


def _serialize_expense_categories():
    categories = ExpenseCategory.objects.prefetch_related('subcategories').order_by('name')
    mapping = OrderedDict()
    for category in categories:
        subs = list(category.subcategories.order_by('name').values_list('name', flat=True))
        mapping[category.name] = subs
    return mapping


@api_view(['GET', 'POST'])
@permission_classes([IsAdminUser])
def expenses(request):
    if request.method == 'GET':
        entries = ExpenseEntry.objects.select_related('branch').all().order_by('-date', '-created_at')
        branch_id = _branch_id_from_params(request.query_params)
        if branch_id:
            entries = entries.filter(branch_id=branch_id)
        return Response([_serialize_expense(entry) for entry in entries])

    data = request.data or {}
    branch = _parse_branch_from_request(request)
    date_value = _parse_client_date(data.get('date'))
    if not date_value:
        return Response({'detail': 'Fecha invalida'}, status=status.HTTP_400_BAD_REQUEST)

    amount = _parse_decimal(data.get('amount'))
    if amount <= Decimal('0'):
        return Response({'detail': 'El monto debe ser mayor a cero'}, status=status.HTTP_400_BAD_REQUEST)

    method = _normalize_expense_label(data.get('method'))
    if method not in ExpenseEntry.Method.values:
        method = ExpenseEntry.Method.CASH

    category = _normalize_expense_label(data.get('category'))
    subcategory = _normalize_expense_label(data.get('subcategory'))
    description = (data.get('description') or '').strip()
    external_id = (data.get('external_id') or '').strip() or None

    if external_id:
        entry, created = ExpenseEntry.objects.update_or_create(
            external_id=external_id,
            defaults={
                'date': date_value,
                'amount': amount,
                'branch': branch,
                'method': method,
                'category': category,
                'subcategory': subcategory,
                'description': description,
            },
        )
        return Response(_serialize_expense(entry), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    entry = ExpenseEntry.objects.create(
        date=date_value,
        amount=amount,
        branch=branch,
        method=method,
        category=category,
        subcategory=subcategory,
        description=description,
    )
    return Response(_serialize_expense(entry), status=status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAdminUser])
def expense_detail(request, pk):
    entry = get_object_or_404(ExpenseEntry, pk=pk)

    if request.method == 'DELETE':
        entry.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    data = request.data or {}
    updated_fields = []
    if 'date' in data:
        date_value = _parse_client_date(data.get('date'))
        if not date_value:
            return Response({'detail': 'Fecha invalida'}, status=status.HTTP_400_BAD_REQUEST)
        entry.date = date_value
        updated_fields.append('date')
    if 'amount' in data:
        amount = _parse_decimal(data.get('amount'))
        if amount <= Decimal('0'):
            return Response({'detail': 'El monto debe ser mayor a cero'}, status=status.HTTP_400_BAD_REQUEST)
        entry.amount = amount
        updated_fields.append('amount')
    if 'method' in data:
        method = _normalize_expense_label(data.get('method'))
        if method not in ExpenseEntry.Method.values:
            return Response({'detail': 'Metodo invalido'}, status=status.HTTP_400_BAD_REQUEST)
        entry.method = method
        updated_fields.append('method')
    if 'category' in data:
        entry.category = _normalize_expense_label(data.get('category'))
        updated_fields.append('category')
    if 'subcategory' in data:
        entry.subcategory = _normalize_expense_label(data.get('subcategory'))
        updated_fields.append('subcategory')
    if 'description' in data:
        entry.description = (data.get('description') or '').strip()
        updated_fields.append('description')
    if 'branch_id' in data or 'branch_name' in data:
        entry.branch = _parse_branch_from_request(request)
        updated_fields.append('branch')

    if updated_fields:
        entry.save(update_fields=updated_fields + ['updated_at'])

    return Response(_serialize_expense(entry))


@api_view(['GET', 'POST', 'DELETE'])
@permission_classes([IsAdminUser])
def expense_categories(request):
    if request.method == 'GET':
        return Response({'categories': _serialize_expense_categories()})

    data = request.data or {}
    category = _normalize_expense_label(data.get('category'))
    if not category:
        return Response({'detail': 'Categoria requerida'}, status=status.HTTP_400_BAD_REQUEST)

    if request.method == 'DELETE':
        subcategory = _normalize_expense_label(data.get('subcategory'))
        if not subcategory:
            return Response({'detail': 'Subcategoria requerida'}, status=status.HTTP_400_BAD_REQUEST)
        deleted, _ = ExpenseSubcategory.objects.filter(category__name=category, name=subcategory).delete()
        if not deleted:
            return Response({'detail': 'Subcategoria no encontrada'}, status=status.HTTP_404_NOT_FOUND)
        ExpenseEntry.objects.filter(category=category, subcategory=subcategory).update(subcategory='')
        BankExpenseAssignment.objects.filter(category=category, subcategory=subcategory).update(subcategory='')
        return Response({'detail': 'Subcategoria eliminada'})

    subcategories = data.get('subcategories')
    created = []
    cat_obj, _ = ExpenseCategory.objects.get_or_create(name=category)
    if isinstance(subcategories, list):
        for item in subcategories:
            name = _normalize_expense_label(item)
            if not name:
                continue
            _, was_created = ExpenseSubcategory.objects.get_or_create(category=cat_obj, name=name)
            if was_created:
                created.append(name)
        return Response({'created': created})

    subcategory = _normalize_expense_label(data.get('subcategory'))
    if not subcategory:
        return Response({'detail': 'Subcategoria requerida'}, status=status.HTTP_400_BAD_REQUEST)
    _, was_created = ExpenseSubcategory.objects.get_or_create(category=cat_obj, name=subcategory)
    return Response({'created': [subcategory] if was_created else []})


@api_view(['GET', 'POST'])
@permission_classes([IsAdminUser])
def expense_assignments(request):
    if request.method == 'GET':
        assignments = BankExpenseAssignment.objects.all()
        payload = {
            item.external_id: {
                'category': item.category or '',
                'subcategory': item.subcategory or '',
            }
            for item in assignments
        }
        return Response({'assignments': payload})

    data = request.data or {}
    raw_assignments = data.get('assignments') or data
    items = []
    if isinstance(raw_assignments, dict):
        for ext_id, values in raw_assignments.items():
            if isinstance(values, dict):
                items.append({'external_id': ext_id, **values})
    elif isinstance(raw_assignments, list):
        items = [item for item in raw_assignments if isinstance(item, dict)]

    updated = 0
    deleted = 0
    for item in items:
        ext_id = (item.get('external_id') or item.get('id') or '').strip()
        if not ext_id:
            continue
        category = _normalize_expense_label(item.get('category'))
        subcategory = _normalize_expense_label(item.get('subcategory'))
        if not category and not subcategory:
            deleted += BankExpenseAssignment.objects.filter(external_id=ext_id).delete()[0]
            continue
        BankExpenseAssignment.objects.update_or_create(
            external_id=ext_id,
            defaults={'category': category, 'subcategory': subcategory},
        )
        updated += 1

    return Response({'updated': updated, 'deleted': deleted})


@api_view(['POST'])
@permission_classes([IsAdminUser])
def expenses_import(request):
    data = request.data or {}
    categories = data.get('categories') or {}
    expenses = data.get('expenses') or []
    assignments = data.get('assignments') or {}
    branch = _parse_branch_from_request(request)

    created_categories = 0
    created_subcategories = 0
    if isinstance(categories, dict):
        for category_name, subs in categories.items():
            category = _normalize_expense_label(category_name)
            if not category:
                continue
            cat_obj, was_created = ExpenseCategory.objects.get_or_create(name=category)
            if was_created:
                created_categories += 1
            if not isinstance(subs, list):
                continue
            for sub in subs:
                sub_name = _normalize_expense_label(sub)
                if not sub_name:
                    continue
                _, sub_created = ExpenseSubcategory.objects.get_or_create(category=cat_obj, name=sub_name)
                if sub_created:
                    created_subcategories += 1

    created_expenses = 0
    updated_expenses = 0
    if isinstance(expenses, list):
        for item in expenses:
            if not isinstance(item, dict):
                continue
            date_value = _parse_client_date(item.get('date'))
            if not date_value:
                continue
            amount = _parse_decimal(item.get('amount'))
            if amount <= Decimal('0'):
                continue
            method = _normalize_expense_label(item.get('method'))
            if method not in ExpenseEntry.Method.values:
                method = ExpenseEntry.Method.CASH
            category = _normalize_expense_label(item.get('category'))
            subcategory = _normalize_expense_label(item.get('subcategory'))
            description = (item.get('description') or '').strip()
            external_id = (item.get('external_id') or item.get('id') or '').strip() or None

            if external_id:
                _, was_created = ExpenseEntry.objects.update_or_create(
                    external_id=external_id,
                    defaults={
                        'date': date_value,
                        'amount': amount,
                        'branch': branch,
                        'method': method,
                        'category': category,
                        'subcategory': subcategory,
                        'description': description,
                    },
                )
                if was_created:
                    created_expenses += 1
                else:
                    updated_expenses += 1
            else:
                ExpenseEntry.objects.create(
                    date=date_value,
                    amount=amount,
                    branch=branch,
                    method=method,
                    category=category,
                    subcategory=subcategory,
                    description=description,
                )
                created_expenses += 1

    updated_assignments = 0
    if isinstance(assignments, dict):
        for ext_id, values in assignments.items():
            if not isinstance(values, dict):
                continue
            external_id = (ext_id or '').strip()
            if not external_id:
                continue
            category = _normalize_expense_label(values.get('category'))
            subcategory = _normalize_expense_label(values.get('subcategory'))
            if not category and not subcategory:
                continue
            BankExpenseAssignment.objects.update_or_create(
                external_id=external_id,
                defaults={'category': category, 'subcategory': subcategory},
            )
            updated_assignments += 1

    return Response({
        'categories_created': created_categories,
        'subcategories_created': created_subcategories,
        'expenses_created': created_expenses,
        'expenses_updated': updated_expenses,
        'assignments_updated': updated_assignments,
    })


def _safe_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_client_datetime(value):
    if not value:
        return None
    parsed = parse_datetime(value)
    if parsed:
        return parsed
    if isinstance(value, str) and value.endswith('Z'):
        return parse_datetime(value[:-1] + '+00:00')
    return None


def _parse_client_date(value):
    if not value:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        # Try ISO first
        try:
            return date.fromisoformat(cleaned)
        except ValueError:
            pass
        for fmt in ('%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
            try:
                return datetime.strptime(cleaned, fmt).date()
            except ValueError:
                continue
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_decimal(value):
    if value is None or value == '':
        return Decimal('0')
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal(str(_to_float(value)))


def _normalize_account_tx_status(value, *, original_amount=None, paid_amount=None):
    raw = (value or '').strip().lower()
    aliases = {
        'active': AccountTransaction.Status.ACTIVE,
        'activo': AccountTransaction.Status.ACTIVE,
        'activa': AccountTransaction.Status.ACTIVE,
        'partial': AccountTransaction.Status.PARTIAL,
        'parcial': AccountTransaction.Status.PARTIAL,
        'overdue': AccountTransaction.Status.OVERDUE,
        'vencido': AccountTransaction.Status.OVERDUE,
        'vencida': AccountTransaction.Status.OVERDUE,
        'paid': AccountTransaction.Status.PAID,
        'pagado': AccountTransaction.Status.PAID,
        'pagada': AccountTransaction.Status.PAID,
    }
    status_value = aliases.get(raw, AccountTransaction.Status.ACTIVE)

    original = original_amount if original_amount is not None else Decimal('0')
    paid = paid_amount if paid_amount is not None else Decimal('0')
    remaining = original - paid
    if original > Decimal('0') and remaining <= Decimal('0'):
        return AccountTransaction.Status.PAID
    if paid > Decimal('0') and remaining > Decimal('0') and status_value == AccountTransaction.Status.ACTIVE:
        return AccountTransaction.Status.PARTIAL
    if status_value == AccountTransaction.Status.PAID and remaining > Decimal('0'):
        return AccountTransaction.Status.PARTIAL if paid > Decimal('0') else AccountTransaction.Status.ACTIVE
    return status_value


def _recalc_account_totals(client_ids=None):
    qs = AccountTransaction.objects.all()
    if client_ids is not None:
        qs = qs.filter(client_id__in=client_ids)

    pending_expr = ExpressionWrapper(
        F('original_amount') - F('paid_amount'),
        output_field=DecimalField(max_digits=14, decimal_places=2),
    )

    summary = qs.values('client_id').annotate(
        pending=Sum(
            Case(
                When(original_amount__gt=F('paid_amount'), then=pending_expr),
                default=Value(Decimal('0')),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        ),
        overdue=Count('id', filter=Q(status=AccountTransaction.Status.OVERDUE, original_amount__gt=F('paid_amount'))),
        partial=Count('id', filter=Q(status=AccountTransaction.Status.PARTIAL, original_amount__gt=F('paid_amount'))),
    )

    updated_ids = set()
    for row in summary:
        client_id = row['client_id']
        pending = row['pending'] or Decimal('0')
        status_value = AccountClient.Status.PAID
        if pending > Decimal('0'):
            if row['overdue']:
                status_value = AccountClient.Status.OVERDUE
            elif row['partial']:
                status_value = AccountClient.Status.PARTIAL
            else:
                status_value = AccountClient.Status.ACTIVE
        AccountClient.objects.filter(id=client_id).update(total_debt=pending, status=status_value)
        updated_ids.add(client_id)

    if client_ids is None:
        remaining_qs = AccountClient.objects.exclude(id__in=updated_ids)
    else:
        missing_ids = set(client_ids) - updated_ids
        remaining_qs = AccountClient.objects.filter(id__in=missing_ids)
    if remaining_qs.exists():
        remaining_qs.update(total_debt=Decimal('0'), status=AccountClient.Status.PAID)


def _parse_month_param(value):
    """'2026-11' -> (primer dia, ultimo dia) o None."""
    try:
        year, month = (int(part) for part in str(value or '').split('-')[:2])
        start = date(year, month, 1)
    except (TypeError, ValueError):
        return None
    end = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return start, end


def _serialize_account_client(client, branch_id=None):
    reference_date = client.source_created_at or client.created_at
    branch_total = getattr(client, 'branch_total_debt', None)
    return {
        'id': str(client.id),
        'external_id': client.external_id,
        'first_name': client.first_name,
        'last_name': client.last_name,
        'full_name': client.full_name,
        'phone': client.phone or '',
        'email': client.email or '',
        'business_name': client.business_name or '',
        'tax_id_type': client.tax_id_type or '',
        'tax_id': client.tax_id or '',
        'vat_condition': client.vat_condition,
        'vat_condition_label': client.get_vat_condition_display(),
        'fiscal_address': client.fiscal_address or '',
        'invoice_letter': voucher_letter(voucher_type_for_condition(client.vat_condition)),
        'whatsapp_surcharge': client.whatsapp_surcharge,
        'month_consumption': (
            float(client.month_consumption or 0) if hasattr(client, 'month_consumption') else None
        ),
        'created_at': reference_date.isoformat() if reference_date else None,
        'status': client.status,
        'status_label': client.get_status_display(),
        'total_debt': float(client.total_debt or 0),
        'branch_total_debt': float(branch_total or 0) if branch_id else None,
    }


@api_view(['POST'])
@permission_classes([IsAdminUser])
def upload_account_clients(request):
    upload = request.FILES.get('file')
    if not upload:
        return Response({'detail': 'Falta el archivo "file"'}, status=status.HTTP_400_BAD_REQUEST)
    branch = _parse_branch_from_request(request)
    branch_supplied = bool(
        (request.POST.get('branch_id') or '').strip()
        or (request.POST.get('branch_name') or '').strip()
    )

    try:
        payload = json.load(upload)
    except json.JSONDecodeError as exc:
        return Response({'detail': f'JSON inválido: {exc}'}, status=status.HTTP_400_BAD_REQUEST)

    clients = payload.get('clientes')
    transactions = payload.get('transacciones', [])
    if not isinstance(clients, list):
        return Response({'detail': 'La clave "clientes" debe ser una lista'}, status=status.HTTP_400_BAD_REQUEST)
    if not isinstance(transactions, list):
        return Response({'detail': 'La clave "transacciones" debe ser una lista'}, status=status.HTTP_400_BAD_REQUEST)

    normalized_clients = []
    for entry in clients:
        external_id = str(entry.get('id') or '').strip()
        if not external_id:
            continue
        first_name = (entry.get('nombre') or '').strip()
        last_name = (entry.get('apellido') or '').strip()
        created_at = _parse_client_datetime(entry.get('fechaCreacion'))
        normalized_clients.append({
            'external_id': external_id,
            'first_name': first_name,
            'last_name': last_name,
            'source_created_at': created_at,
            'phone': (entry.get('telefono') or entry.get('phone') or '').strip(),
        })

    if not normalized_clients:
        return Response({'detail': 'No se encontraron clientes válidos'}, status=status.HTTP_400_BAD_REQUEST)

    client_external_ids = [row['external_id'] for row in normalized_clients]
    existing_map = {
        client.external_id: client
        for client in AccountClient.objects.filter(external_id__in=client_external_ids)
    }

    to_create = []
    to_update = []
    touched_clients = set()
    for row in normalized_clients:
        external_id = row['external_id']
        if external_id in existing_map:
            client = existing_map[external_id]
            changed = False
            if client.first_name != row['first_name']:
                client.first_name = row['first_name']
                changed = True
            if client.last_name != row['last_name']:
                client.last_name = row['last_name']
                changed = True
            if row['source_created_at'] and client.source_created_at != row['source_created_at']:
                client.source_created_at = row['source_created_at']
                changed = True
            if client.phone != row['phone']:
                client.phone = row['phone']
                changed = True
            if changed:
                to_update.append(client)
                touched_clients.add(client.id)
        else:
            new_client = AccountClient(
                external_id=external_id,
                first_name=row['first_name'],
                last_name=row['last_name'],
                source_created_at=row['source_created_at'],
                phone=row['phone'],
            )
            to_create.append(new_client)

    with db_transaction.atomic():
        if to_create:
            AccountClient.objects.bulk_create(to_create, batch_size=1000)
            touched_clients.update(client.id for client in to_create)
        if to_update:
            AccountClient.objects.bulk_update(to_update, ['first_name', 'last_name', 'source_created_at', 'phone'], batch_size=1000)

        client_map = {
            client.external_id: client
            for client in AccountClient.objects.filter(external_id__in=client_external_ids)
        }

        referenced_ids = {str(item.get('clienteId') or '').strip() for item in transactions}
        missing_clients = [external_id for external_id in referenced_ids if external_id and external_id not in client_map]
        if missing_clients:
            new_missing = [
                AccountClient(external_id=ext_id)
                for ext_id in missing_clients
            ]
            AccountClient.objects.bulk_create(new_missing, batch_size=1000)
            for client in new_missing:
                client_map[client.external_id] = client
                touched_clients.add(client.id)

        transaction_ids = [str(tx.get('id') or '').strip() for tx in transactions if str(tx.get('id') or '').strip()]
        existing_tx_map = {
            tx.external_id: tx
            for tx in AccountTransaction.objects.filter(external_id__in=transaction_ids)
        }

        tx_to_create = []
        tx_to_update = []
        clients_to_recalc = set(touched_clients)
        touched_clients = set()
        for tx in transactions:
            ext_id = str(tx.get('id') or '').strip()
            client_ext = str(tx.get('clienteId') or '').strip()
            if not ext_id or not client_ext:
                continue
            client = client_map.get(client_ext)
            if not client:
                continue
            touched_clients.add(client.id)
            description = (tx.get('descripcion') or '').strip()
            parsed_date = _parse_client_date(tx.get('fecha'))
            created_at = _parse_client_datetime(tx.get('createdAt'))
            original_amount = _parse_decimal(tx.get('monto'))
            paid_amount = _parse_decimal(tx.get('montoPagado'))
            status_value = _normalize_account_tx_status(
                tx.get('estado'),
                original_amount=original_amount,
                paid_amount=paid_amount,
            )
            payments = tx.get('pagos') if isinstance(tx.get('pagos'), list) else []

            if ext_id in existing_tx_map:
                obj = existing_tx_map[ext_id]
                changed = False
                if obj.client_id != client.id:
                    obj.client = client
                    changed = True
                if obj.description != description:
                    obj.description = description
                    changed = True
                if obj.status != status_value:
                    obj.status = status_value
                    changed = True
                if obj.date != parsed_date:
                    obj.date = parsed_date
                    changed = True
                if obj.created_at != created_at:
                    obj.created_at = created_at
                    changed = True
                if obj.original_amount != original_amount:
                    obj.original_amount = original_amount
                    changed = True
                if obj.paid_amount != paid_amount:
                    obj.paid_amount = paid_amount
                    changed = True
                if obj.payments != payments:
                    obj.payments = payments
                    changed = True
                if branch_supplied and obj.branch_id != (branch.id if branch else None):
                    obj.branch = branch
                    changed = True
                if changed:
                    tx_to_update.append(obj)
            else:
                tx_to_create.append(AccountTransaction(
                    external_id=ext_id,
                    client=client,
                    branch=branch,
                    description=description,
                    status=status_value,
                    date=parsed_date,
                    created_at=created_at,
                    original_amount=original_amount,
                    paid_amount=paid_amount,
                    payments=payments,
                ))

        if tx_to_create:
            AccountTransaction.objects.bulk_create(tx_to_create, batch_size=1000)
        if tx_to_update:
            AccountTransaction.objects.bulk_update(
                tx_to_update,
                ['client', 'branch', 'description', 'status', 'date', 'created_at', 'original_amount', 'paid_amount', 'payments'],
                batch_size=500,
            )

        touched_clients.update(clients_to_recalc)
        if touched_clients:
            _recalc_account_totals(list(touched_clients))

    return Response({
        'detail': 'Datos de cuentas procesados correctamente',
        'clients_created': len(to_create),
        'clients_updated': len(to_update),
        'transactions_created': len(tx_to_create),
        'transactions_updated': len(tx_to_update),
        'clients_total': len(normalized_clients),
        'transactions_total': len(transactions),
        'branch': _serialize_branch(branch),
    })


@api_view(['GET', 'POST'])
@permission_classes([IsAdminUser])
def list_account_clients(request):
    if request.method == 'POST':
        data = request.data or {}
        first = (data.get('first_name') or '').strip()
        last = (data.get('last_name') or '').strip()
        phone = (data.get('phone') or '').strip()
        if len(first) < 2 or len(last) < 2:
            return Response({'detail': 'Nombre y apellido son obligatorios'}, status=status.HTTP_400_BAD_REQUEST)
        external_id = (data.get('external_id') or '').strip() or uuid4().hex
        while AccountClient.objects.filter(external_id=external_id).exists():
            external_id = uuid4().hex
        client = AccountClient(
            external_id=external_id,
            first_name=first,
            last_name=last,
            phone=phone,
            status=data.get('status') if data.get('status') in AccountClient.Status.values else AccountClient.Status.ACTIVE,
        )
        try:
            _apply_fiscal_data(client, data)
        except (ReceiverError, ValidationError) as exc:
            message = exc.messages[0] if isinstance(exc, ValidationError) else str(exc)
            return Response({'detail': message}, status=status.HTTP_400_BAD_REQUEST)
        client.save()
        return Response(_serialize_account_client(client), status=status.HTTP_201_CREATED)

    search = (request.query_params.get('search') or '').strip()
    ordering = (request.query_params.get('ordering') or 'last_name').strip()
    status_filter = request.query_params.get('status')
    branch_id = _branch_id_from_params(request.query_params)
    limit = min(max(_safe_int(request.query_params.get('limit', 15), 15), 1), 200)
    offset = max(_safe_int(request.query_params.get('offset', 0), 0), 0)

    qs = AccountClient.objects.all()
    if branch_id:
        pending_expr = ExpressionWrapper(
            F('transactions__original_amount') - F('transactions__paid_amount'),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
        qs = qs.filter(transactions__branch_id=branch_id).annotate(
            branch_total_debt=Coalesce(Sum(
                Case(
                    When(
                        transactions__branch_id=branch_id,
                        transactions__original_amount__gt=F('transactions__paid_amount'),
                        then=pending_expr,
                    ),
                    default=Value(Decimal('0')),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                )
            ), Decimal('0'))
        ).distinct()

    if search:
        tokens = [token for token in search.split() if token]
        for token in tokens:
            digits = ''.join(char for char in token if char.isdigit())
            token_filter = (
                Q(first_name__icontains=token) |
                Q(last_name__icontains=token) |
                Q(business_name__icontains=token) |
                Q(external_id__icontains=token)
            )
            if len(digits) >= 4:
                token_filter |= Q(tax_id__contains=digits)
            qs = qs.filter(token_filter)

    if status_filter and status_filter != 'all':
        qs = qs.filter(status=status_filter)

    # Consumo del mes (lo que compro en ese mes), para ordenar a quien mandarle el resumen.
    month_range = _parse_month_param(request.query_params.get('month'))
    if month_range:
        month_tx = AccountTransaction.objects.filter(
            client=OuterRef('pk'), date__gte=month_range[0], date__lte=month_range[1],
        )
        if branch_id:
            month_tx = month_tx.filter(branch_id=branch_id)
        month_sum = month_tx.values('client').annotate(total=Sum('original_amount')).values('total')[:1]
        qs = qs.annotate(month_consumption=Coalesce(
            Subquery(month_sum, output_field=DecimalField(max_digits=14, decimal_places=2)),
            Value(Decimal('0')),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        ))

    ordering_map = {
        'last_name': ('last_name', 'first_name'),
        '-last_name': ('-last_name', '-first_name'),
        'debt': ('-branch_total_debt', 'last_name') if branch_id else ('-total_debt', 'last_name'),
    }
    if month_range:
        ordering_map['consumption'] = ('-month_consumption', 'last_name')
    qs = qs.order_by(*ordering_map.get(ordering, ordering_map['last_name']))

    total = qs.count()
    clients = list(qs[offset:offset + limit])
    results = [_serialize_account_client(client, branch_id=branch_id) for client in clients]

    status_counts = {choice.value: 0 for choice in AccountClient.Status}
    counts_qs = AccountClient.objects.all()
    if branch_id:
        counts_qs = counts_qs.filter(transactions__branch_id=branch_id).distinct()
    total_clients = counts_qs.count()
    for row in counts_qs.values('status').annotate(total=Count('id', distinct=True)):
        status_counts[row['status']] = row['total']
    status_counts['all'] = total_clients

    return Response({
        'results': results,
        'count': total,
        'limit': limit,
        'offset': offset,
        'summary': status_counts,
    })


def _serialize_transactions(qs):
    data = []
    for tx in qs:
        data.append({
            'id': tx.external_id,
            'branch': _serialize_branch(tx.branch),
            'date': tx.date.isoformat() if tx.date else None,
            # created_at es cuando entro el movimiento al sistema; date es la
            # fecha del vale. Se exponen los dos para poder distinguir un vale
            # viejo cargado tarde de uno mal fechado.
            'created_at': tx.created_at.isoformat() if tx.created_at else None,
            'description': tx.description or '',
            'original': float(tx.original_amount or 0),
            'paid': float(tx.paid_amount or 0),
            'remaining': float(tx.remaining_amount),
            'status': tx.status,
            'status_label': tx.get_status_display(),
            'payments': tx.payments or [],
        })
    return data


def _account_transaction_totals(client, branch_id=None):
    qs = client.transactions.all()
    if branch_id:
        qs = qs.filter(branch_id=branch_id)
    totals = qs.aggregate(
        original=Coalesce(Sum('original_amount'), Decimal('0')),
        paid=Coalesce(Sum('paid_amount'), Decimal('0')),
        remaining=Coalesce(Sum(
            Case(
                When(original_amount__gt=F('paid_amount'), then=ExpressionWrapper(
                    F('original_amount') - F('paid_amount'),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                )),
                default=Value(Decimal('0')),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        ), Decimal('0')),
    )
    return {
        'original': float(totals['original']),
        'paid': float(totals['paid']),
        'remaining': float(totals['remaining']),
    }


@api_view(['GET'])
@permission_classes([IsAdminUser])
def account_clients_stats(request):
    start = _parse_client_date(request.query_params.get('start_date'))
    end = _parse_client_date(request.query_params.get('end_date'))
    year = _safe_int(request.query_params.get('year'), None)
    month = _safe_int(request.query_params.get('month'), None)
    day = _safe_int(request.query_params.get('day'), None)
    branch_id = _branch_id_from_params(request.query_params)
    qs = (
        AccountTransaction.objects
        .select_related('client')
        .annotate(generated_date=Coalesce('date', TruncDate('created_at')))
        .filter(generated_date__isnull=False)
    )
    if start:
        qs = qs.filter(generated_date__gte=start)
    if end:
        qs = qs.filter(generated_date__lte=end)
    if year:
        qs = qs.filter(generated_date__year=year)
    if month:
        qs = qs.filter(generated_date__month=month)
    if day:
        qs = qs.filter(generated_date__day=day)
    if branch_id:
        qs = qs.filter(branch_id=branch_id)
    qs = qs.order_by('-generated_date', '-created_at')

    months = OrderedDict()

    year_totals = {'original': Decimal('0'), 'remaining': Decimal('0')}
    client_totals = defaultdict(lambda: Decimal('0'))

    for tx in qs:
        stat_date = tx.generated_date
        if not stat_date:
            continue
        month_key = stat_date.strftime('%Y-%m')
        month_label = _format_spanish_month(stat_date)
        month_entry = months.setdefault(month_key, {
            'month': month_key,
            'month_label': month_label,
            'totals': {'original': Decimal('0'), 'paid': Decimal('0'), 'remaining': Decimal('0')},
            'days': OrderedDict(),
        })

        remaining = tx.remaining_amount
        month_entry['totals']['original'] += tx.original_amount or Decimal('0')
        month_entry['totals']['paid'] += tx.paid_amount or Decimal('0')
        month_entry['totals']['remaining'] += remaining

        day_key = stat_date.strftime('%Y-%m-%d')
        day_label = _format_spanish_day(stat_date)
        day_entry = month_entry['days'].setdefault(day_key, {
            'date': day_key,
            'label': day_label,
            'totals': {'original': Decimal('0'), 'paid': Decimal('0'), 'remaining': Decimal('0')},
            'transactions': [],
        })

        day_entry['totals']['original'] += tx.original_amount or Decimal('0')
        day_entry['totals']['paid'] += tx.paid_amount or Decimal('0')
        day_entry['totals']['remaining'] += remaining

        day_entry['transactions'].append({
            'client': tx.client.full_name if tx.client else '',
            'description': tx.description or '',
            'original': float(tx.original_amount or 0),
            'paid': float(tx.paid_amount or 0),
            'remaining': float(remaining),
            'status': tx.status,
            'transaction_date': tx.date.isoformat() if tx.date else None,
            'generated_date': stat_date.isoformat(),
        })

        year_totals['original'] += tx.original_amount or Decimal('0')
        year_totals['remaining'] += remaining
        if tx.client:
            client_totals[tx.client.full_name] += tx.original_amount or Decimal('0')

    page = max(_safe_int(request.query_params.get('page', 1), 1), 1)
    page_size = min(max(_safe_int(request.query_params.get('page_size', 4), 4), 1), 12)

    response = []
    for month in months.values():
        month['totals'] = {k: float(v) for k, v in month['totals'].items()}
        days_list = []
        for day in month['days'].values():
            day['totals'] = {k: float(v) for k, v in day['totals'].items()}
            days_list.append(day)
        month['days'] = days_list
        response.append(month)

    total_months = len(response)
    start_idx = (page - 1) * page_size
    end_idx = start_idx + page_size
    paginated = response[start_idx:end_idx]

    top_clients = sorted(client_totals.items(), key=lambda x: x[1], reverse=True)[:8]

    return Response({
        'results': paginated,
        'total_months': total_months,
        'page': page,
        'page_size': page_size,
        'year_totals': {
            'original': float(year_totals['original']),
            'remaining': float(year_totals['remaining']),
        },
        'top_clients': [
            {'client': name, 'original': float(total)}
            for name, total in top_clients
        ],
    })


def _apply_fiscal_data(client, data):
    """Actualiza los datos fiscales presentes en ``data``. Devuelve los campos cambiados."""
    fields = []
    if 'email' in data:
        email = (data.get('email') or '').strip()
        if email:
            validate_email(email)
        client.email = email
        fields.append('email')
    if 'business_name' in data:
        client.business_name = (data.get('business_name') or '').strip()[:255]
        fields.append('business_name')
    if 'fiscal_address' in data:
        client.fiscal_address = (data.get('fiscal_address') or '').strip()[:255]
        fields.append('fiscal_address')
    if 'tax_id' in data or 'tax_id_type' in data:
        kind, number = normalize_tax_id(
            data.get('tax_id_type', client.tax_id_type),
            data.get('tax_id', client.tax_id),
        )
        client.tax_id_type = kind
        client.tax_id = number
        fields += ['tax_id_type', 'tax_id']
    if 'vat_condition' in data:
        client.vat_condition = normalize_vat_condition(data.get('vat_condition'))
        fields.append('vat_condition')
    return fields


@api_view(['GET', 'PATCH', 'DELETE'])
@permission_classes([IsAdminUser])
def account_client_view(request, pk):
    client = get_object_or_404(AccountClient, pk=pk)

    if request.method == 'GET':
        limit = min(max(_safe_int(request.query_params.get('limit', 30), 30), 1), 5000)
        offset = max(_safe_int(request.query_params.get('offset', 0), 0), 0)
        branch_id = _branch_id_from_params(request.query_params)
        qs = client.transactions.select_related('branch').order_by('-date', '-created_at', '-id')
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        total = qs.count()
        page = qs[offset:offset + limit]

        return Response({
            'client': _serialize_account_client(client),
            'transactions': _serialize_transactions(page),
            'transactions_total': total,
            'limit': limit,
            'offset': offset,
            'totals': _account_transaction_totals(client, branch_id=branch_id),
        })

    if request.method == 'PATCH':
        data = request.data
        updated_fields = []
        if 'first_name' in data:
            client.first_name = (data.get('first_name') or '').strip()
            updated_fields.append('first_name')
        if 'last_name' in data:
            client.last_name = (data.get('last_name') or '').strip()
            updated_fields.append('last_name')
        if 'phone' in data:
            client.phone = (data.get('phone') or '').strip()
            updated_fields.append('phone')
        if 'whatsapp_surcharge' in data:
            client.whatsapp_surcharge = str(data.get('whatsapp_surcharge')).lower() in {'1', 'true', 'yes', 'si'}
            updated_fields.append('whatsapp_surcharge')
        try:
            updated_fields += _apply_fiscal_data(client, data)
        except (ReceiverError, ValidationError) as exc:
            message = exc.messages[0] if isinstance(exc, ValidationError) else str(exc)
            return Response({'detail': message}, status=status.HTTP_400_BAD_REQUEST)
        if 'status' in data:
            new_status = data.get('status')
            if new_status in AccountClient.Status.values:
                client.status = new_status
                updated_fields.append('status')
        if updated_fields:
            client.save(update_fields=updated_fields + ['updated_at'])
        return Response(_serialize_account_client(client))

    # DELETE
    client.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


def _apply_payment_to_tx(tx, amount, payment_date):
    if amount <= Decimal('0'):
        return Decimal('0')
    remaining = tx.remaining_amount
    pay_amount = min(remaining, amount)
    if pay_amount <= Decimal('0'):
        return Decimal('0')
    tx.paid_amount = (tx.paid_amount or Decimal('0')) + pay_amount
    payments = list(tx.payments or [])
    payments.append({
        'fecha': payment_date.isoformat(),
        'monto': float(pay_amount),
    })
    tx.payments = payments
    if tx.remaining_amount <= Decimal('0'):
        tx.status = AccountTransaction.Status.PAID
        tx.paid_amount = tx.original_amount
    else:
        tx.status = AccountTransaction.Status.PARTIAL
    tx.save(update_fields=['paid_amount', 'status', 'payments', 'updated_at'])
    return pay_amount


@api_view(['POST'])
@permission_classes([IsAdminUser])
def account_client_pay(request, pk):
    client = get_object_or_404(AccountClient, pk=pk)
    mode = (request.data.get('mode') or 'selected').lower()
    branch_id = _branch_id_from_params(request.data) or _branch_id_from_params(request.query_params)
    today = date.today()
    changed_tx_ids = set()

    with db_transaction.atomic():
        if mode == 'selected':
            tx_ids = request.data.get('transaction_ids') or []
            if not isinstance(tx_ids, list) or not tx_ids:
                return Response({'detail': 'Debes indicar las transacciones a pagar'}, status=status.HTTP_400_BAD_REQUEST)
            txs_qs = client.transactions.filter(external_id__in=tx_ids)
            if branch_id:
                txs_qs = txs_qs.filter(branch_id=branch_id)
            txs = list(txs_qs)
            if not txs:
                return Response({'detail': 'No se encontraron las transacciones seleccionadas'}, status=status.HTTP_400_BAD_REQUEST)
            partial_amount = _parse_decimal(request.data.get('amount'))
            if partial_amount > Decimal('0'):
                amount_left = partial_amount
                for tx in txs:
                    remaining = tx.remaining_amount
                    if remaining <= Decimal('0'):
                        continue
                    paid = _apply_payment_to_tx(tx, amount_left, today)
                    if paid > Decimal('0'):
                        changed_tx_ids.add(tx.pk)
                    amount_left -= paid
                    if amount_left <= Decimal('0'):
                        break
                if amount_left == partial_amount:
                    return Response({'detail': 'No hay movimientos pendientes en la selección'}, status=status.HTTP_400_BAD_REQUEST)
            else:
                for tx in txs:
                    remaining = tx.remaining_amount
                    if remaining <= Decimal('0'):
                        continue
                    paid = _apply_payment_to_tx(tx, remaining, today)
                    if paid > Decimal('0'):
                        changed_tx_ids.add(tx.pk)

        elif mode == 'full':
            txs_qs = client.transactions.filter(original_amount__gt=F('paid_amount'))
            if branch_id:
                txs_qs = txs_qs.filter(branch_id=branch_id)
            txs = list(txs_qs)
            for tx in txs:
                remaining = tx.remaining_amount
                if remaining > Decimal('0'):
                    paid = _apply_payment_to_tx(tx, remaining, today)
                    if paid > Decimal('0'):
                        changed_tx_ids.add(tx.pk)

        elif mode == 'partial':
            amount = _parse_decimal(request.data.get('amount'))
            if amount <= Decimal('0'):
                return Response({'detail': 'El monto debe ser mayor a cero'}, status=status.HTTP_400_BAD_REQUEST)
            start_limit = request.data.get('start_date')
            end_limit = request.data.get('end_date')
            pending_qs = client.transactions.filter(original_amount__gt=F('paid_amount'))
            if branch_id:
                pending_qs = pending_qs.filter(branch_id=branch_id)
            if start_limit:
                try:
                    start_dt = date.fromisoformat(start_limit)
                    pending_qs = pending_qs.filter(date__gte=start_dt)
                except ValueError:
                    return Response({'detail': 'Fecha inicial inválida'}, status=status.HTTP_400_BAD_REQUEST)
            if end_limit:
                try:
                    end_dt = date.fromisoformat(end_limit)
                    pending_qs = pending_qs.filter(date__lte=end_dt)
                except ValueError:
                    return Response({'detail': 'Fecha final inválida'}, status=status.HTTP_400_BAD_REQUEST)
            pending = list(pending_qs.order_by('date', 'created_at', 'id'))
            amount_left = amount
            for tx in pending:
                paid = _apply_payment_to_tx(tx, amount_left, today)
                if paid > Decimal('0'):
                    changed_tx_ids.add(tx.pk)
                amount_left -= paid
                if amount_left <= Decimal('0'):
                    break
            if amount_left == amount:
                return Response({'detail': 'No hay movimientos pendientes para aplicar el pago'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            return Response({'detail': 'Modo de pago inválido'}, status=status.HTTP_400_BAD_REQUEST)

        _recalc_account_totals([client.id])
        client.refresh_from_db()

    changed_transactions = []
    if changed_tx_ids:
        changed_transactions = AccountTransaction.objects.select_related('branch').filter(pk__in=changed_tx_ids).order_by('-date', '-created_at', '-id')

    return Response({
        'detail': 'Pago registrado correctamente',
        'client': _serialize_account_client(client),
        'transactions': _serialize_transactions(changed_transactions),
        'totals': _account_transaction_totals(client, branch_id=branch_id),
    })


@api_view(['POST'])
@permission_classes([IsAdminUser])
def account_transaction_create(request, pk):
    client = get_object_or_404(AccountClient, pk=pk)
    data = request.data or {}
    branch = _parse_branch_from_request(request)

    amount = _parse_decimal(data.get('amount') or data.get('original') or data.get('monto'))
    if amount <= Decimal('0'):
        return Response({'detail': 'El monto debe ser mayor a cero'}, status=status.HTTP_400_BAD_REQUEST)

    tx_date = _parse_client_date(data.get('date')) or date.today()
    description = (data.get('description') or '').strip()
    status_value = _normalize_account_tx_status(data.get('status'))
    if status_value == AccountTransaction.Status.ACTIVE:
        today = date.today()
        start_of_month = date(today.year, today.month, 1)
        if tx_date < start_of_month:
            status_value = AccountTransaction.Status.OVERDUE

    external_id = (data.get('external_id') or '').strip() or uuid4().hex
    if AccountTransaction.objects.filter(external_id=external_id).exists():
        external_id = uuid4().hex

    new_tx = AccountTransaction.objects.create(
        client=client,
        branch=branch,
        external_id=external_id,
        description=description,
        date=tx_date,
        created_at=timezone.now(),
        original_amount=amount,
        paid_amount=Decimal('0'),
        status=status_value,
        payments=[],
    )

    _recalc_account_totals([client.id])
    client.refresh_from_db()

    return Response({
        'detail': 'Movimiento registrado correctamente',
        'transaction': _serialize_transactions([new_tx])[0],
        'client': _serialize_account_client(client),
        'totals': _account_transaction_totals(client, branch_id=str(branch.id) if branch else None),
    }, status=status.HTTP_201_CREATED)


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAdminUser])
def account_transaction_detail(request, external_id):
    tx = get_object_or_404(AccountTransaction, external_id=external_id)
    client_id = tx.client_id

    if request.method == 'PATCH':
        data = request.data or {}
        updated_fields = []

        if 'date' in data:
            new_date = _parse_client_date(data.get('date'))
            if not new_date:
                return Response({'detail': 'Fecha invalida'}, status=status.HTTP_400_BAD_REQUEST)
            tx.date = new_date
            updated_fields.append('date')
            # El estado depende del mes de la fecha, asi que se recalcula salvo
            # que el movimiento ya tenga pagos aplicados (ahi manda el pago).
            if tx.status in (AccountTransaction.Status.ACTIVE, AccountTransaction.Status.OVERDUE):
                today = date.today()
                start_of_month = date(today.year, today.month, 1)
                tx.status = (
                    AccountTransaction.Status.OVERDUE
                    if new_date < start_of_month
                    else AccountTransaction.Status.ACTIVE
                )
                updated_fields.append('status')

        if 'description' in data:
            tx.description = (data.get('description') or '').strip()
            updated_fields.append('description')

        if not updated_fields:
            return Response({'detail': 'No hay cambios para aplicar'}, status=status.HTTP_400_BAD_REQUEST)

        tx.save(update_fields=updated_fields + ['updated_at'])
        _recalc_account_totals([client_id])
        client = AccountClient.objects.filter(pk=client_id).first()
        return Response({
            'detail': 'Movimiento actualizado correctamente',
            'transaction': _serialize_transactions([tx])[0],
            'client': _serialize_account_client(client) if client else None,
            'totals': _account_transaction_totals(client) if client else {'original': 0, 'paid': 0, 'remaining': 0},
        })

    tx.delete()
    _recalc_account_totals([client_id])
    client = AccountClient.objects.filter(pk=client_id).first()
    return Response({
        'detail': 'Movimiento eliminado correctamente',
        'deleted_transaction_id': external_id,
        'client': _serialize_account_client(client) if client else None,
        'totals': _account_transaction_totals(client) if client else {'original': 0, 'paid': 0, 'remaining': 0},
    })
