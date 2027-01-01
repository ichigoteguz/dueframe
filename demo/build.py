"""Build the public Pages site using only fictional Dueframe records."""

import argparse
import os
import posixpath
import shutil
from datetime import date, timedelta
from itertools import product
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / 'demo'
SAMPLE_DATE = date(2026, 6, 15)

# The demo has no sign-in page, so its asset list excludes the welcome portrait.
CLARA_SCENES = {
    '': 'overview.webp', 'tracker': 'tracker.webp',
    'transactions': 'investigation.webp', 'budgets': 'budgets.webp',
}

# The default choice goes first and uses the section's top-level URL.
WINDOW = ('days', 'Forecast window', [('60', '60 days'), ('30', '30 days'), ('90', '90 days')])
MONTH = ('month', 'Sample month', [('2026-06', 'June 2026'), ('2026-05', 'May 2026')])


def sections():
    from ledger.models import PaymentState, Route, TransactionKind

    route = ('route', 'Payment route', [('', 'All routes'), *Route.choices])
    status = ('status', 'Status', [('', 'All statuses'), ('open', 'Open'),
                                   ('completed', 'Complete'), ('review', 'Needs amount review')])
    state = ('state', 'Payment status', [('', 'All statuses'), *PaymentState.choices])
    kinds = [TransactionKind.EXPENSE, TransactionKind.REFUND, TransactionKind.EARNED, TransactionKind.CARD_PAYMENT]
    kind = ('kind', 'Transaction type', [('', 'All types'), *((value, value.label) for value in kinds)])
    amount = ('amount-filter', 'Sample amount filter', [('', 'All amounts'), ('exact-48', '$48 exact'), ('min-50', '$50 or more'), ('range-40-100', '$40–$100')])
    return {
        '': ('Overview', '▦', 'dashboard', 'overview', []),
        'tracker': ('Monthly tracker', '☷', 'tracker', 'tracker', [MONTH, route, status]),
        'calendar': ('Calendar', '▣', 'calendar', 'calendar', [MONTH]),
        'payments': ('Payment history', '↗', 'payments', 'payments', [state]),
        'forecast': ('Cash-flow forecast', '↝', 'forecast', 'forecast', [WINDOW]),
        'accounts': ('Accounts', '▤', 'accounts', 'accounts', []),
        'transactions': ('Transactions', '≡', 'transactions', 'transactions', [MONTH, kind, amount]),
        'budgets': ('Budgets & reports', '◫', 'budgets', 'budgets', [MONTH]),
        'receivables': ('Money owed to you', '↙', 'receivables', 'receivables', []),
        'data': ('Import & export', '⇅', None, 'imports', []),
        'about': ('About', 'ⓘ', None, 'about', []),
    }


