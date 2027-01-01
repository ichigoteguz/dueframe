import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, DecimalException
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import (AccountKind, BankAccountMapping, BankStatementAccess, BankStatementAccountAccess,
                     StatementAccessStatus, StatementImport, StatementImportRow)
from .pdf_statement import transaction_kind
from .services import cents
from .statement_imports import digest_values, stage_records


class PlaidError(ValidationError):
    pass


@dataclass(frozen=True)
class BankConnection:
    key: str
    name: str
    access_token: str = field(repr=False)


def configured():
    mode = settings.PLAID_MODE
    return bool((mode == 'trial' or (mode == 'sandbox' and settings.DEBUG))
                and settings.PLAID_CLIENT_ID and settings.PLAID_SECRET_FILE)


def environment():
    return 'sandbox' if settings.PLAID_MODE == 'sandbox' else 'production'


def call(path, data):
    if not configured():
        raise PlaidError('The bank connection is disabled on this installation.')
    try:
        secret = Path(settings.PLAID_SECRET_FILE).read_text(encoding='ascii').strip()
        if not secret:
            raise ValueError
    except (OSError, ValueError) as error:
        raise PlaidError('Dueframe could not read the Plaid secret file.') from error
    payload = json.dumps({**data, 'client_id': settings.PLAID_CLIENT_ID, 'secret': secret})
    timeout = 40 if path == '/accounts/balance/get' else 12
    connection = HTTPSConnection(f'{environment()}.plaid.com', timeout=timeout)
    try:
        connection.request('POST', path, payload, {'Content-Type': 'application/json'})
        response = connection.getresponse()
        limit = 4 * 1024 * 1024
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError
        result = json.loads(raw, parse_float=Decimal)
        if not isinstance(result, dict):
            raise ValueError
        if response.status != 200:
            code = result.get('error_code')
            if code == 'PRODUCT_NOT_READY':
                raise PlaidError('The bank is preparing your transactions. Try again in a few minutes.')
            if code == 'ITEM_LOGIN_REQUIRED':
                raise PlaidError('The bank requires renewed consent. Check the connection in the Plaid Dashboard.')
            if code == 'ITEM_NOT_FOUND' and path == '/item/remove':
                return {}
            raise PlaidError('Plaid could not complete the request. Check the connection and free Trial status in its Dashboard.')
        return result
    except (OSError, HTTPException, ValueError) as error:
        raise PlaidError('Dueframe could not read a response from Plaid. Try again later.') from error
    finally:
        connection.close()


def connection_directory():
    return settings.DATA_DIR / f'plaid-{settings.PLAID_MODE}-connections'


def connection_file(key):
    if key == 'legacy':
        return settings.DATA_DIR / f'plaid-{settings.PLAID_MODE}.token'
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise PlaidError('Choose a saved bank connection.')
    return connection_directory() / f'{key}.token'


def read_connection(key):
    path = connection_file(key)
    try:
        contents = path.read_text(encoding='ascii').strip()
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise PlaidError('Dueframe could not read the saved bank connection.') from error
    try:
        if key == 'legacy':
            name, access = 'Previously connected bank', contents
        else:
            data = json.loads(contents)
            name, access = data['name'], data['access_token']
        if not isinstance(name, str) or not name or not valid_token(access, 'access'):
            raise ValueError
    except (TypeError, KeyError, ValueError) as error:
        raise PlaidError('A saved bank connection could not be read.') from error
    try:
        name = path.with_suffix('.name').read_text(encoding='utf-8').strip() or name
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        raise PlaidError('Dueframe could not read the saved connection name.') from error
    return BankConnection(key, name, access)


def connections():
    keys = [file.stem for file in connection_directory().glob('*.token')]
    items = [connection for key in ['legacy', *keys] if (connection := read_connection(key)) is not None]
    return sorted(items, key=lambda connection: (connection.name.casefold(), connection.key))


def rename_connection(key, name):
    if read_connection(key) is None:
        raise PlaidError('Choose a saved bank connection.')
    path = connection_file(key).with_suffix('.name')
    pending_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', delete=False) as pending:
            pending_path = Path(pending.name)
            pending.write(name)
        os.replace(pending_path, path)
    except OSError as error:
        raise PlaidError('Dueframe could not save the connection name. Try again.') from error
    finally:
        if pending_path is not None:
            pending_path.unlink(missing_ok=True)


def valid_token(value, kind):
    return isinstance(value, str) and re.fullmatch(rf'{kind}-{environment()}-[a-zA-Z0-9_-]{{1,200}}', value)


def start_link(user_key):
    result = call('/link/token/create', {
        'user': {'client_user_id': user_key}, 'client_name': 'Dueframe',
        'country_codes': ['US'], 'language': 'en', 'products': ['transactions'],
        'required_if_supported_products': ['liabilities'],
        'hosted_link': {}, 'transactions': {'days_requested': 30},
    })
    return hosted_link(result)


