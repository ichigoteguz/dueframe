from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (Account, AccountKind, Definition, Frequency, Obligation, Payment,
                     PaymentState, Route, Rule, TransactionEntry, TransactionKind, TransactionPaymentLink)
from .obligation_estimates import estimate_history, history_estimate
from .services import generate_through, month_of, position, record_payment, shift_month


@override_settings(SECURE_SSL_REDIRECT=False)
class RecurringEstimateTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.today = timezone.localdate()
        self.month = month_of(self.today)
        self.bank = Account.objects.create(name='Synthetic bank', kind=AccountKind.CHECKING,
                                           balance_cents=250000, balance_as_of=self.today)
        self.biller = Account.objects.create(name='Synthetic utility', kind=AccountKind.UTILITY)
        self.definition = Definition.objects.create(name='Synthetic recurring electric')
        self.old_rule = Rule.objects.create(definition=self.definition, account=self.biller, funding=self.bank,
            effective_month=shift_month(self.month, -12), route=Route.CASH,
            dates={'due': {'day': 1, 'offset': 0}})
        self.edit_url = reverse('definition_edit', args=[self.definition.pk])
        self.next_month = shift_month(self.month, 1)

    def obligation(self, offset, confirmed=None, expected=None, count=None, **kwargs):
        month = shift_month(self.month, offset)
        return Obligation.objects.create(definition=self.definition, account=self.biller, funding=self.bank,
            billing_month=month, due_on=month, route=Route.CASH, label=self.definition.name,
            confirmed_cents=confirmed, expected_cents=expected, expected_history_count=count, **kwargs)

    def posted(self, item, amount, *, source='direct', state=PaymentState.POSTED, extra=0):
        payment = record_payment(Payment(destination=self.biller, funding=self.bank, amount_cents=amount+extra,
            state=state, posted_on=item.due_on if state == PaymentState.POSTED else None,
            scheduled_on=item.due_on if state == PaymentState.SCHEDULED else None), [(item, amount)])
        if state == PaymentState.POSTED:
            if source == 'direct':
                TransactionEntry.objects.create(account=self.bank, counterparty=self.biller, amount_cents=amount+extra,
                    posted_on=payment.posted_on, description='Synthetic confirmed bank debit',
                    kind=TransactionKind.EXPENSE, payment=payment)
            elif source == 'linked':
                entry = TransactionEntry.objects.create(account=self.bank, counterparty=self.biller, amount_cents=amount+extra,
                    posted_on=payment.posted_on, description='Synthetic reconciled bank debit',kind=TransactionKind.EXPENSE)
                TransactionPaymentLink.objects.create(transaction=entry, payment=payment,
                    posted_on=payment.posted_on, amount_cents=payment.amount_cents)
        return payment

    def save_rule(self, *, auto=False, amount='', effective=None):
        response = self.client.post(self.edit_url, {
            'name': self.definition.name, 'account': self.biller.pk, 'funding': self.bank.pk,
            'route': Route.CASH, 'frequency': Frequency.MONTHLY, 'due_day': '1', 'due_offset': '0',
            'effective_month': (effective or self.next_month).strftime('%Y-%m'), 'active': 'on',
            'estimate_from_history': 'on' if auto else '', 'expected': amount,
        })
        self.assertEqual(response.status_code, 302, getattr(response, 'context', None))

    def test_auto_uses_completed_reconciled_allocations_once_and_labels_forecast(self):
        older = self.obligation(-3, confirmed=10001)
        self.posted(older, 10001, source='direct')
        previous = self.obligation(-2, confirmed=12000)
        self.posted(previous, 5000, source='linked')
        self.posted(previous, 7000, source='direct')
        partial = self.obligation(-1, confirmed=9000)
        self.posted(partial, 4000)
        self.save_rule(auto=True, amount='999.00')
        rule = self.definition.rules.first()
        self.assertTrue(rule.estimate_from_history)
        self.assertIsNone(rule.expected_cents)
        self.assertEqual(history_estimate(estimate_history(rule)), (11001, 2))
        due = Obligation.objects.get(definition=self.definition, billing_month=self.next_month)
        self.assertEqual((due.expected_cents, due.expected_history_count), (11001,2))
        self.assertEqual(position(due,self.today).remaining,11001)
        self.assertTrue(position(due,self.today).estimated)
        self.assertTrue(position(due,self.today).automatic_estimate)
        self.assertContains(self.client.get(reverse('definitions')), 'Automatic estimate · 2 occurrences')
        self.assertContains(self.client.get(reverse('tracker'), {'month':self.next_month.strftime('%Y-%m')}),
                            'Automatic estimate $110.01 · 2 occurrences')
        details = self.client.get(reverse('obligation_edit',args=[due.pk]))
        self.assertContains(details,'Change the recurring expected amount')
        self.assertContains(details,'$110.01 from 2 completed occurrences.')
        self.assertContains(self.client.get(reverse('forecast'), {'days':60}), 'Automatic estimate')
        # Once the partial bill is completed, already generated untouched future rows update.
        self.posted(partial, 5000)
        generate_through(shift_month(self.month, 2))
        due.refresh_from_db()
        self.assertEqual((due.expected_cents,due.expected_history_count),(10334,3))
        older.refresh_from_db()
        self.assertEqual(older.confirmed_cents,10001)

    def test_missing_history_and_manual_override_preserve_individual_changes(self):
        self.save_rule(auto=True)
        due=Obligation.objects.get(definition=self.definition,billing_month=self.next_month)
        beyond=Obligation.objects.get(definition=self.definition,billing_month=shift_month(self.month, 2))
        self.assertEqual((due.expected_cents,due.expected_history_count),(None,0))
        self.assertContains(self.client.get(reverse('definitions')),'Automatic estimate unavailable')
        self.assertContains(self.client.get(reverse('tracker'), {'month':self.next_month.strftime('%Y-%m')}),
                            'Automatic estimate unavailable')
        # Override one occurrence through the actual edit form.
        response=self.client.post(reverse('obligation_edit',args=[beyond.pk]),{'label':beyond.label,
            'funding':self.bank.pk,'route':Route.CASH,'due_on':beyond.due_on.isoformat(),'expected':'42.10'})
        self.assertEqual(response.status_code,302)
        beyond.refresh_from_db()
        self.assertEqual((beyond.expected_cents,beyond.expected_history_count,beyond.edited),(4210,None,True))
        self.save_rule(amount='85.02')
        due.refresh_from_db()
        beyond.refresh_from_db()
        self.assertEqual((due.expected_cents,due.expected_history_count),(8502,None))
        self.assertEqual(beyond.expected_cents,4210)
        self.save_rule(auto=True)
        due.refresh_from_db()
        self.assertEqual((due.expected_cents,due.expected_history_count),(None,0))

    def test_excludes_auto_feedback_stale_bank_partial_unknown_and_overpaid(self):
        valid=self.obligation(-8,expected=8000)
        self.posted(valid,8000)
        auto=self.obligation(-7,expected=7000,count=3)
        self.posted(auto,7000)
        stale=self.obligation(-6,confirmed=6000)
        payment=self.posted(stale,6000)
        TransactionEntry.objects.filter(payment=payment).update(amount_cents=7000)
        incomplete=self.obligation(-5,confirmed=5000)
        self.posted(incomplete,2000)
        self.posted(incomplete,3000,state=PaymentState.SCHEDULED)
        unknown=self.obligation(-4)
        self.posted(unknown,4000)
        overpaid=self.obligation(-3,confirmed=3000)
        self.posted(overpaid,3100)
        unverified=self.obligation(-2,expected=2000,source_unverified=True)
        self.posted(unverified,2000)
        reversed_item=self.obligation(-1,confirmed=1000)
        payment=self.posted(reversed_item,1000)
        Payment.objects.filter(pk=payment.pk).update(state=PaymentState.REVERSED)
        self.assertEqual(history_estimate(estimate_history(self.old_rule)),(8000,1))

    def test_only_recent_six_matching_cycles_and_frequency(self):
        for i in range(1,9):
            item=self.obligation(-i,confirmed=1000*i)
            self.posted(item,1000*i,source=None)
        self.assertEqual(history_estimate(estimate_history(self.old_rule)),(3500,6))
        self.old_rule.frequency=Frequency.WEEKLY
        self.assertEqual(history_estimate(estimate_history(self.old_rule)),(None,0))

    def test_combined_bank_payment_counts_only_this_occurrences_allocation(self):
        item = self.obligation(-1, confirmed=3500)
        other = Obligation.objects.create(account=self.biller, label='Separate one-time obligation',
            billing_month=item.billing_month, due_on=item.due_on, confirmed_cents=6500)
        payment = record_payment(Payment(destination=self.biller, funding=self.bank, amount_cents=10000,
            state=PaymentState.POSTED, posted_on=item.due_on), [(item,3500),(other,6500)])
        transaction = TransactionEntry.objects.create(account=self.bank, counterparty=self.biller,
            amount_cents=10000, posted_on=item.due_on, description='Synthetic combined bank debit',
            kind=TransactionKind.EXPENSE)
        TransactionPaymentLink.objects.create(transaction=transaction, payment=payment,
            posted_on=item.due_on, amount_cents=10000)
        self.assertEqual(history_estimate(estimate_history(self.old_rule)), (3500,1))
