import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import (Account, AccountKind, BalanceSnapshot, ClassificationRule, DebtKind, DebtPlan, IncomeReceipt,
                     IncomeSchedule, Payment, PaymentState, PayoffQuote, SpendingCategory, TransactionEntry, TransactionKind,
                     TransactionType)
from .planning import simulate_debt
from .portability import json_export, json_import


@override_settings(SECURE_SSL_REDIRECT=False)
class PlanningTests(TestCase):
    today = date(2026, 11, 28)

    def setUp(self):
        self.bank = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        self.card = Account.objects.create(name='Synthetic card', kind=AccountKind.CREDIT)
        self.owner = get_user_model().objects.create_user('planning-owner')
        self.client.force_login(self.owner)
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

    def test_merge_repayment_preserves_the_funding_record_and_reports_amount_once(self):
        funding = self.add_entry('Synthetic Quicksilver payment', '586.68', TransactionKind.EXPENSE)
        card = self.add_entry('Synthetic payment received', '586.68', TransactionKind.CARD_PAYMENT, self.card)
        card.posted_on -= timedelta(days=2)
        card.save(update_fields=['posted_on'])
        unrelated = self.add_entry('Unrelated amount', '100', account=self.bank)
        merge = reverse('transaction_merge_repayment', args=[card.pk])
        self.assertContains(self.client.get(merge), funding.description)
        self.assertContains(self.client.post(merge, {'entry': unrelated.pk}), 'Choose a matching transaction')
        self.assertEqual(TransactionEntry.objects.count(), 3)
        self.assertRedirects(self.client.post(merge, {'entry': funding.pk}),
                             reverse('transactions', query={'month': '2026-11'}))
        self.assertFalse(TransactionEntry.objects.filter(pk=card.pk).exists())
        funding.refresh_from_db()
        self.assertEqual((funding.account, funding.counterparty, funding.kind, funding.posted_on),
                         (self.bank, self.card, TransactionKind.CARD_PAYMENT, self.today))
        ledger = self.client.get(reverse('transactions'))
        self.assertContains(ledger, f'{self.bank} → {self.card}', count=1)
        self.assertContains(ledger, '-$586.68', count=1)
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['card_payments'], 58668)

    def test_transaction_filters_and_page_survive_edit_and_delete(self):
        subtype = TransactionType.objects.create(name='Synthetic subcategory', kind=TransactionKind.OTHER_INCOME,
                                                 archived=True)
        entry = self.add_entry('Target purchase', '12', TransactionKind.EXPENSE)
        self.add_entry('Excluded transfer', '32', TransactionKind.TRANSFER)
        TransactionEntry.objects.bulk_create([
            TransactionEntry(account=self.bank, posted_on=self.today, description=f'Deposit {index}',
                             amount_cents=100, kind=subtype.kind, custom_type=subtype) for index in range(35)
        ])
        query = [('month', '2026-11'), ('kind', 'expense'), ('kind', f'custom:{subtype.pk}'), ('page', '2')]
        page_url = reverse('transactions', query=query)
        edit_url = reverse('transaction_edit', args=[entry.pk], query={'next': page_url})
        delete_url = reverse('transaction_delete', args=[entry.pk], query={'next': page_url})
        page = self.client.get(page_url)
        self.assertEqual(page.context['page'].paginator.count, 36)
        self.assertEqual(page.context['selected'], ['expense', f'custom:{subtype.pk}'])
        self.assertContains(page, '2 types selected')
        self.assertContains(page, f'?month=2026-10&amp;kind=expense&amp;kind=custom%3A{subtype.pk}')
        self.assertContains(page, edit_url)
        self.assertContains(self.client.get(edit_url), page_url.replace('&', '&amp;'))
        form = {'posted_on': self.today.isoformat(), 'account': self.bank.pk,
                'description': 'Updated purchase', 'amount': '12', 'kind': 'expense'}
        self.assertRedirects(self.client.post(edit_url, form), page_url)
        external = reverse('transaction_edit', args=[entry.pk], query={'next': '//outside.invalid/'})
        self.assertRedirects(self.client.post(external, form), reverse('transactions', query={'month': '2026-11'}))
        self.assertRedirects(self.client.post(delete_url), page_url)

    def test_merge_repayment_with_two_already_assigned_accounts(self):
        common = {'account': self.bank, 'counterparty': self.card, 'kind': TransactionKind.CARD_PAYMENT,
                  'amount_cents': 58668}
        duplicate = TransactionEntry.objects.create(**common, description='Duplicate card payment', posted_on=self.today)
        posted_on = self.today - timedelta(days=4)
        payment = Payment.objects.create(funding=self.bank, destination=self.card, state=PaymentState.POSTED,
                                         posted_on=posted_on, amount_cents=58668)
        reconciled = TransactionEntry.objects.create(**common, description='Posted card payment', posted_on=posted_on,
                                                     payment=payment)
        back = reverse('transactions', query=[('month', '2026-11'), ('kind', 'card_payment'), ('kind', 'transfer')])
        merge = reverse('transaction_merge_repayment', args=[duplicate.pk], query={'next': back})
        self.assertContains(self.client.get(merge), f'Keep {self.bank} to {self.card}')
        self.assertRedirects(self.client.post(merge, {'entry': reconciled.pk}), back)
        entry = TransactionEntry.objects.get()
        self.assertEqual((entry.pk, entry.payment_id, entry.posted_on, entry.counterparty),
                         (reconciled.pk, payment.pk, posted_on, self.card))

    def test_merge_internal_transfer_from_both_accounts(self):
        savings = Account.objects.create(name='Synthetic savings', kind=AccountKind.SAVINGS)
        other_bank = Account.objects.create(name='Unrelated bank', kind=AccountKind.CHECKING)
        debit = TransactionEntry.objects.create(account=self.bank, counterparty=savings, kind=TransactionKind.TRANSFER,
                                                posted_on=self.today - timedelta(days=1), amount_cents=12000,
                                                description='Transfer to savings')
        credit = TransactionEntry.objects.create(account=savings, counterparty=self.bank, kind=TransactionKind.TRANSFER,
                                                 posted_on=self.today, amount_cents=12000, description='Transfer credit')
        other = TransactionEntry.objects.create(account=savings, counterparty=other_bank, kind=TransactionKind.TRANSFER,
                                                posted_on=self.today, amount_cents=12000, description='Different move')
        listing = self.client.get(reverse('transactions', query={'kind': 'transfer'}))
        self.assertContains(listing, 'Merge transfer')
        self.assertContains(listing, f'{self.bank} → {savings}')
        merge = reverse('transaction_merge_repayment', args=[debit.pk])
        response = self.client.get(merge)
        self.assertContains(response, credit.description)
        self.assertNotContains(response, other.description)
        self.assertRedirects(self.client.post(merge, {'entry': credit.pk}), reverse('transactions', query={'month': '2026-11'}))
        remaining = TransactionEntry.objects.exclude(pk=other.pk).get()
        self.assertEqual((remaining.account, remaining.counterparty, remaining.kind, remaining.posted_on),
                         (self.bank, savings, TransactionKind.TRANSFER, debit.posted_on))

    def test_reconciliation_lists_each_merge_pair_within_three_business_days(self):
        friday = date(2026, 10, 30)
        wednesday = date(2026, 11, 4)
        funding = TransactionEntry.objects.create(account=self.bank, counterparty=self.card, posted_on=friday,
                                                  description='Friday card payment', amount_cents=7500,
                                                  kind=TransactionKind.CARD_PAYMENT)
        card = TransactionEntry.objects.create(account=self.card, posted_on=wednesday, description='Wednesday card credit',
                                               amount_cents=7500, kind=TransactionKind.CARD_PAYMENT)
        TransactionEntry.objects.create(account=self.bank, counterparty=self.card, posted_on=date(2026, 10, 29),
                                        description='Outside the business-day window', amount_cents=7500,
                                        kind=TransactionKind.CARD_PAYMENT)
        page_url = reverse('reconciliation', query={'month': '2026-11'})
        response = self.client.get(page_url)
        self.assertEqual(response.context['merge_pairs'], [(funding, card, 3)])
        self.assertContains(response, '3 business days')
        link = reverse('transaction_merge_repayment', args=[funding.pk], query={'candidate': card.pk, 'next': page_url})
        self.assertContains(response, link.replace('&', '&amp;'))
        self.assertContains(self.client.get(link), f'value="{card.pk}" selected')
        self.assertRedirects(self.client.post(link, {'entry': card.pk}), page_url)
        self.assertContains(self.client.get(page_url), 'No merge candidates for this month.')

    def test_reconcile_card_side_and_delete_ledger_entry_keeps_recorded_payment(self):
        payment = Payment.objects.create(funding=self.bank, destination=self.card, state=PaymentState.POSTED,
                                         posted_on=self.today, amount_cents=58668)
        imported = self.add_entry('Payment received', '586.68', TransactionKind.CARD_PAYMENT, self.card)
        imported.posted_on -= timedelta(days=2)
        imported.save(update_fields=['posted_on'])
        reconciliation = reverse('reconciliation', query={'month': '2026-11'})
        self.assertContains(self.client.get(reconciliation), imported.description)
        self.assertRedirects(self.client.get(reverse('transaction_from_source', args=['payment', payment.pk])),
                             reconciliation)
        self.assertRedirects(self.client.post(reverse('transaction_link', args=['payment', payment.pk]),
                                              {'entry': imported.pk}), reconciliation)
        entry = TransactionEntry.objects.get()
        self.assertEqual((entry.account, entry.counterparty, entry.payment, entry.posted_on),
                         (self.bank, self.card, payment, self.today))
        url = reverse('transaction_delete', args=[entry.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertContains(client.get(url), entry.description)
        self.assertEqual(client.post(url).status_code, 403)
        self.assertTrue(TransactionEntry.objects.filter(pk=entry.pk).exists())
        self.assertRedirects(client.post(url, {'csrfmiddlewaretoken': client.cookies['csrftoken'].value}),
                             reverse('transactions', query={'month': '2026-11'}))
        self.assertFalse(TransactionEntry.objects.exists())
        self.assertTrue(Payment.objects.filter(pk=payment.pk, state=PaymentState.POSTED).exists())
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['card_payments'], 0)

    def test_manual_repayment_entered_from_card_saves_funding_first(self):
        response = self.client.post(reverse('transaction_new'), {
            'posted_on': self.today.isoformat(), 'account': self.card.pk, 'counterparty': self.bank.pk,
            'description': 'Synthetic payment', 'amount': '20', 'kind': TransactionKind.CARD_PAYMENT,
        })
        self.assertRedirects(response, reverse('transactions', query={'month': '2026-11'}))
        entry = TransactionEntry.objects.get()
        self.assertEqual((entry.account, entry.counterparty), (self.bank, self.card))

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
