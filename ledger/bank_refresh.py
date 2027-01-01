import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from django.utils import timezone

from . import plaid
from .bank_dues import save_bank_statement
from .models import Account, BankAccountMapping, BankStatementAccountAccess, BankRefresh, BankRefreshSchedule, StatementImportRow
from .statement_imports import MAX_ROWS


logger = logging.getLogger(__name__)


def save_balance(account, balance):
    if balance is None:
        raise ValidationError('Plaid did not return a usable current balance. Your saved balance was kept.')
    amount, as_of = balance
    if account.balance_as_of and account.balance_as_of > as_of:
        raise ValidationError('Your saved balance is newer than the balance Plaid returned.')
    updated = Account.objects.available().filter(
        pk=account.pk, active=True, kind=account.kind,
        balance_cents=account.balance_cents, balance_as_of=account.balance_as_of,
    ).update(balance_cents=amount, balance_as_of=as_of)
    if not updated:
        raise ValidationError('The Dueframe account changed during refresh. Try refreshing again.')


def refresh_connections(progress=None, on_batch_created=None):
    report = {'checked': 0, 'queued': 0, 'balances_updated': 0, 'statements_updated': 0, 'statement_connections_unavailable': 0, 'issues': []}
    issues = report['issues']
    try:
        connections = plaid.connections()
    except ValidationError as problem:
        issues.append({'bank': 'Bank connections', 'message': problem.messages[0]})
        return report
    if not connections:
        issues.append({'bank': 'Bank connections', 'message': 'Connect a bank before starting a refresh.'})
        return report

    matches = {mapping.fingerprint: mapping.account for mapping in BankAccountMapping.objects.select_related('account')}
    total = len(connections)
    for index, connection in enumerate(connections):
        if progress:
            progress(report, index, total, connection.name, 'Loading accounts')
        try:
            try:
                banks = plaid.bank_accounts(connection.access_token)
            except ValidationError as problem:
                issues.append({'bank': connection.name, 'message': problem.messages[0]})
                continue
            if not banks:
                issues.append({'bank': connection.name, 'message': 'This connection has no supported accounts to review.'})
            matched = []
            for bank in banks:
                label = bank['name'] + (f" · ending {bank['mask']}" if bank['mask'] else '')
                account = matches.get(plaid.account_fingerprint(bank))
                context = {'bank': connection.name, 'account': label}
                if account is None:
                    issues.append({**context, 'message': 'Match this bank account to a Dueframe account to include it in future refreshes.'})
                elif not account.active or account.deleted_at or account.kind != bank['kind']:
                    issues.append({**context, 'message': 'The matched Dueframe account is unavailable. Check the account before refreshing again.'})
                else:
                    matched.append((bank, account, context))
            if not matched:
                continue

            if progress:
                progress(report, index, total, connection.name, 'Updating balances')
            balances = None
            try:
                balances = plaid.current_balances(connection.access_token, [bank['id'] for bank, _, _ in matched])
            except ValidationError as problem:
                issues.append({'bank': connection.name, 'message': f'Balances could not be refreshed. {problem.messages[0]}'})

            credit_ids = [bank['id'] for bank, account, _ in matched if account.kind == 'credit']
            statements = None
            if credit_ids:
                if progress:
                    progress(report, index, total, connection.name, 'Checking statement amounts')
                try:
                    plaid.bind_statement_access(connection, [bank for bank, _, _ in matched])
                    statements = plaid.existing_card_statements(connection, credit_ids)
                    if statements is not None:
                        for bank, account, _ in matched:
                            if bank['id'] in credit_ids:
                                BankStatementAccountAccess.objects.filter(mapping__fingerprint=plaid.account_fingerprint(bank)).update(
                                    data_status='received' if bank['id'] in statements else 'not_returned', checked_at=timezone.now())
                    if statements is None:
                        report['statement_connections_unavailable'] += 1
                except ValidationError as problem:
                    issues.append({'bank': connection.name, 'message': f'Statement amounts could not be refreshed. {problem.messages[0]}'})

            for bank, account, context in matched:
                if progress:
                    progress(report, index, total, connection.name, 'Checking transactions')
                if balances is not None:
                    try:
                        save_balance(account, balances.get(bank['id']))
                        report['balances_updated'] += 1
                    except ValidationError as problem:
                        issues.append({**context, 'message': problem.messages[0]})
                if statements and bank['id'] in statements:
                    try:
                        report['statements_updated'] += bool(save_bank_statement(account, statements[bank['id']]))
                    except ValidationError as problem:
                        issues.append({**context, 'message': f'Statement amount kept for review. {problem.messages[0]}'})
                try:
                    rows = plaid.posted_transactions(connection.access_token, bank, 30)
                    report['checked'] += 1
                    for offset in range(0, len(rows), MAX_ROWS):
                        batch = plaid.stage_preview(bank, account, rows[offset:offset + MAX_ROWS], queue_only=True, on_created=on_batch_created)
                        report['queued'] += bool(batch)
                except ValidationError as problem:
                    issues.append({**context, 'message': problem.messages[0]})
        finally:
            if progress:
                progress(report, index + 1, total, '', 'Connection checked')
    return report


