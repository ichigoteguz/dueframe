"""Capture the illustrated guide or exercise its layouts, with no running server."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from demo.build import SAMPLE_DATE, SOURCE


def examples():
    from django.contrib.auth import get_user_model
    from django.test import Client, override_settings
    from django.urls import reverse

    from demo.guide_data import seed_guide
    from ledger import plaid
    from ledger.setup_review import REVIEW_STEPS

    paths = seed_guide()
    paths.update({name: reverse(name) for name in (
        'dashboard', 'accounts', 'definitions', 'tracker', 'calendar', 'reminders', 'payments', 'income', 'forecast',
        'transactions', 'classification', 'reconciliation', 'transaction_types', 'budgets', 'debts', 'data_tools',
        'agents', 'bank_connection', 'statement_imports', 'import_history', 'about', 'account_new', 'definition_new',
        'transaction_new', 'agent_new', 'budget_new', 'obligation_new', 'income_new', 'debt_new',
    )})
    paths.update({step + '_step': reverse('setup_step', args=[step]) for step in REVIEW_STEPS})
    paths['week'] = reverse('calendar', query={'view': 'week'})
    client = Client(HTTP_HOST='localhost')
    pages = {'login': client.get(reverse('login'))}
    client.force_login(get_user_model().objects.get(username='review'))
    pages.update({name: client.get(url) for name, url in paths.items()})

    # Exercise the bank picker without any provider secrets, tokens or requests.
    bank = SimpleNamespace(key='demo', name='Example Credit Union', access_token=None)
    accounts = [{'name': 'Everyday checking', 'mask': '1234', 'id': 'demo-checking', 'kind': 'checking'}]
    with (override_settings(PLAID_MODE='sandbox'), patch.object(plaid, 'configured', return_value=True),
          patch.object(plaid, 'connections', return_value=[bank]),
          patch.object(plaid, 'bank_accounts', return_value=accounts)):
        pages['bank_match'] = client.post(paths['bank_connection'], {'action': 'accounts', 'connection': bank.key})
    for name, page in pages.items():
        if page.status_code != 200:
            raise RuntimeError(f'Could not render {name} ({page.status_code})')
    return {name: page.content.decode() for name, page in pages.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='run browser checks without replacing any images')
    parser.add_argument('--channel', choices=('msedge', 'chrome'), help='optional headless Playwright channel')
    args = parser.parse_args()
    with TemporaryDirectory(prefix='dueframe-guide-') as scratch:
        for key in list(os.environ):
            if key.startswith('DUEFRAME_'):
                del os.environ[key]
        os.environ.update(DJANGO_SETTINGS_MODULE='dueframe.settings', DUEFRAME_DATA_DIR=scratch,
                          DUEFRAME_DEBUG='1', DUEFRAME_REVIEW='1')
        import django
        django.setup()
        from django.core.management import call_command
        from django.db import connections

        if Path(connections['default'].settings_dict['NAME']).resolve().parent != Path(scratch).resolve():
            raise RuntimeError('Guide capture requires an isolated temporary database.')
        try:
            call_command('migrate', interactive=False, verbosity=0)
            with patch('django.utils.timezone.localdate', return_value=SAMPLE_DATE):
                pages = examples()
        finally:
            connections.close_all()
        # The browser only receives rendered fictional pages and local static files.
        subprocess.run(['node', str(SOURCE / 'guide.cjs'), 'check' if args.check else 'capture', args.channel or ''],
                       input=json.dumps(pages).encode(), check=True)


if __name__ == '__main__':
    main()
