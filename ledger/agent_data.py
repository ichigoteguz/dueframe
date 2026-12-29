from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .forecast import cash_forecast
from .models import (Account, AgentChange, AgentGrant, BalanceSnapshot, CardStatement, MonthlyBudget, SpendingCategory,
                     StatementImport, TransactionEntry)
from .planning import monthly_history
from .services import generate_through, month_of, obligation_positions, planning_obligations, shift_month
from .statement_imports import digest_values, stage_records

DATASETS = ('transactions', 'balances', 'statements', 'obligations', 'budgets', 'forecast')
WRITE_OPERATIONS = {
    'create_transaction': 'Add transactions',
    'set_category': 'Change transaction categories',
    'set_budget': 'Set monthly budget limits',
    'stage_import': 'Submit imports for owner review',
}


class AgentPermissionError(Exception):
    pass


def visible_accounts(grant):
    if grant.future_account_cutoff_id is None:
        return grant.accounts.available()
    return Account.objects.available().filter(
        Q(pk__in=grant.accounts.values('pk')) | Q(pk__gt=grant.future_account_cutoff_id),
    )


def allowed_account(grant, pk):
    account = visible_accounts(grant).filter(pk=pk).first()
    if account is None:
        raise AgentPermissionError('This account is outside the agent’s grant.')
    return account


def require_dataset(grant, *datasets):
    if not set(datasets) <= set(grant.datasets):
        raise AgentPermissionError('This data type is outside the agent’s grant.')


def parse_day(raw):
    try:
        result = date.fromisoformat(raw)
        if result.isoformat() == raw and 1900 <= result.year <= 2200:
            return result
    except (TypeError, ValueError):
        pass
    raise ValidationError('Use a date in YYYY-MM-DD format from 1900 through 2200.')


def page(queryset, args, serializer):
    limit = args.get('limit', 50)
    records = list(queryset.filter(pk__gt=args.get('after_id', 0)).order_by('pk')[:limit + 1])
    return {'records': [serializer(item) for item in records[:limit]],
            'next_after_id': records[limit - 1].pk if len(records) > limit else None}


def transaction_record(entry):
    fields = {'id': entry.pk, 'account_id': entry.account_id, 'posted_on': entry.posted_on.isoformat(),
              'description': entry.description, 'kind': entry.kind, 'amount_cents': entry.amount_cents,
              'category_id': entry.category_id}
    if entry.custom_type_id:
        fields.update(custom_type_id=entry.custom_type_id, type_label=entry.type_label)
    return {**fields, 'revision': digest_values(fields)}


def budget_record(budget):
    fields = {'id': budget.pk, 'category_id': budget.category_id, 'month_on': budget.month.isoformat(),
              'limit_cents': budget.limit_cents}
    return {**fields, 'revision': digest_values(fields)}


def list_accounts(grant, args):
    def serialize(account):
        fields = {'id': account.pk, 'name': str(account), 'kind': account.kind, 'active': account.active}
        if 'balances' in grant.datasets:
            fields.update(balance_cents=account.balance_cents, balance_as_of=account.balance_as_of)
        return fields

    return page(visible_accounts(grant), args, serialize)


def list_categories(grant, args):
    if not set(grant.datasets) & {'transactions', 'budgets'} and not set(grant.write_modes) & {
        'create_transaction', 'set_category', 'set_budget',
    }:
        raise AgentPermissionError('Category access is outside the agent’s grant.')
    return page(SpendingCategory.objects.all(), args, lambda item: {'id': item.pk, 'name': item.name})


