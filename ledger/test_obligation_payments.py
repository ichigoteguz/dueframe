import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forecast import cash_forecast
from .models import (Account, AccountKind, Allocation, ClassificationRule, Definition, EarlyPayoff, Frequency, Obligation,
                     Payment, PaymentState, Route, Rule, TransactionEntry, TransactionKind, TransactionType)
from .portability import json_export, json_import
from .services import active_obligations, generate_through, month_of, position, record_payment, shift_month


@override_settings(SECURE_SSL_REDIRECT=False)
class ObligationPaymentTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.today = timezone.localdate()
        self.month = month_of(self.today)

    def account(self, name, kind):
        return Account.objects.create(name=name, kind=kind)

    def obligation(self, account, label, cents=6000, due=None, funding=None):
        due = due or self.today
        return Obligation.objects.create(account=account, label=label, expected_cents=cents, due_on=due,
                                         billing_month=month_of(due), funding=funding, route=Route.CASH)

    def debit(self, bank, amount=10000, destination=None, kind=TransactionKind.EXPENSE, custom_type=None):
        return TransactionEntry.objects.create(account=bank, counterparty=destination, amount_cents=amount,
                                               posted_on=self.today, description='Synthetic settlement', kind=kind,
                                               custom_type=custom_type)

    def test_split_uses_one_posted_payment_and_saves_destination(self):
        bank = self.account('Checking', AccountKind.CHECKING)
        utility = self.account('Utility', AccountKind.UTILITY)
        other = self.account('Other utility', AccountKind.UTILITY)
        parent = TransactionType.objects.create(name='Home services', kind=TransactionKind.EXPENSE)
        subtype = TransactionType.objects.create(name='Combined utility payment', kind=parent.kind, parent=parent)
        entry = self.debit(bank, custom_type=subtype)
        first = self.obligation(utility, 'Synthetic electric')
        second = self.obligation(utility, 'Synthetic water')
        wrong = self.obligation(other, 'Different destination')
        pending = self.obligation(utility, 'Already scheduled')
        record_payment(Payment(amount_cents=500, funding=bank, destination=utility, state=PaymentState.SCHEDULED,
                               scheduled_on=self.today), [(pending, 500)])
        href = reverse('transaction_obligations', args=[entry.pk])
        self.assertContains(self.client.get(reverse('reconciliation')), href)
        self.assertNotContains(self.client.get(href), first.label)
        matches = self.client.get(href, {'destination': utility.pk})
        self.assertContains(matches, first.label)
        self.assertContains(matches, 'Review scheduled or processing payment')
        self.assertNotContains(matches, wrong.label)
        base = {'mode': 'allocate', 'destination': utility.pk}
        for invalid in ({f'amount_{wrong.pk}': '30'}, {f'amount_{pending.pk}': '1'}, {f'amount_{first.pk}': '61'},
                        {f'amount_{first.pk}': '55', f'amount_{second.pk}': '50'}, {f'amount_{first.pk}': '0'}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.post(href, {**base, **invalid}).status_code, 200)
                self.assertFalse(entry.linked_payments.exists())
        data = {**base, f'amount_{first.pk}': '60', f'amount_{second.pk}': '20'}
        self.assertEqual(self.client.post(href, data).status_code, 302)
        self.assertContains(self.client.post(href, data), 'Linked obligations')
        entry.refresh_from_db()
        link = entry.linked_payments.get()
        self.assertTrue(entry.reconciliation_current)
        self.assertEqual((entry.counterparty, entry.custom_type), (utility, subtype))
        self.assertEqual((link.payment.amount_cents, link.payment.posted_on), (10000, self.today))
        self.assertEqual(dict(link.payment.allocations.values_list('obligation_id', 'amount_cents')),
                         {first.pk: 6000, second.pk: 2000})
        self.assertEqual(Payment.objects.filter(state=PaymentState.POSTED).count(), 1)
        positions = {row['item'].pk: row['state'] for row in self.client.get(reverse('tracker')).context['rows']}
        self.assertTrue(positions[first.pk].closed)
        self.assertEqual(positions[second.pk].remaining, 4000)
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['spending'], 10000)
        self.assertNotContains(self.client.get(reverse('reconciliation')), reverse('transaction_from_source', args=['payment', link.payment_id]))

    def test_recorded_payments_preserve_dates_and_flag_reversal(self):
        bank = self.account('Checking', AccountKind.CHECKING)
        other_bank = self.account('Other checking', AccountKind.CHECKING)
        utility = self.account('Utility', AccountKind.UTILITY)
        loan = self.account('Lender', AccountKind.LOAN)
        first, second = [self.obligation(utility, label) for label in ('Synthetic electric', 'Synthetic water')]
        parent = TransactionType.objects.create(name='Home services', kind=TransactionKind.EXPENSE)
        sibling = TransactionType.objects.create(name='Utility bills', kind=parent.kind, parent=parent)
        entry = self.debit(bank, destination=utility, custom_type=sibling)
        wrong_kind = self.debit(bank, destination=loan, kind=TransactionKind.EXPENSE)
        self.assertContains(self.client.get(reverse('transaction_obligations', args=[wrong_kind.pk])),
                            'The saved destination and transaction type must match.')
        wrong_kind.delete()
        ClassificationRule.objects.create(contains='Synthetic settlement', kind=TransactionKind.EXPENSE,
                                          reconciliation_days=2)

        def posted(item, cents, days=0, funding=bank):
            return record_payment(Payment(destination=utility, funding=funding, amount_cents=cents,
                                          state=PaymentState.POSTED, posted_on=self.today - timedelta(days=days)),
                                  [(item, cents)])

        first_payment = posted(first, 6000, 2)
        second_payment = posted(second, 4000, 1)
        outside = posted(second, 4000, 3)
        wrong_funding = posted(second, 4000, 1, other_bank)
        wrong_total = posted(second, 3000)
        same_obligation = posted(first, 4000)
        href = reverse('transaction_obligations', args=[entry.pk])
        for alternative in (outside, wrong_funding, wrong_total, same_obligation):
            response = self.client.post(href, {'mode': 'recorded', 'payments': [first_payment.pk, alternative.pk]})
            self.assertEqual(response.status_code, 200)
            self.assertFalse(entry.linked_payments.exists())
        data = {'mode': 'recorded', 'payments': [first_payment.pk, second_payment.pk]}
        self.assertEqual(self.client.post(href, data).status_code, 302)
        dupe = self.debit(bank, destination=utility)
        self.assertEqual(self.client.post(reverse('transaction_obligations', args=[dupe.pk]), data).status_code, 200)
        dupe.delete()
        entry.refresh_from_db()
        self.assertEqual(entry.posted_on, self.today)
        self.assertCountEqual(entry.linked_payments.values_list('posted_on', flat=True), [first_payment.posted_on, second_payment.posted_on])
        self.assertContains(self.client.get(href), second.label)
        self.client.post(reverse('payment_state', args=[first_payment.pk]), {'state': PaymentState.REVERSED})
        self.assertContains(self.client.get(reverse('transactions')), 'Source changed')
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['spending'], 0)
        self.client.post(reverse('transaction_unlink', args=[entry.pk]))
        self.assertFalse(entry.linked_payments.exists())
        self.assertEqual(Payment.objects.count(), 6)
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['spending'], 10000)

    def test_recurring_payoff_hides_future_installments_and_undo_restores_them(self):
        bank = self.account('Checking', AccountKind.CHECKING)
        loan = self.account('Lender', AccountKind.LOAN)
        older = shift_month(self.month, -1)
        following = shift_month(self.month, 1)
        far = shift_month(self.month, 5)
        preserved = self.obligation(loan, 'Separate obligation', 2500, funding=bank)
        scopes = []
        for frequency in Frequency.values:
            definition = Definition.objects.create(name=f'Synthetic {frequency} loan')
            Rule.objects.create(definition=definition, account=loan, funding=bank, effective_month=older, route=Route.CASH,
                                frequency=frequency, first_due_on=older if frequency != Frequency.MONTHLY else None,
                                dates={'due': {'day': 1, 'offset': 0}} if frequency == Frequency.MONTHLY else {},
                                expected_cents=30000)
            scopes.append(definition)
        generate_through(following)
        monthly = scopes[0]
        already_generated = Obligation.objects.filter(definition=monthly, billing_month=following).get()
        record_payment(Payment(destination=loan, funding=bank, state=PaymentState.PROCESSING,
                               initiated_on=self.today, amount_cents=5000), [(already_generated, 5000)])
        for definition in scopes:
            href = reverse('definition_payoff', args=[definition.pk])
            response = self.client.get(href)
            self.assertContains(response, 'This payment settled the obligation in full')
            data = {'token': response.context['form']['token'].value(), 'settled': 'on', 'amount': '760',
                    'scheduled': '900', 'posted_on': self.today.isoformat(), 'funding': bank.pk}
            self.assertRedirects(self.client.post(href, data), reverse('payments'))
            self.assertContains(self.client.post(href, data), 'Undo early payoff')
        self.assertEqual(Payment.objects.filter(state=PaymentState.POSTED, amount_cents=76000).count(), 3)
        history = self.client.get(reverse('payments'))
        self.assertContains(history, '$140.00 savings', count=3)
        self.assertContains(history, 'Review after early payoff')
        self.assertContains(self.client.get(reverse('tracker')), 'Paid off')
        for endpoint, month in (('tracker', following), ('calendar', shift_month(following, 1))):
            response = self.client.get(reverse(endpoint), {'month': month.strftime('%Y-%m')})
            for definition in scopes:
                self.assertNotContains(response, definition.name)
        self.assertNotContains(self.client.get(reverse('reminders')), monthly.name)
        reports, _ = cash_forecast(self.today, self.today + timedelta(days=60))
        self.assertEqual(reports[0]['expenses'], 7500)
        self.assertTrue(Obligation.objects.filter(pk=preserved.pk, not_applicable=False).exists())
        generate_through(far)
        self.assertFalse(Obligation.objects.filter(definition__in=scopes, billing_month__gt=following).exists())
        for payoff in EarlyPayoff.objects.all():
            self.client.post(reverse('payoff_undo', args=[payoff.pk]))
        generate_through(far)
        self.assertEqual(Obligation.objects.filter(definition__in=scopes, billing_month=far).values('definition').distinct()
                         .order_by().count(), 3)
        self.assertEqual(Payment.objects.filter(state=PaymentState.POSTED).count(), 3)

    def test_existing_payment_payoff_and_group_links_round_trip_json(self):
        with transaction.atomic():
            bank = self.account('Checking', AccountKind.CHECKING)
            lender = self.account('Lender', AccountKind.BNPL)
            other_lender = self.account('Other lender', AccountKind.BNPL)
            first = self.obligation(lender, 'Synthetic installment', 90000)
            second = self.obligation(lender, 'Another contract', 20000)
            payment = record_payment(Payment(destination=lender, funding=bank, state=PaymentState.POSTED,
                                             posted_on=self.today, amount_cents=76000), [])
            wrong_payment = record_payment(Payment(destination=other_lender, funding=bank, state=PaymentState.POSTED,
                                                   posted_on=self.today, amount_cents=76000), [])
            href = reverse('obligation_payoff', args=[first.pk])
            self.assertContains(self.client.get(reverse('obligation_edit', args=[first.pk])), 'Record early payoff')
            token = self.client.get(href).context['form']['token'].value()
            data = {'token': token, 'settled': 'on'}
            self.assertEqual(self.client.post(href, {**data, 'payment': wrong_payment.pk}).status_code, 200)
            self.assertRedirects(self.client.post(href, {**data, 'payment': payment.pk}), reverse('payments'))
            self.assertEqual(Payment.objects.count(), 2)
            self.assertEqual(position(active_obligations().get(pk=first.pk), self.today).label, 'Paid off')
            self.assertFalse(position(active_obligations().get(pk=second.pk), self.today).closed)
            entry = self.debit(bank, amount=20000, destination=lender, kind=TransactionKind.DEBT_PAYMENT)
            link = reverse('transaction_obligations', args=[entry.pk])
            self.assertEqual(self.client.post(link, {'mode': 'allocate', f'amount_{second.pk}': '200'}).status_code, 302)
            export = json.dumps(json_export(), default=str)
            transaction.set_rollback(True)

        self.assertEqual(json_import(export), len(json.loads(export)['records']))
        restored = EarlyPayoff.objects.get()
        self.assertIsNone(restored.savings_cents)
        self.assertTrue(TransactionEntry.objects.get().reconciliation_current)
        self.assertEqual(Allocation.objects.count(), 1)
        self.client.post(reverse('payment_state', args=[restored.payment_id]), {'state': PaymentState.REVERSED})
        self.assertFalse(position(active_obligations().get(pk=restored.obligation_id), self.today).closed)
        self.assertContains(self.client.get(reverse('payments')), 'Reversed')
