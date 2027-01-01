from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import plaid
from .bank_dues import parse_card_statements, save_bank_statement
from .bank_refresh import refresh_connections
from .models import Account, AccountKind, BANK_STATEMENT_SOURCE, CardStatement, Definition, Obligation, Promotion, Route, Rule
from .services import month_of, position


@override_settings(SECURE_SSL_REDIRECT=False, PLAID_MODE='trial', PLAID_CLIENT_ID='synthetic', PLAID_SECRET_FILE='synthetic.secret')
class BankStatementTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.due = self.today + timedelta(days=5)
        self.closed = self.today - timedelta(days=10)
        self.card = Account.objects.create(name='Synthetic card', kind=AccountKind.CREDIT, balance_cents=100000, balance_as_of=self.today)
        self.definition = Definition.objects.create(name='Synthetic card bill')
        Rule.objects.create(definition=self.definition, account=self.card, effective_month=month_of(self.today),
                            dates={'due': {'day': self.due.day, 'offset': 0}}, route=Route.SETTLEMENT)
        self.item = Obligation.objects.create(account=self.card, definition=self.definition, label='Synthetic bill',
            billing_month=month_of(self.due), due_on=self.due, expected_history_count=2, expected_cents=42000)
        self.bank = {'id': 'synthetic-card', 'name': 'Synthetic card', 'mask': '0001', 'kind': AccountKind.CREDIT}
        plaid.save_account_match(self.bank, self.card)
        self.connection = plaid.BankConnection('a', 'Synthetic bank', 'access-production-synthetic')

    def response(self, **kwargs):
        return {'accounts': [{'account_id': self.bank['id'], 'balances': {'iso_currency_code':'USD'}}],
                'liabilities': {'credit': [{'account_id': self.bank['id'], 'last_statement_issue_date': str(self.closed),
                    'next_payment_due_date': str(self.due), 'last_statement_balance': Decimal('675.50'),
                    'minimum_payment_amount': Decimal('36.25'), **kwargs}]}}

    def facts(self, **kwargs):
        return parse_card_statements(self.response(**kwargs), [self.bank['id']], self.today)[self.bank['id']]

    def test_no_product_activation_and_safe_parse(self):
        with patch('ledger.plaid.call', return_value={'item': {'billed_products': ['transactions'], 'products': ['transactions'], 'available_products':['liabilities']}}) as call:
            self.assertIsNone(plaid.existing_card_statements(self.connection,[self.bank['id']]))
            call.assert_called_once_with('/item/get', {'access_token': self.connection.access_token})
        for invalid in ({'last_statement_issue_date': None}, {'next_payment_due_date': str(self.today-timedelta(days=1))},
                        {'minimum_payment_amount': -1}, {'last_statement_balance': 'invalid'}, {'last_statement_balance': None,'minimum_payment_amount': None}):
            self.assertEqual(parse_card_statements(self.response(**invalid), [self.bank['id']], self.today), {})
        self.assertEqual(self.facts()['balance_cents'],67550)
        self.assertEqual(self.facts()['minimum_cents'],3625)

    def test_refresh_imports_current_statement_and_preserves_manual_confirmation(self):
        def provider(path, data):
            if path == '/item/get':
                return {'item': {'billed_products': ['transactions','liabilities']}}
            if path == '/liabilities/get':
                return self.response()
            raise AssertionError(path)
        with patch('ledger.plaid.connections',return_value=[self.connection]), \
             patch('ledger.plaid.bank_accounts',return_value=[self.bank]), \
             patch('ledger.plaid.current_balances',return_value={self.bank['id']:(100000,self.today)}), \
             patch('ledger.plaid.posted_transactions',return_value=[]), patch('ledger.plaid.call',side_effect=provider):
            result=refresh_connections()
            self.assertEqual(result['statements_updated'],1)
            self.assertEqual(refresh_connections()['statements_updated'],0)
        statement=CardStatement.objects.get()
        self.assertEqual((statement.obligation_id,statement.source),(self.item.pk,BANK_STATEMENT_SOURCE))
        self.item.refresh_from_db()
        self.assertEqual((position(self.item,self.today).target,position(self.item,self.today).target_source),(67550,'bank_statement'))
        self.assertEqual(self.item.expected_cents,42000)
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.assertContains(self.client.get(reverse('tracker'),{'month':self.item.billing_month.strftime('%Y-%m')}),'Bank-reported statement balance')
        self.assertContains(self.client.get(reverse('obligation_edit',args=[self.item.pk])),'Minimum payment $36.25')
        self.item.confirmed_cents=53000
        self.item.save(update_fields=['confirmed_cents'])
        self.assertEqual(position(self.item,self.today).target,53000)

    def test_minimum_not_added_to_promotion_or_replaced_by_full_balance(self):
        save_bank_statement(self.card,self.facts(minimum_payment_amount=Decimal('200.00')))
        Promotion.objects.create(account=self.card,definition=self.definition,expires_on=self.due+timedelta(days=90),balance_cents=10000)
        self.item.refresh_from_db()
        state=position(self.item,self.today,{self.item.pk:15000})
        self.assertEqual((state.target,state.target_source),(20000,'promotion'))
        state=position(self.item,self.today,{self.item.pk:29000})
        self.assertEqual(state.target,29000)
        # Minimum only, no reliable linked payoff plan, is not the full statement.
        self.assertEqual(position(self.item,self.today,{}).target_source,'bank_minimum')

    def test_ambiguous_or_manual_data_not_overwritten(self):
        Obligation.objects.create(account=self.card,label='Other bill',billing_month=month_of(self.due),due_on=self.due)
        self.assertTrue(save_bank_statement(self.card,self.facts()))
        statement=CardStatement.objects.get()
        self.assertIsNone(statement.obligation_id)
        statement.source='User verified statement';statement.save(update_fields=['source'])
        self.assertFalse(save_bank_statement(self.card,self.facts(last_statement_balance=Decimal('123.45'))))
        statement.refresh_from_db()
        self.assertEqual(statement.balance_cents,67550)

    def test_owner_reauthorizes_existing_item_then_batches_one_refresh(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from .models import BankRefresh
        self.client.force_login(get_user_model().objects.create_user('statement-access-owner'))
        url=reverse('bank_connection')
        consented=False
        billed=False
        calls=[]
        def provider(path,data):
            nonlocal billed
            calls.append(path)
            if path == '/item/get':
                return {'item': {'billed_products':['transactions', *(['liabilities'] if billed else [])],
                    'available_products': [] if billed else ['liabilities'],
                    'consented_products':['liabilities'] if consented else []}}
            if path == '/link/token/create':
                self.assertEqual(data['access_token'],self.connection.access_token)
                self.assertEqual(data['additional_consented_products'],['liabilities'])
                self.assertNotIn('products',data)
                return {'link_token':'link-production-synthetic', 'hosted_link_url':'https://secure.plaid.com/hl/synthetic',
                    'expiration':(timezone.now()+timedelta(minutes=20)).isoformat()}
            if path == '/liabilities/get':
                self.assertTrue(consented)
                self.assertEqual(data['options']['account_ids'],[self.bank['id']])
                billed=True
                return self.response()
            raise AssertionError(path)
        with TemporaryDirectory() as root, self.settings(DATA_DIR=Path(root)), \
                patch('ledger.plaid.connections',return_value=[self.connection]), \
                patch('ledger.plaid.bank_accounts',return_value=[self.bank]), patch('ledger.plaid.call',side_effect=provider):
            self.assertContains(self.client.get(url),'Check statement availability')
            self.assertNotContains(self.client.get(url),'Enable statement amounts')
            self.assertContains(self.client.post(url,{'action':'start_statement_access','connection':self.connection.key}),'Confirm the requested action')
            self.assertEqual(calls,[])
            self.assertRedirects(self.client.post(url,{'action':'check_statement_coverage','connection':self.connection.key}),url)
            self.assertContains(self.client.get(url),'Enable statement amounts')
            self.assertRedirects(self.client.post(url,{'action':'start_statement_access','connection':self.connection.key,'confirm_trial':'yes'}),url)
            page = self.client.get(url)
            self.assertContains(page,'Enable statement amounts for Synthetic bank')
            from html.parser import HTMLParser
            class AuthorizationLocation(HTMLParser):
                bank = None
                locations = []
                def handle_starttag(self, tag, attrs):
                    attrs = dict(attrs)
                    if tag == 'article':
                        self.bank = attrs.get('data-workspace-anchor')
                    if tag == 'section' and attrs.get('aria-label') == 'Statement authorization':
                        self.locations.append(self.bank)
                def handle_endtag(self, tag):
                    if tag == 'article':
                        self.bank = None
            parser = AuthorizationLocation()
            parser.feed(page.content.decode())
            self.assertEqual(parser.locations, ['bank-' + self.connection.key])
            self.assertNotIn('/liabilities/get',calls)
            self.assertContains(self.client.post(url,{'action':'finish'}),'Plaid has not confirmed statement access')
            self.assertFalse(BankRefresh.objects.exists())
            consented=True
            self.assertRedirects(self.client.post(url,{'action':'finish'}),url)
            self.assertFalse(billed)
            self.assertFalse(BankRefresh.objects.exists())
            self.assertNotIn('/liabilities/get',calls)
            self.assertNotContains(self.client.get(url),'Enable statement amounts')
            self.assertContains(self.client.get(url),'Authorized. Refresh all connections once')
            self.assertRedirects(self.client.post(reverse('bank_refresh')),reverse('import_history'))
            self.assertEqual(BankRefresh.objects.count(),1)
            with patch('ledger.plaid.current_balances',return_value={self.bank['id']:(100000,self.today)}), \
                 patch('ledger.plaid.posted_transactions',return_value=[]):
                self.assertEqual(refresh_connections()['statements_updated'],1)
            self.assertTrue(billed)
            self.assertEqual(calls.count('/liabilities/get'),1)
            self.assertNotIn('/item/public_token/exchange',calls)
            self.assertNotIn('plaid_link',self.client.session)

    def test_initial_unavailable_coverage_preserved_on_account_and_retry_only_when_missing(self):
        from .models import BankStatementAccess, StatementAccessStatus
        self.client.force_login(get_user_model().objects.create_user('coverage-owner'))
        url=reverse('bank_connection')
        unavailable={'products':['transactions'],'billed_products':['transactions'],'available_products':[]}
        row=plaid.record_statement_access(self.connection,unavailable,initial=True)
        self.assertEqual(row.linked_status,StatementAccessStatus.NOT_OFFERED)
        plaid.bind_statement_access(self.connection,[self.bank])
        details=reverse('account_edit',args=[self.card.pk])
        self.assertContains(self.client.get(details),'at the time of linking')
        with patch('ledger.plaid.connections',return_value=[self.connection]), \
             patch('ledger.plaid.call',return_value={'item':unavailable}) as provider:
            self.assertContains(self.client.get(url),'Enable statement amounts')
            self.assertContains(self.client.get(url),'coverage does not change often')
            provider.assert_not_called()
            response=self.client.post(url,{'action':'start_statement_access','connection':self.connection.key,'confirm_trial':'yes'})
            self.assertContains(response,'still does not offer statement amounts')
            self.assertEqual([c.args[0] for c in provider.call_args_list],['/item/get'])
            self.assertEqual(BankStatementAccess.objects.get().linked_status,StatementAccessStatus.NOT_OFFERED)
        # Provider begins offering Liabilities (already initialized). Do not show duplicate consent controls.
        plaid.record_statement_access(self.connection,{'products':['transactions','liabilities'],'billed_products':['transactions','liabilities'],'available_products':[]})
        with patch('ledger.plaid.connections',return_value=[self.connection]):
            self.assertNotContains(self.client.get(url),'Enable statement amounts')
            self.assertContains(self.client.get(details),'coverage has since changed')

    def test_missing_card_data_distinct_from_missing_permission(self):
        self.client.force_login(get_user_model().objects.create_user('coverage-card-owner'))
        with patch('ledger.plaid.connections',return_value=[self.connection]), \
             patch('ledger.plaid.bank_accounts',return_value=[self.bank]), \
             patch('ledger.plaid.current_balances',return_value={self.bank['id']:(100000,self.today)}), \
             patch('ledger.plaid.posted_transactions',return_value=[]), \
             patch('ledger.plaid.call',side_effect=lambda path,data: {'item':{'billed_products':['liabilities']}} if path=='/item/get' else self.response(last_statement_issue_date=None)):
            result=refresh_connections()
            self.assertEqual(result['statements_updated'],0)
            self.assertNotContains(self.client.get(reverse('bank_connection')),'Enable statement amounts')
            self.assertContains(self.client.get(reverse('account_edit',args=[self.card.pk])),'did not return usable current statement details for this specific card')
