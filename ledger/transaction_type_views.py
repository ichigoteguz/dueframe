from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .models import ArchivedTransactionKind, TransactionKind, TransactionType
from .navigation import return_location
from .transaction_types import TransactionTypeForm, available_types, resolve_type


@login_required
@require_safe
def transaction_types(request):
    choices = available_types(include_archived=True)
    removed = {f'custom:{pk}' for pk in TransactionType.objects.filter(archived=True).values_list('pk', flat=True)}
    removed.update(ArchivedTransactionKind.objects.values_list('kind', flat=True))
    for item in choices:
        item['removed'] = item['value'] in removed
        if item['value'].startswith('custom:'):
            item['custom_id'] = item['value'].removeprefix('custom:')
    return render(request, 'ledger/transaction_types.html', {'choices': choices,
                  'back_href': return_location(request, reverse('transactions'))})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_type(request, pk=None):
    item = get_object_or_404(TransactionType.objects.select_related('parent'), pk=pk) if pk else TransactionType()
    json_request = request.method == 'POST' and request.headers.get('Accept') == 'application/json'
    form = TransactionTypeForm(request.POST if request.method == 'POST' else None, instance=item,
                               prefix='new-type' if json_request else None)
    back = return_location(request, reverse('transaction_types'))
    if request.method == 'POST' and form.is_valid():
        form.save()
        if json_request:
            return JsonResponse({'value': f'custom:{item.pk}', 'options': available_types(),
                                 'parents': TransactionTypeForm().fields['parent_choice'].choices})
        messages.success(request, 'Transaction type saved.')
        return redirect(back)
    if json_request:
        return JsonResponse({'errors': [str(error) for errors in form.errors.values() for error in errors]}, status=400)
    return render(request, 'ledger/form.html', {'form': form, 'title': 'Edit transaction type' if pk else 'Add type or subtype',
                                                'back_href': back})


@login_required
@require_POST
@transaction.atomic
def change_type_visibility(request):
    value, action = request.POST.get('type', ''), request.POST.get('action')
    if action not in ('remove', 'restore'):
        raise Http404
    try:
        kind, item = resolve_type(value, keep=value)
    except ValidationError as error:
        raise Http404 from error
    if item:
        item.archived = action == 'remove'
        item.save(update_fields=['archived'])
    elif action == 'remove':
        ArchivedTransactionKind.objects.get_or_create(kind=kind)
    else:
        ArchivedTransactionKind.objects.filter(kind=kind).delete()
    messages.success(request, 'Transaction type removed from entry menus.' if action == 'remove' else 'Transaction type restored.')
    return redirect(return_location(request, reverse('transaction_types')))
