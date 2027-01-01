import hashlib
import uuid
from datetime import date, timedelta

from django.contrib import messages
from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import OperationalError, connection, transaction
from django.db.models import Exists, OuterRef, Prefetch, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forecast import (active_savings_transfers, cash_forecast, income_dates, next_expected_deposit,
                       overview_checking_projection, upcoming_income)
from . import plaid
from .forms import (AccountForm, AllocationsFormSet, CardStatementForm, IncomeReceiptForm, IncomeScheduleForm,
                    JsonUploadForm, ObligationForm, PaymentForm, PromotionForm, QuickAmountForm, RuleForm,
                    SavingsTransferForm)
from .models import (PAYOFF_ACCOUNT_KINDS, Account, AccountKind, Allocation, BalanceSnapshot, CardStatement, CustomAccountKind, Definition,
                     DepositSavingsTransfer, EVENT_FIELDS, IncomeReceipt, IncomeSchedule, ImportBatch, ImportBinding,
                     ImportEntry, Institution, Obligation, Payment, PaymentState, Promotion, Route, Rule,
                     SavingsTransferRule, TrackerPreferences)
from .obligation_estimates import estimate_history, history_estimate
from .navigation import return_location
from .payoff_views import scheduled_payoff_rule
from .portability import csv_export, json_export, json_import
from .services import (PAYMENT_EVENT_FIELDS, TRANSITIONS, active_obligations, active_payoffs, advance_payment, calendar_days,
                       calendar_weeks, dollars, generate_through, linked_promotion_schedule, month_of,
                       obligation_positions, planning_obligations, position, promotion_payoff, quick_payment,
                       record_payment, recurring_promotion_preview, refresh_future, shift_month, totals, valid_month, visible_installments,
                       weekly_payment_subtotals, with_payoff_date)
from .setup_guidance import GUIDE, WORKBOOK
from .setup_review import REVIEW_STEPS, resolve_import_entry, review_queues, tracker_source
from .statement_views import delete_original
from .workbook import MAX_UPLOAD, load_workbook_snapshot, workbook_path


PAYMENT_TOTAL_LABELS = [(kind, label) for kind, (_, label) in PAYMENT_EVENT_FIELDS.items()]


class OwnerAuthenticationForm(AuthenticationForm):
    remember_device = forms.BooleanField(
        required=False, initial=True, label='Keep me signed in for 30 days on this device',
        help_text='Uncheck on shared devices to end the session when you close the browser.',
    )


class OwnerLoginView(LoginView):
    template_name = 'ledger/login.html'
    authentication_form = OwnerAuthenticationForm
    redirect_authenticated_user = True

    def form_valid(self, form):
        response = super().form_valid(form)
        if form.cleaned_data['remember_device']:
            # Absolute, bounded expiry; a normal request cannot extend the remembered login.
            self.request.session.set_expiry(timezone.now() + timedelta(days=30))
        else:
            self.request.session.set_expiry(0)
        return response

    def post(self, request, *args, **kwargs):
        address = request.META.get('REMOTE_ADDR', 'local')
        key = f'owner-login:{hashlib.sha256(address.encode()).hexdigest()}'
        cache.add(key, 0, 300)
        try:
            attempts = cache.incr(key)
        except ValueError:
            cache.set(key, 1, 300)
            attempts = 1
        if attempts > 8:
            return HttpResponse('Too many sign-in attempts. Try again in five minutes.', status=429)
        response = super().post(request, *args, **kwargs)
        if request.user.is_authenticated:
            cache.delete(key)
        return response


def ensure_months(through=None):
    current = month_of(timezone.localdate())
    generate_through(max(through or current, shift_month(current, 2)))


def summary_groups(rows):
    groups = totals(rows)
    return [{'label': label, 'route': key, **groups[key]} for key, label in Route.choices]


def tracker_url(month):
    return f'{reverse("tracker")}?month={month:%Y-%m}'


def destination_account_filter(request, obligations):
    accounts = Account.objects.filter(pk__in=obligations.order_by().values('account_id'))
    selected = request.GET.get('account')
    chosen = next((account.pk for account in accounts if str(account.pk) == selected), None) if selected else None
    return {'destination_accounts': accounts, 'chosen_account': chosen}


def form_error(form, error):
    for message in error.messages:
        form.add_error(None, message)


