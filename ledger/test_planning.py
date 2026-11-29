import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import (Account, AccountKind, BalanceSnapshot, ClassificationRule, DebtKind, DebtPlan, IncomeReceipt,
                     IncomeSchedule, Payment, PaymentState, PayoffQuote, SpendingCategory, TransactionEntry, TransactionKind)
from .planning import simulate_debt
from .portability import json_export, json_import


@override_settings(SECURE_SSL_REDIRECT=False)
class PlanningTests(TestCase):
    today = date(2026, 11, 28)

    def setUp(self):
        self.bank = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        self.card = Account.objects.create(name='Synthetic card', kind=AccountKind.CREDIT)
        self.client.force_login(get_user_model().objects.create_user('planning-owner'))
        current_date = patch('django.utils.timezone.localdate', return_value=self.today)
        current_date.start()
        self.addCleanup(current_date.stop)

    def add_entry(self, name, amount, kind='', account=None):
        response = self.client.post(reverse('transaction_new'), {
            'posted_on': self.today.isoformat(), 'account': (account or self.bank).pk, 'description': name,
            'amount': amount, 'kind': kind,
        })
        self.assertRedirects(response, reverse('transactions', query={'month': '2026-11'}))
        return TransactionEntry.objects.get(description=name)

    def test_budget_uses_purchases_without_counting_card_repayments_and_separates_support(self):
        category = SpendingCategory.objects.create(name='Groceries')
        ClassificationRule.objects.create(contains='TEST MART', account=self.card, kind=TransactionKind.EXPENSE,
                                          category=category, priority=1)
        purchase = self.add_entry('Test mart groceries', '90', account=self.card)
        self.assertEqual(purchase.category, category)
        self.add_entry('Regular contribution', '30', TransactionKind.SUPPORT)
        self.add_entry('Emergency contribution', '10', TransactionKind.ASSISTANCE)
        self.add_entry('Personal loan return', '120', TransactionKind.LOAN_RETURN)
        self.add_entry('Paycheck', '700', TransactionKind.EARNED)
        payment = Payment.objects.create(funding=self.bank, destination=self.card, state=PaymentState.POSTED,
                                         posted_on=self.today, amount_cents=9000)
        payment_url = reverse('transaction_from_source', args=['payment', payment.pk])
        self.assertContains(self.client.get(payment_url), 'Credit card repayment')
        response = self.client.post(payment_url, {'description': 'Card settlement', 'kind': 'expense'})
        self.assertRedirects(response, reverse('transactions', query={'month': '2026-11'}))
        self.assertEqual(TransactionEntry.objects.get(payment=payment).kind, TransactionKind.CARD_PAYMENT)
        self.assertEqual(self.client.post(payment_url, {'description': 'Retry'}).status_code, 302)
        self.assertEqual(TransactionEntry.objects.filter(payment=payment).count(), 1)

        budget = reverse('budget_new')
        form = {'month': '2026-11', 'category': category.pk, 'amount': '150'}
        self.assertRedirects(self.client.post(budget, form), reverse('budgets', query={'month': '2026-11'}))
        self.assertContains(self.client.post(budget, form), 'A budget already exists')
        report = self.client.get(reverse('budgets'))
        summary = report.context['summary']
        self.assertEqual([summary[key] for key in ('spending', 'earned', 'loan_returns', 'card_payments',
                                                   'regular_support', 'assistance')], [13000, 70000, 12000, 9000, 3000, 1000])
        self.assertContains(report, '$60.00')
        self.assertContains(self.client.get(reverse('export_data', args=['transactions'])), 'Card settlement')

    def test_reconciliation_matches_with_a_rule_and_flags_changed_receipts(self):
        schedule = IncomeSchedule.objects.create(name='Synthetic payroll', account=self.bank, first_on=self.today)
        receipt = IncomeReceipt.objects.create(schedule=schedule, account=self.bank, expected_on=self.today,
                                               received_on=self.today, net_cents=50000)
        entry = TransactionEntry.objects.create(account=self.bank, posted_on=self.today - timedelta(days=1),
                                                amount_cents=50000, description='Posted payroll', kind=TransactionKind.EARNED)
        route = reverse('transaction_link', args=['receipt', receipt.pk])
        self.client.post(route, {'entry': entry.pk})
        entry.refresh_from_db()
        self.assertIsNone(entry.receipt)
        ClassificationRule.objects.create(contains='payroll', kind=TransactionKind.EARNED, reconciliation_days=2)
        self.assertContains(self.client.get(reverse('reconciliation')), 'Posted payroll')
        self.client.post(route, {'entry': entry.pk})
        entry.refresh_from_db()
        self.assertEqual((entry.receipt, entry.posted_on), (receipt, self.today))
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['earned'], 50000)
        receipt.net_cents = 51000
        receipt.save(update_fields=['net_cents'])
        self.assertContains(self.client.get(reverse('transactions')), 'Source changed')
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['earned'], 0)
        self.assertRedirects(self.client.post(reverse('transaction_edit', args=[entry.pk]),
                                               {'description': 'Posted payroll', 'kind': 'earned'}),
                             reverse('transactions', query={'month': '2026-11'}))
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['earned'], 51000)

    def test_debt_simulation_and_validity_window_keep_quote_separate(self):
        self.card.balance_cents = 10000
        self.card.balance_as_of = self.today
        self.card.standard_apr = Decimal('12')
        self.card.save()
        plan = DebtPlan.objects.create(account=self.card, kind=DebtKind.REVOLVING, payment_cents=6000)
        self.assertEqual(simulate_debt(plan, 6000)['total'], 10141)
        self.assertEqual(simulate_debt(plan, 100)['status'], 'insufficient')
        scenario = self.client.get(reverse('debt_detail', args=[plan.pk]), {'payment': '60'})
        self.assertContains(scenario, '2 monthly payments')

        loan = Account.objects.create(name='Synthetic loan', kind=AccountKind.LOAN,
                                      balance_cents=140000, balance_as_of=self.today)
        precomputed = DebtPlan.objects.create(account=loan, kind=DebtKind.PRECOMPUTED,
                                               payment_cents=10000, remaining_installments=12)
        edit = reverse('quote_new', args=[precomputed.pk])
        page = reverse('debt_detail', args=[precomputed.pk])
        self.assertRedirects(self.client.post(edit, {
            'issued_on': self.today.isoformat(), 'valid_through': self.today.isoformat(),
            'amount': '1150', 'source': 'Example quote',
        }), page)
        result = self.client.get(page, {'payment': '1000'})
        self.assertEqual(result.context['result']['total'], 120000)
        self.assertContains(result, '$1,150.00')
        self.assertContains(result, 'Current lender payoff quote')
        with patch('django.utils.timezone.localdate', return_value=self.today + timedelta(days=1)):
            self.assertContains(self.client.get(page), 'Expired')

    def test_balance_snapshots_and_debt_quote_survive_export_restore(self):
        url = reverse('account_edit', args=[self.bank.pk])
        fields = {'name': self.bank.name, 'kind': self.bank.kind, 'active': 'on'}
        for day, value in ((self.today - timedelta(days=1), '99.50'), (self.today, '103.50')):
            self.assertRedirects(self.client.post(url, {**fields, 'balance': value, 'balance_as_of': day.isoformat()}),
                                 reverse('accounts'))
        self.assertEqual(list(BalanceSnapshot.objects.values_list('balance_cents', flat=True)), [10350, 9950])
        plan = DebtPlan.objects.create(account=self.card, kind=DebtKind.AMORTIZING)
        quote = PayoffQuote.objects.create(debt=plan, issued_on=self.today, valid_through=self.today, amount_cents=10500)
        payload = json.dumps(json_export(), default=str)
        quote.delete()
        plan.delete()
        BalanceSnapshot.objects.all().delete()
        Account.objects.all().delete()
        self.assertEqual(json_import(payload), 6)
        self.assertEqual(BalanceSnapshot.objects.count(), 2)
        self.assertEqual(PayoffQuote.objects.get().amount_cents, 10500)
