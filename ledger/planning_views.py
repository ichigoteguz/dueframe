from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .card_repayments import merge_candidates, repayment_candidates, review_merge_candidates
from .import_classification import pattern_key, suggested_rules
from .models import (Account, BalanceSnapshot, ClassificationRule, DebtKind, DebtPlan, IncomeReceipt, MonthlyBudget,
                     Payment, PaymentState, PayoffQuote, ResolvedImportPattern, SpendingCategory, StatementImportRow,
                     TransactionEntry, TransactionKind)
from .navigation import return_location
from .reconciliation_candidates import available_matches, bank_import_annotation, bank_match, legacy_match, link_bank_match, review_matches
from .receivable_links import record_loan_transaction
from .obligation_reconciliation import (PAYMENT_KINDS, AllocateObligationsForm, DestinationForm, RecordedPaymentsForm,
                                        destination_matches, linkable_transactions, save_obligation_links)
from .planning import monthly_history, payment_source, receipt_source, simulate_debt
from .planning_forms import (ClassificationRuleForm, DebtPlanForm, DebtScenarioForm, MonthlyBudgetForm, PayoffQuoteForm,
                             SpendingCategoryForm, TransactionForm)
from .services import dollars, month_of, shift_month, valid_month
from .transaction_amount_filter import TransactionAmountFilter
from .transaction_types import TransactionTypeForm, available_types, resolve_type


def chosen_month(request):
    return valid_month(request.GET.get('month'), month_of(timezone.localdate()))


def month_url(name, month):
    return reverse(name, query={'month': month.isoformat()[:7]})


def month_context(month):
    return {'current': month, 'previous': shift_month(month, -1), 'next_month': shift_month(month, 1)}


def transaction_records():
    return TransactionEntry.objects.select_related('account', 'counterparty', 'category', 'payment', 'receipt',
                                                   'custom_type__parent', 'originated_receivable', 'receivable_repayment__receivable').prefetch_related('linked_payments__payment')


def posted_payments():
    return Payment.objects.filter(state=PaymentState.POSTED, funding__isnull=False).select_related('funding', 'destination')


def recorded_receipts():
    return IncomeReceipt.objects.filter(net_cents__gt=0).select_related('account', 'schedule')


def source_record(source_type, pk):
    if source_type == 'payment':
        return payment_source(get_object_or_404(posted_payments(), pk=pk))
    if source_type == 'receipt':
        return receipt_source(get_object_or_404(recorded_receipts(), pk=pk))
    raise Http404


def edit_form(request, form, title, back_href, **context):
    return render(request, 'ledger/form.html', {'form': form, 'title': title, 'back_href': back_href, **context})


