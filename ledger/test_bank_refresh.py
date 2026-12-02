from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import plaid
from .models import Account, BankRefresh, StatementImport, StatementImportRow, TransactionEntry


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
                patch('ledger.plaid.posted_transactions', side_effect=fetch) as download:
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertRedirects(self.client.post(url), history)
            self.assertRedirects(self.client.post(url), history)
            self.assertEqual(BankRefresh.objects.count(), 1)
            self.assertContains(self.client.get(history), 'Refreshing bank connections')
            download.assert_not_called()
            call_command('refresh_bank_imports')
            self.assertEqual(StatementImport.objects.count(), 2)
            self.assertEqual(set(StatementImport.objects.values_list('account_id', flat=True)), {account.pk for account in accounts})
            self.assertFalse(TransactionEntry.objects.exists())
            latest = BankRefresh.objects.get()
            self.assertIsNotNone(latest.completed_at)
            self.assertEqual((latest.result['checked'], latest.result['queued']), (2, 2))
            self.assertContains(self.client.get(history), 'Match this bank account')
            self.assertContains(self.client.get(history), 'Bank requires attention.')

            self.assertRedirects(self.client.post(url), history)
            call_command('refresh_bank_imports')
            self.assertEqual(StatementImport.objects.count(), 2)

            transactions[banks[0]['id']].append(row(3, today - timedelta(days=1)))
            self.assertRedirects(self.client.post(url), history)
            call_command('refresh_bank_imports')
            self.assertEqual(StatementImport.objects.filter(account=accounts[0]).count(), 2)
            self.assertEqual(StatementImport.objects.filter(account=accounts[1]).count(), 1)
            self.assertEqual(StatementImportRow.objects.count(), 3)
