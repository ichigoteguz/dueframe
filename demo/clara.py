"""Check Clara's Ledger and preview its five scenes on synthetic guide pages."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from demo.build import ROOT, SAMPLE_DATE, SOURCE
from demo.guide import examples


def review_pages():
    # Keep the guide fixture's database protections. Never accept a running server URL.
    with TemporaryDirectory(prefix='dueframe-guide-', dir=ROOT / '.local') as scratch:
        env = {k: v for k, v in os.environ.items() if not k.startswith('DUEFRAME_')}
        env.update(DJANGO_SETTINGS_MODULE='dueframe.settings', DUEFRAME_DATA_DIR=scratch,
                   DUEFRAME_DEBUG='1', DUEFRAME_REVIEW='1')
        with patch.dict(os.environ, env, clear=True):
            import django
            django.setup()
            from django.core.management import call_command
            from django.db import connections
            from django.test import Client
            from django.urls import reverse

            if Path(connections['default'].settings_dict['NAME']).resolve().parent != Path(scratch).resolve():
                raise RuntimeError('Clara previews require an isolated temporary database.')
            try:
                call_command('migrate', interactive=False, verbosity=0)
                with patch('django.utils.timezone.localdate', return_value=SAMPLE_DATE):
                    pages = examples()
                    client = Client(HTTP_HOST='localhost')
                    invalid = client.post(reverse('login'), {'username': 'sample', 'password': 'incorrect'})
                    return {
                        **{key: pages[key] for key in ('login', 'dashboard', 'tracker', 'transactions', 'budgets')},
                        'invalid': invalid.content.decode(), 'offline': client.get('/offline/').content.decode(),
                    }
            finally:
                connections.close_all()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--channel', choices=('chrome', 'msedge'), help='optional headless Playwright channel')
    parser.add_argument('--check', action='store_true', help='skip saving PNGs in .local/clara-review/')
    args = parser.parse_args()
    (ROOT / '.local').mkdir(exist_ok=True)
    pages = review_pages()
    subprocess.run(['node', str(SOURCE / 'clara.cjs'), 'check' if args.check else 'capture', args.channel or ''],
                   input=json.dumps(pages).encode(), check=True)


if __name__ == '__main__':
    main()
