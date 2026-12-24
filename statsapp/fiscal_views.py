from datetime import date, timedelta

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_GET
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response

from .arca_client import ArcaError
from .arca_retry import retry_pending_invoices, verify_invoices_with_arca
from .arca_services import arca_status
from .clover_services import import_pos_csv
from .getnet_services import GetnetImportError, import_getnet_csv, terminal_payload
from .fiscal_services import (
    FiscalError,
    _default_point_of_sale,
    account_invoice_plan,
    account_invoice_preview,
    authorize_invoice,
    billing_summary,
    create_account_invoice,
    create_client_invoice,
    create_credit_note,
    create_getnet_invoices,
    create_manual_invoices,
    create_manual_payment,
    getnet_candidate_payload,
    getnet_chronological_key,
    getnet_invoiceable_payments,
    invoice_payload,
    payment_payload,
    process_getnet_webhook,
)
from .invoice_dates import BACKDATE_DAYS, issue_date_limits, limits_payload, limits_reason
from .invoice_delivery import DeliveryError, send_invoice_email, whatsapp_share
from .invoice_pdf import invoice_from_public_token, pdf_filename, render_invoice_pdf
from .models import AccountClient, Branch, GetnetTerminal, Invoice, Payment


def _parse_date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _month_range(request):
    today = timezone.localdate()
    year = int(request.query_params.get('year') or today.year)
    month = int(request.query_params.get('month') or today.month)
    start = date(year, month, 1)
    if month == 12:
        end = date(year, 12, 31)
    else:
        end = date(year, month + 1, 1) - timedelta(days=1)
    return start, end