@login_required
@require_safe
def dashboard(request):
    today = timezone.localdate()
    current = month_of(today)
    ensure_months()
    planned = planning_obligations().filter(not_applicable=False)
    items = planned.filter(Q(billing_month__lte=current) | Q(due_on__lte=today + timedelta(days=30)))
    rows = obligation_positions(items, today)
    monthly = [(item, state) for item, state in rows if item.billing_month == current]
    upcoming = [(item, state) for item, state in rows if not state.closed and (not item.source_unverified or state.uses_interest_target)
                and item.due_on and today <= item.due_on <= today + timedelta(days=30)]
    overdue = [(item, state) for item, state in rows if state.overdue]
    needs_amount = [(item, state) for item, state in monthly if not state.closed and
                    (item.source_unverified or state.target is None or item.due_on is None)]
    pending = Payment.objects.filter(state__in=[PaymentState.SCHEDULED, PaymentState.PROCESSING])
    closing = (planned.filter(closes_on__range=(today, today + timedelta(days=14)))
               .order_by('closes_on')[:6])
    groups = totals(monthly)
    cash_known = groups[Route.CASH]['confirmed'] + groups[Route.SETTLEMENT]['confirmed']
    estimated = groups[Route.CASH]['estimate'] + groups[Route.SETTLEMENT]['estimate']
    cash_to_pay = cash_known + estimated
    expected_deposits, savings_needed = overview_checking_projection(today, today + timedelta(days=29), monthly)
    open_unknown = sum(group['unknown'] + group['review'] for group in groups.values())
    done = sum(state.closed for _, state in monthly)
    return render(request, 'ledger/dashboard.html', {
        'today': today, 'current': current, 'monthly_count': len(monthly), 'done': done,
        'progress': round(done * 100 / len(monthly)) if monthly else 0,
        'cash_to_pay': cash_to_pay, 'checking_to_pay': cash_to_pay - savings_needed if savings_needed is not None else None,
        'savings_needed': savings_needed, 'estimated': estimated, 'open_unknown': open_unknown,
        'overdue': overdue[:6], 'overdue_count': len(overdue), 'upcoming': upcoming[:8],
        'closing': closing, 'needs_amount': needs_amount[:6], 'pending': pending.select_related('destination')[:6],
        'expected_deposits': expected_deposits,
        'groups': summary_groups(monthly), 'has_accounts': Account.objects.available().exists(),
        'has_setup_review': any(queue.exists() for queue in review_queues().values()),
    })


@login_required
@require_safe
def tracker(request):
    today = timezone.localdate()
    paycheck_source = TrackerPreferences.current().paycheck_source
    payday = next_expected_deposit(paycheck_source, today) if paycheck_source else None
    current = valid_month(request.GET.get('month'), month_of(today))
    ensure_months(current)
    obligations = visible_installments(active_obligations()).filter(not_applicable=False)
    destination = destination_account_filter(request, obligations)
    items = obligations.filter(billing_month=current)
    if destination['chosen_account'] is not None:
        items = items.filter(account_id=destination['chosen_account'])
    route = request.GET.get('route', '')
    if route in Route.values:
        items = items.filter(route=route)
    sort = request.GET.get('sort', 'due')
    if sort == 'name':
        items = items.order_by('label', 'id')
    elif sort == 'route':
        items = items.order_by('route', 'label', 'id')
    raw_status = request.GET.get('status', '')
    rows = []
    for item, state in obligation_positions(items, today):
        if raw_status == 'open' and state.closed or raw_status == 'completed' and not state.closed:
            continue
        if raw_status == 'review' and (item.early_payoff_on or not (item.source_unverified or state.target is None and not state.closed)):
            continue
        pending = any(a.payment.state in (PaymentState.PROCESSING, PaymentState.SCHEDULED) for a in item.allocations.all())
        due_by_payday = bool(payday and item.due_on and today <= item.due_on <= payday and not state.closed)
        rows.append({'item': item, 'state': state, 'token': uuid.uuid4(), 'can_quick': state.remaining and not pending,
                     'due_by_payday': due_by_payday})
    positions = [(row['item'], row['state']) for row in rows]
    groups = summary_groups(positions)
    grand_total = {
        'cents': sum(group['confirmed'] + group['estimate'] for group in groups),
        'unknown': sum(group['unknown'] + group['review'] for group in groups),
    }
    return render(request, 'ledger/tracker.html', {
        **destination,
        'paycheck_source': paycheck_source, 'payday': payday,
        'current': current, 'previous': shift_month(current, -1), 'next_month': shift_month(current, 1),
        'rows': rows, 'groups': groups, 'grand_total': grand_total,
        'weekly_totals': list(weekly_payment_subtotals(positions)), 'payment_total_labels': PAYMENT_TOTAL_LABELS,
        'chosen_route': route, 'chosen_sort': sort, 'chosen_status': raw_status, 'routes': Route.choices,
    })


@login_required
@require_safe
def schedule(request):
    today = timezone.localdate()
    current = valid_month(request.GET.get('month'), month_of(today))
    weekly = request.GET.get('view') == 'week'
    if weekly:
        try:
            selected = date.fromisoformat(request.GET.get('on', today.isoformat() if current == month_of(today) else current.isoformat()))
            if not 1900 <= selected.year <= 2200:
                raise ValueError
        except ValueError:
            selected = current
        start = selected - timedelta(days=selected.weekday())
        last = start + timedelta(days=6)
        previous, following = start - timedelta(days=7), start + timedelta(days=7)
    else:
        start = current - timedelta(days=current.weekday())
        last = shift_month(current, 1) - timedelta(days=1)
        last += timedelta(days=6 - last.weekday())
        selected = current if month_of(today) != current else today
        previous, following = shift_month(current, -1), shift_month(current, 1)
    ensure_months(shift_month(month_of(last), 2))
    obligations = planning_obligations().filter(not_applicable=False)
    destination = destination_account_filter(request, obligations)
    chosen_account = destination['chosen_account']
    enabled = set(request.GET.getlist('event')) & EVENT_FIELDS.keys() if 'filter' in request.GET else set(EVENT_FIELDS)
    matching = Q()
    for key in enabled:
        field, _ = EVENT_FIELDS[key]
        matching |= Q(**{f'{field}__range': (start, last)})
    if chosen_account is not None:
        obligations = obligations.filter(account_id=chosen_account)
    items = obligations.filter(matching) if enabled else []
    days = list(calendar_days(start, last, obligation_positions(items, today), enabled))
    agenda_days = [day for day in days if day['events'] and (weekly or month_of(day['date']) == current)]
    filter_params = ''.join(f'&event={kind}' for kind in EVENT_FIELDS if kind in enabled)
    if chosen_account is not None:
        filter_params += f'&account={chosen_account}'
    return render(request, 'ledger/calendar.html', {
        **destination,
        'days': days, 'weeks': list(calendar_weeks(days)), 'agenda_days': agenda_days,
        'current': month_of(selected), 'weekly': weekly,
        'start': start, 'finish': last,
        'previous': previous, 'following': following, 'today': today, 'selected': selected,
        'event_types': [(key, label, key in enabled) for key, (_, label) in EVENT_FIELDS.items()],
        'payment_total_labels': PAYMENT_TOTAL_LABELS,
        'filter_params': f'&filter=1{filter_params}',
    })


