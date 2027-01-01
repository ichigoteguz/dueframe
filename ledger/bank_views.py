import threading
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from . import plaid
from .navigation import return_location
from .models import Account, BankAccountMapping, BankStatementAccess, BankRefresh, BankRefreshSchedule, StatementAccessStatus
from .statement_imports import PDF_ACCOUNT_KINDS


_connection_change = threading.Lock()


class BankRefreshScheduleForm(forms.ModelForm):
    class Meta:
        model = BankRefreshSchedule
        fields = ['enabled', 'refresh_time', 'notify_enabled', 'notify_time']
        labels = {
            'enabled': 'Automatically refresh bank connections every day',
            'refresh_time': 'Daily refresh time (Eastern)',
            'notify_enabled': 'Notify me via ntfy when new transactions need review',
            'notify_time': 'Earliest notification time (Eastern)',
        }
        widgets = {
            'enabled': forms.CheckboxInput(attrs={'data-full-width-check': ''}),
            'notify_enabled': forms.CheckboxInput(attrs={'data-full-width-check': ''}),
            'refresh_time': forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
            'notify_time': forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
        }


class BankRenameForm(forms.Form):
    name = forms.CharField(label='Connection name', max_length=160)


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
@require_POST
def queue_bank_refresh(request):
    try:
        if not plaid.configured() or not plaid.connections():
            raise ValidationError('Connect a bank before starting a refresh.')
        BankRefresh.objects.get_or_create(mode=settings.PLAID_MODE, completed_at=None)
    except ValidationError as problem:
        messages.error(request, problem.messages[0])
    return redirect(return_location(request, reverse('import_history')))


@login_required
@never_cache
@require_safe
def bank_refresh_status(request):
    refresh = BankRefresh.objects.filter(mode=settings.PLAID_MODE).first() if plaid.configured() else None
    return render(request, 'ledger/bank_refresh_status.html', {'refresh': refresh})