def _positive_int(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


@api_view(['GET'])
@permission_classes([IsAdminUser])
def billing_dashboard(request):
    start = _parse_date(request.query_params.get('start_date'))
    end = _parse_date(request.query_params.get('end_date'))
    if not start or not end:
        start, end = _month_range(request)
    terminal_id = _positive_int(request.query_params.get('terminal_id'))
    return Response(billing_summary(start, end, getnet_terminal_id=terminal_id))


@api_view(['GET'])
@permission_classes([IsAdminUser])
def invoices_list(request):
    start = _parse_date(request.query_params.get('start_date'))
    end = _parse_date(request.query_params.get('end_date'))
    if not start or not end:
        start, end = _month_range(request)
    qs = (
        Invoice.objects
        .select_related('client', 'branch')
        .prefetch_related('lines')
        .filter(issue_date__gte=start, issue_date__lte=end)
    )
    status_filter = (request.query_params.get('status') or '').strip()
    if status_filter:
        qs = qs.filter(status=status_filter)
    source_filter = (request.query_params.get('source') or '').strip()
    if source_filter:
        qs = qs.filter(source=source_filter)
    return Response([invoice_payload(invoice, include_lines=False) for invoice in qs[:3000]])


@api_view(['GET'])
@permission_classes([IsAdminUser])
def invoice_detail(request, pk):
    invoice = get_object_or_404(
        Invoice.objects.select_related('client', 'branch').prefetch_related('lines'),
        pk=pk,
    )
    return Response(invoice_payload(invoice))


@api_view(['POST'])
@permission_classes([IsAdminUser])
def invoice_authorize(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    try:
        invoice = authorize_invoice(invoice)
    except FiscalError as exc:
        invoice.refresh_from_db()
        if invoice.status == Invoice.Status.DRAFT:
            invoice.status = Invoice.Status.ERROR
            invoice.error_message = str(exc)
            invoice.save(update_fields=['status', 'error_message', 'updated_at'])
        return Response({'detail': str(exc), 'invoice': invoice_payload(invoice)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(invoice_payload(invoice))


def _pdf_response(invoice, disposition='inline'):
    response = HttpResponse(render_invoice_pdf(invoice), content_type='application/pdf')
    response['Content-Disposition'] = f'{disposition}; filename="{pdf_filename(invoice)}"'
    response['Cache-Control'] = 'private, no-store'
    return response


@api_view(['GET'])
@permission_classes([IsAdminUser])
def invoice_pdf(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related('client').prefetch_related('lines'), pk=pk)
    if not invoice.cae:
        return Response({'detail': 'El comprobante todavia no fue autorizado'}, status=status.HTTP_400_BAD_REQUEST)
    return _pdf_response(invoice, 'attachment' if request.query_params.get('download') else 'inline')


@require_GET
def invoice_public_pdf(request, token):
    """PDF para el cliente: el link firmado que se manda por WhatsApp, sin login."""
    invoice_id = invoice_from_public_token(token)
    if not invoice_id:
        raise Http404('Link invalido')
    invoice = get_object_or_404(Invoice.objects.prefetch_related('lines'), pk=invoice_id)
    if not invoice.cae:
        raise Http404('Comprobante no disponible')
    return _pdf_response(invoice)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def invoice_send_email(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related('client').prefetch_related('lines'), pk=pk)
    try:
        result = send_invoice_email(invoice, to=(request.data.get('to') or '').strip(), user=request.user)
    except DeliveryError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({**result, 'invoice': invoice_payload(invoice)})


@api_view(['POST'])
@permission_classes([IsAdminUser])
def invoice_whatsapp(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related('client'), pk=pk)
    try:
        result = whatsapp_share(invoice, request=request, user=request.user)
    except DeliveryError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(result)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def invoice_credit_note(request, pk):
    get_object_or_404(Invoice, pk=pk)
    try:
        credit_note = create_credit_note(pk, reason=request.data.get('reason', ''), created_by=request.user)
    except FiscalError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(invoice_payload(credit_note), status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAdminUser])
def getnet_invoiceable(request):
    start = _parse_date(request.query_params.get('start_date'))
    end = _parse_date(request.query_params.get('end_date'))
    if not start or not end:
        start, end = _month_range(request)
    payments = getnet_invoiceable_payments(
        start,
        end,
        terminal_id=_positive_int(request.query_params.get('terminal_id')),
        branch_id=_positive_int(request.query_params.get('branch_id')),
    )
    ordered = sorted(payments[:3000], key=getnet_chronological_key)
    return Response([getnet_candidate_payload(payment) for payment in ordered])


@api_view(['POST'])
@permission_classes([IsAdminUser])
def getnet_invoices_create(request):
    payment_ids = request.data.get('payment_ids') or []
    if not isinstance(payment_ids, list):
        return Response({'detail': 'payment_ids debe ser una lista'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        results = create_getnet_invoices(
            [str(payment_id) for payment_id in payment_ids],
            vat_rate=request.data.get('vat_rate'),
            created_by=request.user,
            date_mode=(request.data.get('date_mode') or 'today'),
        )
    except FiscalError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    authorized = sum(1 for item in results if item['ok'])
    return Response({
        'authorized': authorized,
        'failed': len(results) - authorized,
        'results': results,
    })


@api_view(['POST'])
@permission_classes([IsAdminUser])
def manual_invoices_create(request):
    items = request.data.get('items') or []
    if not isinstance(items, list):
        return Response({'detail': 'items debe ser una lista'}, status=status.HTTP_400_BAD_REQUEST)
    branch_value = request.data.get('branch_id')
    branch_id = _positive_int(branch_value)
    if branch_value not in (None, '') and not branch_id:
        return Response({'detail': 'Sucursal invalida'}, status=status.HTTP_400_BAD_REQUEST)
    branch = get_object_or_404(Branch, pk=branch_id, active=True) if branch_id else None
    try:
        results = create_manual_invoices(
            items,
            vat_rate=request.data.get('vat_rate'),
            branch=branch,
            created_by=request.user,
            issue_date=request.data.get('issue_date'),
        )
    except FiscalError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    authorized = [item for item in results if item['ok']]
    return Response({
        'authorized': len(authorized),
        'failed': len(results) - len(authorized),
        'authorized_total': sum(item['amount'] for item in authorized),
        'results': results,
    })


@api_view(['GET'])
@permission_classes([IsAdminUser])
def arca_status_view(request):
    return Response(arca_status())


@api_view(['POST'])
@permission_classes([IsAdminUser])
def arca_retry_view(request):
    """Reintenta ya las facturas pendientes (lo mismo que hace el hilo automatico)."""
    return Response(retry_pending_invoices())


@api_view(['GET'])
@permission_classes([IsAdminUser])
def arca_verify_view(request):
    start = _parse_date(request.query_params.get('start_date'))
    end = _parse_date(request.query_params.get('end_date'))
    if not start or not end:
        start, end = _month_range(request)
    try:
        return Response(verify_invoices_with_arca(start, end))
    except ArcaError as exc:
        return Response(
            {'detail': f'No se pudo verificar con ARCA: {exc}'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


@api_view(['GET'])
@permission_classes([IsAdminUser])
def account_invoice_preview_view(request, pk):
    client = get_object_or_404(AccountClient, pk=pk)
    branch_value = request.query_params.get('branch_id')
    branch_id = _positive_int(branch_value)
    if branch_value not in (None, '') and not branch_id:
        return Response({'detail': 'Sucursal invalida'}, status=status.HTTP_400_BAD_REQUEST)
    branch = get_object_or_404(Branch, pk=branch_id, active=True) if branch_id else None
    return Response(account_invoice_preview(client, branch=branch))


@api_view(['POST'])
@permission_classes([IsAdminUser])
def account_invoice_create_view(request, pk):
    client = get_object_or_404(AccountClient, pk=pk)
    transaction_ids = request.data.get('transaction_ids') or []
    authorize = bool(request.data.get('authorize', True))
    branch_value = request.data.get('branch_id')
    branch_id = _positive_int(branch_value)
    if branch_value not in (None, '') and not branch_id:
        return Response({'detail': 'Sucursal invalida'}, status=status.HTTP_400_BAD_REQUEST)
    branch = get_object_or_404(Branch, pk=branch_id, active=True) if branch_id else None
    try:
        invoice = create_account_invoice(
            client,
            transaction_ids,
            authorize=authorize,
            created_by=request.user,
            branch=branch,
            vat_rate=request.data.get('vat_rate'),
            issue_date=request.data.get('issue_date'),
        )
    except FiscalError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(invoice_payload(invoice), status=status.HTTP_201_CREATED)


def _request_branch(value):
    """Sucursal pedida, None si no vino. Lanza ValueError si el valor no es valido."""
    branch_id = _positive_int(value)
    if value not in (None, '') and not branch_id:
        raise ValueError('Sucursal invalida')
    return get_object_or_404(Branch, pk=branch_id, active=True) if branch_id else None


@api_view(['GET'])
@permission_classes([IsAdminUser])
def client_invoice_plan_view(request, pk):
    """Que comprobante le sale al cliente (A o B) y con que punto de venta."""
    client = get_object_or_404(AccountClient, pk=pk)
    try:
        branch = _request_branch(request.query_params.get('branch_id'))
    except ValueError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({
        'client': {'id': str(client.id), 'name': client.full_name},
        'invoice_plan': account_invoice_plan(client, branch=branch),
    })


@api_view(['POST'])
@permission_classes([IsAdminUser])
def client_invoice_create_view(request, pk):
    """Factura suelta a un cliente: importes libres, no descuenta de su cuenta corriente."""
    client = get_object_or_404(AccountClient, pk=pk)
    items = request.data.get('items') or []
    if not isinstance(items, list):
        return Response({'detail': 'items debe ser una lista'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        branch = _request_branch(request.data.get('branch_id'))
        invoice = create_client_invoice(
            client,
            items,
            vat_rate=request.data.get('vat_rate'),
            branch=branch,
            created_by=request.user,
            issue_date=request.data.get('issue_date'),
        )
    except (FiscalError, ValueError) as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(invoice_payload(invoice), status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAdminUser])
def arca_date_limits_view(request):
    """Fechas con las que se puede facturar hoy en un punto de venta y tipo de comprobante."""
    point_of_sale = _positive_int(request.query_params.get('point_of_sale')) or _default_point_of_sale()
    voucher_type = _positive_int(request.query_params.get('voucher_type')) or 6
    try:
        limits = issue_date_limits(point_of_sale, voucher_type)
    except ArcaError as exc:
        return Response(
            {'detail': f'No se pudo consultar en ARCA la fecha permitida: {exc}'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response({**limits_payload(limits), 'reason': limits_reason(limits), 'backdate_days': BACKDATE_DAYS})


@api_view(['GET', 'POST'])
@permission_classes([IsAdminUser])
def payments_list(request):
    if request.method == 'POST':
        data = request.data or {}
        client = None
        invoice = None
        if data.get('client_id'):
            client = get_object_or_404(AccountClient, pk=data.get('client_id'))
        if data.get('invoice_id'):
            invoice = get_object_or_404(Invoice, pk=data.get('invoice_id'))
            client = client or invoice.client
        try:
            payment = create_manual_payment(
                source=data.get('source'),
                amount=data.get('amount'),
                payment_date=_parse_date(data.get('date')) or timezone.localdate(),
                client=client,
                invoice=invoice,
                external_id=(data.get('external_id') or '').strip(),
                meta={'created_by': request.user.username},
            )
        except FiscalError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(payment_payload(payment), status=status.HTTP_201_CREATED)

    start = _parse_date(request.query_params.get('start_date'))
    end = _parse_date(request.query_params.get('end_date'))
    if not start or not end:
        start, end = _month_range(request)
    qs = Payment.objects.select_related('client', 'invoice', 'terminal', 'branch').filter(
        date__gte=start,
        date__lte=end,
    )
    source_filter = (request.query_params.get('source') or '').strip()
    if source_filter:
        qs = qs.filter(source=source_filter)
    terminal_id = _positive_int(request.query_params.get('terminal_id'))
    if terminal_id:
        qs = qs.filter(terminal_id=terminal_id)
    return Response([payment_payload(payment) for payment in qs[:3000]])


@api_view(['POST'])
@permission_classes([IsAdminUser])
def getnet_import(request):
    uploaded_file = request.FILES.get('file')
    if not uploaded_file:
        return Response({'detail': 'Falta el archivo CSV de Getnet'}, status=status.HTTP_400_BAD_REQUEST)
    if uploaded_file.size > 20 * 1024 * 1024:
        return Response({'detail': 'El archivo Getnet supera el limite de 20 MB'}, status=status.HTTP_400_BAD_REQUEST)

    branch = None
    branch_id = _positive_int(request.data.get('branch_id'))
    if branch_id:
        branch = get_object_or_404(Branch, pk=branch_id, active=True)
    try:
        result = import_getnet_csv(uploaded_file, default_branch=branch)
    except GetnetImportError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(result, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def pos_import(request):
    """Importa el CSV de Clover o de Getnet; el formato se detecta por los encabezados."""
    uploaded_file = request.FILES.get('file')
    if not uploaded_file:
        return Response({'detail': 'Falta el archivo CSV del posnet'}, status=status.HTTP_400_BAD_REQUEST)
    if uploaded_file.size > 20 * 1024 * 1024:
        return Response({'detail': 'El archivo supera el limite de 20 MB'}, status=status.HTTP_400_BAD_REQUEST)
    branch_id = _positive_int(request.data.get('branch_id'))
    branch = get_object_or_404(Branch, pk=branch_id, active=True) if branch_id else None
    try:
        result = import_pos_csv(uploaded_file, default_branch=branch)
    except GetnetImportError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response(result)


@api_view(['GET'])
@permission_classes([IsAdminUser])
def getnet_terminals(request):
    qs = GetnetTerminal.objects.select_related('branch').order_by('code')
    return Response([terminal_payload(terminal) for terminal in qs])


@api_view(['PATCH'])
@permission_classes([IsAdminUser])
def getnet_terminal_detail(request, pk):
    terminal = get_object_or_404(GetnetTerminal.objects.select_related('branch'), pk=pk)
    branch_id = _positive_int(request.data.get('branch_id'))
    branch = get_object_or_404(Branch, pk=branch_id, active=True) if branch_id else None
    terminal.branch = branch
    terminal.save(update_fields=['branch', 'updated_at'])
    Payment.objects.filter(terminal=terminal).update(branch=branch)
    terminal.refresh_from_db()
    return Response(terminal_payload(terminal))


@api_view(['POST'])
@permission_classes([AllowAny])
def getnet_webhook(request):
    signature = (
        request.headers.get('X-Getnet-Signature')
        or request.headers.get('X-Hub-Signature-256')
        or ''
    )
    try:
        result = process_getnet_webhook(request.body, signature=signature)
    except FiscalError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    payment = result.get('payment')
    return Response({
        'detail': 'Evento procesado',
        'duplicate': result.get('duplicate', False),
        'event_id': result['event'].event_id,
        'payment': payment_payload(payment) if payment else None,
    })