ACCOUNT_FILTERS = {'active': 'Active', 'inactive': 'Inactive', 'all': 'All accounts', 'deleted': 'Deleted'}


@login_required
@require_safe
def accounts(request):
    status = request.GET.get('status', 'active')
    if status not in ACCOUNT_FILTERS:
        status = 'active'

    items = Account.objects.select_related('institution', 'custom_kind')
    upcoming = {}
    if status == 'deleted':
        items = items.filter(deleted_at__isnull=False).order_by('-deleted_at', 'name')
    else:
        items = items.available()
        if status in ('active', 'inactive'):
            items = items.filter(active=status == 'active')
        ensure_months()
        today = timezone.localdate()
        nearby = active_obligations().filter(account__in=items, due_on__range=(today, today + timedelta(days=31)))
        for item, state in obligation_positions(nearby, today):
            if not state.closed:
                upcoming.setdefault(item.account_id, {'due_on': item.due_on, 'remaining': state.remaining})
    return render(request, 'ledger/accounts.html', {
        'accounts': [(account, upcoming.get(account.pk)) for account in items],
        'status': status, 'account_filters': ACCOUNT_FILTERS.items(),
    })


def refresh_account_schedules(account, current):
    for definition in Definition.objects.filter(rules__account=account).distinct():
        refresh_future(definition, current)


@login_required
@transaction.atomic
def edit_account(request, pk=None):
    account = get_object_or_404(Account.objects.available(), pk=pk) if pk else Account()
    reviewing = pk and request.GET.get('review') == 'accounts'
    inline = not pk and request.method == 'POST' and request.headers.get('Accept') == 'application/json'
    form = AccountForm(request.POST if request.method == 'POST' else None, instance=account,
                       prefix='new-account' if inline else None)
    if request.method == 'POST' and form.is_valid():
        item = form.save(commit=False)
        current = month_of(timezone.localdate())
        if account.pk:
            generate_through(current)
        if name := form.cleaned_data['new_institution']:
            item.institution = Institution.objects.get_or_create(name=name)[0]
        if name := form.cleaned_data['new_kind_name']:
            item.custom_kind = CustomAccountKind.objects.create(name=name, base_kind=item.kind)
        item.save()
        if item.balance_as_of and item.balance_cents is not None:
            BalanceSnapshot.objects.update_or_create(account=item, as_of=item.balance_as_of,
                                                      defaults={'balance_cents': item.balance_cents})
        if reviewing:
            ImportBinding.objects.filter(account=item).update(account_reviewed=True)
        refresh_account_schedules(item, current)
        if inline:
            fresh = AccountForm(prefix='new-account')
            return JsonResponse({
                'value': str(item.pk), 'label': str(item),
                'institutions': [(str(value), str(label)) for value, label in fresh.fields['institution'].choices],
                'kinds': [(str(value), str(label)) for value, label in fresh.fields['kind'].choices],
            }, status=201)
        messages.success(request, 'Account saved.')
        if reviewing:
            return redirect('setup_step', step='accounts')
        return redirect(return_location(request, reverse('accounts') if item.active else
                                        reverse('accounts', query={'status': 'inactive'})))
    if inline:
        return JsonResponse({'errors': {name: [str(error) for error in errors]
                                        for name, errors in form.errors.items()}}, status=400)
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Review imported account' if reviewing else ('Edit account' if pk else 'New account'),
        'back': 'accounts', 'back_href': None if reviewing else return_location(request),
        'setup_step': 'accounts' if reviewing else None,
        'account_for_payoff': account if pk and not reviewing and account.kind == AccountKind.CREDIT else None,
        'statement_accesses': plaid.account_statement_access(account) if pk else [],
        'save_label': 'Save and mark reviewed' if reviewing else None,
        'instruction': 'Check the name, account type, activity status, and funding details. Enter balances only when you can date them.' if reviewing else None,
    })


