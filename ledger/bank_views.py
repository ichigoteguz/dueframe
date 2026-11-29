import threading

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_http_methods

from . import plaid
from .models import Account, BankAccountMapping
from .statement_imports import PDF_ACCOUNT_KINDS, digest_values


_connection_change = threading.Lock()


class BankPreviewForm(forms.Form):
    bank = forms.ChoiceField(label='Bank account')
    account = forms.ModelChoiceField(label='Matching Dueframe account', queryset=Account.objects.available().filter(
        active=True, kind__in=PDF_ACCOUNT_KINDS,
    ))
    days = forms.TypedChoiceField(label='Date range', choices=[(30, 'Last 30 days'), (7, 'Last 7 days')], coerce=int)

    def __init__(self, *args, banks, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['bank'].choices = [(bank['id'], bank['name'] + (f" · ending {bank['mask']}" if bank['mask'] else ''))
                                       for bank in banks]


def pending_link(request):
    pending = request.session.get('plaid_link')
    if pending and pending['mode'] == settings.PLAID_MODE:
        expires = parse_datetime(pending['expires'])
        if expires and timezone.is_aware(expires) and expires > timezone.now():
            return pending
    return None


@login_required
@require_http_methods(['GET', 'POST'])
def bank_connection(request):
    enabled = plaid.configured()
    action = request.POST.get('action')
    link = pending_link(request) if enabled else None
    access = None
    form = None
    mappings = []
    error = None
    try:
        if enabled:
            access = plaid.access_token()
        if enabled and request.method == 'POST':
            if action in ('start', 'finish', 'disconnect'):
                with _connection_change:
                    access = plaid.access_token()
                    if action == 'start' and not access and request.POST.get('confirm_trial') == 'yes':
                        if not link:
                            owner = salted_hmac('dueframe-plaid-owner', str(request.user.pk)).hexdigest()
                            request.session['plaid_link'] = plaid.start_link(owner)
                    elif action == 'finish' and not access and link:
                        plaid.finish_link(link['token'])
                        request.session.pop('plaid_link', None)
                        messages.success(request, 'Bank connected. Load accounts to preview posted activity.')
                    elif action == 'disconnect' and access and request.POST.get('confirm_disconnect') == 'yes':
                        plaid.disconnect(access)
                        request.session.pop('plaid_link', None)
                        messages.success(request, 'Bank access disconnected. Reviewed imports remain in Dueframe.')
                    else:
                        raise ValidationError('Confirm the requested action and try again.')
                return redirect('bank_connection')
            if action in ('accounts', 'preview') and access:
                banks = plaid.bank_accounts(access)
                local = {row.fingerprint: row.account for row in BankAccountMapping.objects.select_related('account')}
                mappings = [(bank, local.get(digest_values('plaid', plaid.environment(), bank['id']))) for bank in banks]
                if banks:
                    form = BankPreviewForm(request.POST if action == 'preview' else None, banks=banks, initial={'days': 30})
                else:
                    messages.info(request, 'Plaid returned no supported USD checking, savings, or credit-card accounts.')
                if action == 'preview' and form and form.is_valid():
                    selected = next(bank for bank in banks if bank['id'] == form.cleaned_data['bank'])
                    account = form.cleaned_data['account']
                    existing = next(match for bank, match in mappings if bank['id'] == selected['id'])
                    if existing is not None and existing != account:
                        raise ValidationError('Choose the Dueframe account already mapped to this bank account.')
                    if account.kind != selected['kind']:
                        raise ValidationError('Choose a Dueframe account of the same type as the bank account.')
                    rows = plaid.posted_transactions(access, selected, form.cleaned_data['days'])
                    if batch := plaid.stage_preview(selected, account, rows):
                        return redirect('statement_import_review', pk=batch.pk)
                    messages.info(request, 'There are no new posted transactions to review in this range.')
    except ValidationError as problem:
        error = problem.messages[0]
    return render(request, 'ledger/bank_connection.html', {
        'enabled': enabled, 'connected': bool(access), 'link': link, 'form': form,
        'mappings': mappings, 'error': error, 'sandbox': settings.PLAID_MODE == 'sandbox',
    })