def seed():
    from django.core.management import call_command

    from ledger.models import (
        Account, BalanceSnapshot, IncomeSchedule, MonthlyBudget, Obligation, Payment,
        PaymentState, Rule, SpendingCategory, TrackerPreferences, TransactionEntry, TransactionKind, Receivable, ReceivableRepayment,
    )
    from ledger.services import generate_through, month_of, record_payment, shift_month
    from ledger.bank_dues import save_bank_statement

    call_command('prepare_review', verbosity=0)
    current = month_of(SAMPLE_DATE)
    previous = shift_month(current, -1)
    Rule.objects.update(effective_month=previous)
    generate_through(current)
    checking = Account.objects.get(name='Everyday checking')
    card = Account.objects.get(name='Harbor Rewards')
    paycheck = IncomeSchedule.objects.get(account=checking)
    paycheck.first_on -= timedelta(weeks=4)
    paycheck.save(update_fields=['first_on'])
    TrackerPreferences.objects.update_or_create(pk=1, defaults={'paycheck_source': paycheck})
    bill = Obligation.objects.get(billing_month=previous, label='Northline Fiber')
    record_payment(Payment(funding=checking, destination=bill.account, amount_cents=6500,
                           state=PaymentState.POSTED, posted_on=bill.due_on), [(bill, 6500)])
    # Fictional historical estimate and issued statement use the same payment amounts
    # as the original demo. No external connections or real private data.
    bill.confirmed_cents = 6500
    bill.save(update_fields=['confirmed_cents'])
    current_fiber = Obligation.objects.get(billing_month=current, label='Northline Fiber')
    current_fiber.confirmed_cents = None
    current_fiber.expected_cents = 6500
    current_fiber.expected_history_count = 1
    current_fiber.save(update_fields=['confirmed_cents', 'expected_cents', 'expected_history_count'])
    card_bill = Obligation.objects.get(billing_month=current, label='Harbor Rewards')
    card_bill.confirmed_cents = None
    card_bill.save(update_fields=['confirmed_cents'])
    save_bank_statement(card, {'closed_on': SAMPLE_DATE-timedelta(days=20),
                               'due_on': card_bill.due_on, 'balance_cents': 24890,
                               'minimum_cents': 2500})

    receivable = Receivable.objects.create(debtor='Example borrower', description='Shared travel advance',
                                            principal_cents=12000, opened_on=SAMPLE_DATE-timedelta(days=15),
                                            due_on=SAMPLE_DATE+timedelta(days=7), repayment_frequency="weekly",
                                          repayment_first_on=SAMPLE_DATE-timedelta(days=8), repayment_installment_cents=4000)
    ReceivableRepayment.objects.create(receivable=receivable, amount_cents=4500,
                                       received_on=SAMPLE_DATE-timedelta(days=2))
    groceries = SpendingCategory.objects.create(name='Groceries')
    transport = SpendingCategory.objects.create(name='Transportation')
    for month, balance, grocery_spend in ((previous, 219528, 7295), (current, 264528, 8612)):
        BalanceSnapshot.objects.create(account=checking, as_of=month.replace(day=15), balance_cents=balance)
        MonthlyBudget.objects.create(month=month, category=groceries, limit_cents=28000)
        MonthlyBudget.objects.create(month=month, category=transport, limit_cents=11000)
        for day, account, name, kind, cents, category, counterparty in (
            (5, checking, 'Example paycheck', TransactionKind.EARNED, 95000, None, None),
            (7, card, 'Sample Market', TransactionKind.EXPENSE, grocery_spend, groceries, None),
            (8, card, 'City transit pass', TransactionKind.EXPENSE, 4800, transport, None),
            (10, card, 'Sample Market refund', TransactionKind.REFUND, 500, groceries, None),
            (12, checking, 'Harbor Rewards payment', TransactionKind.CARD_PAYMENT, 10000, None, card),
        ):
            TransactionEntry.objects.create(posted_on=month.replace(day=day), account=account,
                                            description=name, kind=kind, amount_cents=cents,
                                            category=category, counterparty=counterparty)


def page_path(section, filters, selected):
    parts = [f'{key}-{selected[key]}' for key, _, choices in filters if selected[key] != choices[0][0]]
    return PurePosixPath(section, *parts, 'index.html')


def relative_url(target, current):
    if target.name == 'index.html':
        return posixpath.relpath(target.parent, current.parent) + '/'
    return posixpath.relpath(target, current.parent)