@login_required
@require_safe
def promotions(request, account_pk):
    account = get_object_or_404(Account.objects.available(), pk=account_pk, kind=AccountKind.CREDIT)
    today = timezone.localdate()
    plans = [(promotion, promotion_payoff(promotion, today))
             for promotion in account.promotions.select_related('definition')]
    _, next_payment = linked_promotion_schedule(account, plans, today)
    return render(request, 'ledger/promotions.html', {
        'account': account, 'next_payment': next_payment,
        'back_href': return_location(request, reverse('accounts')),
        'plans': [(promotion, plan, promotion_payoff(promotion, today, early=True) if promotion.target_on else None)
                  for promotion, plan in plans],
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_promotion(request, account_pk, pk=None):
    account = get_object_or_404(Account.objects.available(), pk=account_pk, kind=AccountKind.CREDIT)
    today = timezone.localdate()
    if pk:
        promotion = get_object_or_404(account.promotions, pk=pk)
    else:
        promotion = Promotion(account=account, balance_as_of=today)
        current_promos = account.promotions.filter(expires_on__gte=today).filter(
            Q(use_account_balance=True) | Q(balance_cents__gt=0),
        )
        if (account.balance_cents is not None and account.balance_cents >= 0 and account.balance_as_of
                and not current_promos.exists()):
            promotion.balance_cents = account.balance_cents
            promotion.balance_as_of = account.balance_as_of
    prior_balance = promotion.balance_cents
    form = PromotionForm(request.POST if request.method == 'POST' else None, instance=promotion)
    back_href = return_location(request, reverse('promotions', args=[account.pk]))
    if request.method == 'POST' and form.is_valid():
        item = form.save(commit=False)
        if item.balance_cents != prior_balance:
            item.balance_as_of = today
        item.save()
        messages.success(request, 'Promotion saved.')
        return redirect(back_href)
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Edit promotion' if pk else 'Add promotion', 'back_href': back_href,
        'instruction': f'Enter the agreement terms and balance for {account}.',
    })


@login_required
@require_safe
def statements(request, account_pk):
    account = get_object_or_404(Account.objects.available(), pk=account_pk, kind=AccountKind.CREDIT)
    page = Paginator(account.statements.select_related('obligation'), 12).get_page(request.GET.get('page'))
    return render(request, 'ledger/statements.html', {'account': account, 'page': page,
                                                       'statement_accesses': plaid.account_statement_access(account),
                                                       'back_href': return_location(request, reverse('accounts'))})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_statement(request, account_pk, pk=None):
    account = get_object_or_404(Account.objects.available(), pk=account_pk, kind=AccountKind.CREDIT)
    statement = get_object_or_404(account.statements, pk=pk) if pk else CardStatement(account=account)
    ensure_months()
    form = CardStatementForm(request.POST if request.method == 'POST' else None, instance=statement)
    back_href = return_location(request, reverse('statements', args=[account.pk]))
    if request.method == 'POST' and form.is_valid():
        saved = form.save(commit=False)
        if statement.is_bank_reported:
            saved.source = 'Plaid · manually reviewed statement'
        saved.save()
        messages.success(request, 'Statement saved.')
        return redirect(back_href)
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Edit statement' if pk else 'Add statement', 'back_href': back_href,
        'instruction': f'Enter the amounts shown on the statement for {account}. Leave any unavailable amount blank.',
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def delete_account(request, pk):
    account = get_object_or_404(Account, pk=pk)
    if account.deleted_at:
        return redirect(reverse('accounts', query={'status': 'deleted'}))
    status = 'active' if account.active else 'inactive'
    back = return_location(request, reverse('accounts', query={'status': status}))
    if request.method == 'POST':
        account.deleted_at = timezone.now()
        account.active = False
        account.save(update_fields=['deleted_at', 'active'])
        refresh_account_schedules(account, month_of(timezone.localdate()))
        messages.success(request, 'Account deleted. You can restore it from Deleted.')
        return redirect(back)
    return render(request, 'ledger/delete_account.html', {'account': account, 'back_href': back})


@login_required
@require_POST
@transaction.atomic
def restore_account(request, pk):
    account = get_object_or_404(Account, pk=pk)
    if account.deleted_at:
        account.deleted_at = None
        account.save(update_fields=['deleted_at'])
        messages.success(request, 'Account restored as inactive.')
    return redirect(return_location(request, reverse('accounts', query={'status': 'inactive'})))


@login_required
@require_safe
def definitions(request):
    scheduled = Definition.objects.exclude(rules__isnull=True, importbinding__account__deleted_at__isnull=False)
    entries = [(definition, next(iter(definition.rules.all()), None))
               for definition in scheduled.prefetch_related(Prefetch('rules', queryset=Rule.objects.select_related('account')))]
    for _, rule in entries:
        if rule:
            rule.promotion_preview = recurring_promotion_preview(rule, timezone.localdate())
        if rule and rule.estimate_from_history:
            rule.history_amount, rule.history_count = history_estimate(estimate_history(rule))
    return render(request, 'ledger/definitions.html', {'entries': entries, 'back_href': return_location(request)})


