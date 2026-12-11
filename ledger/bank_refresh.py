from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from . import plaid
from .models import Account, BankAccountMapping, BankRefresh
from .statement_imports import MAX_ROWS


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


def refresh_connections():
    report = {'checked': 0, 'queued': 0, 'balances_updated': 0, 'issues': []}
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
    for connection in connections:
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

        balances = None
        try:
            balances = plaid.current_balances(connection.access_token, [bank['id'] for bank, _, _ in matched])
        except ValidationError as problem:
            issues.append({'bank': connection.name, 'message': f'Balances could not be refreshed. {problem.messages[0]}'})

        for bank, account, context in matched:
            if balances is not None:
                try:
                    save_balance(account, balances.get(bank['id']))
                    report['balances_updated'] += 1
                except ValidationError as problem:
                    issues.append({**context, 'message': problem.messages[0]})
            try:
                rows = plaid.posted_transactions(connection.access_token, bank, 30)
                report['checked'] += 1
                for offset in range(0, len(rows), MAX_ROWS):
                    batch = plaid.stage_preview(bank, account, rows[offset:offset + MAX_ROWS], queue_only=True)
                    report['queued'] += bool(batch)
            except ValidationError as problem:
                issues.append({**context, 'message': problem.messages[0]})
    return report


def process_pending_refresh():
    if not plaid.configured():
        return
    pending = BankRefresh.objects.filter(mode=settings.PLAID_MODE, completed_at__isnull=True).first()
    if pending is None:
        return
    report = refresh_connections()
    BankRefresh.objects.filter(pk=pending.pk, completed_at__isnull=True).update(
        completed_at=timezone.now(), result=report,
    )