def hosted_link(result):
    url = result.get('hosted_link_url', '')
    token = result.get('link_token')
    expires = result.get('expiration')
    if (not isinstance(url, str) or not url.startswith('https://secure.plaid.com/hl/')
            or urlsplit(url).netloc != 'secure.plaid.com' or not valid_token(token, 'link')
            or not isinstance(expires, str)):
        raise PlaidError('Plaid did not return a usable sign-in link.')
    return {'url': url, 'token': token, 'expires': expires, 'mode': settings.PLAID_MODE}


def finish_link(link_token):
    result = call('/link/token/get', {'link_token': link_token})
    try:
        items = {item['public_token']: item for session in (result.get('link_sessions') or [])
                 for item in ((session.get('results') or {}).get('item_add_results') or [])}
    except (AttributeError, KeyError, TypeError) as error:
        raise PlaidError('The bank returned an unsupported connection result.') from error
    if not items:
        raise PlaidError('Plaid has not confirmed the sign-in yet. Finish in the other tab, then try again.')
    if len(items) != 1:
        raise PlaidError('Connect one bank login at a time.')
    token, item = next(iter(items.items()))
    if not valid_token(token, 'public'):
        raise PlaidError('Plaid did not return a usable bank connection.')
    key = digest_values('plaid-link', environment(), token)
    if connection := read_connection(key):
        return connection
    institution = item.get('institution')
    reported_name = institution.get('name') if isinstance(institution, dict) else None
    name = (' '.join(reported_name.split())[:160] if isinstance(reported_name, str) else '') or 'Connected bank'
    pending_path = None
    try:
        directory = connection_directory()
        directory.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, mode='w', encoding='ascii', delete=False) as pending:
            pending_path = Path(pending.name)
            access = call('/item/public_token/exchange', {'public_token': token}).get('access_token')
            if not valid_token(access, 'access'):
                raise PlaidError('Plaid did not return a usable bank connection.')
            json.dump({'name': name, 'access_token': access}, pending)
        os.replace(pending_path, connection_file(key))
    except OSError as error:
        raise PlaidError('Dueframe could not save this connection. Check the Plaid Dashboard before trying again.') from error
    finally:
        if pending_path is not None:
            pending_path.unlink(missing_ok=True)
    connection = BankConnection(key, name, access)
    # A temporary status-check failure must never make the already-created Item look unlinked.
    try:
        record_statement_access(connection, statement_product_status(connection), initial=True)
    except ValidationError:
        BankStatementAccess.objects.get_or_create(mode=settings.PLAID_MODE, connection_key=key)
    return connection


def disconnect(connection):
    call('/item/remove', {'access_token': connection.access_token})
    path = connection_file(connection.key)
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        raise PlaidError('Bank access was revoked. Dueframe could not remove the local credential file.') from error
    try:
        path.with_suffix('.name').unlink(missing_ok=True)
        BankStatementAccess.objects.filter(mode=settings.PLAID_MODE, connection_key=connection.key).delete()
    except OSError as error:
        raise PlaidError('Bank access was revoked. Dueframe could not remove the local connection name.') from error


def bank_accounts(access):
    accounts = []
    result = call('/accounts/get', {'access_token': access})
    try:
        for account in result['accounts']:
            if account.get('type') == 'depository' and account.get('subtype') in ('checking', 'savings'):
                kind = account['subtype']
            elif account.get('type') == 'credit' and account.get('subtype') == 'credit card':
                kind = AccountKind.CREDIT
            else:
                continue
            if (account.get('balances') or {}).get('iso_currency_code') != 'USD':
                continue
            if not all(isinstance(account[field], str) and account[field] for field in ('account_id', 'name')):
                raise ValueError
            accounts.append({'id': account['account_id'], 'name': account['name'], 'mask': account.get('mask'), 'kind': kind})
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise PlaidError('Plaid returned an unsupported account list.') from error
    return accounts


def current_balances(access, account_ids):
    oldest = timezone.now() - timedelta(days=7)
    result = call('/accounts/balance/get', {
        'access_token': access, 'options': {
            'account_ids': account_ids, 'min_last_updated_datetime': oldest.strftime('%Y-%m-%dT%H:%M:%SZ'),
        },
    })
    accounts = result.get('accounts')
    if not isinstance(accounts, list):
        raise PlaidError('Plaid returned an unsupported balance response.')

    today = timezone.localdate()
    balances = {}
    for account in accounts:
        if not isinstance(account, dict) or account.get('account_id') not in account_ids:
            continue
        data = account.get('balances')
        if not isinstance(data, dict) or data.get('iso_currency_code') != 'USD':
            continue
        amount = data.get('current')
        if type(amount) not in (int, Decimal):
            continue
        try:
            updated = data.get('last_updated_datetime')
            as_of = today
            if updated is not None:
                parsed = parse_datetime(updated)
                if parsed is None or timezone.is_naive(parsed):
                    continue
                as_of = timezone.localdate(parsed)
            if as_of <= today:
                balances[account['account_id']] = (cents(amount), as_of)
        except (ValidationError, DecimalException, ValueError, TypeError, OverflowError):
            continue
    return balances