@login_required
@transaction.atomic
def edit_definition(request, pk=None):
    definition = get_object_or_404(Definition, pk=pk) if pk else None
    prior = definition.rules.first() if definition else None
    binding = ImportBinding.objects.filter(definition=definition).select_related('account').first() if definition else None
    reviewing = binding and request.GET.get('review') == 'schedules'
    current = month_of(timezone.localdate())
    initial = Rule()
    if prior:
        initial = Rule(account=prior.account, funding=prior.funding, active=prior.active, route=prior.route,
                       expected_cents=prior.expected_cents, estimate_from_history=prior.estimate_from_history,
                       dates=prior.dates, end_month=prior.end_month,
                       frequency=prior.frequency, first_due_on=prior.first_due_on)
    elif binding:
        initial.account = binding.account
        if reviewing:
            initial.active = False
    earliest = shift_month(current, 1) if prior else None
    form = RuleForm(request.POST if request.method == 'POST' else None, instance=initial, definition=definition, earliest=earliest)
    if request.method == 'POST' and form.is_valid():
        item = form.save(commit=False)
        if definition:
            generate_through(current)
            definition.name = form.cleaned_data['name']
            definition.save(update_fields=['name'])
        else:
            definition = Definition.objects.create(name=form.cleaned_data['name'])
        saved = definition.rules.filter(effective_month=item.effective_month).first()
        if saved:
            item.pk = saved.pk
        item.definition = definition
        item.save()
        refresh_future(definition, current)
        ensure_months()
        messages.success(request, 'Recurring obligation saved.')
        return redirect('setup_step', step='schedules') if reviewing else redirect(return_location(request, reverse('definitions')))
    review = []
    if binding and not prior:
        sheet, column = binding.source_key.rsplit(':', 1)
        compatible = ImportEntry.objects.filter(key=f'{sheet}:account:{column}', disposition='account')
        latest = compatible.order_by('-id').values_list('batch_id', flat=True).first()
        evidence = ImportEntry.objects.filter(key__startswith=f'{sheet}:calendar:{column}-')
        review = list(evidence.filter(batch_id=latest).order_by('key'))
        for entry in review:
            entry.day = entry.key.rsplit('-', 1)[-1].lstrip('0')
    payoff_rule = scheduled_payoff_rule(definition) if definition and not reviewing else None
    payoff = active_payoffs().filter(definition=definition, account_id=payoff_rule.account_id).exists() if payoff_rule else False
    payoff_action = payoff_rule and (payoff or payoff_rule.account.kind in PAYOFF_ACCOUNT_KINDS)
    estimate_amount, estimate_count = history_estimate(estimate_history(prior)) if prior else (None, 0)
    return render(request, 'ledger/form.html', {
        'recurring_estimate_preview': True, 'estimate_amount': estimate_amount, 'estimate_count': estimate_count,
        'promotion_preview': recurring_promotion_preview(prior, timezone.localdate()),
        'form': form, 'title': 'Review imported schedule' if reviewing else ('Edit recurring obligation' if pk else 'New recurring obligation'),
        'inline_account_form': AccountForm(prefix='new-account') if not pk else None,
        'back': 'definitions', 'back_href': None if reviewing else return_location(request),
        'source_review': review, 'setup_step': 'schedules' if reviewing else None,
        'early_payoff_href': reverse('definition_payoff', args=[pk], query={'next': request.get_full_path()}) if payoff_action else '',
        'has_early_payoff': payoff,
        'instruction': ('Use a bill or statement to verify the frequency, dates, and any fixed amount. '
                        'Check Active to generate future obligations, or save as inactive if this obligation no longer recurs.')
                       if reviewing else 'Weekly and every-two-weeks schedules repeat from the first due date. Choose an automatic estimate or enter a manual amount per occurrence.',
    })


@login_required
@transaction.atomic
def edit_obligation(request, pk=None):
    today = timezone.localdate()
    month = valid_month(request.GET.get('month'), month_of(today))
    item = (get_object_or_404(active_obligations(), pk=pk)
            if pk else Obligation(billing_month=month))
    payoff_on = getattr(item, 'early_payoff_on', None)
    reviewing = pk and item.source_unverified and request.GET.get('review') == 'amounts'
    initial = {'confirmed': dollars(item.expected_cents), 'verify_amount': True} if reviewing else None
    payment_position = position(item, today) if pk else None
    promotional_target = payment_position.target if payment_position and payment_position.target_source == 'promotion' else None
    form = ObligationForm(request.POST if request.method == 'POST' else None, instance=item, initial=initial,
                          promotional_target=promotional_target)
    account_before = item.account_id
    if request.method == 'POST' and form.is_valid():
        if payoff_on and (item.not_applicable or item.account_id != account_before):
            form.add_error(None, 'Undo the early payoff before changing the destination or marking this obligation not applicable.')
        elif item.not_applicable and item.allocations.exclude(payment__state__in=[PaymentState.CANCELED, PaymentState.REVERSED]).exists():
            form.add_error('not_applicable', 'Remove or reverse active payments before marking this obligation not applicable.')
        else:
            item.edited = True
            if form.cleaned_data.get('verify_amount') or item.not_applicable:
                item.source_unverified = False
            item.save()
            messages.success(request, 'Obligation saved.')
            return redirect('setup_step', step='amounts') if reviewing else redirect(
                return_location(request, tracker_url(item.billing_month)))
    payoff_action = pk and not reviewing and not item.not_applicable and (payoff_on or item.account.kind in PAYOFF_ACCOUNT_KINDS)
    return render(request, 'ledger/form.html', {'form': form, 'title': 'Edit obligation' if pk else 'Add one-time obligation',
                                               'inline_account_form': AccountForm(prefix='new-account') if not pk else None,
                                               'early_payoff_href': reverse('obligation_payoff', args=[pk], query={'next': request.get_full_path()}) if payoff_action else '',
                                               'has_early_payoff': bool(payoff_on),
                                               'back': 'tracker', 'item': item if pk else None,
                                               'back_href': None if reviewing else return_location(request, tracker_url(item.billing_month)),
                                               'payment_position': payment_position,
                                               'account_for_payoff': item.account if promotional_target is not None else None,
                                               'linked_statement': getattr(item, 'card_statement', None) if pk and
                                               item.account.kind == AccountKind.CREDIT and not item.account.deleted_at else None,
                                               'setup_step': 'amounts' if reviewing else None})