@login_required
@require_http_methods(['GET', 'POST'])
def bank_connection(request):
    enabled = plaid.configured()
    action = request.POST.get('action')
    schedule = BankRefreshSchedule.current(settings.PLAID_MODE) if enabled else None
    schedule_form = None
    if schedule:
        # Keep the saved activation state before ModelForm validation mutates its instance.
        was_enabled = schedule.enabled
        schedule_form = BankRefreshScheduleForm(
            request.POST if request.method == 'POST' and action == 'save_schedule' else None,
            instance=schedule,
        )
        if request.method == 'POST' and action == 'save_schedule' and schedule_form.is_valid():
            values = dict(schedule_form.cleaned_data)
            if values['enabled'] and not was_enabled:
                now = timezone.localtime()
                values['first_refresh_on'] = now.date() + timedelta(days=now.time() >= values['refresh_time'])
            with transaction.atomic():
                BankRefreshSchedule.objects.update_or_create(mode=settings.PLAID_MODE, defaults=values)
                # Only the currently configured bank environment may initiate or notify.
                BankRefreshSchedule.objects.exclude(mode=settings.PLAID_MODE).update(enabled=False, notify_enabled=False)
            messages.success(request, 'Automatic bank refresh settings saved.')
            return redirect(request.get_full_path())
    link = pending_link(request) if enabled else None
    connections = []
    selected_key = request.POST.get('connection')
    form = None
    rename_form = None
    mappings = []
    error = None
    try:
        if enabled:
            connections = plaid.connections()
        if enabled and request.method == 'POST':
            if action == 'rename':
                if not any(item.key == selected_key for item in connections):
                    raise ValidationError('Choose a saved bank connection.')
                rename_form = BankRenameForm(request.POST, auto_id=f'bank-{selected_key}-%s')
                if rename_form.is_valid():
                    with _connection_change:
                        plaid.rename_connection(selected_key, rename_form.cleaned_data['name'])
                    messages.success(request, 'Bank connection renamed.')
                    return redirect(request.get_full_path())
            elif action == 'cancel_link':
                request.session.pop('plaid_link', None)
                return redirect(request.get_full_path())
            elif action == 'check_statement_coverage':
                connection = next((item for item in connections if item.key == selected_key), None)
                if connection is None:
                    raise ValidationError('Choose a saved bank connection.')
                plaid.record_statement_access(connection, plaid.statement_product_status(connection))
                plaid.bind_statement_access(connection, plaid.bank_accounts(connection.access_token))
                return redirect(request.get_full_path())
            elif action in ('start', 'finish', 'disconnect', 'start_statement_access'):
                with _connection_change:
                    if action == 'start' and request.POST.get('confirm_trial') == 'yes':
                        if not link:
                            owner = salted_hmac('dueframe-plaid-owner', str(request.user.pk)).hexdigest()
                            request.session['plaid_link'] = plaid.start_link(owner)
                    elif action == 'start_statement_access' and request.POST.get('confirm_trial') == 'yes':
                        if link:
                            raise ValidationError('Finish the current Plaid sign-in before starting another.')
                        connection = next((item for item in connections if item.key == selected_key), None)
                        if connection is None:
                            raise ValidationError('Choose a saved bank connection.')
                        owner = salted_hmac('dueframe-plaid-owner', str(request.user.pk)).hexdigest()
                        update = plaid.start_statement_access(connection, owner)
                        if update:
                            request.session['plaid_link'] = update
                        else:
                            messages.success(request, 'Statement access authorized. You can authorize the next bank, then refresh all connections once.')
                    elif action == 'finish' and link:
                        if link.get('statement_connection'):
                            connection = next((item for item in connections if item.key == link['statement_connection']), None)
                            if connection is None:
                                raise ValidationError('This bank connection has been removed.')
                            plaid.activate_statement_access(connection)
                            messages.success(request, f'{connection.name} statement access authorized. Authorize any other banks, then refresh all connections once.')
                        else:
                            connection = plaid.finish_link(link['token'])
                            messages.success(request, f'{connection.name} connected. Load accounts to preview posted activity.')
                        request.session.pop('plaid_link', None)
                    elif action == 'disconnect' and selected_key and request.POST.get('confirm_disconnect') == 'yes':
                        connection = plaid.read_connection(selected_key)
                        if connection is None:
                            raise ValidationError('This bank connection has already been removed.')
                        plaid.disconnect(connection)
                        messages.success(request, f'{connection.name} disconnected. Reviewed imports remain in Dueframe.')
                    else:
                        raise ValidationError('Confirm the requested action and try again.')
                return redirect(request.get_full_path())
            elif action in ('accounts', 'preview', 'match'):
                connection = next((item for item in connections if item.key == selected_key), None)
                if connection is None:
                    raise ValidationError('Choose a saved bank connection.')
                banks = plaid.bank_accounts(connection.access_token)
                coverage = plaid.bind_statement_access(connection, banks)
                if coverage.status == StatementAccessStatus.UNKNOWN:
                    try:
                        plaid.record_statement_access(connection, plaid.statement_product_status(connection))
                    except ValidationError:
                        pass  # still allow normal account mapping and transaction workflow
                local = {row.fingerprint: row.account for row in BankAccountMapping.objects.select_related('account')}
                mappings = [(bank, local.get(plaid.account_fingerprint(bank))) for bank in banks]
                if banks:
                    form = BankPreviewForm(request.POST if action != 'accounts' else None, banks=banks, initial={'days': 30})
                else:
                    messages.info(request, 'Plaid returned no supported USD checking, savings, or credit-card accounts.')
                if action in ('preview', 'match') and form and form.is_valid():
                    selected = next(bank for bank in banks if bank['id'] == form.cleaned_data['bank'])
                    account = form.cleaned_data['account']
                    existing = next(match for bank, match in mappings if bank['id'] == selected['id'])
                    if existing is not None and existing != account:
                        raise ValidationError('Choose the Dueframe account already mapped to this bank account.')
                    if account.kind != selected['kind']:
                        raise ValidationError('Choose a Dueframe account of the same type as the bank account.')
                    if action == 'match':
                        plaid.save_account_match(selected, account)
                        plaid.bind_statement_access(connection, [selected])
                        messages.success(request, 'Account matched. Use Refresh all connections to update its balance and queue new activity.')
                        return redirect(request.get_full_path())
                    rows = plaid.posted_transactions(connection.access_token, selected, form.cleaned_data['days'])
                    batch = plaid.stage_preview(selected, account, rows)
                    plaid.bind_statement_access(connection, [selected])
                    if batch:
                        return redirect(reverse('statement_import_review', args=[batch.pk],
                                                query={'next': request.get_full_path()} if return_location(request) else None))
                    messages.info(request, 'There are no new posted transactions to review in this range.')
    except ValidationError as problem:
        error = problem.messages[0]
    last_automatic = BankRefresh.objects.filter(mode=settings.PLAID_MODE, automatic_for__isnull=False).first() if enabled else None
    next_refresh_on = None
    if schedule and schedule.enabled:
        today = timezone.localdate()
        next_refresh_on = max(today, schedule.first_refresh_on or today)
        if last_automatic and last_automatic.automatic_for >= next_refresh_on:
            next_refresh_on = last_automatic.automatic_for + timedelta(days=1)
    coverages = {row.connection_key: row for row in BankStatementAccess.objects.filter(mode=settings.PLAID_MODE)} if enabled else {}
    return render(request, 'ledger/bank_connection.html', {
        'enabled': enabled,
        'back_href': return_location(request, reverse('data_tools')),
        'connections': [
            (item.key, item.name, rename_form if rename_form is not None and item.key == selected_key else
             BankRenameForm(auto_id=f'bank-{item.key}-%s', initial={'name': item.name}), coverages.get(item.key))
            for item in connections
        ],
        'selected_key': selected_key, 'link': link, 'form': form,
        'refresh': BankRefresh.objects.filter(mode=settings.PLAID_MODE).first() if enabled else None,
        'mappings': mappings, 'error': error, 'sandbox': settings.PLAID_MODE == 'sandbox',
        'schedule': schedule, 'schedule_form': schedule_form,
        'last_automatic': last_automatic, 'next_refresh_on': next_refresh_on,
    })
