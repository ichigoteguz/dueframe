import hashlib
import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .agent_mcp import MODERN_VERSION
from .models import Account, AccountKind, AgentChange, AgentGrant, MonthlyBudget, SpendingCategory, StatementImport, TransactionEntry


@override_settings(SECURE_SSL_REDIRECT=False)
class AgentAccessTests(TestCase):
    token = 'df_synthetic_test_token_abc'

    def setUp(self):
        self.owner = get_user_model().objects.create_user('synthetic-owner')
        today = timezone.localdate()
        self.today = today.isoformat()
        self.bank = Account.objects.create(name='Synthetic authorized checking', kind=AccountKind.CHECKING,
                                           balance_cents=20000, balance_as_of=today)
        self.other = Account.objects.create(name='Synthetic private checking', kind=AccountKind.CHECKING,
                                            balance_cents=99900, balance_as_of=today)
        self.category = SpendingCategory.objects.create(name='Synthetic category')
        self.grant = AgentGrant.objects.create(name='Synthetic local agent',
            token_digest=hashlib.sha256(self.token.encode()).hexdigest(),
            datasets=['transactions', 'balances', 'budgets', 'forecast'],
            write_modes={'create_transaction': 'review', 'set_category': 'direct',
                         'set_budget': 'direct', 'stage_import': 'review'})
        self.grant.accounts.add(self.bank)
        self.endpoint = reverse('agent_mcp')

    def rpc(self, method, params=None, *, token=None, host=None, modern=False):
        params = dict(params or {})
        headers = {'HTTP_AUTHORIZATION': f'Bearer {token or self.token}'}
        if host:
            headers['HTTP_HOST'] = host
        if modern:
            headers['HTTP_MCP_PROTOCOL_VERSION'] = MODERN_VERSION
            headers['HTTP_MCP_METHOD'] = method
            params['_meta'] = {'io.modelcontextprotocol/protocolVersion': MODERN_VERSION,
                               'io.modelcontextprotocol/clientInfo': {'name': 'Test agent', 'version': '1'},
                               'io.modelcontextprotocol/clientCapabilities': {}}
            if method == 'tools/call':
                headers['HTTP_MCP_NAME'] = params['name']
        return self.client.post(self.endpoint, json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}),
                                content_type='application/json', secure=True, **headers)

    def tool(self, name, arguments):
        return self.rpc('tools/call', {'name': name, 'arguments': arguments}).json()['result']

    def transaction_args(self, account=None):
        return {'request_id': 'add-row', 'account_id': (account or self.bank).pk, 'posted_on': self.today,
                'description': 'Synthetic expense', 'kind': 'expense', 'amount_cents': 2000}

    def test_local_discovery_and_privacy(self):
        unauthenticated = Client(enforce_csrf_checks=True)
        self.assertEqual(unauthenticated.post(self.endpoint, '{}', content_type='application/json').status_code, 401)
        discovery = self.rpc('server/discover', modern=True)
        self.assertEqual(discovery.json()['result']['supportedVersions'], [MODERN_VERSION])
        init = self.rpc('initialize', {'protocolVersion': '2025-11-25'})
        self.assertEqual(init.json()['result']['protocolVersion'], '2025-11-25')
        data = self.tool('list_accounts', {})['structuredContent']['records']
        self.assertEqual([record['id'] for record in data], [self.bank.pk])
        report = self.tool('analyze', {'analysis': 'forecast', 'account_id': self.bank.pk})['structuredContent']
        self.assertEqual(report['starting_cents'], 20000)
        self.assertTrue(self.tool('analyze', {'analysis': 'forecast', 'account_id': self.other.pk})['isError'])
        self.assertTrue(self.tool('create_transaction', self.transaction_args(self.other))['isError'])
        self.assertFalse(AgentChange.objects.exists())

    def test_future_accounts_follow_the_current_opt_in_and_existing_permissions(self):
        before_opt_in = Account.objects.create(name='Synthetic account created while disabled')
        self.client.force_login(self.owner)
        edit = reverse('agent_edit', args=[self.grant.pk])
        self.assertFalse(self.client.get(edit).context['form']['include_future_accounts'].value())
        self.assertEqual([row['id'] for row in self.tool('list_accounts', {})['structuredContent']['records']],
                         [self.bank.pk])

        fields = {'name': self.grant.name, 'accounts': [self.bank.pk], 'datasets': ['transactions'],
                  'create_transaction': 'review'}
        enabled_fields = {**fields, 'include_future_accounts': 'on'}
        self.assertRedirects(self.client.post(edit, enabled_fields), reverse('agents'))
        self.assertTrue(self.client.get(edit).context['form']['include_future_accounts'].value())
        self.assertRedirects(self.client.post(reverse('account_new'),
                                             {'name': 'Synthetic newly authorized', 'kind': AccountKind.CHECKING,
                                              'active': 'on'}), reverse('accounts'))
        new = Account.objects.get(name='Synthetic newly authorized')

        self.assertRedirects(self.client.post(edit, enabled_fields), reverse('agents'))
        listed = self.tool('list_accounts', {})['structuredContent']['records']
        self.assertEqual([row['id'] for row in listed], [self.bank.pk, new.pk])
        self.assertNotIn('balance_cents', listed[1])
        self.assertTrue(self.tool('create_transaction', self.transaction_args(before_opt_in))['isError'])
        read_args = {'account_id': new.pk, 'start_on': self.today, 'end_on': self.today}
        self.assertTrue(self.tool('get_records', {**read_args, 'dataset': 'balances'})['isError'])
        self.assertEqual(self.tool('get_records', {**read_args, 'dataset': 'transactions'})['structuredContent'],
                         {'records': [], 'next_after_id': None})
        row = {'description': 'Synthetic imported expense', 'posted_on': self.today,
               'kind': 'expense', 'amount_cents': 1800}
        blocked = self.rpc('tools/call', {'name': 'stage_import', 'arguments': {
            'request_id': 'disabled-write', 'account_id': new.pk, 'source': 'Synthetic', 'records': [row],
        }}).json()
        self.assertEqual(blocked['error']['message'], 'This tool is unavailable for this agent.')
        self.assertEqual(self.tool('create_transaction', self.transaction_args(new))['structuredContent']['state'],
                         'pending')
        self.assertFalse(TransactionEntry.objects.filter(account=new).exists())

        self.assertRedirects(self.client.post(edit, fields), reverse('agents'))
        while_disabled = Account.objects.create(name='Synthetic account created after turning off')
        self.assertEqual([row['id'] for row in self.tool('list_accounts', {})['structuredContent']['records']],
                         [self.bank.pk])
        change = AgentChange.objects.get()
        review = reverse('agent_change', args=[change.pk])
        self.assertRedirects(self.client.post(review, {'decision': 'approve'}), review)
        change.refresh_from_db()
        self.assertEqual(change.state, AgentChange.State.CONFLICT)

        self.assertRedirects(self.client.post(edit, enabled_fields), reverse('agents'))
        newest = Account.objects.create(name='Synthetic account created after turning back on')
        self.assertEqual([row['id'] for row in self.tool('list_accounts', {})['structuredContent']['records']],
                         [self.bank.pk, newest.pk])
        self.assertTrue(self.tool('create_transaction', self.transaction_args(while_disabled))['isError'])

    def test_new_grant_can_include_future_accounts_without_selecting_existing_accounts(self):
        self.client.force_login(self.owner)
        create = reverse('agent_new')
        self.assertFalse(self.client.get(create).context['form']['include_future_accounts'].value())
        response = self.client.post(create, {'name': 'Future-only agent', 'include_future_accounts': 'on'})
        self.assertContains(response, 'Bearer token')
        new = Account.objects.create(name='Synthetic newly added account')
        deleted = Account.objects.create(name='Synthetic deleted account', active=False, deleted_at=timezone.now())
        result = self.rpc('tools/call', {'name': 'list_accounts'}, token=response.context['token']).json()['result']
        self.assertEqual([row['id'] for row in result['structuredContent']['records']], [new.pk])
        Account.objects.filter(pk=deleted.pk).update(deleted_at=None, active=True)
        result = self.rpc('tools/call', {'name': 'list_accounts'}, token=response.context['token']).json()['result']
        self.assertEqual([row['id'] for row in result['structuredContent']['records']], [new.pk, deleted.pk])

    def test_owner_review_direct_edits_idempotency_and_stale_detection(self):
        args = self.transaction_args()
        self.assertEqual(self.tool('create_transaction', args)['structuredContent']['state'], 'pending')
        self.assertEqual(self.tool('create_transaction', args)['structuredContent']['state'], 'pending')
        self.assertFalse(TransactionEntry.objects.exists())
        self.assertTrue(self.tool('create_transaction', {**args, 'amount_cents': 1})['isError'])
        proposal = AgentChange.objects.get()
        self.client.force_login(self.owner)
        review = reverse('agent_change', args=[proposal.pk])
        self.assertContains(self.client.get(review), 'Approve change')
        self.assertRedirects(self.client.post(review, {'decision': 'approve'}), review)
        proposal.refresh_from_db()
        self.assertEqual(proposal.reviewer_id, self.owner.pk)
        first = TransactionEntry.objects.get()
        query = {'dataset': 'transactions', 'account_id': self.bank.pk, 'start_on': self.today, 'end_on': self.today}
        row = self.tool('get_records', query)['structuredContent']['records'][0]
        edit = {'request_id': 'set-category', 'transaction_id': first.pk, 'category_id': self.category.pk,
                'expected_revision': row['revision']}
        self.assertEqual(self.tool('set_category', edit)['structuredContent']['state'], 'applied')
        self.assertEqual(self.tool('set_category', edit)['structuredContent']['state'], 'applied')
        result = self.tool('set_category', {**edit, 'request_id': 'new-edit', 'category_id': None})['structuredContent']
        self.assertEqual(result['state'], 'conflict')
        self.assertIn('record changed', result['message'])
        self.assertEqual(TransactionEntry.objects.get().category_id, self.category.pk)
        month = timezone.localdate().replace(day=1).isoformat()
        budget = self.tool('set_budget', {'request_id': 'budget', 'category_id': self.category.pk,
                                          'month_on': month, 'limit_cents': 10000, 'expected_revision': 'new'})
        self.assertEqual(budget['structuredContent']['state'], 'applied')
        self.assertEqual(MonthlyBudget.objects.get().limit_cents, 10000)
        self.assertContains(self.client.get(reverse('agents')), 'Changes &amp; review')

        self.grant.accounts.remove(self.bank)
        previous = self.tool('get_change', {'request_id': 'set-category'})['structuredContent']
        self.assertIsNone(previous['result'])
        self.assertRedirects(self.client.post(reverse('agent_revoke', args=[self.grant.pk])), reverse('agents'))
        self.assertEqual(self.rpc('tools/list').status_code, 401)

    def test_bridge_reuses_import_review_and_stable_source_identity(self):
        row = {key: value for key, value in self.transaction_args().items() if key not in ('account_id', 'request_id')}
        args = {'request_id': 'source-batch', 'account_id': self.bank.pk, 'source': 'Synthetic connector',
                'records': [{**row, 'external_id': 'external-row-1'}]}
        first = self.tool('stage_import', args)['structuredContent']
        self.assertFalse(TransactionEntry.objects.exists())
        self.assertEqual(self.tool('stage_import', args)['structuredContent'], first)
        batch = StatementImport.objects.get()
        item = batch.rows.get()
        self.client.force_login(self.owner)
        url = reverse('statement_import_review', args=[batch.pk])
        self.assertRedirects(self.client.post(url, {'reviewed': 'yes', f'action-{item.pk}': 'add'}), url)

        self.tool('stage_import', {**args, 'request_id': 'second-batch',
                                  'records': [{**args['records'][0], 'description': 'Corrected merchant label'}]})
        second_batch = StatementImport.objects.exclude(pk=batch.pk).get()
        second_url = reverse('statement_import_review', args=[second_batch.pk])
        self.assertContains(self.client.get(second_url), 'Source ID already recorded')
        second = second_batch.rows.get()
        self.assertContains(self.client.post(second_url, {'reviewed': 'yes', f'action-{second.pk}': 'distinct'}),
                            'cannot be added again')
        entry = TransactionEntry.objects.get()
        self.assertRedirects(self.client.post(second_url, {'reviewed': 'yes', f'action-{second.pk}': f'link:{entry.pk}'}),
                             second_url)
        self.assertEqual(TransactionEntry.objects.count(), 1)

    def test_owner_approval_rechecks_revision_and_preserves_the_latest_edit(self):
        item = TransactionEntry.objects.create(account=self.bank, posted_on=timezone.localdate(), kind='expense',
                                               description='Synthetic purchase', amount_cents=2000)
        self.grant.write_modes['set_category'] = 'review'
        self.grant.save(update_fields=['write_modes'])
        records = self.tool('get_records', {'dataset': 'transactions', 'account_id': self.bank.pk,
                                            'start_on': self.today, 'end_on': self.today})['structuredContent']
        result = self.tool('set_category', {'request_id': 'review-stale', 'transaction_id': item.pk,
                                            'category_id': self.category.pk,
                                            'expected_revision': records['records'][0]['revision']})
        self.assertEqual(result['structuredContent']['state'], 'pending')
        item.amount_cents = 3000
        item.save(update_fields=['amount_cents'])
        self.client.force_login(self.owner)
        change = AgentChange.objects.get()
        path = reverse('agent_change', args=[change.pk])
        self.assertRedirects(self.client.post(path, {'decision': 'approve'}), path)
        change.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual((change.state, change.reviewer_id, item.amount_cents, item.category_id),
                         ('conflict', self.owner.pk, 3000, None))

    def test_local_grant_form_issues_token_and_does_not_export_it(self):
        self.client.force_login(self.owner)
        form = self.client.get(reverse('agent_new'))
        self.assertContains(form, 'Review before applying')
        created = self.client.post(reverse('agent_new'), {'name': 'Second local agent', 'accounts': [self.bank.pk],
                                                          'datasets': ['balances'], 'create_transaction': 'review'})
        self.assertContains(created, 'Bearer token')
        agent = AgentGrant.objects.get(name='Second local agent')
        self.assertEqual(agent.write_modes, {'create_transaction': 'review'})
        self.assertIsNone(agent.future_account_cutoff_id)
        token = created.context['token']
        self.assertNotEqual(token, agent.token_digest)
        data = self.client.get(reverse('export_data', args=['json']))
        self.assertNotContains(data, token)
        self.assertNotContains(data, agent.token_digest)

    @override_settings(AGENT_PUBLIC_ORIGIN='https://agents.example.test', AGENT_OAUTH_ISSUER='https://identity.example.test',
                       ALLOWED_HOSTS=['testserver', 'agents.example.test'])
    def test_hosted_oauth_is_bound_to_agent_host_audience_and_grant(self):
        host = 'agents.example.test'
        self.assertEqual(self.client.get('/data/', secure=True, HTTP_HOST=host).status_code, 404)
        metadata = self.client.get(reverse('agent_resource_metadata'), secure=True, HTTP_HOST=host)
        self.assertEqual(metadata.json()['resource'], 'https://agents.example.test/agent/mcp')
        self.assertEqual(self.rpc('tools/list', host=host).status_code, 401)  # A local key is never accepted on the hosted origin.
        grant = AgentGrant.objects.create(name='Synthetic hosted agent', oauth_client='client', oauth_subject='owner',
                                          datasets=['balances'])
        grant.accounts.add(self.bank)
        claims = {'active': True, 'client_id': 'client', 'sub': 'owner', 'scope': 'dueframe.agent',
                  'exp': int((timezone.now() + timedelta(hours=1)).timestamp()), 'aud': metadata.json()['resource']}
        oauth_token = 'synthetic.oauth.access.token'
        with patch('ledger.agent_mcp.introspect', return_value=claims):
            result = self.rpc('tools/call', {'name': 'list_accounts'}, host=host, modern=True, token=oauth_token)
            self.assertEqual(result.json()['result']['structuredContent']['records'][0]['id'], self.bank.pk)
            self.assertEqual(self.rpc('tools/list', token=oauth_token).status_code, 401)
            claims['aud'] = 'https://a-different-service.example.test'
            self.assertEqual(self.rpc('tools/list', host=host, token=oauth_token).status_code, 401)
            claims['aud'] = metadata.json()['resource']
            grant.revoked_at = timezone.now()
            grant.save(update_fields=['revoked_at'])
            self.assertEqual(self.rpc('tools/list', host=host, token=oauth_token).status_code, 401)
