from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Account, BalanceSnapshot, Definition, Institution, Obligation, Route


@override_settings(SECURE_SSL_REDIRECT=False)
class InlineAccountTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('synthetic-owner')
        self.client.force_login(self.owner)

    def add_account(self, **fields):
        data = {'name': 'Synthetic destination', 'kind': 'biller', 'active': 'on', **fields}
        return self.client.post(reverse('account_new'), {f'new-account-{k}': v for k, v in data.items()},
                                HTTP_ACCEPT='application/json')

    def test_forms_offer_separate_account_creation_without_leaving(self):
        for route in ('definition_new', 'obligation_new'):
            page = self.client.get(reverse(route))
            self.assertContains(page, 'data-inline-account-dialog')
            self.assertContains(page, 'data-add-account="id_account"')
            self.assertContains(page, 'data-add-account="id_funding"')
            self.assertContains(page, 'name="new-account-name"')
            self.assertContains(page, 'name="new-account-new_institution"')
            self.assertContains(page, 'name="new-account-kind"')
        self.assertEqual(Account.objects.count(), 0)

    def test_create_destination_and_funding_then_save_recurring(self):
        response = self.add_account(new_institution='Synthetic institution')
        self.assertEqual(response.status_code, 201)
        account_id = response.json()['value']
        self.assertEqual(response.json()['label'], 'Synthetic destination')
        self.assertTrue(Institution.objects.filter(name='Synthetic institution').exists())
        response = self.add_account(name='Synthetic funding', kind='checking', balance='10.00',
                                    balance_as_of=timezone.localdate().isoformat())
        self.assertEqual(response.status_code, 201)
        funding_id = response.json()['value']
        self.assertTrue(BalanceSnapshot.objects.filter(account_id=funding_id, balance_cents=1000).exists())
        self.assertEqual(Definition.objects.count(), 0)
        response = self.client.post(reverse('definition_new'), {
            'name': 'Synthetic monthly bill', 'account': account_id, 'funding': funding_id,
            'route': Route.CASH, 'frequency': 'monthly', 'expected': '5.00', 'active': 'on',
            'effective_month': timezone.localdate().strftime('%Y-%m'),
            'due_day': 15, 'due_offset': 0,
        })
        self.assertRedirects(response, reverse('definitions'))
        rule = Definition.objects.get(name='Synthetic monthly bill').rules.first()
        self.assertEqual((str(rule.account_id), str(rule.funding_id)), (account_id, funding_id))

    def test_create_full_account_then_save_one_time(self):
        response = self.add_account(kind='new', new_kind_name='Synthetic custom kind',
                                    new_kind_base='biller')
        self.assertEqual(response.status_code, 201)
        account_id = response.json()['value']
        self.assertEqual(Account.objects.get(pk=account_id).custom_kind.name, 'Synthetic custom kind')
        self.assertTrue(any(label == 'Synthetic custom kind' for _, label in response.json()['kinds']))
        response = self.client.post(reverse('obligation_new'), {
            'label': 'Synthetic one-time bill', 'account': account_id, 'route': Route.UNKNOWN,
            'billing_month': timezone.localdate().strftime('%Y-%m'), 'expected': '2.50',
        })
        self.assertEqual(response.status_code, 302)
        item = Obligation.objects.get(label='Synthetic one-time bill')
        self.assertEqual(item.account_id, int(account_id))
        self.assertEqual(item.expected_cents, 250)

    def test_validation_preserves_existing_records_and_returns_errors(self):
        response = self.add_account(name='', kind='checking', balance='10.00')
        self.assertEqual(response.status_code, 400)
        self.assertIn('name', response.json()['errors'])
        self.assertEqual(Account.objects.count(), 0)

    def test_inline_creation_requires_login_and_csrf(self):
        self.client.logout()
        self.assertEqual(self.add_account().status_code, 302)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        response = csrf_client.post(reverse('account_new'), {'new-account-name': 'Unauthorized'},
                                    HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Account.objects.count(), 0)