@login_required
@require_safe
def transactions(request):
    month = chosen_month(request)
    entries = transaction_records().filter(posted_on__gte=month, posted_on__lt=shift_month(month, 1))
    requested = set(request.GET.getlist('kind'))
    kinds = available_types(keep=requested)
    selected = [item['value'] for item in kinds if item['value'] in requested]
    if selected:
        builtin = [kind for kind in selected if kind in TransactionKind.values]
        custom = [kind.removeprefix('custom:') for kind in selected if kind.startswith('custom:')]
        entries = entries.filter(Q(kind__in=builtin) | Q(custom_type_id__in=custom) | Q(custom_type__parent_id__in=custom))
    amount_filter = TransactionAmountFilter(request.GET)
    entries = amount_filter.filter_entries(entries)
    page = Paginator(entries, 35).get_page(request.GET.get('page'))
    type_query = '&' + urlencode({'kind': selected}, doseq=True) if selected else ''
    amount_query = '&' + urlencode(amount_filter.query_params) if amount_filter.query_params else ''
    month_query = type_query + amount_query
    return render(request, 'ledger/transactions.html', {**month_context(month), 'page': page, 'selected': selected,
                                                        'kinds': kinds, 'month_query': month_query,
                                                        'amount_filter': amount_filter, 'type_query': type_query,
                                                        'amount_query': amount_query, 'payment_kinds': PAYMENT_KINDS})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_transaction(request, pk=None, source_type=None, source_pk=None):
    today = timezone.localdate()
    entry = get_object_or_404(transaction_records(), pk=pk) if pk else TransactionEntry(posted_on=today)
    source = source_record(source_type, source_pk) if source_type else None
    return_to = return_location(request)
    if source:
        existing = getattr(source.record, 'transaction_entry', None)
        if source.type == 'payment' and (link := getattr(source.record, 'obligation_transaction_link', None)):
            existing = link.transaction
        if existing:
            return redirect(reverse('transaction_edit', args=[existing.pk], query={'next': return_to} if return_to else None))
        if source.kind == TransactionKind.CARD_PAYMENT:
            funding = TransactionEntry(account=source.account, counterparty_id=source.record.destination_id,
                                       kind=source.kind, posted_on=source.posted_on, amount_cents=source.cents)
            if repayment_candidates(funding):
                return redirect(return_to or month_url('reconciliation', month_of(source.posted_on)))
        strict, bank = review_matches(source)
        if (strict or bank) and request.GET.get('distinct') != 'yes':
            messages.error(request, 'An existing transaction may match this record. Review it before creating a duplicate.')
            return redirect(return_to or month_url('reconciliation', month_of(source.posted_on)))
        if request.GET.get('distinct') == 'yes' and request.method == 'POST' and request.POST.get('confirm_distinct') != 'yes':
            messages.error(request, 'Confirm that this is a genuinely separate transaction.')
            return redirect(return_to or month_url('reconciliation', month_of(source.posted_on)))
        setattr(entry, source.type, source.record)
    elif entry.payment_id and entry.payment.state == PaymentState.POSTED and entry.payment.funding_id:
        source = payment_source(entry.payment)
    elif entry.receipt_id and entry.receipt.net_cents > 0:
        source = receipt_source(entry.receipt)
    elif entry.payment_id or entry.receipt_id or (entry.obligation_links and not entry.reconciliation_current):
        messages.error(request, 'This source can no longer be reconciled. Use Keep as manual on the transaction if it should stay in your reports.')
        return redirect(return_to or month_url('transactions', month_of(entry.posted_on)))

    back_month = month_of(source.posted_on if source else entry.posted_on) if pk or source else chosen_month(request)
    if not pk and not source and back_month != month_of(today) and back_month < today:
        entry.posted_on = back_month
    form = TransactionForm(request.POST if request.method == 'POST' else None, instance=entry, source=source)
    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                saved = form.save()
                loan = record_loan_transaction(saved, debt=form.cleaned_data.get('loan_receivable'),
                                               repayment=form.cleaned_data.get('loan_repayment'),
                                               create_new=form.cleaned_data.get('loan_new_record', False))
        except ValidationError as error:
            form.add_error(None, error.messages)
        else:
            messages.success(request, 'Transaction saved and linked to money owed to you.' if loan else 'Transaction saved.')
            return redirect(return_to or month_url('transactions', month_of(entry.posted_on)))
    return edit_form(request, form, 'Edit transaction' if pk else 'Add transaction',
                     return_to or month_url('transactions', back_month),
                     instruction='Uses the date, account, and amount from the linked record.' if source else None,
                     confirm_distinct=bool(source_type and not pk and request.GET.get('distinct') == 'yes'),
                     type_form=TransactionTypeForm(prefix='new-type'), linked_loan=entry.loan_receivable,
                     linked_loan_repayment=entry.loan_repayment, loan_entry=entry)


@login_required
@require_safe
def reconciliation(request):
    month = chosen_month(request)
    end = shift_month(month, 1)
    margin = timedelta(days=7)
    manual = list(available_matches().filter(posted_on__gte=month-margin, posted_on__lt=end+margin))
    payments = posted_payments().filter(posted_on__gte=month, posted_on__lt=end, transaction_entry__isnull=True,
                                       obligation_transaction_link__isnull=True)
    receipts = recorded_receipts().filter(received_on__gte=month, received_on__lt=end, transaction_entry__isnull=True)
    sources = sorted([*(payment_source(payment) for payment in payments), *(receipt_source(receipt) for receipt in receipts)],
                     key=lambda source: source.posted_on, reverse=True)
    rows = []
    suggested_ids = set()
    for source in sources:
        candidates, bank_candidates = review_matches(source, manual)
        suggested_ids.update(entry.pk for entry in candidates)
        suggested_ids.update(match.entry.pk for match in bank_candidates)
        rows.append((source, candidates, bank_candidates))
    back = return_location(request)
    show_all = request.GET.get('all_linkable') == 'yes'
    entries = (linkable_transactions().filter(posted_on__gte=month, posted_on__lt=end)
               .annotate(from_bank=bank_import_annotation())
               .select_related('account', 'counterparty', 'custom_type__parent'))
    if not show_all:
        entries = entries.filter(Q(from_bank=False) | Q(counterparty__isnull=False)).exclude(pk__in=suggested_ids)
    link_page = Paginator(entries, 15).get_page(request.GET.get('link_page'))
    month_query = '&' + urlencode({'next': back}) if back else ''
    return render(request, 'ledger/reconciliation.html', {**month_context(month), 'rows': rows,
                  'back_href': back or month_url('transactions', month),
                  'obligation_link_page': link_page, 'show_all_linkable': show_all,
                  'link_query': month_query + ('&all_linkable=yes' if show_all else ''),
                  'merge_pairs': review_merge_candidates(month, end), 'month_query': month_query})