def render_pages(output):
    from django.contrib.auth import get_user_model
    from django.template.loader import render_to_string
    from django.test import Client
    from django.urls import reverse

    client = Client()
    client.force_login(get_user_model().objects.get(username='review'))
    site = sections()
    default_paths = {key: PurePosixPath(key, 'index.html') for key in site}
    for section, (title, _, view, template, filters) in site.items():
        for values in product(*(choices for _, _, choices in filters)):
            selected = dict(zip((key for key, _, _ in filters), (value for value, _ in values), strict=True))
            current = page_path(section, filters, selected)
            context = {}
            if view:
                query = {key: value for key, value in selected.items() if value and key != 'amount-filter'}
                query.update({'exact-48': {'amount': '48.00'}, 'min-50': {'min_amount': '50.00'},
                              'range-40-100': {'min_amount': '40.00', 'max_amount': '100.00'}}.get(selected.get('amount-filter'), {}))
                response = client.get(reverse(view), query)
                if response.status_code != 200 or response.context is None:
                    raise RuntimeError(f'{view} did not render a demo context (HTTP {response.status_code})')
                context = response.context.flatten()
            groups = [
                {'label': label, 'links': [
                    {'label': text, 'active': selected[key] == value,
                     'url': relative_url(page_path(section, filters, selected | {key: value}), current)}
                    for value, text in choices
                ]}
                for key, label, choices in filters
            ]
            paths = {key: relative_url(path, current) for key, path in default_paths.items()}
            context.update(
                title=title, section=section, sample_date=SAMPLE_DATE, demo_filters=groups,
                navigation=[(key, label, icon, paths[key]) for key, (label, icon, *_) in site.items()],
                home=paths[''], tracker=paths['tracker'], calendar=paths['calendar'],
                payments=paths['payments'], forecast=paths['forecast'],
                assets=relative_url(PurePosixPath('assets'), current),
                clara_scene=CLARA_SCENES.get(section),
            )
            destination = output / current
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(render_to_string(f'demo/{template}.html', context), encoding='utf-8')


def build(output):
    import django
    from django.test.utils import setup_test_environment, teardown_test_environment
    from django.utils import timezone

    if output.exists():
        raise SystemExit(f'Choose a new output directory. Already exists: {output}')
    with TemporaryDirectory(prefix='dueframe-pages-') as scratch:
        env = {key: value for key, value in os.environ.items() if not key.startswith('DUEFRAME_')}
        env.update(DJANGO_SETTINGS_MODULE='dueframe.settings', DUEFRAME_DATA_DIR=scratch,
                   DUEFRAME_DEBUG='1', DUEFRAME_REVIEW='1')
        with patch.dict(os.environ, env, clear=True):
            django.setup()
            from django.conf import settings
            from django.core.management import call_command
            from django.db import connections
            from django.test import override_settings

            database = Path(connections['default'].settings_dict['NAME']).resolve()
            if database.parent != Path(scratch).resolve():
                raise RuntimeError('Building the demo requires its own temporary database.')
            # Capture the production views' data before any template consumes it.
            # Only demo templates and shared read-only partials write HTML to disk.
            view_templates = {f'ledger/{view}.html': '' for _, _, view, _, _ in sections().values() if view}
            template_config = settings.TEMPLATES[0]
            templates = [{
                **template_config,
                'DIRS': [*template_config['DIRS'], SOURCE / 'templates'],
                'APP_DIRS': False,
                'OPTIONS': {
                    **template_config['OPTIONS'],
                    'loaders': [
                        ('django.template.loaders.locmem.Loader', view_templates),
                        'django.template.loaders.filesystem.Loader',
                        'django.template.loaders.app_directories.Loader',
                    ],
                },
            }]
            setup_test_environment()
            try:
                with override_settings(TEMPLATES=templates), patch.object(timezone, 'localdate', return_value=SAMPLE_DATE):
                    call_command('migrate', interactive=False, verbosity=0)
                    seed()
                    render_pages(output)
            finally:
                teardown_test_environment()
                connections.close_all()

    assets = output / 'assets'
    static = ROOT / 'ledger' / 'static' / 'ledger'
    (assets / 'clara').mkdir(parents=True)
    for filename in ('app.css', 'theme.js', 'icon-192.png'):
        shutil.copyfile(static / filename, assets / filename)
    for filename in ('ledger.svg', *CLARA_SCENES.values()):
        shutil.copyfile(static / 'clara' / filename, assets / 'clara' / filename)
    shutil.copyfile(SOURCE / 'menu.js', assets / 'menu.js')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='a new directory for the static site')
    build(parser.parse_args().output)