@login_required
@require_safe
def setup_guide(request, step=None):
    queues = review_queues()
    counts = {name: queue.count() for name, queue in queues.items()}
    if step is None:
        step = next((name for name, count in counts.items() if count), 'guide')
        return redirect('setup_step', step=step)
    if step not in REVIEW_STEPS:
        raise Http404

    rows = list(queues[step]) if step in queues else []
    if step == 'exceptions':
        for entry in rows:
            entry.binding, entry.month, _ = tracker_source(entry)
    tabs = [(name, title, counts.get(name)) for name, title in REVIEW_STEPS.items()]
    index = list(REVIEW_STEPS).index(step)
    return render(request, 'ledger/setup_guide.html', {
        'step': step, 'step_title': REVIEW_STEPS[step], 'tabs': tabs, 'rows': rows,
        'guide': GUIDE, 'workbook_task': WORKBOOK.get(step),
        'pending': sum(counts.values()), 'next_step': tabs[index + 1] if index + 1 < len(tabs) else None,
        'has_import': ImportBatch.objects.exists(),
    })


@login_required
@require_POST
@transaction.atomic
def resolve_setup_entry(request, pk):
    entry = get_object_or_404(review_queues()['exceptions'], pk=pk)
    try:
        resolve_import_entry(entry, request.POST.get('decision'))
    except ValidationError as error:
        messages.error(request, error.messages[0])
    else:
        messages.success(request, 'Source entry reviewed.')
    return redirect('setup_step', step='exceptions')


@login_required
@require_POST
@transaction.atomic
def keep_setup_amount_unknown(request, pk):
    item = get_object_or_404(review_queues()['amounts'], pk=pk)
    item.expected_cents = item.confirmed_cents = None
    item.expected_history_count = None
    item.source_unverified = False
    item.edited = True
    item.save(update_fields=['expected_cents', 'expected_history_count', 'confirmed_cents', 'source_unverified', 'edited'])
    messages.success(request, 'Amount saved as unknown. The original workbook entry is still available.')
    return redirect('setup_step', step='amounts')


@login_required
@require_POST
@transaction.atomic
def edit_amount(request, pk):
    item = get_object_or_404(Obligation, pk=pk, retired=False)
    form = QuickAmountForm(request.POST)
    if form.is_valid() and not item.not_applicable and not item.legacy_complete:
        amount = form.cleaned_data['amount']
        item.confirmed_cents = int(amount * 100) if amount is not None else None
        if item.confirmed_cents is not None:
            item.source_unverified = False
        item.edited = True
        item.save(update_fields=['confirmed_cents', 'source_unverified', 'edited'])
        messages.success(request, 'Amount saved.')
    else:
        messages.error(request, 'Enter a valid amount for an applicable obligation.')
    return redirect(return_location(request, tracker_url(item.billing_month)))


@login_required
@require_POST
def post_quick_payment(request, pk):
    item = get_object_or_404(Obligation, pk=pk, retired=False)
    try:
        quick_payment(pk, uuid.UUID(request.POST['token']), int(request.POST['amount']))
    except (KeyError, ValueError, ValidationError, Obligation.DoesNotExist):
        messages.error(request, 'The payment was not recorded. Review the amount and any pending payments.')
    else:
        messages.success(request, 'Posted payment recorded.')
    return redirect(return_location(request, tracker_url(item.billing_month)))


@login_required
@require_safe
def payments(request):
    payoff_destinations = active_payoffs().filter(account_id=OuterRef('destination_id'))
    history = Payment.objects.select_related('funding', 'destination').annotate(
        payoff_at_destination=Exists(payoff_destinations),
    ).prefetch_related(
        Prefetch('allocations__obligation', queryset=with_payoff_date(Obligation.objects.all())),
        'early_payoffs__definition', 'early_payoffs__obligation',
    )
    chosen = request.GET.get('state', '')
    if chosen in PaymentState.values:
        history = history.filter(state=chosen)
    page = Paginator(history, 25).get_page(request.GET.get('page'))
    return render(request, 'ledger/payments.html', {'page': page, 'states': PaymentState.choices, 'chosen': chosen,
                                                    'today': timezone.localdate(), 'back_href': return_location(request)})