@login_required
@require_POST
@transaction.atomic
def link_transaction(request, source_type, source_pk):
    source = source_record(source_type, source_pk)
    back = return_location(request, month_url('reconciliation', month_of(source.posted_on)))
    if (getattr(source.record, 'transaction_entry', None)
            or (source.type == 'payment' and getattr(source.record, 'obligation_transaction_link', None))):
        return redirect(back)
    try:
        pk = int(request.POST.get('entry', ''))
    except (TypeError, ValueError):
        pk = None
    entry = available_matches().filter(pk=pk).first()
    imported_match = bank_match(entry, source) if entry else None
    if imported_match:
        if request.POST.get('confirm_bank_match') != 'yes':
            messages.error(request, 'Review and confirm the existing bank match before linking.')
            return redirect(back)
        try:
            with transaction.atomic():
                link_bank_match(source, imported_match)
        except ValidationError as error:
            messages.error(request, ' '.join(error.messages))
        else:
            messages.success(request, 'Existing bank transaction linked; its classification and posting details were preserved.')
        return redirect(back)
    if not entry or not legacy_match(entry, source):
        messages.error(request, 'Choose a transaction with the same account, amount, and direction within the allowed dates.')
        return redirect(back)
    if source.fixed_kind:
        if entry.kind != source.kind:
            entry.custom_type = None
        entry.kind = source.kind
        entry.category = None
        entry.account = source.account
        entry.counterparty_id = source.record.destination_id
    entry.posted_on = source.posted_on
    setattr(entry, source.type, source.record)
    entry.save(update_fields=['kind', 'custom_type', 'category', 'account', 'counterparty', 'posted_on', source.type])
    messages.success(request, 'Transaction reconciled.')
    return redirect(back)


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def link_obligations(request, pk):
    entry = get_object_or_404(transaction_records(), pk=pk)
    back = return_location(request, month_url('transactions', month_of(entry.posted_on)))
    if entry.obligation_links:
        return render(request, 'ledger/link_obligations.html', {'entry': entry, 'back_href': back})
    if entry.payment_id or entry.receipt_id or entry.kind not in PAYMENT_KINDS or entry.is_outgoing_loan or entry.has_loan_link:
        raise Http404
    post = request.POST if request.method == 'POST' else None
    destination_form = DestinationForm(entry, post if post is not None else
                                       request.GET if 'destination' in request.GET else None)
    destination = entry.counterparty
    if destination and (not destination_matches(entry, destination)
                        or (post and post.get('destination', str(destination.pk)) != str(destination.pk))):
        destination = None
    elif destination is None and destination_form.is_bound and destination_form.is_valid():
        destination = destination_form.cleaned_data['destination']
    allocate = recorded = None
    if destination:
        mode = post.get('mode') if post is not None else None
        allocate = AllocateObligationsForm(entry, destination, post if mode == 'allocate' else None)
        recorded = RecordedPaymentsForm(entry, destination, post if mode == 'recorded' else None)
        form = {'allocate': allocate, 'recorded': recorded}.get(mode)
        if form and form.is_valid():
            try:
                save_obligation_links(entry, destination, form)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, 'Obligations linked to the transaction.')
                return redirect(return_location(request, reverse('transaction_obligations', args=[pk], query={'next': back})))
    return render(request, 'ledger/link_obligations.html', {'entry': entry, 'back_href': back,
                  'destination_form': destination_form, 'destination': destination, 'allocate': allocate, 'recorded': recorded})