def records(grant, args):
    dataset = args['dataset']
    require_dataset(grant, dataset)
    start, end = parse_day(args['start_on']), parse_day(args['end_on'])
    if not 0 <= (end - start).days <= 366:
        raise ValidationError('Choose an ordered date range of at most one year.')
    period = (start, end)
    if dataset == 'budgets':
        return page(MonthlyBudget.objects.filter(month__range=(month_of(start), month_of(end))), args, budget_record)
    account = allowed_account(grant, args.get('account_id'))
    if dataset == 'transactions':
        queryset = TransactionEntry.objects.filter(account=account, posted_on__range=period).select_related(
            'payment', 'receipt', 'custom_type__parent',
        ).prefetch_related('linked_payments__payment')
        return page(queryset, args, lambda entry: {**transaction_record(entry), 'currency': 'USD',
                                                   'source_current': entry.reconciliation_current})
    if dataset == 'balances':
        queryset = BalanceSnapshot.objects.filter(account=account, as_of__range=period)
        return page(queryset, args, lambda item: {'id': item.pk, 'as_of': item.as_of, 'balance_cents': item.balance_cents,
                                                 'currency': 'USD'})
    if dataset == 'statements':
        queryset = CardStatement.objects.filter(account=account, closed_on__range=period)
        return page(queryset, args, lambda item: {field: getattr(item, field) for field in
                    ('id', 'closed_on', 'due_on', 'balance_cents', 'minimum_cents', 'interest_saving_cents')})
    if dataset == 'obligations':
        today = timezone.localdate()
        generate_through(max(shift_month(month_of(today), 2), shift_month(month_of(end), 2)))
        queryset = planning_obligations().filter(account=account, not_applicable=False, due_on__range=period)
        raw = page(queryset, args, lambda item: item)
        raw['records'] = [{'id': item.pk, 'label': item.label, 'due_on': item.due_on,
                           'status': position.label, 'target_cents': position.target,
                           'remaining_cents': position.remaining, 'estimated': position.estimated,
                           'automatic_estimate': position.automatic_estimate}
                          for item, position in obligation_positions(raw['records'], today)]
        return raw
    raise ValidationError('Choose a supported record type.')


def analyze(grant, args):
    account = allowed_account(grant, args['account_id'])
    if args['analysis'] == 'budget':
        require_dataset(grant, 'transactions', 'budgets')
        month = parse_day(args.get('month_on', month_of(timezone.localdate()).isoformat()))
        if month.day != 1:
            raise ValidationError('Use the first day of the month.')
        entries = TransactionEntry.objects.filter(account=account, posted_on__gte=month,
                                                 posted_on__lt=shift_month(month, 1)).select_related(
            'payment', 'receipt').prefetch_related('linked_payments__payment')
        history, categories = monthly_history(entries, month, month)
        limits = MonthlyBudget.objects.filter(month=month).values_list('category_id', 'limit_cents')
        return {'account_id': account.pk, 'month_on': month, 'currency': 'USD', 'totals_cents': history[month],
                'category_spending': [{'category_id': key, 'spent_cents': value} for key, value in categories.items()],
                'global_budget_limits': [{'category_id': key, 'limit_cents': value} for key, value in limits]}
    require_dataset(grant, 'forecast')
    today = timezone.localdate()
    end = today + timedelta(days=args.get('days', 30) - 1)
    generate_through(shift_month(month_of(end), 2))
    reports, _ = cash_forecast(today, end)
    match = next((report for report in reports if report['account'].pk == account.pk), None)
    if match is None:
        raise ValidationError('A forecast is available for active checking and savings accounts.')
    # Projection labels can reveal the names of counterparties outside this grant.
    return {'account_id': account.pk, 'start_on': today, 'end_on': end, 'currency': 'USD',
            'starting_cents': match['opening'], 'ending_cents': match['closing'], 'shortfall': match['shortfall'],
            'stale_balance': match['stale'], 'known_income_cents': match['income'], 'known_expenses_cents': match['expenses'],
            'unknown_amount_count': match['unknown'], 'additional_issue_count': len(match['issues']),
            'timeline': [{'on': flow.on, 'amount_cents': flow.cents, 'balance_before_cents': before,
                          'balance_after_cents': after,
                          'type': 'transfer' if flow.transfer else 'deposit' if flow.income else 'outflow'}
                         for flow, before, after in match['rows'][:400]],
            'timeline_truncated': len(match['rows']) > 400}


def allowed_write_mode(grant, operation):
    mode = grant.write_modes.get(operation)
    if grant.revoked_at or mode not in ('review', 'direct'):
        raise AgentPermissionError('This operation is outside the agent’s write grant.')
    return mode


def category(identifier, *, optional=False):
    if identifier is None and optional:
        return None
    item = SpendingCategory.objects.filter(pk=identifier).first()
    if not item:
        raise ValidationError('Choose an existing spending category.')
    return item


def check_revision(before, revision):
    if (before['revision'] if before else 'new') != revision:
        raise ValidationError('The record changed. Read it again and submit a new request.')


