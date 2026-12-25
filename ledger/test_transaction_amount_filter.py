from datetime import date
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Account, AccountKind, TransactionEntry


@override_settings(SECURE_SSL_REDIRECT=False)
class TransactionAmountFilterTests(TestCase):
    def setUp(self):
        self.account = Account.objects.create(name='Synthetic bank', kind=AccountKind.CHECKING)
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.url = reverse('transactions', query={'month': '2026-01'})
        self.a = self.entry(1234)
        self.b = self.entry(1235)
        self.c = self.entry(1234, 'earned')
        self.d = self.entry(1234, on=date(2026, 2, 1))

    def entry(self, cents, kind='expense', on=date(2026, 1, 1)):
        return TransactionEntry.objects.create(account=self.account, posted_on=on,
                                               description='Synthetic ' + kind, amount_cents=cents, kind=kind)

    def get(self, **params):
        return self.client.get(reverse('transactions'), {'month': '2026-01', **params})

    def test_exact_and_range_match_unsigned_integer_cents(self):
        self.assertEqual(list(self.get(amount='12.34').context['page']), [self.c, self.a])
        self.assertEqual(list(self.get(min_amount='12.35').context['page']), [self.b])
        self.assertEqual(list(self.get(max_amount='12.34').context['page']), [self.c, self.a])
        self.assertEqual(list(self.get(min_amount='12.34', max_amount='12.35').context['page']), [self.c, self.b, self.a])
        self.assertEqual(list(self.get(amount='12.34', kind='expense').context['page']), [self.a])
        self.assertEqual(list(self.get(amount='12.34', min_amount='0', max_amount='12.34').context['page']), [self.c, self.a])
        self.assertEqual(list(self.get(amount='').context['page']), [self.c, self.b, self.a])
        self.assertEqual(list(self.get(max_amount='0').context['page']), [])

    def test_invalid_filters_report_errors_and_do_not_broaden_results(self):
        for params in [{'amount': '-12'}, {'amount': '12.341'}, {'amount': 'abc'}, {'amount': 'NaN'},
                       {'amount': 'Infinity'}, {'amount': '999999999999999999999'},
                       {'min_amount': '14', 'max_amount': '12'}, {'amount': '5', 'min_amount': '10'}]:
            with self.subTest(params=params):
                response = self.get(**params)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['amount_filter'].errors)
                self.assertEqual(list(response.context['page']), [])
                self.assertContains(response, 'Correct the amount filters')

    def test_pagination_month_links_and_clear_filters(self):
        for _ in range(35):
            self.entry(1234)
        response = self.get(amount='12.34', kind=['expense', 'earned'], page=2)
        self.assertEqual(response.context['page'].paginator.count, 37)
        self.assertEqual(list(response.context['page']), [self.c, self.a])
        self.assertEqual(parse_qs(response.context['month_query'].lstrip('&')),
                         {'kind': ['expense', 'earned'], 'amount': ['12.34']})
        self.assertContains(response, 'month=2026-02&amp;kind=expense&amp;kind=earned&amp;amount=12.34')
        self.assertContains(response, 'month=2026-01&amp;kind=expense&amp;kind=earned&amp;amount=12.34&amp;page=1')
        self.assertContains(response, 'href="?month=2026-01&amp;amount=12.34">Clear types')
        self.assertContains(response, 'href="?month=2026-01&amp;kind=expense&amp;kind=earned">Clear amounts')

    def test_edit_returns_to_filtered_list(self):
        response = self.get(amount='12.34', kind='expense')
        target = response.wsgi_request.get_full_path()
        edit = reverse('transaction_edit', args=[self.a.pk], query={'next': target})
        self.assertContains(response, 'href="' + edit + '"')
        form = self.client.get(edit)
        self.assertEqual(form.context['back_href'], target)
        result = self.client.post(edit, {'posted_on': '2026-01-01', 'account': self.account.pk,
                                        'description': 'Synthetic edited', 'amount': '12.34', 'kind': 'expense'})
        self.assertRedirects(result, target)
        self.assertEqual(self.get(amount='12.34', kind='expense').context['page'][0].description,
                         'Synthetic edited')
