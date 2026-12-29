from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import plaid
from .card_repayments import posting_gap
from .import_classification import import_type_defaults
from .models import Account, BankRefresh, StatementImport, TransactionKind
from .navigation import return_location
from .statement_imports import (MAX_PDF_BYTES, PDF_ACCOUNT_KINDS, SUMMARY_LABELS, commit_statement, match_candidates,
                               pdf_imports, pdf_path, stage_pdf, statement_summary)
from .transaction_types import TransactionTypeForm, available_types


class StatementUploadForm(forms.Form):
    account = forms.ModelChoiceField(queryset=Account.objects.available().filter(kind__in=PDF_ACCOUNT_KINDS))
    file = forms.FileField(label='Downloaded PDF statement', widget=forms.FileInput(attrs={'accept': '.pdf,application/pdf'}))


@login_required
@require_http_methods(['GET', 'POST'])
def statement_imports(request):
    form = StatementUploadForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        try:
            batch = stage_pdf(form.cleaned_data['account'], form.cleaned_data['file'].read(MAX_PDF_BYTES + 1))
            return redirect(reverse('statement_import_review', args=[batch.pk],
                                    query={'next': request.get_full_path()} if return_location(request) else None))
        except ValidationError as error:
            form.add_error(None, error)
    if request.method == 'GET' and request.GET.get('status') == 'deleted':
        return redirect(f'{reverse("import_history")}?status=deleted')
    return render(request, 'ledger/statement_imports.html', {'form': form,
                  'back_href': return_location(request, reverse('data_tools'))})


@login_required
@require_safe
def import_history(request):
    requested_status = request.GET.get('status')
    status = requested_status
    batches = StatementImport.objects.filter(deleted_at__isnull=status != 'deleted').select_related('account')
    if status != 'deleted':
        pending = batches.filter(committed_at__isnull=True)
        if status not in ('pending', 'reviewed'):
            status = 'pending' if pending.exists() else 'reviewed'
        batches = (pending.order_by('account__name', 'account_id', '-id') if status == 'pending'
                   else batches.filter(committed_at__isnull=False))
    page = Paginator(batches, 25).get_page(request.GET.get('page'))
    bank_enabled = plaid.configured()
    refresh = BankRefresh.objects.filter(mode=settings.PLAID_MODE).first() if bank_enabled else None
    return render(request, 'ledger/import_history.html', {
        'status': status, 'page': page, 'refresh': refresh, 'bank_enabled': bank_enabled,
        'show_refresh': status == 'pending' or status != requested_status,
        'back_href': return_location(request, reverse('data_tools')),
    })