def posted_transactions(access, bank, day_count):
    today = timezone.localdate()
    start = today - timedelta(days=day_count - 1)
    rows = {}
    offset = 0
    expected_total = None
    while offset < 1000:
        result = call('/transactions/get', {
            'access_token': access, 'start_date': start.isoformat(), 'end_date': today.isoformat(),
            'options': {'account_ids': [bank['id']], 'count': 100, 'offset': offset},
        })
        try:
            entries, total = result['transactions'], result['total_transactions']
            if type(total) is not int or total < offset + len(entries) or (expected_total is not None and total != expected_total):
                raise ValueError
            expected_total = total
            for entry in entries:
                if entry['account_id'] != bank['id'] or entry['pending'] or entry.get('iso_currency_code') != 'USD':
                    continue
                posted = date.fromisoformat(entry['date'])
                if not start <= posted <= today:
                    raise ValueError
                amount = cents(entry['amount'])
                if amount is None:
                    raise ValueError
                if amount == 0:
                    continue
                external_id = entry['transaction_id']
                description = ' '.join(entry['name'].split())[:180]
                checking = bank['kind'] != AccountKind.CREDIT
                kind = transaction_kind(description, -amount if checking else amount, checking)
                if not external_id or external_id in rows:
                    raise ValueError
                rows[external_id] = {'external_id': external_id, 'posted_on': posted.isoformat(),
                                     'description': description, 'amount_cents': abs(amount), 'kind': kind}
            offset += len(entries)
            if offset >= total:
                return [rows[key] for key in sorted(rows)]
            if not entries:
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise PlaidError('Plaid returned incomplete or changing transactions. Try the preview again.') from error
    raise PlaidError('There are too many transactions in this range. Try the last seven days.')


def account_fingerprint(bank):
    return digest_values('plaid', environment(), bank['id'])


def save_account_match(bank, account):
    if not account.active or account.deleted_at or account.kind != bank['kind']:
        raise PlaidError('Choose an active Dueframe account of the same type as the bank account.')
    namespace = account_fingerprint(bank)
    mapping, _ = BankAccountMapping.objects.get_or_create(fingerprint=namespace, defaults={'account': account})
    if mapping.account_id != account.pk:
        raise PlaidError('This bank account is already mapped to a different Dueframe account.')
    return namespace


@transaction.atomic
def stage_preview(bank, account, rows, *, queue_only=False, on_created=None):
    namespace = save_account_match(bank, account)
    if not rows:
        return None
    digest = digest_values(namespace, account.pk, rows)
    batches = StatementImport.objects.filter(origin=StatementImport.Origin.BANK)
    if batch := batches.filter(digest=digest).first():
        return batch if not queue_only or not (batch.committed_at or batch.deleted_at) else None

    keyed = {digest_values(account.pk, namespace, row['external_id']): row for row in rows}
    previous = StatementImportRow.objects.filter(external_key__in=keyed)
    if not queue_only:
        previous = previous.filter(batch__committed_at__isnull=False)
    already_recorded = {(r.external_key, r.posted_on.isoformat(), r.description, r.amount_cents) for r in previous}
    pending = [row for key, row in keyed.items()
               if (key, row['posted_on'], row['description'], row['amount_cents']) not in already_recorded]
    if not pending:
        return None
    batch = stage_records(account, StatementImport.Origin.BANK, 'Plaid bank connection', digest, pending,
                          namespace=namespace)
    if on_created:
        on_created(batch)
    return batch


def statement_product_status(connection):
    item = call('/item/get', {'access_token': connection.access_token}).get('item')
    if not isinstance(item, dict):
        raise PlaidError('Plaid did not return the connection product status.')
    return item


def classify_statement_access(item, approved=False):
    if not isinstance(item, dict):
        return StatementAccessStatus.UNKNOWN
    def offered(field):
        values = item.get(field)
        return isinstance(values, list) and 'liabilities' in values
    if offered('billed_products') or offered('products'):
        return StatementAccessStatus.ENABLED
    if approved and offered('consented_products'):
        return StatementAccessStatus.AUTHORIZED
    if offered('available_products') or offered('consented_products'):
        return StatementAccessStatus.PERMISSION_REQUIRED
    if isinstance(item.get('available_products'), list) and (isinstance(item.get('billed_products'), list)
            or isinstance(item.get('products'), list)):
        return StatementAccessStatus.NOT_OFFERED
    return StatementAccessStatus.UNKNOWN


