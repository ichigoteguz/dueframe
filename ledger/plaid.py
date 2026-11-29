import json
import os
import re
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import AccountKind, BankAccountMapping, StatementImport, StatementImportRow
from .pdf_statement import transaction_kind
from .services import cents
from .statement_imports import digest_values, stage_records


class PlaidError(ValidationError):
    pass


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
    connection = HTTPSConnection(f'{environment()}.plaid.com', timeout=12)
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


def connection_file():
    return settings.DATA_DIR / f'plaid-{settings.PLAID_MODE}.token'


def access_token():
    try:
        return connection_file().read_text(encoding='ascii').strip()
    except FileNotFoundError:
        return ''
    except (OSError, ValueError) as error:
        raise PlaidError('Dueframe could not read the saved bank connection.') from error


def valid_token(value, kind):
    return isinstance(value, str) and re.fullmatch(rf'{kind}-{environment()}-[a-zA-Z0-9_-]{{1,200}}', value)


def start_link(user_key):
    result = call('/link/token/create', {
        'user': {'client_user_id': user_key}, 'client_name': 'Dueframe',
        'country_codes': ['US'], 'language': 'en', 'products': ['transactions'],
        'hosted_link': {}, 'transactions': {'days_requested': 30},
    })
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
        tokens = {item['public_token'] for session in (result.get('link_sessions') or [])
                  for item in ((session.get('results') or {}).get('item_add_results') or [])}
    except (AttributeError, KeyError, TypeError) as error:
        raise PlaidError('The bank returned an unsupported connection result.') from error
    if not tokens:
        raise PlaidError('Plaid has not confirmed the sign-in yet. Finish in the other tab, then try again.')
    if len(tokens) != 1 or not valid_token(token := tokens.pop(), 'public'):
        raise PlaidError('Connect one bank login at a time.')
    if access_token():
        raise PlaidError('A bank login is already connected.')
    pending_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=settings.DATA_DIR, mode='w', encoding='ascii', delete=False) as pending:
            pending_path = Path(pending.name)
            access = call('/item/public_token/exchange', {'public_token': token}).get('access_token')
            if not valid_token(access, 'access'):
                raise PlaidError('Plaid did not return a usable bank connection.')
            pending.write(access)
        os.replace(pending_path, connection_file())
    except OSError as error:
        raise PlaidError('Dueframe could not save this connection. Check the Plaid Dashboard before trying again.') from error
    finally:
        if pending_path is not None:
            pending_path.unlink(missing_ok=True)


def disconnect(access):
    call('/item/remove', {'access_token': access})
    try:
        connection_file().unlink(missing_ok=True)
    except OSError as error:
        raise PlaidError('Bank access was revoked. Dueframe could not remove the local credential file.') from error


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


@transaction.atomic
def stage_preview(bank, account, rows):
    if not account.active or account.deleted_at or account.kind != bank['kind']:
        raise PlaidError('Choose an active Dueframe account of the same type as the bank account.')
    if not rows:
        return None
    namespace = digest_values('plaid', environment(), bank['id'])
    mapping, _ = BankAccountMapping.objects.get_or_create(fingerprint=namespace, defaults={'account': account})
    if mapping.account_id != account.pk:
        raise PlaidError('This bank account is already mapped to a different Dueframe account.')
    digest = digest_values(namespace, account.pk, rows)
    batches = StatementImport.objects.filter(origin=StatementImport.Origin.BANK)
    if batch := batches.filter(digest=digest).first():
        return batch

    keyed = {digest_values(account.pk, namespace, row['external_id']): row for row in rows}
    previous = StatementImportRow.objects.filter(external_key__in=keyed, batch__committed_at__isnull=False)
    reviewed = {(r.external_key, r.posted_on.isoformat(), r.description, r.amount_cents) for r in previous}
    pending = [row for key, row in keyed.items()
               if (key, row['posted_on'], row['description'], row['amount_cents']) not in reviewed]
    if not pending:
        return None
    return stage_records(account, StatementImport.Origin.BANK, 'Plaid bank connection', digest, pending,
                         namespace=namespace)
