from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from . import plaid
from .models import BankAccountMapping, BankRefresh
from .statement_imports import MAX_ROWS


def refresh_connections():
    report = {'checked': 0, 'queued': 0, 'issues': []}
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
        for bank in banks:
            label = bank['name'] + (f" · ending {bank['mask']}" if bank['mask'] else '')
            account = matches.get(plaid.account_fingerprint(bank))
            try:
                if account is None:
                    raise ValidationError('Match this bank account to a Dueframe account to include it in future refreshes.')
                if not account.active or account.deleted_at or account.kind != bank['kind']:
                    raise ValidationError('The matched Dueframe account is unavailable. Check the account before refreshing again.')
                rows = plaid.posted_transactions(connection.access_token, bank, 30)
                report['checked'] += 1
                for offset in range(0, len(rows), MAX_ROWS):
                    batch = plaid.stage_preview(bank, account, rows[offset:offset + MAX_ROWS], queue_only=True)
                    report['queued'] += bool(batch)
            except ValidationError as problem:
                issues.append({'bank': connection.name, 'account': label, 'message': problem.messages[0]})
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