@login_required
@require_POST
@transaction.atomic
def unlink_transaction(request, pk):
    entry = get_object_or_404(transaction_records(), pk=pk)
    if not entry.reconciliation_current:
        entry.payment = None
        entry.receipt = None
        entry.save(update_fields=['payment', 'receipt'])
        entry.linked_payments.all().delete()
        messages.success(request, 'Transaction kept as a manual record.')
    return redirect(return_location(request, month_url('transactions', month_of(entry.posted_on))))


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def merge_repayment(request, pk):
    entry = get_object_or_404(transaction_records(), pk=pk)
    candidates = merge_candidates(entry)
    return_to = return_location(request)
    back = return_to or month_url('transactions', month_of(entry.posted_on))
    repayment = entry.kind == TransactionKind.CARD_PAYMENT
    selected = request.GET.get('candidate')
    if request.method == 'POST':
        selected = request.POST.get('entry')
        match = next((match for other, match in candidates if str(other.pk) == selected), None)
        if match:
            merged = match.save()
            messages.success(request, 'Repayment merged into one transaction.' if repayment else 'Transfer merged into one transaction.')
            return redirect(return_to or month_url('transactions', month_of(merged.posted_on)))
        messages.error(request, 'Choose a matching transaction to merge.')
    return render(request, 'ledger/merge_repayment.html', {'entry': entry, 'candidates': candidates, 'back_href': back,
                                                         'selected': selected,
                                                         'title': 'Merge repayment' if repayment else 'Merge transfer'})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def delete_transaction(request, pk):
    entry = get_object_or_404(transaction_records(), pk=pk)
    back = return_location(request, month_url('transactions', month_of(entry.posted_on)))
    if request.method == 'POST':
        if entry.has_loan_link:
            messages.error(request, 'Unlink the receivable or repayment before deleting this transaction.')
            return redirect(back)
        # Keep source identities in import history so a deleted bank row stays deleted on a subsequent review.
        entry.imports.update(transaction=None)
        entry.delete()
        messages.success(request, 'Transaction deleted.')
        return redirect(back)
    return render(request, 'ledger/delete_transaction.html', {'entry': entry, 'back_href': back})