def prepare_change(grant, operation, args, apply=False):
    if operation == 'create_transaction':
        account = allowed_account(grant, args['account_id'])
        kind = args['kind']
        item = TransactionEntry(account=account, posted_on=parse_day(args['posted_on']),
                                description=args['description'].strip(), amount_cents=args['amount_cents'], kind=kind,
                                category=category(args.get('category_id'), optional=True))
        item.full_clean()
        existing = TransactionEntry.objects.filter(
            Q(account=account) | Q(counterparty=account), posted_on=item.posted_on, amount_cents=item.amount_cents,
        ).exists()
        if existing:
            raise ValidationError('A possible duplicate exists on this date. Submit it as an import for review.')
        if apply:
            item.save()
            from .receivable_links import record_loan_transaction
            record_loan_transaction(item)
        return None, transaction_record(item)

    if operation == 'set_category':
        require_dataset(grant, 'transactions')
        item = TransactionEntry.objects.filter(pk=args['transaction_id'], account__in=visible_accounts(grant)).first()
        if item is None:
            raise AgentPermissionError('This transaction is outside the agent’s grant.')
        before = transaction_record(item)
        check_revision(before, args['expected_revision'])
        item.category = category(args['category_id'], optional=True)
        item.full_clean()
        if apply:
            item.save(update_fields=['category'])
        return before, transaction_record(item)

    if operation == 'set_budget':
        require_dataset(grant, 'budgets')
        item_category = category(args['category_id'])
        month = parse_day(args['month_on'])
        item = MonthlyBudget.objects.filter(category=item_category, month=month).first()
        before = budget_record(item) if item else None
        check_revision(before, args['expected_revision'])
        item = item or MonthlyBudget(category=item_category, month=month)
        item.limit_cents = args['limit_cents']
        item.full_clean()
        if apply:
            item.save()
        return before, budget_record(item)

    if operation == 'stage_import':
        account = allowed_account(grant, args['account_id'])
        source = args['source'].strip()
        if not source:
            raise ValidationError('Name the authorized source of these records.')
        namespace = f'{grant.pk}:{source.casefold()}'
        digest = digest_values(account.pk, namespace, args['records'])
        batch = StatementImport.objects.filter(origin=StatementImport.Origin.AGENT, digest=digest).first()
        if batch is None and apply:
            batch = stage_records(account, StatementImport.Origin.AGENT, f'{grant.name} · {source}'[:180],
                                  digest, args['records'], namespace=namespace)
        return None, {'import_id': batch.pk if batch else None, 'account_id': account.pk,
                      'source': source, 'row_count': len(args['records'])}
    raise AgentPermissionError('Unknown write operation.')


@transaction.atomic
def submit_change(grant, operation, request_id, args):
    grant = AgentGrant.objects.get(pk=grant.pk)
    mode = allowed_write_mode(grant, operation)
    existing = AgentChange.objects.filter(grant=grant, request_id=request_id).first()
    if existing:
        if (existing.operation, existing.arguments) != (operation, args):
            raise ValidationError('This request ID was already used for different changes.')
        return existing
    # Staging is already a review workflow. It cannot commit transactions.
    apply = mode == 'direct' or operation == 'stage_import'
    change = AgentChange(grant=grant, request_id=request_id, operation=operation, mode=mode, arguments=args)
    try:
        with transaction.atomic():
            change.before, change.after = prepare_change(grant, operation, args, apply=apply)
        if apply:
            change.state = AgentChange.State.APPLIED
    except ValidationError as error:
        change.state = AgentChange.State.CONFLICT
        change.message = ' '.join(error.messages)[:220]
    if change.state != AgentChange.State.PENDING:
        change.resolved_at = timezone.now()
    change.save()
    return change


@transaction.atomic
def resolve_change(pk, approve, reviewer):
    change = AgentChange.objects.select_related('grant').get(pk=pk)
    if change.state != AgentChange.State.PENDING:
        return change
    if not approve:
        change.state = AgentChange.State.REJECTED
    else:
        try:
            allowed_write_mode(change.grant, change.operation)
            with transaction.atomic():
                change.before, change.after = prepare_change(change.grant, change.operation, change.arguments, apply=True)
            change.state = AgentChange.State.APPLIED
        except (ValidationError, AgentPermissionError) as error:
            change.state = AgentChange.State.CONFLICT
            change.message = str(error)[:220]
    change.resolved_at = timezone.now()
    change.reviewer = reviewer
    change.save(update_fields=['before', 'after', 'state', 'message', 'resolved_at', 'reviewer'])
    return change