@transaction.atomic
def record_statement_access(connection, item, *, initial=False, approved=False):
    row, _ = BankStatementAccess.objects.select_for_update().get_or_create(mode=settings.PLAID_MODE,
                                                                        connection_key=connection.key)
    status = classify_statement_access(item, row.approved_for_activation or approved)
    changes = {'status': status, 'checked_at': timezone.now()}
    if initial and not row.linked_checked_at:
        changes.update(linked_status=status, linked_checked_at=changes['checked_at'])
    if approved:
        changes['approved_for_activation'] = True
    for key, value in changes.items():
        setattr(row, key, value)
    row.save(update_fields=list(changes))
    return row


def bind_statement_access(connection, banks):
    row, _ = BankStatementAccess.objects.get_or_create(mode=settings.PLAID_MODE, connection_key=connection.key)
    keys = [account_fingerprint(bank) for bank in banks if bank['kind'] == AccountKind.CREDIT]
    for mapping in BankAccountMapping.objects.filter(fingerprint__in=keys):
        BankStatementAccountAccess.objects.update_or_create(mapping=mapping, defaults={'connection': row})
    return row


def existing_card_statements(connection, account_ids):
    """Only established access or the owner's already-consented, explicitly approved activation."""
    row = record_statement_access(connection, statement_product_status(connection))
    if row.status not in (StatementAccessStatus.ENABLED, StatementAccessStatus.AUTHORIZED):
        return None
    from .bank_dues import parse_card_statements
    payload = call('/liabilities/get', {'access_token': connection.access_token, 'options': {'account_ids': account_ids}})
    if row.status == StatementAccessStatus.AUTHORIZED:
        # Endpoint succeeded; record active product so the permission control disappears even if
        # the provider does not expose the additional billed product until the next status call.
        row.status = StatementAccessStatus.ENABLED
        row.save(update_fields=['status'])
    return parse_card_statements(payload, account_ids)


def matched_credit_ids(connection):
    banks = bank_accounts(connection.access_token)
    keys = set(BankAccountMapping.objects.filter(account__active=True, account__deleted_at__isnull=True,
                    account__kind=AccountKind.CREDIT).values_list('fingerprint', flat=True))
    bind_statement_access(connection, banks)
    return [bank['id'] for bank in banks if bank['kind'] == AccountKind.CREDIT and account_fingerprint(bank) in keys]


def start_statement_access(connection, user_key):
    """The owner's Trial confirmation precedes the legacy / coverage-change consent flow."""
    item = statement_product_status(connection)
    row = record_statement_access(connection, item)
    if row.status in (StatementAccessStatus.ENABLED, StatementAccessStatus.AUTHORIZED):
        return None
    if row.status == StatementAccessStatus.NOT_OFFERED:
        raise PlaidError('This institution still does not offer statement amounts for this connection. Coverage changes infrequently; continue using estimates or statements.')
    if row.status == StatementAccessStatus.UNKNOWN:
        raise PlaidError('Statement coverage could not be verified. Try checking availability again later.')
    if not matched_credit_ids(connection):
        raise PlaidError('Match a supported credit card before enabling statement amounts.')
    if 'liabilities' in (item.get('consented_products') or []):
        record_statement_access(connection, item, approved=True)
        return None
    link = hosted_link(call('/link/token/create', {
        'user': {'client_user_id': user_key}, 'client_name': 'Dueframe',
        'country_codes': ['US'], 'language': 'en', 'access_token': connection.access_token,
        'additional_consented_products': ['liabilities'], 'hosted_link': {},
    }))
    return {**link, 'statement_connection': connection.key, 'statement_name': connection.name}


def activate_statement_access(connection):
    """Verify owner consent, but defer all statement retrieval until the next normal refresh."""
    item = statement_product_status(connection)
    row = record_statement_access(connection, item)
    if row.status == StatementAccessStatus.ENABLED:
        return
    if 'liabilities' not in (item.get('consented_products') or []):
        raise PlaidError('Plaid has not confirmed statement access. Finish the consent in the other tab, then check again.')
    if not matched_credit_ids(connection):
        raise PlaidError('Match a supported credit card before enabling statement amounts.')
    record_statement_access(connection, item, approved=True)


def account_statement_access(account):
    if not configured() or not account or not account.pk or account.kind != AccountKind.CREDIT:
        return []
    return list(BankStatementAccountAccess.objects.filter(mapping__account=account, connection__mode=settings.PLAID_MODE).select_related('connection'))