@login_required
def new_payment(request):
    back = return_location(request, reverse('payments'))
    item = None
    if obligation_id := request.GET.get('obligation'):
        if not obligation_id.isascii() or not obligation_id.isdigit() or len(obligation_id) > 18:
            raise Http404
        item = get_object_or_404(active_obligations(), pk=obligation_id)
    today = timezone.localdate()
    initial = {'token': uuid.uuid4(), 'state': PaymentState.POSTED}
    allocation_initial = []
    if item:
        initial['destination'] = item.account_id
        initial['funding'] = item.funding_id
        allocation_initial = [{'obligation': item}]
        payment_position = position(item, today)
        if payment_position.uses_interest_target and payment_position.remaining and not payment_position.closed:
            amount = dollars(payment_position.remaining)
            initial['amount'] = amount
            allocation_initial[0]['amount'] = amount
    post = request.POST if request.method == 'POST' else None
    form = PaymentForm(post, initial=initial)
    allocations = AllocationsFormSet(post, initial=allocation_initial, prefix='allocation')
    if post is not None:
        form_valid, allocations_valid = form.is_valid(), allocations.is_valid()
        if form_valid and allocations_valid:
            payment = form.save(commit=False)
            payment.token = form.cleaned_data['token']
            try:
                record_payment(payment, [(row['obligation'], int(row['amount'] * 100))
                                         for row in allocations.cleaned_data if row.get('obligation')])
            except ValidationError as error:
                form_error(form, error)
            else:
                messages.success(request, 'Payment recorded.')
                return redirect(back)
    return render(request, 'ledger/new_payment.html', {'form': form, 'allocations': allocations, 'today': today,
                                                     'back_href': back})


@login_required
@require_POST
def change_payment(request, pk):
    get_object_or_404(Payment, pk=pk)
    state = request.POST.get('state')
    try:
        event_on = date.fromisoformat(request.POST['event_on']) if state in (PaymentState.PROCESSING, PaymentState.POSTED) else None
        advance_payment(pk, state, event_on)
    except (ValidationError, ValueError, KeyError):
        messages.error(request, 'That payment change could not be applied. Review the status and date.')
    else:
        messages.success(request, 'Payment status updated.')
    return redirect(return_location(request, reverse('payments')))


@login_required
@require_safe
def forecast(request):
    windows = {'30': 30, '60': 60, '90': 90}
    window = windows.get(request.GET.get('days'), 60)
    today = timezone.localdate()
    end = today + timedelta(days=window - 1)
    ensure_months(shift_month(month_of(end), 2))
    reports, unassigned = cash_forecast(today, end)
    return render(request, 'ledger/forecast.html', {'reports': reports, 'unassigned': unassigned, 'today': today,
                                                   'end': end, 'window': window, 'windows': windows.values()})


class PaycheckSourceForm(forms.Form):
    paycheck_source = forms.ModelChoiceField(label='Paycheck source', queryset=IncomeSchedule.objects.filter(active=True),
                                            required=False, empty_label='No paycheck source')