@login_required
@require_safe
def classification(request):
    labels = {item['value']: item['label'] for item in available_types()}
    suggestions = sorted(suggested_rules(labels),
                         key=lambda item: (-item.date_count, item.description.casefold(), item.row_id))
    page = Paginator(suggestions, 20).get_page(request.GET.get('suggestions'))
    accounts = Account.objects.in_bulk({item.account_id for item in page})
    source_labels = dict(TransactionKind.choices)
    return render(request, 'ledger/classification.html', {
        'rules': ClassificationRule.objects.select_related('account', 'category', 'custom_type__parent'),
        'categories': SpendingCategory.objects.all(),
        'suggestion_page': page,
        'suggestions': [(item, accounts[item.account_id], labels[item.type_value], source_labels[item.source_kind])
                        for item in page],
        'back_href': return_location(request, reverse('transactions')),
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def review_classification_suggestion(request, pk):
    row = get_object_or_404(StatementImportRow.objects.select_related('batch'), pk=pk)
    account_id = row.batch.account_id
    key = pattern_key(account_id, row.description, row.kind)
    _, description_key, source_kind = key
    types = {item['value'] for item in available_types()}
    pattern = next(iter(suggested_rules(types, account_id, keys={key})), None)
    back = return_location(request, reverse('classification', fragment='suggested-rules'))
    if pattern is None or pattern.row_id != row.pk:
        messages.info(request, 'That suggested rule is no longer available.')
        return redirect(back)
    decision = {'account_id': account_id, 'description_key': description_key, 'source_kind': source_kind}
    if request.method == 'POST' and request.POST.get('decision') == 'dismiss':
        ResolvedImportPattern.objects.get_or_create(**decision)
        messages.success(request, 'Suggested rule dismissed.')
        return redirect(back)

    kind, custom_type = resolve_type(pattern.type_value)
    draft = ClassificationRule(contains=pattern.description, account_id=account_id, import_source_kind=row.kind,
                               kind=kind, custom_type=custom_type)
    form = ClassificationRuleForm(request.POST if request.method == 'POST' else None, instance=draft)
    if request.method == 'POST' and form.is_valid():
        form.save()
        ResolvedImportPattern.objects.get_or_create(**decision)
        messages.success(request, 'Classification rule saved.')
        return redirect(back)
    return edit_form(request, form, 'Review suggested rule', back, save_label='Approve rule',
                     instruction='Review or edit the rule before saving. The suggested match uses the full description, account, and source type.',
                     type_form=TransactionTypeForm(prefix='new-type'))


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_classification(request, item, pk=None):
    model, form_class, label = {
        'rule': (ClassificationRule, ClassificationRuleForm, 'classification rule'),
        'category': (SpendingCategory, SpendingCategoryForm, 'spending category'),
    }.get(item, (None, None, None))
    if model is None:
        raise Http404
    instance = get_object_or_404(model, pk=pk) if pk else model()
    form = form_class(request.POST if request.method == 'POST' else None, instance=instance)
    back = return_location(request, reverse('classification'))
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Saved.')
        return redirect(back)
    return edit_form(request, form, f'{"Edit" if pk else "Add"} {label}', back,
                     type_form=TransactionTypeForm(prefix='new-type') if item == 'rule' else None)


@login_required
@require_safe
def budgets(request):
    month = chosen_month(request)
    first, end = shift_month(month, -5), shift_month(month, 1)
    entries = transaction_records().filter(posted_on__gte=first, posted_on__lt=end)
    history, category_spend = monthly_history(entries, first, month)
    monthly = {budget.category_id: budget for budget in MonthlyBudget.objects.filter(month=month)}
    rows = []
    for category in SpendingCategory.objects.all():
        budget = monthly.get(category.pk)
        actual = category_spend.get(category.pk, 0)
        if budget or category.pk in category_spend:
            rows.append((category, budget, actual, budget.limit_cents - actual if budget else None))
    snapshots = BalanceSnapshot.objects.filter(as_of__gte=month, as_of__lt=end).select_related('account')
    return render(request, 'ledger/budgets.html', {
        **month_context(month), 'rows': rows, 'history': reversed(list(history.items())), 'summary': history[month],
        'uncategorized': category_spend.get(None, 0), 'snapshots': snapshots,
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_budget(request, pk=None):
    budget = get_object_or_404(MonthlyBudget, pk=pk) if pk else MonthlyBudget(month=chosen_month(request))
    back = return_location(request, month_url('budgets', budget.month))
    form = MonthlyBudgetForm(request.POST if request.method == 'POST' else None, instance=budget)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Budget saved.')
        return redirect(return_location(request, month_url('budgets', budget.month)))
    return edit_form(request, form, 'Edit monthly budget' if pk else 'Add monthly budget', back)


@login_required
@require_safe
def debts(request):
    plans = DebtPlan.objects.filter(account__deleted_at__isnull=True).select_related('account')
    return render(request, 'ledger/debts.html', {'plans': plans})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_debt(request, pk=None):
    plan = get_object_or_404(DebtPlan, pk=pk) if pk else DebtPlan()
    form = DebtPlanForm(request.POST if request.method == 'POST' else None, instance=plan)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Debt plan saved.')
        return redirect(return_location(request, reverse('debt_detail', args=[plan.pk])))
    back = return_location(request, reverse('debt_detail', args=[pk]) if pk else reverse('debts'))
    return edit_form(request, form, 'Edit debt plan' if pk else 'Add debt plan', back)


@login_required
@require_safe
def debt_detail(request, pk):
    plan = get_object_or_404(DebtPlan.objects.select_related('account'), pk=pk)
    scenario = DebtScenarioForm(request.GET if 'payment' in request.GET else None,
                                 initial={'payment': dollars(plan.payment_cents)})
    payment = plan.payment_cents
    if plan.kind != DebtKind.PRECOMPUTED and scenario.is_valid():
        amount = scenario.cleaned_data['payment']
        payment = int(amount * 100) if amount is not None else plan.payment_cents
    today = timezone.localdate()
    quotes = list(plan.quotes.all())
    active_quote = next((quote for quote in quotes if quote.issued_on <= today <= quote.valid_through), None)
    return render(request, 'ledger/debt_detail.html', {
        'plan': plan, 'scenario': scenario, 'result': simulate_debt(plan, payment),
        'quotes': quotes, 'active_quote': active_quote, 'today': today,
        'back_href': return_location(request, reverse('debts')),
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_quote(request, debt_pk, pk=None):
    plan = get_object_or_404(DebtPlan, pk=debt_pk)
    quote = get_object_or_404(plan.quotes, pk=pk) if pk else PayoffQuote(debt=plan, issued_on=timezone.localdate())
    form = PayoffQuoteForm(request.POST if request.method == 'POST' else None, instance=quote)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Payoff quote saved.')
        return redirect(return_location(request, reverse('debt_detail', args=[plan.pk])))
    return edit_form(request, form, 'Edit payoff quote' if pk else 'Record payoff quote',
                     return_location(request, reverse('debt_detail', args=[plan.pk])))
