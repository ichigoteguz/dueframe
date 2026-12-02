from collections import defaultdict
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .card_repayments import merge_candidates, repayment_candidates, review_merge_candidates
from .models import (BalanceSnapshot, ClassificationRule, DebtKind, DebtPlan, IncomeReceipt, MonthlyBudget,
                     Payment, PaymentState, PayoffQuote, SpendingCategory, TransactionEntry, TransactionKind)
from .navigation import return_location
from .planning import (matches_transaction_source, monthly_history, payment_source, receipt_source, simulate_debt,
                       transaction_match_key)
from .planning_forms import (ClassificationRuleForm, DebtPlanForm, DebtScenarioForm, MonthlyBudgetForm, PayoffQuoteForm,
                             SpendingCategoryForm, TransactionForm)
from .services import dollars, month_of, shift_month, valid_month
from .transaction_types import TransactionTypeForm, available_types


def chosen_month(request):
    return valid_month(request.GET.get('month'), month_of(timezone.localdate()))


def month_url(name, month):
    return reverse(name, query={'month': month.isoformat()[:7]})


def month_context(month):
    return {'current': month, 'previous': shift_month(month, -1), 'next_month': shift_month(month, 1)}


def transaction_records():
    return TransactionEntry.objects.select_related('account', 'counterparty', 'category', 'payment', 'receipt', 'custom_type__parent')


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
        entries = entries.filter(Q(kind__in=builtin) | Q(custom_type_id__in=custom))
    page = Paginator(entries, 35).get_page(request.GET.get('page'))
    month_query = '&' + urlencode({'kind': selected}, doseq=True) if selected else ''
    return render(request, 'ledger/transactions.html', {**month_context(month), 'page': page, 'selected': selected,
                                                        'kinds': kinds, 'month_query': month_query})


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
        if existing:
            return redirect(reverse('transaction_edit', args=[existing.pk], query={'next': return_to} if return_to else None))
        if source.kind == TransactionKind.CARD_PAYMENT:
            funding = TransactionEntry(account=source.account, counterparty_id=source.record.destination_id,
                                       kind=source.kind, posted_on=source.posted_on, amount_cents=source.cents)
            if repayment_candidates(funding):
                return redirect(return_to or month_url('reconciliation', month_of(source.posted_on)))
        setattr(entry, source.type, source.record)
    elif entry.payment_id and entry.payment.state == PaymentState.POSTED and entry.payment.funding_id:
        source = payment_source(entry.payment)
    elif entry.receipt_id and entry.receipt.net_cents > 0:
        source = receipt_source(entry.receipt)
    elif entry.payment_id or entry.receipt_id:
        messages.error(request, 'This source can no longer be reconciled. Use Keep as manual on the transaction if it should stay in your reports.')
        return redirect(return_to or month_url('transactions', month_of(entry.posted_on)))

    back_month = month_of(source.posted_on if source else entry.posted_on) if pk or source else chosen_month(request)
    if not pk and not source and back_month != month_of(today) and back_month < today:
        entry.posted_on = back_month
    form = TransactionForm(request.POST if request.method == 'POST' else None, instance=entry, source=source)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Transaction saved.')
        return redirect(return_to or month_url('transactions', month_of(entry.posted_on)))
    return edit_form(request, form, 'Edit transaction' if pk else 'Add transaction',
                     return_to or month_url('transactions', back_month),
                     instruction='Uses the date, account, and amount from the linked record.' if source else None,
                     type_form=TransactionTypeForm(prefix='new-type'))


@login_required
@require_safe
def reconciliation(request):
    month = chosen_month(request)
    end = shift_month(month, 1)
    margin = timedelta(days=7)
    manual = TransactionEntry.objects.filter(posted_on__gte=month - margin, posted_on__lt=end + margin, payment__isnull=True,
                                              receipt__isnull=True).select_related('account')
    matches = defaultdict(list)
    for entry in manual:
        matches[transaction_match_key(entry)].append(entry)
    payments = posted_payments().filter(posted_on__gte=month, posted_on__lt=end, transaction_entry__isnull=True)
    receipts = recorded_receipts().filter(received_on__gte=month, received_on__lt=end, transaction_entry__isnull=True)
    sources = sorted([*(payment_source(payment) for payment in payments), *(receipt_source(receipt) for receipt in receipts)],
                     key=lambda source: source.posted_on, reverse=True)
    rows = []
    for source in sources:
        candidates = [entry for entry in matches[source.match_key] if matches_transaction_source(entry, source)]
        if not candidates and source.kind == TransactionKind.CARD_PAYMENT:
            candidates = [entry for entry in matches[source.record.destination_id, source.cents, False]
                          if matches_transaction_source(entry, source)]
        rows.append((source, candidates))
    back = return_location(request)
    return render(request, 'ledger/reconciliation.html', {**month_context(month), 'rows': rows,
                  'back_href': back or month_url('transactions', month),
                  'merge_pairs': review_merge_candidates(month, end),
                  'month_query': '&' + urlencode({'next': back}) if back else ''})


@login_required
@require_POST
@transaction.atomic
def link_transaction(request, source_type, source_pk):
    source = source_record(source_type, source_pk)
    back = return_location(request, month_url('reconciliation', month_of(source.posted_on)))
    if getattr(source.record, 'transaction_entry', None):
        return redirect(back)
    try:
        pk = int(request.POST.get('entry', ''))
    except (TypeError, ValueError):
        pk = None
    entry = transaction_records().filter(pk=pk, payment__isnull=True, receipt__isnull=True).first()
    if not entry or not matches_transaction_source(entry, source):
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
@require_POST
@transaction.atomic
def unlink_transaction(request, pk):
    entry = get_object_or_404(transaction_records(), pk=pk)
    if not entry.reconciliation_current:
        entry.payment = None
        entry.receipt = None
        entry.save(update_fields=['payment', 'receipt'])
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
        # Keep source identities in import history so a deleted bank row stays deleted on a subsequent review.
        entry.imports.update(transaction=None)
        entry.delete()
        messages.success(request, 'Transaction deleted.')
        return redirect(back)
    return render(request, 'ledger/delete_transaction.html', {'entry': entry, 'back_href': back})


@login_required
@require_safe
def classification(request):
    return render(request, 'ledger/classification.html', {
        'rules': ClassificationRule.objects.select_related('account', 'category', 'custom_type__parent'),
        'categories': SpendingCategory.objects.all(),
        'back_href': return_location(request, reverse('transactions')),
    })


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
    back = month_url('budgets', budget.month)
    form = MonthlyBudgetForm(request.POST if request.method == 'POST' else None, instance=budget)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Budget saved.')
        return redirect(month_url('budgets', budget.month))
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
        return redirect('debt_detail', pk=plan.pk)
    back = reverse('debt_detail', args=[pk]) if pk else reverse('debts')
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
        return redirect('debt_detail', pk=plan.pk)
    return edit_form(request, form, 'Edit payoff quote' if pk else 'Record payoff quote', reverse('debt_detail', args=[plan.pk]))