@login_required
@require_http_methods(['GET', 'POST'])
def income(request):
    today = timezone.localdate()
    preferences = TrackerPreferences.current()
    form = PaycheckSourceForm(request.POST if request.method == 'POST' else None,
                              initial={'paycheck_source': preferences.paycheck_source_id})
    if request.method == 'POST' and form.is_valid():
        TrackerPreferences.objects.update_or_create(pk=1, defaults={'paycheck_source': form.cleaned_data['paycheck_source']})
        messages.success(request, 'Paycheck source saved.')
        return redirect(request.get_full_path() + '#paycheck-source')
    return render(request, 'ledger/income.html', {
        'schedules': IncomeSchedule.objects.filter(active=True).select_related('account'),
        'archived_schedules': IncomeSchedule.objects.filter(active=False).select_related('account'), 'today': today,
        'paycheck_source_form': form,
        'upcoming': upcoming_income(today - timedelta(days=30), today + timedelta(days=30)),
        'receipts': IncomeReceipt.objects.select_related('account', 'schedule', 'savings_transfer__destination')[:30],
        'transfers': SavingsTransferRule.objects.select_related('source', 'destination'),
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_income(request, pk=None):
    schedule = get_object_or_404(IncomeSchedule, pk=pk) if pk else IncomeSchedule(first_on=timezone.localdate())
    form = IncomeScheduleForm(request.POST if request.method == 'POST' else None, instance=schedule)
    if request.method == 'POST' and form.is_valid():
        saved = form.save()
        if not saved.active:
            TrackerPreferences.objects.filter(paycheck_source=saved).update(paycheck_source=None)
        messages.success(request, 'Income source saved.')
        return redirect(return_location(request, reverse('income')))
    return render(request, 'ledger/form.html', {'title': 'Edit income source' if pk else 'Add income source',
                                               'back': 'income', 'back_href': return_location(request), 'form': form})


@login_required
@require_POST
@transaction.atomic
def change_income_visibility(request, pk):
    schedule = get_object_or_404(IncomeSchedule, pk=pk)
    action = request.POST.get('action')
    if action not in ('archive', 'restore'):
        return HttpResponse('Choose archive or restore.', status=400)
    schedule.active = action == 'restore'
    schedule.save(update_fields=['active'])
    if not schedule.active:
        TrackerPreferences.objects.filter(paycheck_source=schedule).update(paycheck_source=None)
        messages.success(request, 'Income source archived. Previous deposits and transactions are unchanged.')
    else:
        messages.success(request, 'Income source restored. Its existing schedule dates are unchanged.')
    return redirect(return_location(request, reverse('income', fragment='income-sources' if schedule.active else 'archived-income')))


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_savings_transfer(request, pk=None):
    rule = get_object_or_404(SavingsTransferRule, pk=pk) if pk else SavingsTransferRule()
    form = SavingsTransferForm(request.POST if request.method == 'POST' else None, instance=rule)
    back_href = return_location(request, reverse('income', fragment='savings-transfers'))
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Savings transfer saved.')
        return redirect(back_href)
    return render(request, 'ledger/form.html', {
        'title': 'Edit savings transfer' if pk else 'Add savings transfer', 'back_href': back_href, 'form': form,
        'instruction': 'Dueframe projects the transfer on the deposit date and uses the actual amount when you record the deposit.',
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def receive_income(request, pk, expected):
    schedule = get_object_or_404(IncomeSchedule.objects.select_related('account'), pk=pk)
    try:
        expected_on = date.fromisoformat(expected)
    except ValueError as error:
        raise Http404 from error
    if expected_on.isoformat() != expected or not 1900 <= expected_on.year <= 2200:
        raise Http404
    receipt = schedule.receipts.filter(expected_on=expected_on).first()
    editing = receipt is not None
    if not editing:
        if not next(income_dates(schedule, expected_on, expected_on), None):
            raise Http404
        receipt = IncomeReceipt(schedule=schedule, account=schedule.account, expected_on=expected_on,
                                received_on=min(expected_on, timezone.localdate()), net_cents=schedule.net_cents)
    form = IncomeReceiptForm(request.POST if request.method == 'POST' else None, instance=receipt)
    if request.method == 'POST' and form.is_valid():
        form.save()
        if not editing and schedule.participates_in_savings_transfers:
            rule = active_savings_transfers().filter(source_id=receipt.account_id, starts_on__lte=receipt.received_on).first()
            if rule:
                DepositSavingsTransfer.objects.create(receipt=receipt, destination_id=rule.destination_id, percent=rule.percent)
        messages.success(request, 'Deposit recorded.')
        return redirect(return_location(request, reverse('income')))
    return render(request, 'ledger/form.html', {
        'title': 'Edit deposit' if editing else 'Record deposit', 'back': 'income', 'back_href': return_location(request), 'form': form,
        'instruction': f'{schedule} · Expected {expected_on:%b %d, %Y} · {receipt.account}',
    })


@login_required
@require_http_methods(['GET', 'POST'])
def data_tools(request):
    json_upload = JsonUploadForm()
    if request.method == 'POST':
        if request.POST.get('format') != 'json':
            return HttpResponse('Only Dueframe JSON restores are accepted here.', status=400)
        json_upload = JsonUploadForm(request.POST, request.FILES)
        if json_upload.is_valid():
            raw = json_upload.cleaned_data['file'].read(MAX_UPLOAD + 1)
            try:
                count = json_import(raw)
                messages.success(request, f'Restored {count} data records from JSON.')
                return redirect(request.get_full_path())
            except ValidationError as error:
                form_error(json_upload, error)
    return render(request, 'ledger/data.html', {'json_upload': json_upload,
                                               'recent_imports': ImportBatch.objects.order_by('-committed_at')[:8]})


@login_required
@require_safe
def import_review(request, digest):
    batch = get_object_or_404(ImportBatch, digest=digest)
    try:
        sheet, candidates = load_workbook_snapshot(digest)
    except ValidationError:
        sheet, candidates = None, []
    saved_entries = list(batch.entries.select_related('obligation').order_by('pk'))
    committed = {entry.cell: entry for entry in saved_entries}
    for candidate in candidates:
        if account_entry := committed.get(candidate.account_cell):
            candidate.header_conflict = account_entry.disposition == 'header-conflict'
        for entry in candidate.tracker:
            if saved := committed.get(entry['cell']):
                entry['conflict'] = 'Kept existing record · review conflict' if saved.disposition == 'conflict' else ''
                entry['result'] = {
                    'not-applicable': 'Classified as not applicable', 'unknown-amount': 'Applicable · amount unknown',
                    'acknowledged': 'Reviewed · source kept',
                }.get(saved.disposition)
                if saved.disposition == 'amount' and saved.obligation and not saved.obligation.source_unverified:
                    entry['result'] = 'Amount reviewed'
    counts = {kind: sum(entry['kind'] == kind for item in candidates for entry in item.tracker)
              for kind in ('paid', 'amount', 'blank', 'unknown')}
    return render(request, 'ledger/import_review.html', {
        'batch': batch, 'candidates': candidates, 'counts': counts, 'sheet': sheet,
        'back_href': return_location(request, reverse('data_tools')),
        'has_workbook': workbook_path(digest).is_file(),
        'saved_entries': saved_entries,
    })


@login_required
@require_http_methods(['GET', 'POST'])
def delete_original_workbook(request, digest):
    get_object_or_404(ImportBatch, digest=digest)
    return delete_original(request, workbook_path(digest), 'workbook', reverse('import_review', args=[digest]))


@login_required
@require_safe
def export_data(request, kind):
    if kind == 'json':
        return JsonResponse(json_export(), headers={'Content-Disposition': 'attachment; filename="dueframe.json"'})
    if kind in ('obligations', 'payments', 'statements', 'transactions'):
        return csv_export(kind)
    raise Http404


@require_safe
def health(request):
    if settings.UPDATE_DIR:
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1 FROM django_migrations LIMIT 1')
        except OperationalError:
            return HttpResponse('Database unavailable', status=503, content_type='text/plain')
    return HttpResponse('ok', content_type='text/plain')
