from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import plaid
from .models import Account, AccountKind, BankAccountMapping, StatementImport, TransactionEntry, TransactionKind
from .statement_imports import commit_statement


@override_settings(SECURE_SSL_REDIRECT=False, DEBUG=True, PLAID_MODE='sandbox',
                   PLAID_CLIENT_ID='synthetic-client', PLAID_SECRET_FILE='synthetic.secret')
class PlaidPilotTests(TestCase):
    def setUp(self):
        self.url = reverse('bank_connection')
        self.owner = get_user_model().objects.create_user('synthetic-owner')
        self.checking = Account.objects.create(name='Local checking', kind=AccountKind.CHECKING)
        self.remote = {'id': 'test-checking-id', 'kind': AccountKind.CHECKING, 'name': 'Test checking', 'mask': '1234'}

    def test_owner_can_link_preview_review_and_disconnect(self):
        self.assertRedirects(self.client.get(self.url), f'{reverse("login")}?next={self.url}')
        self.client.force_login(self.owner)
        today = timezone.localdate().isoformat()
        transaction_row = {'account_id': self.remote['id'], 'amount': Decimal('25.30'), 'name': 'Test grocer',
                           'pending': False, 'iso_currency_code': 'USD', 'date': today, 'transaction_id': 'posted-test-id'}
        responses = {
            '/link/token/create': {'link_token': 'link-sandbox-first', 'hosted_link_url': 'https://secure.plaid.com/hl/test',
                                   'expiration': (timezone.now() + timedelta(minutes=20)).isoformat()},
            '/link/token/get': {'link_sessions': [{'results': {'item_add_results': [{'public_token': 'public-sandbox-first'}]}}]},
            '/item/public_token/exchange': {'access_token': 'access-sandbox-first'},
            '/accounts/get': {'accounts': [{'account_id': self.remote['id'], 'type': 'depository', 'subtype': 'checking',
                                           'name': self.remote['name'], 'mask': '1234', 'balances': {'iso_currency_code': 'USD'}}]},
            '/transactions/get': {'transactions': [transaction_row, {**transaction_row, 'pending': True}], 'total_transactions': 2},
            '/item/remove': {'removed': True},
        }
        with TemporaryDirectory() as directory, self.settings(DATA_DIR=Path(directory)), \
                patch('ledger.plaid.call', side_effect=lambda path, data: responses[path]) as provider:
            self.assertContains(self.client.get(self.url), 'Start bank sign-in')
            provider.assert_not_called()
            self.assertContains(self.client.post(self.url, {'action': 'start'}), 'Confirm the requested action')
            provider.assert_not_called()
            self.assertRedirects(self.client.post(self.url, {'action': 'start', 'confirm_trial': 'yes'}), self.url)
            setup = provider.call_args.args[1]
            self.assertEqual(setup['products'], ['transactions'])
            self.assertEqual(setup['hosted_link'], {})
            self.assertContains(self.client.get(self.url), 'Open Plaid sign-in')
            self.assertRedirects(self.client.post(self.url, {'action': 'finish'}), self.url)
            self.assertEqual(plaid.connection_file().read_text(), 'access-sandbox-first')
            self.assertContains(self.client.post(self.url, {'action': 'accounts'}), 'ending 1234')
            form = {'action': 'preview', 'bank': self.remote['id'], 'account': self.checking.pk, 'days': 30}
            response = self.client.post(self.url, form)
            batch = StatementImport.objects.get()
            self.assertRedirects(response, reverse('statement_import_review', args=[batch.pk]))
            self.assertEqual(batch.origin, StatementImport.Origin.BANK)
            self.assertFalse(TransactionEntry.objects.exists())
            row = batch.rows.get()
            self.assertEqual((row.amount_cents, row.kind), (2530, TransactionKind.EXPENSE))
            self.assertEqual(BankAccountMapping.objects.count(), 1)
            self.assertRedirects(self.client.post(self.url, form), reverse('statement_import_review', args=[batch.pk]))
            commit_statement(batch.pk, {row.pk: ('add', row.kind)}, False)
            self.assertEqual(TransactionEntry.objects.count(), 1)
            self.assertRedirects(self.client.post(self.url, {'action': 'disconnect', 'confirm_disconnect': 'yes'}), self.url)
            self.assertEqual(provider.call_args.args, ('/item/remove', {'access_token': 'access-sandbox-first'}))
            self.assertFalse(plaid.connection_file().exists())
            self.assertEqual(TransactionEntry.objects.count(), 1)

    def test_overlaps_stay_in_review_and_account_cannot_be_remapped(self):
        today = timezone.localdate()
        manual = TransactionEntry.objects.create(account=self.checking, posted_on=today, amount_cents=500, kind='expense',
                                                 description='Existing grocery charge')
        row = {'external_id': 'first', 'posted_on': today.isoformat(), 'description': 'Provider grocery charge',
               'amount_cents': 500, 'kind': 'expense'}
        batch = plaid.stage_preview(self.remote, self.checking, [row])
        with self.assertRaisesMessage(plaid.ValidationError, 'Choose an action'):
            commit_statement(batch.pk, {batch.rows.get().pk: ('add', 'expense')}, False)
        commit_statement(batch.pk, {batch.rows.get().pk: (f'link:{manual.pk}', 'expense')}, False)
        changed = {**row, 'amount_cents': 600}
        newer = plaid.stage_preview(self.remote, self.checking, [changed])
        with self.assertRaisesMessage(plaid.ValidationError, 'Skip a changed source record'):
            commit_statement(newer.pk, {newer.rows.get().pk: (f'link:{manual.pk}', 'expense')}, False)
        other = Account.objects.create(name='Different checking', kind=AccountKind.CHECKING)
        with self.assertRaisesMessage(plaid.PlaidError, 'already mapped'):
            plaid.stage_preview(self.remote, other, [row])
        self.assertEqual(TransactionEntry.objects.count(), 1)

    @override_settings(DEBUG=False)
    def test_sandbox_is_disabled_on_the_live_installation(self):
        self.client.force_login(self.owner)
        with patch('ledger.plaid.call') as provider:
            response = self.client.post(self.url, {'action': 'start', 'confirm_trial': 'yes'})
            self.assertContains(response, 'Set up free bank access')
            provider.assert_not_called()
