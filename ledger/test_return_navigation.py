from datetime import date
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import parse_qs, urljoin, urlsplit

from django.contrib.auth import get_user_model
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .models import (
    Account, AccountKind, DebtKind, DebtPlan, Obligation, Payment, PaymentState, Receivable,
    Route, SpendingCategory, StatementImport, StatementImportRow,
    TransactionEntry, TransactionKind, TransactionType,
)
from .navigation import return_location


class LinkParser(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.links = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        for key in ('href', 'action'):
            if key in attributes:
                self.links.append(attributes[key])


class SafeReturnTargetTests(SimpleTestCase):
    def test_rejects_external_and_ambiguous_targets(self):
        factory = RequestFactory()
        for target in ('https://external.invalid/', '//external.invalid/', '/\\external.invalid/',
                       '/\t/external.invalid/', '/\n/external.invalid/', 'https:external.invalid',
                       'transactions/', ' https://external.invalid/', '/ok\r\nLocation: https://external.invalid'):
            with self.subTest(target=repr(target)):
                request = factory.get('/transactions/1/', {'next': target})
                self.assertEqual(return_location(request, '/transactions/'), '/transactions/')

    def test_accepts_exact_local_nested_url(self):
        factory = RequestFactory()
        origin = '/transactions/?kind=expense&kind=earned&page=2&amount_min=10.00#rows'
        detail = reverse('receivable_detail', args=[1], query={'next': origin})
        request = factory.get('/transactions/1/', {'next': detail})
        self.assertEqual(return_location(request), detail)


@override_settings(SECURE_SSL_REDIRECT=False, NTFY_TOPIC_URL='')
class ReturnNavigationTests(TestCase):
    today = date(2026, 11, 28)

    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('navigation-owner'))
        current_date = patch('django.utils.timezone.localdate', return_value=self.today)
        current_date.start()
        self.addCleanup(current_date.stop)
        self.bank = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        self.card = Account.objects.create(name='Synthetic card', kind=AccountKind.CREDIT)

    def follow_origin_link(self, origin, endpoint, expected_origin=None):
        page = self.client.get(origin)
        self.assertEqual(page.status_code, 200)
        for href in LinkParser(page).links:
            target = urljoin(origin, href)
            parts = urlsplit(target)
            if parts.path == endpoint and parse_qs(parts.query).get('next') == [expected_origin or origin]:
                return target
        self.fail(f'No origin-preserving link from {origin} to {endpoint}')

    def test_nested_receivable_edit_returns_to_transaction_detail_with_its_original_filters(self):
        loan_type = TransactionType.objects.create(name='Outgoing Loan', kind=TransactionKind.EXPENSE)
        entry = TransactionEntry.objects.create(
            account=self.bank, custom_type=loan_type, posted_on=self.today, description='Loan to example',
            amount_cents=10000, kind=TransactionKind.EXPENSE,
        )
        debt = Receivable.objects.create(
            debtor='Example borrower', principal_cents=10000, opened_on=self.today, source_transaction=entry,
        )
        listing = reverse('transactions', query=[('month', '2026-11'), ('kind', 'expense'),
                                                  ('kind', 'earned'), ('amount', '100.00'), ('page', 1)])
        entry_detail = self.follow_origin_link(listing, reverse('transaction_edit', args=[entry.pk]))
        loan_detail = self.follow_origin_link(entry_detail, reverse('receivable_detail', args=[debt.pk]))
        self.assertEqual(self.client.get(loan_detail).context['back_href'], entry_detail)

        edit = self.follow_origin_link(loan_detail, reverse('receivable_edit', args=[debt.pk]))
        invalid = self.client.post(edit, {'debtor': 'Example borrower', 'opened_on': self.today, 'principal': '-1'})
        self.assertEqual(invalid.status_code, 200)
        self.assertTrue(invalid.context['form'].errors)
        self.assertEqual(invalid.context['back_href'], loan_detail)
        self.assertRedirects(self.client.post(edit, {'debtor': 'Corrected borrower', 'opened_on': self.today,
                                                    'principal': '100.00'}), loan_detail)
        restored = self.client.get(entry_detail)
        self.assertEqual(restored.context['back_href'], listing)

    def test_reminder_obligation_validates_and_returns_to_reminders(self):
        item = Obligation.objects.create(label='Example bill', account=self.card, due_on=self.today,
                                         billing_month=self.today.replace(day=1), route=Route.CASH,
                                         confirmed_cents=2000)
        listing = reverse('reminders')
        edit = self.follow_origin_link(listing, reverse('obligation_edit', args=[item.pk]))
        invalid = self.client.post(edit, {'label': 'Example bill', 'route': Route.CASH, 'confirmed': 'invalid'})
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.context['back_href'], listing)
        self.assertRedirects(self.client.post(edit, {'label': 'Example bill', 'route': Route.CASH, 'confirmed': '20',
                                                    'due_on': self.today}), listing)

    def test_debt_quote_returns_to_active_payoff_scenario(self):
        plan = DebtPlan.objects.create(account=self.card, kind=DebtKind.REVOLVING, payment_cents=10000)
        origin = reverse('debt_detail', args=[plan.pk], query={'payment': '125.50', 'next': reverse('debts')})
        quote = self.follow_origin_link(origin, reverse('quote_new', args=[plan.pk]))
        form = {'issued_on': self.today, 'valid_through': self.today, 'amount': '50.00',
                'source': 'Made-up lender quote'}
        self.assertRedirects(self.client.post(quote, form), origin)
        self.assertEqual(self.client.get(origin).context['back_href'], reverse('debts'))

    def test_budget_save_keeps_report_month_even_if_record_changes_month(self):
        category = SpendingCategory.objects.create(name='Example category')
        origin = reverse('budgets', query={'month': '2026-10'})
        edit = self.follow_origin_link(origin, reverse('budget_new'))
        self.assertEqual(parse_qs(urlsplit(edit).query)['month'], ['2026-10'])
        self.assertRedirects(self.client.post(edit, {'month': '2026-11', 'category': category.pk, 'amount': '100'}),
                             origin)

    def test_promotion_nested_back_to_filtered_accounts_view(self):
        origin = reverse('accounts', query={'status': 'all'})
        listing = self.follow_origin_link(origin, reverse('promotions', args=[self.card.pk]))
        new = self.follow_origin_link(listing, reverse('promotion_new', args=[self.card.pk]))
        self.assertRedirects(self.client.post(new, {'name': 'Example promo', 'balance': '95',
                                                   'expires_on': '2027-02-01', 'monthly_due_day': '10'}), listing)
        self.assertEqual(self.client.get(listing).context['back_href'], origin)

    def test_definition_create_from_tracker_preserves_origin_chain(self):
        tracker = reverse('tracker', query={'month': '2026-10', 'status': 'open'})
        definitions = self.follow_origin_link(tracker, reverse('definitions'))
        edit = self.follow_origin_link(definitions, reverse('definition_new'))
        data = {'name': 'Example monthly recurring bill', 'account': self.card.pk, 'active': 'on',
                'route': Route.CASH, 'frequency': 'monthly', 'due_day': '10', 'due_offset': '0',
                'expected': '25.00', 'effective_month': '2026-11'}
        self.assertRedirects(self.client.post(edit, data), definitions)
        self.assertEqual(self.client.get(definitions).context['back_href'], tracker)

    def test_import_review_returns_to_filtered_history(self):
        batch = StatementImport.objects.create(account=self.bank, origin=StatementImport.Origin.AGENT,
                                               source='Synthetic import', digest='a'*64)
        row = StatementImportRow.objects.create(batch=batch, number=1, posted_on=self.today,
                                                description='Synthetic incoming payment', amount_cents=100,
                                                kind=TransactionKind.EARNED)
        origin = reverse('import_history', query={'status': 'pending', 'page': 1, 'next': reverse('data_tools')})
        review = self.follow_origin_link(origin, reverse('statement_import_review', args=[batch.pk]))
        response = self.client.post(review, {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['back_href'], origin)
        self.assertRedirects(self.client.post(review, {'reviewed': 'yes', f'action-{row.pk}': 'add',
                                                       f'kind-{row.pk}': TransactionKind.EARNED}), origin)
        batch.refresh_from_db()
        self.assertIsNotNone(batch.committed_at)

    def test_early_payoff_returns_to_original_obligation_detail(self):
        loan = Account.objects.create(name='Example installment account', kind=AccountKind.LOAN)
        bill = Obligation.objects.create(label='Example installment', account=loan, funding=self.bank,
                                         due_on=self.today, billing_month=self.today.replace(day=1),
                                         route=Route.CASH, confirmed_cents=25000)
        tracker = reverse('tracker', query={'status': 'open'})
        detail = self.follow_origin_link(tracker, reverse('obligation_edit', args=[bill.pk]))
        payoff = self.follow_origin_link(detail, reverse('obligation_payoff', args=[bill.pk]))
        form = self.client.get(payoff).context['form']
        data = {'token': form['token'].value(), 'settled': 'on', 'amount': '250.00',
                'posted_on': self.today, 'funding': self.bank.pk}
        self.assertRedirects(self.client.post(payoff, data), detail)
        self.assertEqual(self.client.get(detail).context['back_href'], tracker)

    def test_invalid_return_url_uses_actual_form_default(self):
        category = SpendingCategory.objects.create(name='Other fictional category')
        form = reverse('budget_new', query={'month': '2026-10', 'next': '//external.invalid/path'})
        self.assertEqual(self.client.get(form).context['back_href'], reverse('budgets', query={'month': '2026-10'}))
        self.assertRedirects(self.client.post(form, {'month': '2026-10', 'category': category.pk, 'amount': '50'}),
                             reverse('budgets', query={'month': '2026-10'}))


    def test_forecast_links_both_obligation_and_filtered_payment_history_to_window(self):
        bill = Obligation.objects.create(label='Example forecast bill', account=self.card, funding=self.bank,
                                         due_on=self.today, billing_month=self.today.replace(day=1),
                                         route=Route.CASH, confirmed_cents=4000)
        pending = Payment.objects.create(destination=self.card, funding=self.bank, state=PaymentState.SCHEDULED,
                                         scheduled_on=self.today, amount_cents=1000)
        forecast = reverse('forecast', query={'days': 30})
        edit = self.follow_origin_link(forecast, reverse('obligation_edit', args=[bill.pk]))
        self.assertRedirects(self.client.post(edit, {'label': bill.label, 'route': Route.CASH, 'confirmed': '40',
                                                    'due_on': self.today, 'funding': self.bank.pk}), forecast)
        history = self.follow_origin_link(forecast, reverse('payments'))
        self.assertEqual(parse_qs(urlsplit(history).query)['state'], ['scheduled'])
        self.assertEqual(self.client.get(history).context['back_href'], forecast)
        update = self.follow_origin_link(history, reverse('payment_state', args=[pending.pk]))
        self.assertRedirects(self.client.post(update, {'state': 'posted', 'event_on': self.today}), history)
