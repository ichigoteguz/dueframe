from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import plaid
from .bank_refresh import refresh_connections
from .models import Account, BankRefresh, StatementImport, StatementImportRow, TransactionEntry
from .statement_imports import digest_values, stage_records


@override_settings(SECURE_SSL_REDIRECT=False)
class ImportHistoryTests(TestCase):
    def test_import_history_splits_pending_reviewed_and_deleted_from_pdf_upload(self):
        account = Account.objects.create(name='Synthetic Checking', kind='checking')
        now = timezone.now()
        pending = StatementImport.objects.create(account=account, origin='agent', source='Agent deposit', digest='a' * 64)
        reviewed = StatementImport.objects.create(account=account, origin='bank', source='Reviewed bank batch',
                                                  digest='b' * 64, committed_at=now)
        deleted = StatementImport.objects.create(account=account, origin='pdf', source='Deleted PDF batch',
                                                 digest='c' * 64, deleted_at=now)
        history = reverse('import_history')
        self.assertRedirects(self.client.get(history), f'{reverse("login")}?next={history}')
        self.client.force_login(get_user_model().objects.create_user('synthetic-history-owner'))
        tools = self.client.get(reverse('data_tools'))
        self.assertContains(tools, 'Open Import History')
        self.assertContains(tools, 'Import PDF statement')
        pdf = self.client.get(reverse('statement_imports'))
        self.assertContains(pdf, 'Preview statement')
        self.assertNotContains(pdf, pending.source)
        default = self.client.get(history)
        self.assertContains(default, '<h2>Synthetic Checking</h2>', html=True)
        self.assertContains(default, pending.source)
        self.assertNotContains(default, reviewed.source)
        self.assertNotContains(default, deleted.source)
        self.assertEqual(list(self.client.get(history + '?status=reviewed').context['page']), [reviewed])
        self.assertEqual(list(self.client.get(history + '?status=deleted').context['page']), [deleted])

    def test_history_from_completed_import_follows_pending_batches_across_accounts_and_sources(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-review-owner'))
        history = reverse('import_history')
        self.assertEqual(self.client.get(history).context['status'], 'reviewed')
        checking = Account.objects.create(name='Synthetic checking', kind='checking')
        savings = Account.objects.create(name='Synthetic savings', kind='savings')
        record = {'posted_on': timezone.localdate().isoformat(), 'description': 'Synthetic deposit',
                  'amount_cents': 1200, 'kind': 'other_income'}
        bank = stage_records(checking, 'bank', 'Bank batch', digest_values('bank'), [record])
        agent = stage_records(savings, 'agent', 'Agent batch', digest_values('agent'), [record])
        pdf = stage_records(checking, 'pdf', 'PDF batch', digest_values('pdf'), [record])
        deleted = stage_records(savings, 'pdf', 'Deleted batch', digest_values('deleted'), [record])
        self.client.post(reverse('statement_import_delete', args=[deleted.pk]))

        for current, remaining in [(bank, [pdf, agent]), (pdf, [agent]), (agent, [])]:
            with self.subTest(source=current.origin):
                review = reverse('statement_import_review', args=[current.pk])
                row = current.rows.get()
                self.assertRedirects(self.client.post(review, {'reviewed': 'yes', f'action-{row.pk}': 'skip'}), review)
                completed = self.client.get(review)
                self.assertIsNotNone(completed.context['batch'].committed_at)
                self.assertContains(completed, f'<a class="back" href="{history}">‹ Import History</a>', html=True)
                returned = self.client.get(history)
                if remaining:
                    self.assertEqual(returned.context['status'], 'pending')
                    self.assertEqual(list(returned.context['page']), remaining)
                else:
                    self.assertEqual(returned.context['status'], 'reviewed')
                    self.assertEqual(list(returned.context['page']), [pdf, agent, bank])
                    self.assertContains(returned, '<a class="button secondary" href="?status=pending">Awaiting review</a>',
                                        html=True)
        pending = self.client.get(reverse('import_history', query={'status': 'pending'}))
        self.assertEqual(pending.context['status'], 'pending')
        self.assertContains(pending, 'No imports are awaiting review.')
        self.assertEqual(list(self.client.get(reverse('import_history', query={'status': 'deleted'})).context['page']),
                         [deleted])


@override_settings(SECURE_SSL_REDIRECT=False, PLAID_MODE='trial', PLAID_CLIENT_ID='synthetic-client',
                   PLAID_SECRET_FILE='synthetic.secret')
class BankRefreshTests(TestCase):
    def test_refresh_queues_matched_accounts_independently_and_retries_without_duplicates(self):
        accounts = [Account.objects.create(name=f'Synthetic account {index}', kind='checking') for index in (1, 2)]
        banks = [{'id': f'account-{index}', 'name': f'Checking {index}', 'mask': str(index) * 4, 'kind': 'checking'}
                 for index in (1, 2, 3)]
        for bank, account in zip(banks, accounts):
            plaid.save_account_match(bank, account)
        connections = [plaid.BankConnection(str(index), f'Synthetic bank {index}', f'access-production-synthetic-{index}')
                       for index in (1, 2, 3)]
        def bank_accounts(access):
            if access == connections[2].access_token:
                raise plaid.PlaidError('Bank requires attention.')
            return [banks[0], banks[2]] if access == connections[0].access_token else [banks[1]]

        def row(number, posted):
            return {'external_id': f'purchase-{number}', 'posted_on': posted.isoformat(),
                    'description': f'Synthetic purchase {number}', 'amount_cents': 1234, 'kind': 'expense'}

        today = timezone.localdate()
        transactions = {banks[0]['id']: [row(1, today)], banks[1]['id']: [row(2, today)]}
        amounts = [Decimal('150.25'), 500]

        def fetch_balances(path, data):
            self.assertEqual(path, '/accounts/balance/get')
            index = [connection.access_token for connection in connections].index(data['access_token'])
            self.assertEqual(data['options']['account_ids'], [banks[index]['id']])
            return {'accounts': [{'account_id': banks[index]['id'], 'balances': {
                'iso_currency_code': 'USD', 'current': amounts[index], 'available': 1,
            }}]}

        def fetch(access, account, days):
            expected = connections[0] if account == banks[0] else connections[1]
            self.assertEqual(access, expected.access_token)
            self.assertEqual(days, 30)
            return transactions[account['id']]

        url = reverse('bank_refresh')
        history = reverse('import_history')
        self.client.force_login(get_user_model().objects.create_user('synthetic-refresh-owner'))
        with patch('ledger.plaid.connections', return_value=connections), \
                patch('ledger.plaid.bank_accounts', side_effect=bank_accounts), \
                patch('ledger.plaid.call', side_effect=fetch_balances) as provider, \
                patch('ledger.plaid.posted_transactions', side_effect=fetch) as download:
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertRedirects(self.client.post(url), history)
            self.assertRedirects(self.client.post(url), history)
            self.assertEqual(BankRefresh.objects.count(), 1)
            during_refresh = self.client.get(history)
            self.assertEqual(during_refresh.context['status'], 'reviewed')
            self.assertContains(during_refresh, 'Refreshing bank connections')
            download.assert_not_called()
            provider.assert_not_called()
            call_command('refresh_bank_imports')
            self.assertEqual(StatementImport.objects.count(), 2)
            self.assertEqual(set(StatementImport.objects.values_list('account_id', flat=True)), {account.pk for account in accounts})
            self.assertFalse(TransactionEntry.objects.exists())
            latest = BankRefresh.objects.get()
            self.assertIsNotNone(latest.completed_at)
            self.assertEqual((latest.result['checked'], latest.result['queued']), (2, 2))
            self.assertEqual(latest.result['balances_updated'], 2)
            after_refresh = self.client.get(history)
            self.assertEqual(after_refresh.context['status'], 'pending')
            self.assertContains(after_refresh, '2 balances updated')
            self.assertContains(self.client.get(history), 'Match this bank account')
            self.assertContains(self.client.get(history), 'Bank requires attention.')
            self.assertContains(self.client.get(reverse('accounts')), '$150.25')
            for account, amount in zip(accounts, (15025, 50000)):
                account.refresh_from_db()
                self.assertEqual((account.balance_cents, account.balance_as_of), (amount, today))

            amounts[0] = 0
            transactions[banks[0]['id']] = []
            self.assertRedirects(self.client.post(url), history)
            call_command('refresh_bank_imports')
            self.assertEqual(StatementImport.objects.count(), 2)
            accounts[0].refresh_from_db()
            self.assertEqual(accounts[0].balance_cents, 0)

            transactions[banks[0]['id']].append(row(3, today - timedelta(days=1)))
            self.assertRedirects(self.client.post(url), history)
            call_command('refresh_bank_imports')
            self.assertEqual(StatementImport.objects.filter(account=accounts[0]).count(), 2)
            self.assertEqual(StatementImport.objects.filter(account=accounts[1]).count(), 1)
            self.assertEqual(StatementImportRow.objects.count(), 3)

    def test_balance_and_transaction_failures_are_independent(self):
        today = timezone.localdate()
        prior_day = today - timedelta(days=1)
        bank_time = datetime.combine(prior_day, time(17), UTC).isoformat()
        connections = [plaid.BankConnection(str(index), f'Synthetic bank {index}', f'access-production-synthetic-{index}')
                       for index in (1, 2)]
        accounts = {}
        banks = {}
        for key, kind, saved_on in [
            ('credit', 'credit', None), ('savings', 'savings', prior_day), ('newer', 'checking', today),
            ('inactive', 'checking', prior_day), ('balance-error', 'checking', prior_day),
        ]:
            account = Account.objects.create(name=key, kind=kind, balance_cents=100 if saved_on else None,
                                             balance_as_of=saved_on)
            bank = {'id': key, 'name': key, 'kind': kind, 'mask': None}
            plaid.save_account_match(bank, account)
            accounts[key], banks[key] = account, bank
        Account.objects.filter(pk=accounts['inactive'].pk).update(active=False)

        def bank_accounts(access):
            return [banks['balance-error']] if access == connections[1].access_token else list(banks.values())[:-1]

        def fetch_balances(path, data):
            if path == '/item/get':
                return {'item': {'billed_products': ['transactions']}}
            self.assertEqual(path, '/accounts/balance/get')
            if data['access_token'] == connections[1].access_token:
                raise plaid.PlaidError('Synthetic balance request failed.')
            self.assertEqual(data['options']['account_ids'], ['credit', 'savings', 'newer'])
            return {'accounts': [{'account_id': key, 'balances': {'iso_currency_code': 'USD', 'current': amount,
                                                                 'available': 500, 'last_updated_datetime': bank_time}}
                                 for key, amount in [('credit', Decimal('-2.50')), ('savings', None), ('newer', 20)]]}

        def fetch_transactions(access, bank, days):
            if bank['id'] == 'credit':
                raise plaid.PlaidError('Synthetic transaction request failed.')
            return [{'external_id': bank['id'], 'posted_on': today.isoformat(),
                     'description': 'Synthetic purchase', 'amount_cents': 155, 'kind': 'expense'}]

        with patch('ledger.plaid.connections', return_value=connections), \
                patch('ledger.plaid.bank_accounts', side_effect=bank_accounts), \
                patch('ledger.plaid.call', side_effect=fetch_balances) as provider, \
                patch('ledger.plaid.posted_transactions', side_effect=fetch_transactions):
            report = refresh_connections()

        self.assertEqual(provider.call_count, 3)
        self.assertEqual((report['balances_updated'], report['checked'], report['queued']), (1, 3, 3))
        self.assertEqual(set(StatementImport.objects.values_list('account__name', flat=True)),
                         {'savings', 'newer', 'balance-error'})
        self.assertFalse(TransactionEntry.objects.exists())
        for key, account in accounts.items():
            account.refresh_from_db()
            self.assertEqual(account.balance_cents, -250 if key == 'credit' else 100)
            self.assertEqual(account.balance_as_of, today if key == 'newer' else prior_day)
        self.assertEqual({issue['message'] for issue in report['issues']}, {
            'The matched Dueframe account is unavailable. Check the account before refreshing again.',
            'Synthetic transaction request failed.',
            'Plaid did not return a usable current balance. Your saved balance was kept.',
            'Your saved balance is newer than the balance Plaid returned.',
            'Balances could not be refreshed. Synthetic balance request failed.',
        })


    def test_status_tracks_real_connection_progress_without_provider_polling(self):
        url = reverse('bank_refresh_status')
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user('synthetic-progress-owner'))
        connections = [plaid.BankConnection(str(i), f'Synthetic bank {i}', f'access-synthetic-{i}') for i in (1, 2)]
        with patch('ledger.plaid.connections', return_value=connections) as discover:
            self.client.post(reverse('bank_refresh'))
            queued = self.client.get(url)
            self.assertContains(queued, 'Waiting for the background worker')
            self.assertContains(queued, '<progress aria-label="Waiting for bank refresh worker"></progress>', html=True)
            self.assertIn('no-store', queued['Cache-Control'])
            self.assertContains(self.client.get(reverse('bank_connection')), 'Refreshing bank connections')
            self.assertEqual(self.client.post(url).status_code, 405)
            before = discover.call_count

            def inspect_accounts(access):
                progress = BankRefresh.objects.get().result['progress']
                expected = 0 if access == connections[0].access_token else 1
                self.assertEqual((progress['done'], progress['total']), (expected, 2))
                page = self.client.get(url)
                self.assertContains(page, f'{expected} of 2 bank connections processed.')
                self.assertContains(page, f'<progress max="2" value="{expected}" aria-label="Bank connections processed"></progress>', html=True)
                self.assertContains(page, 'Loading accounts')
                self.assertNotContains(page, access)
                raise plaid.PlaidError('Synthetic account access failed.')

            with patch('ledger.plaid.bank_accounts', side_effect=inspect_accounts):
                call_command('refresh_bank_imports')
            self.assertEqual(discover.call_count, before + 1)
        finished = self.client.get(url)
        self.assertContains(finished, '<strong>Failed</strong>', html=True)
        self.assertContains(finished, 'Synthetic account access failed.')
        self.assertNotContains(finished, 'data-refresh-active')
        self.assertContains(self.client.get(reverse('import_history') + '?status=reviewed'), 'Latest bank refresh')
        self.assertIsNotNone(BankRefresh.objects.get().completed_at)

    def test_unexpected_failure_preserves_retry_and_hides_provider_details(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-failure-owner'))
        connection = plaid.BankConnection('one', 'Synthetic bank', 'private-synthetic-token')
        with patch('ledger.plaid.connections', return_value=[connection]):
            self.client.post(reverse('bank_refresh'))
            with patch('ledger.plaid.bank_accounts', side_effect=RuntimeError('private-synthetic-token')):
                call_command('refresh_bank_imports')
            failed = self.client.get(reverse('bank_refresh_status'))
            self.assertContains(failed, 'The refresh stopped unexpectedly')
            self.assertNotContains(failed, 'private-synthetic-token')
            self.assertIsNotNone(BankRefresh.objects.get().completed_at)
            self.client.post(reverse('bank_refresh'))
            self.assertEqual(BankRefresh.objects.filter(completed_at__isnull=True).count(), 1)

    def test_legacy_completed_refresh_and_partial_completion(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-legacy-owner'))
        refresh = BankRefresh.objects.create(mode='trial', completed_at=timezone.now(),
                                             result={'checked': 1, 'queued': 0, 'balances_updated': 1, 'issues': []})
        url = reverse('bank_refresh_status')
        self.assertContains(self.client.get(url), '<strong>Completed</strong>', html=True)
        refresh.result['issues'] = [{'bank': 'Synthetic bank', 'message': 'One account needs attention.'}]
        refresh.save(update_fields=['result'])
        self.assertContains(self.client.get(url), '<strong>Completed with issues</strong>', html=True)

    def test_stalled_refresh_warns_without_cancelling_or_creating_a_duplicate(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-stale-owner'))
        job = BankRefresh.objects.create(mode='trial', result={'progress': {
            'done': 0, 'total': 2, 'bank': 'Synthetic bank', 'phase': 'Checking transactions',
            'updated_at': (timezone.now() - timedelta(minutes=6)).isoformat(),
        }, 'checked': 0, 'balances_updated': 0, 'queued': 0})
        response = self.client.get(reverse('bank_refresh_status'))
        self.assertContains(response, 'Taking longer than expected.')
        self.assertContains(response, 'data-refresh-active')
        job.refresh_from_db()
        self.assertIsNone(job.completed_at)
        self.assertEqual(BankRefresh.objects.count(), 1)
