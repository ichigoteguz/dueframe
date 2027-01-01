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
            '/link/token/get': {'link_sessions': [{'results': {'item_add_results': [
                {'public_token': 'public-sandbox-first', 'institution': {'name': 'Synthetic Bank'}},
            ]}}]},
            '/item/public_token/exchange': {'access_token': 'access-sandbox-first'},
            '/item/get': {'item': {'products':['transactions'], 'billed_products':['transactions'], 'available_products':[]}},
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
            self.assertEqual(setup['required_if_supported_products'], ['liabilities'])
            self.assertEqual(setup['hosted_link'], {})
            self.assertContains(self.client.get(self.url), 'Open Plaid sign-in')
            self.assertRedirects(self.client.post(self.url, {'action': 'finish'}), self.url)
            connection, = plaid.connections()
            self.assertEqual((connection.name, connection.access_token), ('Synthetic Bank', 'access-sandbox-first'))
            page = self.client.post(self.url, {'action': 'accounts', 'connection': connection.key})
            self.assertContains(page, 'ending 1234')
            self.assertNotContains(page, connection.access_token)
            form = {'action': 'preview', 'connection': connection.key, 'bank': self.remote['id'],
                    'account': self.checking.pk, 'days': 30}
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
            credential = plaid.connection_file(connection.key).read_bytes()
            provider.reset_mock()
            self.assertContains(self.client.get(self.url), 'Rename connection')
            self.assertRedirects(self.client.post(self.url, {'action': 'rename', 'connection': connection.key,
                                                             'name': '  Household – checking  '}), self.url)
            provider.assert_not_called()
            page = self.client.get(self.url)
            self.assertContains(page, '<h2>Household – checking</h2>', html=True)
            self.assertNotContains(page, connection.access_token)
            self.assertEqual(plaid.connection_file(connection.key).read_bytes(), credential)
            self.assertEqual(plaid.connections(), [plaid.BankConnection(connection.key, 'Household – checking',
                                                                       connection.access_token)])
            self.assertEqual(BankAccountMapping.objects.get().account, self.checking)
            self.assertRedirects(self.client.post(self.url, form), reverse('statement_import_review', args=[batch.pk]))
            self.assertRedirects(self.client.post(self.url, {'action': 'disconnect', 'connection': connection.key,
                                                             'confirm_disconnect': 'yes'}), self.url)
            self.assertEqual(provider.call_args.args, ('/item/remove', {'access_token': 'access-sandbox-first'}))
            self.assertFalse(plaid.connections())
            self.assertFalse(plaid.connection_file(connection.key).with_suffix('.name').exists())
            self.assertEqual(TransactionEntry.objects.count(), 1)

    def test_second_bank_preserves_existing_login_and_routes_each_request_to_the_selected_bank(self):
        self.client.force_login(self.owner)
        legacy_token = 'access-sandbox-original'
        other_token = 'access-sandbox-additional'

        def provider_response(path, data):
            if path == '/link/token/create':
                return {'link_token': 'link-sandbox-additional', 'hosted_link_url': 'https://secure.plaid.com/hl/test',
                        'expiration': (timezone.now() + timedelta(minutes=20)).isoformat()}
            if path == '/link/token/get':
                return {'link_sessions': [{'results': {'item_add_results': [
                    {'public_token': 'public-sandbox-additional', 'institution': {'name': 'Second Test Bank'}},
                ]}}]}
            if path == '/item/public_token/exchange':
                return {'access_token': other_token}
            if path == '/item/get':
                return {'item': {'products':['transactions'], 'billed_products':['transactions'], 'available_products':[]}}
            if path == '/accounts/get':
                mask = '1111' if data['access_token'] == legacy_token else '2222'
                return {'accounts': [{'account_id': f'test-bank-{mask}', 'type': 'depository', 'subtype': 'checking',
                                      'name': 'Checking', 'mask': mask, 'balances': {'iso_currency_code': 'USD'}}]}
            if path == '/item/remove':
                return {'removed': True}
            self.fail('Unexpected provider call')

        with TemporaryDirectory() as directory, self.settings(DATA_DIR=Path(directory)), \
                patch('ledger.plaid.call', side_effect=provider_response) as provider:
            plaid.connection_file('legacy').write_text(legacy_token, encoding='ascii')
            self.assertContains(self.client.get(self.url), 'Add another bank')
            self.assertRedirects(self.client.post(self.url, {'action': 'start', 'confirm_trial': 'yes'}), self.url)
            self.assertRedirects(self.client.post(self.url, {'action': 'finish'}), self.url)
            original, added = plaid.connections()
            self.assertEqual((original.key, original.access_token), ('legacy', legacy_token))
            self.assertEqual((added.name, added.access_token), ('Second Test Bank', other_token))
            self.assertEqual(plaid.finish_link('link-sandbox-additional').key, added.key)
            self.assertEqual(sum(args[0] == '/item/public_token/exchange' for args, _ in provider.call_args_list), 1)
            page = self.client.post(self.url, {'action': 'accounts', 'connection': added.key})
            self.assertContains(page, 'ending 2222')
            self.assertNotContains(page, 'ending 1111')
            self.assertContains(page, 'Previously connected bank')
            self.assertEqual(provider.call_args.args, ('/accounts/get', {'access_token': other_token}))
            page = self.client.post(self.url, {'action': 'preview', 'connection': 'legacy', 'bank': 'test-bank-2222',
                                              'account': self.checking.pk, 'days': 30})
            self.assertContains(page, 'Select a valid choice')
            self.assertFalse(StatementImport.objects.exists())
            provider.reset_mock()
            self.assertRedirects(self.client.post(self.url, {'action': 'rename', 'connection': original.key,
                                                             'name': 'Original checking'}), self.url)
            provider.assert_not_called()
            self.assertEqual(plaid.connection_file('legacy').read_text(encoding='ascii'), legacy_token)
            renamed, other = plaid.connections()
            self.assertEqual(renamed, plaid.BankConnection('legacy', 'Original checking', legacy_token))
            self.assertEqual(other, added)
            page = self.client.post(self.url, {'action': 'accounts', 'connection': renamed.key})
            self.assertContains(page, 'ending 1111')
            self.assertEqual(provider.call_args.args, ('/accounts/get', {'access_token': legacy_token}))
            self.assertRedirects(self.client.post(self.url, {'action': 'disconnect', 'connection': added.key,
                                                             'confirm_disconnect': 'yes'}), self.url)
            self.assertEqual(provider.call_args.args, ('/item/remove', {'access_token': other_token}))
            self.assertEqual(plaid.connections(), [renamed])

    def test_invalid_rename_keeps_the_saved_connection(self):
        self.client.force_login(self.owner)
        token = 'access-sandbox-original'
        with TemporaryDirectory() as directory, self.settings(DATA_DIR=Path(directory)), \
                patch('ledger.plaid.call') as provider:
            plaid.connection_file('legacy').write_text(token, encoding='ascii')
            form = {'action': 'rename', 'connection': 'legacy'}
            for name, error in [('   ', 'This field is required.'), ('X' * 161, 'at most 160 characters')]:
                with self.subTest(name=name):
                    page = self.client.post(self.url, {**form, 'name': name})
                    self.assertContains(page, error)
                    self.assertContains(page, '<details data-workspace-details="bank-legacy-rename" open>')
            self.assertContains(self.client.post(self.url, {**form, 'name': 'Other', 'connection': '0' * 64}),
                                'Choose a saved bank connection.')
            with patch('ledger.plaid.os.replace', side_effect=OSError):
                self.assertContains(self.client.post(self.url, {**form, 'name': 'Other'}),
                                    'Dueframe could not save the connection name.')
            self.assertEqual(plaid.connections(), [plaid.BankConnection('legacy', 'Previously connected bank', token)])
            self.assertEqual(list(Path(directory).iterdir()), [plaid.connection_file('legacy')])
            provider.assert_not_called()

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