@transaction.atomic
def queue_due_refresh(now=None):
    if not plaid.configured():
        return None
    local_now = timezone.localtime(now)
    today = local_now.date()
    preferences = BankRefreshSchedule.current(settings.PLAID_MODE)
    if (not preferences.enabled or local_now.time() < preferences.refresh_time
            or (preferences.first_refresh_on and today < preferences.first_refresh_on)):
        return None
    if BankRefresh.objects.filter(mode=settings.PLAID_MODE, automatic_for=today).exists():
        return None
    pending, _ = BankRefresh.objects.get_or_create(mode=settings.PLAID_MODE, completed_at=None)
    if pending.automatic_for is not None:
        # Finish an unfinished earlier day's automatic job before claiming today.
        return None
    # A queued manual request can satisfy today's run, rather than doing the same work twice.
    BankRefresh.objects.filter(pk=pending.pk, completed_at__isnull=True, automatic_for__isnull=True).update(
        automatic_for=today,
    )
    return pending.pk


def process_pending_refresh():
    if not plaid.configured():
        return
    queue_due_refresh()
    pending = BankRefresh.objects.filter(mode=settings.PLAID_MODE, completed_at__isnull=True).first()
    if pending is None:
        return
    latest = {'checked': 0, 'queued': 0, 'balances_updated': 0, 'statements_updated': 0, 'statement_connections_unavailable': 0, 'issues': []}

    def save_progress(report, done, total, bank, phase):
        nonlocal latest
        latest = {**report, 'progress': {'done': done, 'total': total, 'bank': bank, 'phase': phase,
                                                    'updated_at': timezone.now().isoformat()}}
        BankRefresh.objects.filter(pk=pending.pk, completed_at__isnull=True).update(result=latest)

    def record_new_batch(batch):
        # Called within stage_preview's transaction; a crash cannot separate a batch from its refresh.
        ids = BankRefresh.objects.values_list('new_batches', flat=True).get(pk=pending.pk)
        if batch.pk not in ids:
            BankRefresh.objects.filter(pk=pending.pk).update(new_batches=[*ids, batch.pk])

    save_progress(latest, 0, None, '', 'Loading bank connections')
    try:
        report = refresh_connections(save_progress, record_new_batch)
        if report['issues'] and not (report['checked'] or report['balances_updated']):
            report['failed'] = True
    except OperationalError:
        # The worker already retries a temporary database outage; don't mark it permanently failed.
        raise
    except Exception:
        logger.error('Unexpected error during bank refresh; refresh marked failed.')
        report = {**latest, 'issues': latest['issues'] + [{
            'bank': 'Bank connections',
            'message': 'The refresh stopped unexpectedly. Some accounts may have been updated. Try refreshing again.',
        }], 'failed': True}
    ids = BankRefresh.objects.values_list('new_batches', flat=True).get(pk=pending.pk)
    report['new_rows'] = StatementImportRow.objects.filter(batch_id__in=ids, batch__origin='bank').count()
    BankRefresh.objects.filter(pk=pending.pk, completed_at__isnull=True).update(
        completed_at=timezone.now(), result=report,
    )
