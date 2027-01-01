"""Run only against temporary synthetic data. No requests to Plaid."""
import os
import tempfile
from pathlib import Path
from datetime import timedelta
from unittest.mock import patch
from contextlib import ExitStack

root = tempfile.TemporaryDirectory(prefix='dueframe-browser-')
os.environ.update(DUEFRAME_DATA_DIR=root.name, DUEFRAME_DEBUG='1',
                  DUEFRAME_PLAID_MODE='trial', DUEFRAME_PLAID_CLIENT_ID='fixture',
                  DUEFRAME_PLAID_SECRET_FILE='fixture', DJANGO_SETTINGS_MODULE='dueframe.settings')
import django
django.setup()
from django.core.management import call_command
from django.contrib.auth import get_user_model
from django.utils import timezone
from ledger import plaid
from ledger.models import Account, AccountKind, TransactionEntry, TransactionKind

call_command('migrate', verbosity=0)
get_user_model().objects.create_user('browser-test', password='synthetic-browser-password')
connections = [plaid.BankConnection(f'bank{i}', f'Fixture bank {i}', f'synthetic-{i}') for i in range(1, 9)]
accounts = {}
item = {'products': ['transactions'], 'billed_products': ['transactions'], 'available_products': ['liabilities']}
for c in connections:
    card = Account.objects.create(name='Fixture card ' + c.key, kind=AccountKind.CREDIT)
    bank = {'id': c.key, 'name': card.name, 'mask': '0000', 'kind': AccountKind.CREDIT}
    accounts[c.access_token] = [bank]
    plaid.save_account_match(bank, card)
    plaid.record_statement_access(c, item, initial=True)
    plaid.bind_statement_access(c, [bank])
checking = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
for i in range(1, 60):
    TransactionEntry.objects.create(account=checking, posted_on=timezone.localdate(),
        description=f'Fixture transaction {i:02}', amount_cents=1000+i, kind=TransactionKind.EXPENSE)

def provider(path, data):
    if path == '/item/get':
        return {'item': {**item, 'consented_products': ['liabilities'] if approved.get(data['access_token']) else []}}
    if path == '/link/token/create':
        token = data['access_token']
        approved[token] = True
        return {'link_token': 'link-production-fixture', 'hosted_link_url': 'https://secure.plaid.com/hl/fixture',
                'expiration': (timezone.now()+timedelta(minutes=20)).isoformat()}
    raise AssertionError(f'Unexpected provider endpoint: {path}')

approved = {}
with ExitStack() as stack:
    stack.enter_context(patch('ledger.plaid.connections', return_value=connections))
    stack.enter_context(patch('ledger.plaid.bank_accounts', side_effect=accounts.__getitem__))
    stack.enter_context(patch('ledger.plaid.call', side_effect=provider))
    call_command('runserver', '127.0.0.1:8176', use_reloader=False)