@login_required
@require_http_methods(['GET', 'POST'])
def review_statement_import(request, pk):
    batch = get_object_or_404(StatementImport.objects.select_related('account', 'statement', 'snapshot'), pk=pk)
    rows = list(batch.rows.select_related('transaction__custom_type__parent'))
    errors = []
    has_pdf = batch.origin == StatementImport.Origin.PDF and pdf_path(batch.digest).is_file()
    if batch.deleted_at:
        return render(request, 'ledger/deleted_statement_import.html', {'batch': batch, 'has_pdf': has_pdf,
                      'back_href': return_location(request, reverse('import_history', query={'status': 'deleted'}))})
    selections = {row.pk: (request.POST.get(f'action-{row.pk}', ''), request.POST.get(f'kind-{row.pk}', row.kind))
                  for row in rows}
    if request.method == 'POST' and not batch.committed_at:
        if request.POST.get('reviewed') == 'yes':
            try:
                commit_statement(batch.pk, selections, request.POST.get('include_summary') == 'yes')
                messages.success(request, 'Statement import saved.')
                return redirect(return_location(request, reverse('statement_import_review', args=[pk])))
            except ValidationError as error:
                errors = error.messages
        else:
            errors = ['Confirm that you reviewed the rows and statement fields before importing.']
    matches = match_candidates(batch, rows) if not batch.committed_at else {}
    summary = [(label, batch.summary.get(key), key.endswith('_cents')) for key, label in SUMMARY_LABELS.items()]
    draft, existing = statement_summary(batch)
    summary_kind = 'statement' if batch.account.kind == 'credit' else 'balance snapshot'
    kinds = available_types() if not batch.committed_at else []
    defaults = (import_type_defaults(batch.account_id, rows, {item['value'] for item in kinds})
                if request.method == 'GET' and not batch.committed_at else {})
    items = []
    for row in rows:
        candidates, exact, pairs = matches.get(row.pk, ([], None, {}))
        action, selected = selections[row.pk]
        selected, hint = defaults.get(row.pk, (selected, ''))
        items.append((row, [(entry, posting_gap(row.posted_on, entry.posted_on), pairs.get(entry.pk)) for entry in candidates],
                      exact, bool(pairs), any(match.kind == TransactionKind.CARD_PAYMENT for match in pairs.values()),
                      action, selected, hint))
    return render(request, 'ledger/statement_import_review.html', {
        'batch': batch, 'items': items, 'errors': errors, 'kinds': kinds, 'summary': summary,
        'type_form': TransactionTypeForm(prefix='new-type') if not batch.committed_at else None,
        'has_summary': bool(batch.summary), 'summary_kind': summary_kind, 'save_summary': bool(draft),
        'existing': existing, 'has_pdf': has_pdf,
        'back_href': return_location(request, reverse('import_history')),
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def delete_statement_import(request, pk):
    batch = get_object_or_404(StatementImport.objects.select_related('account'), pk=pk, deleted_at__isnull=True)
    if request.method == 'POST':
        batch.deleted_at = timezone.now()
        batch.save(update_fields=['deleted_at'])
        messages.success(request, 'Statement moved to Deleted imports.')
        return redirect(return_location(request, reverse('import_history')))
    return render(request, 'ledger/delete_statement_import.html', {'batch': batch,
                  'back_href': return_location(request, reverse('statement_import_review', args=[pk]))})


@login_required
@require_POST
@transaction.atomic
def restore_statement_import(request, pk):
    batch = get_object_or_404(StatementImport, pk=pk, deleted_at__isnull=False)
    batch.deleted_at = None
    batch.save(update_fields=['deleted_at'])
    messages.success(request, 'Statement import restored.')
    return redirect(return_location(request, reverse('statement_import_review', args=[pk])))


@login_required
@require_http_methods(['GET', 'POST'])
def delete_original_pdf(request, pk):
    with transaction.atomic():
        batch = get_object_or_404(StatementImport, pk=pk, origin=StatementImport.Origin.PDF)
        affected = list(Account.objects.filter(pk__in=pdf_imports(batch.digest).values('account_id')))
        return delete_original(request, pdf_path(batch.digest), 'PDF',
                               reverse('statement_import_review', args=[pk]), affected)


def delete_original(request, path, document, back, affected=()):
    back = return_location(request, back)
    error = None
    if request.method == 'POST':
        try:
            path.unlink(missing_ok=True)
        except OSError:
            error = 'Dueframe could not remove the original file. Try again.'
        else:
            messages.success(request, f'Original {document} removed.')
            return redirect(back)
    return render(request, 'ledger/delete_original.html', {
        'document': document, 'back': back, 'affected': affected, 'error': error,
    }, status=503 if error else 200)


@login_required
@require_safe
def download_statement(request, pk):
    batch = get_object_or_404(StatementImport, pk=pk, origin=StatementImport.Origin.PDF, deleted_at__isnull=True)
    try:
        handle = pdf_path(batch.digest).open('rb')
    except FileNotFoundError as error:
        raise Http404 from error
    response = FileResponse(handle, as_attachment=True, filename=f'dueframe-statement-{batch.pk}.pdf',
                            content_type='application/pdf')
    response['X-Content-Type-Options'] = 'nosniff'
    return response
