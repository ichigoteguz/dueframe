import csv
import io
import json
import re
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forecast import cash_forecast, income_dates, upcoming_income
from .models import (Account, Allocation, CardStatement, CustomAccountKind, Definition, DepositSavingsTransfer, Frequency,
                     IncomeReceipt, IncomeSchedule, ImportBatch, ImportBinding, ImportEntry, Obligation, Payment,
                     PaymentState, Promotion, PromotionKind, Route, Rule, SavingsTransferRule, TransactionEntry,
                     TransactionKind)
from .portability import create_backup, json_export, json_import, restore_backup
from .review_fixtures import synthetic_workbook
from .services import (advance_payment, generate_through, month_of, position, promotion_payoff, quick_payment, record_payment,
                       refresh_future, shift_month, totals)
from .workbook import commit_workbook, load_workbook_snapshot, parse_workbook, stage_workbook


@override_settings(SECURE_SSL_REDIRECT=False)
class AppearanceTests(TestCase):
    def test_same_choices_on_sign_in_and_in_sidebar(self):
        login = self.client.get(reverse('login'))
        self.client.force_login(get_user_model().objects.create_user('theme-review'))
        transactions = self.client.get(reverse('transactions'))
        choices = (('system', 'System'), ('light', 'Light'), ('dark', 'Dark'), ('clara', 'Clara’s Ledger'))
        for page in (login, transactions):
            self.assertContains(page, 'data-theme-choice', count=1)
            for value, label in choices:
                self.assertContains(page, f'<option value="{value}">{label}</option>', count=1, html=True)

    def test_offline_page_and_cache_use_current_theme_assets(self):
        login = self.client.get(reverse('login')).content.decode()
        offline = self.client.get('/offline/')
        worker = self.client.get('/sw.js')
        for asset in ('theme.js', 'app.css'):
            url = re.search(rf'"(/static/ledger/{re.escape(asset)}\?v=\d+)"', login)
            self.assertIsNotNone(url, asset)
            self.assertContains(offline, url.group())
            self.assertContains(worker, f"'{url.group(1)}'")


@override_settings(SECURE_SSL_REDIRECT=False)
class ForecastTests(TestCase):
    today = date(2026, 11, 28)

    def setUp(self):
        self.bank = Account.objects.create(name='Synthetic checking', kind='checking', balance_cents=10000,
                                           balance_as_of=self.today)
        self.card = Account.objects.create(name='Synthetic card', kind='credit')
        self.owner = get_user_model().objects.create_user('forecast-owner')

    def bill(self, label, cents, on, **kwargs):
        defaults = {'route': Route.SETTLEMENT, 'funding': self.bank, 'account': self.card}
        return Obligation.objects.create(label=label, confirmed_cents=cents, due_on=on, billing_month=month_of(on or self.today),
                                         **{**defaults, **kwargs})

    def test_overview_projects_checking_balance_after_each_deposit_without_upcoming_obligations(self):
        self.bank.balance_as_of = self.today - timedelta(days=1)
        self.bank.save(update_fields=['balance_as_of'])
        other_checking = Account.objects.create(name='Other checking', kind='checking', balance_cents=5000,
                                                balance_as_of=self.today)
        savings = Account.objects.create(name='Synthetic savings', kind='savings', balance_cents=100000,
                                         balance_as_of=self.today)
        inactive = Account.objects.create(name='Inactive checking', kind='checking', active=False)
        payroll = IncomeSchedule.objects.create(name='Synthetic payroll', account=self.bank, first_on=self.today,
                                                net_cents=12500, participates_in_savings_transfers=True)
        IncomeReceipt.objects.create(schedule=payroll, account=self.bank, expected_on=self.today + timedelta(days=7),
                                     received_on=self.today, net_cents=12000)
        SavingsTransferRule.objects.create(source=self.bank, destination=savings, percent=Decimal('10'),
                                           starts_on=self.today)
        Payment.objects.create(destination=self.card, funding=self.bank, amount_cents=2000, state=PaymentState.POSTED,
                               posted_on=self.today)
        Payment.objects.create(destination=self.card, funding=self.bank, amount_cents=3000, state=PaymentState.SCHEDULED,
                               scheduled_on=self.today)
        self.bill('Upcoming bill', 6000, self.today)
        for name, offset, cents, account, active in (
            ('Today second deposit', 0, 1500, other_checking, True),
            ('Unpriced deposit', 1, None, savings, True),
            ('Last day deposit', 29, 3750, savings, True),
            ('Outside forecast', 30, 1000, savings, True),
            ('Past expected deposit', -1, 1000, savings, True),
            ('Paused deposit', 2, 1000, savings, False),
            ('Inactive account deposit', 3, 1000, inactive, True),
        ):
            IncomeSchedule.objects.create(name=name, account=account, frequency=IncomeSchedule.ONCE,
                                          first_on=self.today + timedelta(days=offset), net_cents=cents, active=active)

        self.client.force_login(self.owner)
        forecast_url = reverse('forecast', query={'days': 30})
        with patch('django.utils.timezone.localdate', return_value=self.today):
            overview = self.client.get(reverse('dashboard'))

        self.assertContains(overview, 'Expected income deposits')
        self.assertContains(overview, f'href="{forecast_url}"')
        self.assertContains(overview, 'Synthetic payroll', count=4)
        self.assertContains(overview, '$125.00', count=4)
        self.assertContains(overview, 'Unpriced deposit')
        self.assertContains(overview, 'Last day deposit')
        self.assertContains(overview, '<div class="event-value deposit-amount">$125.00'
                            '<small>Projected checking balance $375.00</small></div>', html=True)
        self.assertEqual(
            [(schedule.name, (on - self.today).days, balance)
             for schedule, on, balance in overview.context['expected_deposits']],
            [('Synthetic payroll', 0, 37500), ('Today second deposit', 0, 39000), ('Unpriced deposit', 1, 37750),
             ('Synthetic payroll', 14, 50250), ('Synthetic payroll', 21, 61500), ('Synthetic payroll', 28, 72750),
             ('Last day deposit', 29, 71500)],
        )
        for name in ('Outside forecast', 'Past expected deposit', 'Paused deposit', 'Inactive account deposit'):
            self.assertNotContains(overview, name)

    def test_overview_marks_checking_forecast_unavailable_with_missing_balance_or_deposit_amount(self):
        payday = self.today + timedelta(days=1)
        IncomeSchedule.objects.create(name='Unknown deposit', account=self.bank, first_on=self.today,
                                      frequency=IncomeSchedule.ONCE)
        IncomeSchedule.objects.create(name='Known deposit', account=self.bank, first_on=payday, net_cents=1000,
                                      frequency=IncomeSchedule.ONCE)
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            self.assertContains(self.client.get(reverse('dashboard')), 'Checking forecast unavailable', count=2)
            IncomeSchedule.objects.filter(name='Unknown deposit').update(net_cents=0)
            self.assertContains(self.client.get(reverse('dashboard')), 'Projected checking balance $110.00')
            Account.objects.create(name='Checking without a balance', kind='checking')
            self.assertContains(self.client.get(reverse('dashboard')), 'Checking forecast unavailable', count=2)

    def test_overview_cash_to_pay_uses_checking_first_when_it_covers_payments(self):
        savings = Account.objects.create(name='Synthetic savings', kind='savings', balance_cents=80000,
                                         balance_as_of=self.today)
        Account.objects.create(name='Second checking', kind='checking', balance_cents=6000, balance_as_of=self.today)
        bill = self.bill('Synthetic bill', 15000, self.today, funding=savings)
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            page = self.client.get(reverse('dashboard'))
        self.assertEqual((page.context['checking_to_pay'], page.context['savings_needed']), (15000, 0))
        self.assertContains(page, '<strong>$150.00</strong>', html=True)
        self.assertNotContains(page, 'Savings needed')
        bill.refresh_from_db()
        self.assertEqual(bill.funding, savings)

    def test_overview_cash_to_pay_shows_savings_needed_before_payday(self):
        savings = Account.objects.create(name='Synthetic savings', kind='savings', balance_cents=100000,
                                         balance_as_of=self.today)
        self.bill('Synthetic bill before payday', 15000, self.today)
        self.bill('Synthetic bill after payday', 8000, self.today + timedelta(days=1), route=Route.CASH)
        self.bill('Synthetic card-funded purchase', 9000, self.today, route=Route.CARD)
        IncomeSchedule.objects.create(name='Synthetic checking payday', account=self.bank, first_on=self.today,
                                      frequency=IncomeSchedule.ONCE, net_cents=20000)
        IncomeSchedule.objects.create(name='Synthetic savings deposit', account=savings, first_on=self.today,
                                      frequency=IncomeSchedule.ONCE, net_cents=25000)
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            page = self.client.get(reverse('dashboard'))
        self.assertEqual((page.context['cash_to_pay'], page.context['checking_to_pay'], page.context['savings_needed']),
                         (23000, 18000, 5000))
        self.assertContains(page, '<strong>$180.00</strong>', html=True)
        self.assertContains(page, 'Savings needed $50.00')
        self.assertContains(page, '$230.00 total for November bills and card payments')

    def test_overview_cash_to_pay_uses_scheduled_dates_and_projected_savings_transfers(self):
        self.bank.balance_cents = 4000
        self.bank.save(update_fields=['balance_cents'])
        savings = Account.objects.create(name='Synthetic savings', kind='savings')
        SavingsTransferRule.objects.create(source=self.bank, destination=savings, percent=Decimal('30'),
                                           starts_on=self.today)
        IncomeSchedule.objects.create(name='Synthetic payday', account=self.bank, first_on=self.today,
                                      frequency=IncomeSchedule.ONCE, net_cents=10000,
                                      participates_in_savings_transfers=True)
        bill = self.bill('Synthetic bill', 16000, self.today + timedelta(days=1))
        posted = Payment(destination=self.card, funding=self.bank, amount_cents=2000, state=PaymentState.POSTED,
                         posted_on=self.today)
        scheduled = Payment(destination=self.card, funding=self.bank, amount_cents=6000, state=PaymentState.SCHEDULED,
                            scheduled_on=self.today)
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            record_payment(posted, [(bill, 2000)], self.today)
            record_payment(scheduled, [(bill, 6000)], self.today)
            page = self.client.get(reverse('dashboard'))
        self.assertEqual((page.context['cash_to_pay'], page.context['checking_to_pay'], page.context['savings_needed']),
                         (14000, 11000, 3000))

    def test_overview_cash_to_pay_keeps_total_when_checking_forecast_is_unavailable(self):
        bill = self.bill('Synthetic bill', 14000, self.today + timedelta(days=1))
        IncomeSchedule.objects.create(name='Synthetic payday', account=self.bank, first_on=self.today,
                                      frequency=IncomeSchedule.ONCE)
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            page = self.client.get(reverse('dashboard'))
            self.assertEqual(page.context['cash_to_pay'], 14000)
            self.assertIsNone(page.context['savings_needed'])
            self.assertContains(page, 'Checking forecast unavailable')
            self.assertNotContains(page, 'Savings needed')

            IncomeSchedule.objects.all().delete()
            bill.due_on = None
            bill.save(update_fields=['due_on'])
            self.assertIsNone(self.client.get(reverse('dashboard')).context['savings_needed'])

            bill.due_on = self.today
            bill.save(update_fields=['due_on'])
            self.bank.balance_as_of = None
            self.bank.save(update_fields=['balance_as_of'])
            self.assertIsNone(self.client.get(reverse('dashboard')).context['savings_needed'])

    def test_forecast_detects_shortfall_before_deposit_and_counts_a_split_payment_once(self):
        payday = self.today + timedelta(days=3)
        IncomeSchedule.objects.create(name='Synthetic payday', account=self.bank, first_on=payday, net_cents=20000)
        first = self.bill('Statement remainder', 7000, payday)
        second = self.bill('Other settlement', 5000, payday)
        self.bill('Paid by credit card', 67000, payday, route=Route.CARD, funding=None)
        self.bill('Excluded tracker entry', 90000, payday, not_applicable=True)
        self.bill('Inactive creditor', 90000, payday, account=Account.objects.create(name='Inactive', active=False))
        payment = Payment(destination=self.card, funding=self.bank, amount_cents=8000, state=PaymentState.SCHEDULED,
                          scheduled_on=self.today + timedelta(days=1))
        record_payment(payment, [(first, 3000), (second, 5000)], self.today)
        reports, unassigned = cash_forecast(self.today, payday)
        self.assertFalse(unassigned)
        self.assertEqual(len(reports), 1)
        report = reports[0]
        self.assertEqual(report['expenses'], 12000)
        self.assertEqual(report['shortfall'], (payday, -2000))
        self.assertEqual(report['closing'], 18000)
        self.assertEqual(report['rows'][-1][1:], (-2000, 18000))
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            page = self.client.get(reverse('forecast'))
            self.assertContains(page, 'Projected shortfall')
            self.assertContains(page, '-$20.00')
            self.assertContains(page, 'Before deposit')
            self.assertNotContains(page, 'Paid by credit card')

    def test_receipt_updates_the_projection_without_counting_expected_deposit_twice(self):
        self.bank.balance_as_of = self.today - timedelta(days=8)
        self.bank.save(update_fields=['balance_as_of'])
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            result = self.client.post(reverse('income_new'), {
                'name': 'Synthetic payroll', 'account': self.bank.pk, 'frequency': 'weekly',
                'first_on': self.today.isoformat(), 'net': '250', 'active': 'on',
            })
            self.assertRedirects(result, reverse('income'))
            schedule = IncomeSchedule.objects.get()
            deposit_url = reverse('income_receive', args=[schedule.pk, self.today.isoformat()])
            receipt_payload = {'received_on': self.today.isoformat(), 'net': '235'}
            self.assertRedirects(self.client.post(deposit_url, receipt_payload), reverse('income'))
            self.assertRedirects(self.client.post(deposit_url, receipt_payload), reverse('income'))
            self.assertContains(self.client.get(reverse('income')), '$235.00')
        self.assertEqual(IncomeReceipt.objects.count(), 1)
        self.bill('Unpriced expense', None, self.today)
        self.bill('Undated expense', 500, None)
        self.bill('Missing funding', 500, self.today, funding=None)
        current = self.bill('Posted after balance date', 1400, self.today)
        record_payment(Payment(destination=self.card, funding=self.bank, amount_cents=1400, state=PaymentState.POSTED,
                               posted_on=self.today - timedelta(days=1)), [(current, 1400)], self.today)
        reports, unassigned = cash_forecast(self.today, self.today + timedelta(days=7))
        report = reports[0]
        self.assertEqual(report['opening'], 32100)
        self.assertEqual(report['income'], 25000)
        self.assertTrue(report['stale'])
        self.assertEqual(report['unknown'], 1)
        self.assertEqual(report['issues'][0][0], 'Undated expense')
        self.assertEqual(unassigned[0][0], 'Missing funding')
        self.bank.balance_as_of = self.today
        self.bank.balance_cents = 32100
        self.bank.save(update_fields=['balance_as_of', 'balance_cents'])
        self.assertEqual(cash_forecast(self.today, self.today)[0][0]['opening'], 32100)

    def test_posted_income_replaces_an_early_deposit_in_every_forecast(self):
        self.bank.balance_as_of = self.today - timedelta(days=1)
        self.bank.save(update_fields=['balance_as_of'])
        payday = self.today + timedelta(days=3)
        next_payday = payday + timedelta(days=7)
        schedule = IncomeSchedule.objects.create(name='Synthetic payroll', account=self.bank, first_on=payday,
                                                 net_cents=25000, participates_in_savings_transfers=True)
        savings = Account.objects.create(name='Synthetic savings', kind='savings')
        SavingsTransferRule.objects.create(source=self.bank, destination=savings, percent=Decimal('10'),
                                           starts_on=self.today)
        self.client.force_login(self.owner)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            result = self.client.post(reverse('transaction_new'), {
                'posted_on': self.today.isoformat(), 'account': self.bank.pk, 'description': 'Synthetic paycheck',
                'amount': '225', 'kind': TransactionKind.EARNED,
            })
            self.assertEqual(result.status_code, 302)
            income = self.client.get(reverse('income'))
            self.assertNotIn((schedule, payday), income.context['upcoming'])
            self.assertIn((schedule, next_payday), income.context['upcoming'])
            overview = self.client.get(reverse('dashboard'))
            self.assertNotIn(payday, [on for _, on, _ in overview.context['expected_deposits']])
            self.assertEqual(overview.context['expected_deposits'][0], (schedule, next_payday, 57500))

        report = cash_forecast(self.today, next_payday)[0][0]
        self.assertEqual(report['opening'], 32500)
        self.assertEqual([(flow.on, flow.cents) for flow, _, _ in report['rows']],
                         [(next_payday, 25000), (next_payday, -2500)])
        self.bank.balance_as_of = self.today
        self.bank.balance_cents = 32500
        self.bank.save(update_fields=['balance_as_of', 'balance_cents'])
        self.assertEqual(cash_forecast(self.today, next_payday)[0][0]['opening'], 32500)
        self.assertFalse(IncomeReceipt.objects.exists())

    def test_only_close_posted_income_clears_a_late_expected_deposit(self):
        past_payday = self.today - timedelta(days=2)
        payroll = IncomeSchedule.objects.create(name='Late payroll', account=self.bank, first_on=past_payday,
                                                net_cents=20000)
        for name, offset, cents in (('Too far', 4, 30000), ('Too different', 1, 40000), ('Refund', 1, 50000),
                                    ('Other account', 1, 60000), ('Future transaction', 1, 70000), ('Unknown', 1, None)):
            IncomeSchedule.objects.create(name=name, account=self.bank, frequency=IncomeSchedule.ONCE,
                                          first_on=self.today + timedelta(days=offset), net_cents=cents)
        savings = Account.objects.create(name='Other account', kind='savings')
        for amount, kind, account, on in (
            (20500, TransactionKind.OTHER_INCOME, self.bank, self.today),
            (30000, TransactionKind.EARNED, self.bank, self.today),
            (35999, TransactionKind.EARNED, self.bank, self.today),
            (50000, TransactionKind.REFUND, self.bank, self.today),
            (60000, TransactionKind.EARNED, savings, self.today),
            (70000, TransactionKind.EARNED, self.bank, self.today + timedelta(days=1)),
        ):
            TransactionEntry.objects.create(account=account, posted_on=on, description='Synthetic transaction',
                                            kind=kind, amount_cents=amount)
        with patch('django.utils.timezone.localdate', return_value=self.today):
            deposits = upcoming_income(past_payday, self.today + timedelta(days=5))
        self.assertEqual(len(deposits), 7)
        self.assertEqual([on for source, on in deposits if source == payroll], [past_payday + timedelta(days=7)])

    def test_posted_income_matches_once_and_respects_explicit_receipts(self):
        self.bank.balance_as_of = self.today - timedelta(days=2)
        self.bank.save(update_fields=['balance_as_of'])
        payday = self.today + timedelta(days=1)
        first = IncomeSchedule.objects.create(name='First payroll', account=self.bank, first_on=payday,
                                              net_cents=20000)
        second = IncomeSchedule.objects.create(name='Second payroll', account=self.bank, first_on=payday,
                                               net_cents=20000)
        entry = TransactionEntry.objects.create(account=self.bank, posted_on=self.today, description='Synthetic payroll',
                                               kind=TransactionKind.EARNED, amount_cents=20000)
        self.assertEqual(cash_forecast(self.today, payday)[0][0]['income'], 40000)

        second.net_cents = 21000
        second.save(update_fields=['net_cents'])
        TransactionEntry.objects.create(account=self.bank, posted_on=self.today - timedelta(days=1),
                                        description='Another synthetic transaction', kind=TransactionKind.EARNED,
                                        amount_cents=20000)
        report = cash_forecast(self.today, payday)[0][0]
        self.assertEqual((report['opening'], report['income']), (30000, 21000))
        self.assertEqual([flow.label for flow, _, _ in report['rows']], [second.name])

        receipt = IncomeReceipt.objects.create(schedule=first, account=self.bank, expected_on=payday,
                                              received_on=self.today, net_cents=20000)
        report = cash_forecast(self.today, payday)[0][0]
        self.assertEqual((report['opening'], report['income']), (30000, 21000))
        entry.receipt = receipt
        entry.save(update_fields=['receipt'])
        report = cash_forecast(self.today, payday)[0][0]
        self.assertEqual((report['opening'], report['income']), (30000, 21000))

    def test_monthly_income_clamps_dates_and_round_trips_receipts(self):
        schedule = IncomeSchedule.objects.create(name='Synthetic monthly', account=self.bank, frequency=Frequency.MONTHLY,
                                                 first_on=date(2024, 1, 31), ends_on=date(2024, 3, 31), net_cents=2000)
        self.assertEqual(list(income_dates(schedule, date(2024, 2, 1), date(2024, 4, 30))),
                         [date(2024, 2, 29), date(2024, 3, 31)])
        on = date(2024, 2, 29)
        receipt = IncomeReceipt.objects.create(schedule=schedule, account=self.bank, expected_on=on, received_on=on,
                                               net_cents=1900)
        exported = json.dumps(json_export(), default=str)
        receipt.delete()
        schedule.delete()
        Account.objects.all().delete()
        self.assertEqual(json_import(exported), 4)
        restored = IncomeReceipt.objects.get()
        self.assertEqual((restored.schedule.name, restored.account.name, restored.net_cents),
                         ('Synthetic monthly', 'Synthetic checking', 1900))
        self.assertFalse(restored.schedule.participates_in_savings_transfers)
        earlier = json.loads(exported)
        earlier['version'] = 4
        for row in earlier['records']:
            if row['model'] == 'ledger.incomeschedule':
                del row['fields']['participates_in_savings_transfers']
        restored.delete()
        IncomeSchedule.objects.all().delete()
        Account.objects.all().delete()
        json_import(json.dumps(earlier))
        self.assertTrue(IncomeSchedule.objects.get().participates_in_savings_transfers)

    def test_savings_transfer_reprojects_both_accounts_using_the_confirmed_deposit(self):
        savings = Account.objects.create(name='Synthetic savings', kind='savings', balance_cents=2000,
                                         balance_as_of=self.today - timedelta(days=1))
        self.bank.balance_as_of = savings.balance_as_of
        self.bank.save(update_fields=['balance_as_of'])
        schedule = IncomeSchedule.objects.create(name='Test payday', account=self.bank, first_on=self.today,
                                                 net_cents=12500, participates_in_savings_transfers=True)
        self.client.force_login(self.owner)
        form_url = reverse('savings_transfer_new')
        form_data = {'source': self.bank.pk, 'destination': savings.pk, 'percent': '10',
                     'starts_on': self.today.isoformat(), 'active': 'on'}
        self.assertRedirects(self.client.post(form_url, form_data), reverse('income', fragment='savings-transfers'))
        self.assertContains(self.client.post(form_url, form_data), 'Pause the existing savings transfer')
        rule = SavingsTransferRule.objects.get()

        forecast = {report['account'].pk: report for report in cash_forecast(self.today, self.today)[0]}
        checking, saved = forecast[self.bank.pk], forecast[savings.pk]
        self.assertEqual([flow.cents for flow, _, _ in checking['rows']], [12500, -1250])
        self.assertEqual([flow.cents for flow, _, _ in saved['rows']], [1250])
        self.assertEqual((checking['income'], checking['expenses'], saved['income']), (12500, 0, 0))
        self.assertIsNone(checking['shortfall'])

        record = reverse('income_receive', args=[schedule.pk, self.today.isoformat()])
        with patch('django.utils.timezone.localdate', return_value=self.today):
            payload = {'received_on': self.today.isoformat(), 'net': '100.05'}
            self.assertRedirects(self.client.post(record, payload), reverse('income'))
            self.assertRedirects(self.client.post(record, payload), reverse('income'))
            self.assertContains(self.client.get(reverse('income')), '$10.01 to Synthetic savings')
        self.assertEqual(DepositSavingsTransfer.objects.count(), 1)
        forecast = {report['account'].pk: report for report in cash_forecast(self.today, self.today)[0]}
        self.assertEqual(forecast[self.bank.pk]['opening'], 19004)
        self.assertEqual(forecast[savings.pk]['opening'], 3001)
        self.assertEqual(forecast[self.bank.pk]['rows'], [])

        rule.percent = Decimal('15')
        rule.save(update_fields=['percent'])
        savings.balance_cents = 3001
        savings.balance_as_of = self.today
        savings.save(update_fields=['balance_cents', 'balance_as_of'])
        with patch('django.utils.timezone.localdate', return_value=self.today):
            self.assertRedirects(self.client.post(record, {**payload, 'net': '120.00'}), reverse('income'))
        self.assertEqual(DepositSavingsTransfer.objects.get().amount_cents, 1200)
        forecast = {report['account'].pk: report for report in cash_forecast(self.today, self.today)[0]}
        self.assertEqual(forecast[self.bank.pk]['opening'], 20800)
        self.assertEqual(forecast[savings.pk]['opening'], 3001)

    def test_savings_participation_is_set_per_income_source(self):
        savings = Account.objects.create(name='Test savings', kind='savings')
        SavingsTransferRule.objects.create(source=self.bank, destination=savings, percent=Decimal('10'), starts_on=self.today)
        self.client.force_login(self.owner)
        form = {'account': self.bank.pk, 'frequency': 'weekly', 'first_on': self.today.isoformat(),
                'net': '100', 'active': 'on'}
        self.assertRedirects(self.client.post(reverse('income_new'), {**form, 'name': 'Extra income'}), reverse('income'))
        self.assertRedirects(self.client.post(reverse('income_new'), {
            **form, 'name': 'Paycheck', 'participates_in_savings_transfers': 'on',
        }), reverse('income'))
        reports = {report['account'].pk: report for report in cash_forecast(self.today, self.today)[0]}
        self.assertEqual(reports[self.bank.pk]['income'], 20000)
        self.assertEqual([flow.cents for flow, _, _ in reports[savings.pk]['rows']], [1000])

        with patch('django.utils.timezone.localdate', return_value=self.today):
            for schedule in IncomeSchedule.objects.all():
                record = reverse('income_receive', args=[schedule.pk, self.today.isoformat()])
                self.assertRedirects(self.client.post(record, {'received_on': self.today.isoformat(), 'net': '110'}),
                                     reverse('income'))
        self.assertEqual(DepositSavingsTransfer.objects.get().receipt.schedule.name, 'Paycheck')
        paycheck = IncomeSchedule.objects.get(name='Paycheck')
        self.assertRedirects(self.client.post(reverse('income_edit', args=[paycheck.pk]), {**form, 'name': paycheck.name}),
                             reverse('income'))
        week = self.today + timedelta(days=7)
        reports = {report['account'].pk: report for report in cash_forecast(week, week)[0]}
        self.assertEqual(reports[savings.pk]['rows'], [])
        self.assertEqual(DepositSavingsTransfer.objects.get().amount_cents, 1100)


@override_settings(SECURE_SSL_REDIRECT=False)
class LedgerTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.month = month_of(self.today)
        self.issuer = Account.objects.create(name='Synthetic card', kind='credit')
        self.bank = Account.objects.create(name='Synthetic checking', kind='checking')

    def obligation(self, cents=10000, **kwargs):
        return Obligation.objects.create(account=self.issuer, label='Synthetic bill', route=Route.SETTLEMENT,
                                         billing_month=self.month, confirmed_cents=cents, **kwargs)

    def payment(self, amount, state, token=None):
        return Payment(token=token or uuid.uuid4(), destination=self.issuer, funding=self.bank, amount_cents=amount,
                       state=state, posted_on=self.today if state == PaymentState.POSTED else None,
                       scheduled_on=self.today if state == PaymentState.SCHEDULED else None)

    def test_statement_records_source_and_supplies_only_its_linked_obligation_target(self):
        due = self.today + timedelta(days=2)
        item = self.obligation(cents=32000, due_on=due, source_unverified=True)
        unrelated = self.obligation(cents=29000, due_on=due)
        other_account_item = self.obligation(cents=9000, due_on=due)
        Obligation.objects.filter(pk=other_account_item.pk).update(account=self.bank)
        self.client.force_login(get_user_model().objects.create_user('statement-owner'))
        new = reverse('statement_new', args=[self.issuer.pk])
        listing = reverse('statements', args=[self.issuer.pk])
        fields = {'closed_on': str(self.today), 'due_on': str(due), 'source': 'Synthetic December statement',
                  'balance': '320', 'minimum': '20', 'interest_saving': '110'}
        invalid = self.client.post(new, {**fields, 'obligation': other_account_item.pk})
        self.assertEqual(invalid.status_code, 200)
        self.assertFalse(CardStatement.objects.exists())
        saved = self.client.post(new, {**fields, 'obligation': item.pk})
        self.assertRedirects(saved, listing)
        duplicate = self.client.post(new, fields)
        self.assertContains(duplicate, 'A statement already exists for this closing date.')
        statement = CardStatement.objects.get()
        self.assertEqual((statement.balance_cents, statement.minimum_cents, statement.interest_saving_cents), (32000, 2000, 11000))
        self.assertContains(self.client.get(listing), statement.source)
        self.assertContains(self.client.get(reverse('dashboard')), '$110.00')
        self.assertContains(self.client.get(reverse('tracker')), '$110.00')
        self.assertEqual(position(unrelated, self.today).target, 29000)
        record_payment(self.payment(3000, PaymentState.POSTED), [(item, 3000)])
        self.assertEqual(position(item, self.today).remaining, 8000)
        item.interest_target_cents = 15000
        item.save(update_fields=['interest_target_cents'])
        self.assertEqual(position(item, self.today).remaining, 12000)
        self.assertContains(self.client.get(reverse('export_data', args=['statements'])), statement.source)

    def test_separate_agreement_balances_and_deadlines_on_one_card(self):
        today = date(2026, 11, 28)
        definition = Definition.objects.create(name='Synthetic statement cycle')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=month_of(today),
                            route=Route.SETTLEMENT, dates={'due': {'day': 10, 'offset': 0}})
        self.issuer.balance_cents = 250000
        self.issuer.balance_as_of = today
        self.issuer.save()
        self.client.force_login(get_user_model().objects.create_user('agreement-owner'))
        add = reverse('promotion_new', args=[self.issuer.pk])
        listing = reverse('promotions', args=[self.issuer.pk])
        fields = {'expires_on': '2027-02-10', 'definition': definition.pk}
        with patch('django.utils.timezone.localdate', return_value=today):
            self.assertRedirects(self.client.post(add, {**fields, 'balance': '900'}), listing)
            equal_pay = {**fields, 'kind': 'equal_pay', 'balance': '250'}
            self.assertContains(self.client.post(add, equal_pay), 'Enter the issuer’s installment for Equal Pay.')
            self.assertRedirects(self.client.post(add, {**equal_pay, 'installment': '100'}), listing)
            deferred = {**fields, 'kind': 'deferred_interest', 'balance': '1200', 'target_on': '2027-01-10'}
            self.assertRedirects(self.client.post(add, deferred), listing)
            overview = self.client.get(listing)
            self.assertContains(overview, '$800.00 in promotional installments and $150.00 outside promotions')
            self.assertContains(overview, 'Contractual installment <strong>$100.00</strong>')
            self.assertContains(overview, 'Early target Jan 10, 2027')
            self.assertContains(overview, '$600.00 per due date')
            promo = self.issuer.promotions.get(kind=PromotionKind.EQUAL_PAY)
            promo.installment_cents = 7000
            self.assertEqual(promotion_payoff(promo, today)['shortfall'], 4000)
            generate_through(date(2027, 2, 1))
            final = Obligation.objects.get(definition=definition, billing_month=date(2027, 2, 1))
            self.assertEqual(position(final, today).target, 75000)
        with patch('django.utils.timezone.localdate', return_value=date(2027, 1, 11)):
            overview = self.client.get(listing)
            self.assertContains(overview, 'Early target passed')
            self.assertContains(overview, 'Expires in 30 days')

    def test_generation_clamps_leap_days_and_keeps_billing_month(self):
        definition = Definition.objects.create(name='Monthly card')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=date(2023, 1, 1),
                            dates={'due': {'day': 31, 'offset': 0}, 'close': {'day': 31, 'offset': -1}})
        generate_through(date(2024, 3, 1))
        generate_through(date(2024, 3, 1))
        items = Obligation.objects.filter(definition=definition)
        self.assertEqual(items.count(), 15)
        self.assertEqual(items.get(billing_month=date(2023, 2, 1)).due_on, date(2023, 2, 28))
        self.assertEqual(items.get(billing_month=date(2024, 2, 1)).due_on, date(2024, 2, 29))
        self.assertEqual(items.get(billing_month=date(2023, 1, 1)).closes_on, date(2022, 12, 31))

    def test_dated_schedules_create_separate_tracker_rows_and_stay_on_cadence(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        new_rule = reverse('definition_new')
        monthly_form = self.client.get(new_rule).context['form']
        self.assertIn('data-recurrence-hidden', monthly_form.fields['first_due_on'].widget.attrs)
        self.assertNotIn('data-recurrence-hidden', monthly_form.fields['due_day'].widget.attrs)
        fields = {'name': 'Weekly synthetic bill', 'account': self.issuer.pk, 'active': 'on', 'route': Route.CASH,
                  'expected': '25.00', 'end_month': '2024-02'}
        response = self.client.post(new_rule, {**fields, 'frequency': Frequency.WEEKLY})
        self.assertFormError(response.context['form'], 'first_due_on', 'Enter the first due date for this schedule.')
        self.assertFalse(Rule.objects.exists())

        for name, frequency in (('Weekly synthetic bill', Frequency.WEEKLY),
                                ('Biweekly synthetic bill', Frequency.BIWEEKLY)):
            response = self.client.post(new_rule, {**fields, 'name': name, 'frequency': frequency,
                                                   'first_due_on': '2023-12-28', 'due_day': 'invalid'})
            self.assertRedirects(response, reverse('definitions'))
            rule = Rule.objects.get(definition__name=name)
            self.assertEqual(rule.frequency, frequency)
            self.assertEqual(rule.effective_month, date(2023, 12, 1))
            self.assertEqual(rule.dates, {})

        generate_through(date(2024, 3, 1))
        tracker = self.client.get(reverse('tracker'), {'month': '2024-02'})
        self.assertEqual(tracker.status_code, 200)
        rows = tracker.context['rows']
        weekly = [row['item'] for row in rows if row['item'].label == 'Weekly synthetic bill']
        biweekly = [row['item'] for row in rows if row['item'].label == 'Biweekly synthetic bill']
        self.assertEqual([item.due_on.day for item in weekly], [1, 8, 15, 22, 29])
        self.assertEqual([item.due_on.day for item in biweekly], [8, 22])
        self.assertEqual([item.due_on for item in weekly], [item.occurrence_on for item in weekly])
        self.assertEqual(next(group['estimate'] for group in tracker.context['groups'] if group['route'] == Route.CASH), 17500)
        self.assertFalse(Obligation.objects.filter(billing_month__gte=date(2024, 3, 1)).exists())
        self.assertEqual(Obligation.objects.filter(billing_month=date(2024, 1, 1)).count(), 6)

        quick_payment(weekly[0].pk, uuid.uuid4(), 2500)
        weekly[0].refresh_from_db()
        self.assertEqual(position(weekly[0], self.today).label, 'Paid')
        self.assertEqual(position(weekly[1], self.today).remaining, 2500)

    def test_cadence_change_preserves_overrides_without_regenerating_their_original_dates(self):
        current = date(2026, 12, 1)
        following = date(2027, 1, 1)
        anchor = date(2026, 12, 31)
        definition = Definition.objects.create(name='Synthetic schedule')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=current,
                            frequency=Frequency.WEEKLY, first_due_on=anchor, expected_cents=500)
        generate_through(following)
        overridden = Obligation.objects.get(definition=definition, occurrence_on=date(2027, 1, 21))
        overridden.edited = True
        overridden.due_on = date(2027, 1, 22)
        overridden.save()

        Rule.objects.create(definition=definition, account=self.issuer, effective_month=following,
                            frequency=Frequency.BIWEEKLY, first_due_on=anchor, expected_cents=800)
        refresh_future(definition, current)
        generate_through(following)

        active = Obligation.objects.filter(definition=definition, retired=False)
        self.assertEqual(list(active.values_list('due_on', 'expected_cents')),
                         [(anchor, 500), (date(2027, 1, 14), 800), (date(2027, 1, 22), 500), (date(2027, 1, 28), 800)])
        self.assertEqual(active.get(occurrence_on=date(2027, 1, 21)).pk, overridden.pk)
        self.assertTrue(Obligation.objects.get(definition=definition, occurrence_on=date(2027, 1, 7)).retired)

    def test_rule_changes_preserve_history_and_manual_overrides(self):
        definition = Definition.objects.create(name='Monthly card')
        prior, next_month, last = [shift_month(self.month, offset) for offset in (-1, 1, 2)]
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=prior, expected_cents=100)
        generate_through(last)
        overridden = Obligation.objects.get(definition=definition, billing_month=last)
        overridden.edited, overridden.expected_cents = True, 500
        overridden.save()
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=next_month, expected_cents=800)
        refresh_future(definition, self.month)
        self.assertEqual(Obligation.objects.get(definition=definition, billing_month=prior).expected_cents, 100)
        self.assertEqual(Obligation.objects.get(definition=definition, billing_month=self.month).expected_cents, 100)
        self.assertEqual(Obligation.objects.get(definition=definition, billing_month=next_month).expected_cents, 800)
        overridden.refresh_from_db()
        self.assertEqual(overridden.expected_cents, 500)

    def test_payoff_uses_remaining_due_days_and_rounds_up(self):
        promotion = Promotion(account=self.issuer, expires_on=date(2028, 3, 31),
                              balance_cents=100001, monthly_due_day=31)
        plan = promotion_payoff(promotion, date(2028, 1, 31))
        self.assertEqual(plan['dates'], [date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 31)])
        self.assertEqual(plan['amount'], 33334)
        promotion.starts_on = date(2028, 2, 29)
        self.assertEqual(promotion_payoff(promotion, date(2028, 1, 31))['dates'], [date(2028, 2, 29), date(2028, 3, 31)])
        self.assertEqual(promotion_payoff(promotion, date(2028, 2, 1))['amount'], 50001)
        self.assertEqual(promotion_payoff(promotion, date(2028, 3, 31))['amount'], 100001)
        self.assertEqual(promotion_payoff(promotion, date(2028, 4, 1))['status'], 'expired')
        promotion.expires_on = date(2028, 3, 30)
        self.assertEqual(promotion_payoff(promotion, date(2028, 3, 1))['status'], 'no_dates')
        self.assertEqual(promotion_payoff(promotion, date(2028, 3, 30))['status'], 'last_day')
        promotion.balance_cents = 0
        self.assertEqual(promotion_payoff(promotion, date(2028, 4, 1))['status'], 'paid')

    def test_payoff_projects_card_due_dates_and_respects_tracker_override(self):
        start = date(2026, 12, 1)
        promotion = Promotion(account=self.issuer, expires_on=date(2027, 2, 5), balance_cents=9900)
        definition = Definition.objects.create(name='Synthetic card due dates')
        self.assertEqual(promotion_payoff(promotion, start)['status'], 'needs_schedule')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=date(2026, 11, 1),
                            dates={'due': {'day': 5, 'offset': 1}, 'autopay': {'day': 4, 'offset': 1}})
        Obligation.objects.create(definition=definition, account=self.issuer, billing_month=start,
                                  due_on=date(2027, 1, 7), label='Synthetic date override', edited=True)
        plan = promotion_payoff(promotion, start)
        self.assertEqual(plan['dates'], (date(2026, 12, 5), date(2027, 1, 7), date(2027, 2, 5)))
        self.assertEqual(plan['amount'], 3300)
        self.assertEqual(Obligation.objects.count(), 1)

        other = Definition.objects.create(name='Another monthly schedule')
        Rule.objects.create(definition=other, account=self.issuer, effective_month=start,
                            dates={'due': {'day': 12, 'offset': 0}})
        self.assertEqual(promotion_payoff(promotion, start)['status'], 'needs_schedule')

    def test_card_promotion_forms_keep_balance_separate_and_support_editing(self):
        self.issuer.balance_cents = 100001
        self.issuer.balance_as_of = date(2026, 12, 15)
        self.issuer.save()
        edit = reverse('promotion_new', args=[self.issuer.pk])
        listing = reverse('promotions', args=[self.issuer.pk])
        self.assertEqual(self.client.get(listing).status_code, 302)
        self.client.force_login(get_user_model().objects.create_user('owner'))

        with patch('ledger.views.timezone.localdate', return_value=date(2026, 12, 20)):
            self.assertContains(self.client.get(reverse('accounts')), listing)
            self.assertEqual(self.client.get(reverse('promotions', args=[self.bank.pk])).status_code, 404)
            response = self.client.get(edit)
            self.assertEqual(str(response.context['form']['balance'].value()), '1000.01')
            self.assertIn('no-store', response['Cache-Control'])
            result = self.client.post(edit, {'name': 'Intro offer', 'balance': '1000.01', 'expires_on': '2027-03-10',
                                            'monthly_due_day': '10'})
            self.assertRedirects(result, listing)
            saved = self.issuer.promotions.get()
            self.assertEqual(saved.balance_as_of, self.issuer.balance_as_of)
            self.assertContains(self.client.get(listing), '$333.34')
            self.assertIsNone(self.client.get(edit).context['form']['balance'].value())

            result = self.client.post(edit, {'name': 'Separate offer', 'balance': '95', 'expires_on': '2027-02-01',
                                            'monthly_due_day': '10'})
            self.assertRedirects(result, listing)
            self.assertContains(self.client.get(listing), '$95.00')
            result = self.client.post(reverse('promotion_edit', args=[self.issuer.pk, saved.pk]), {
                'name': saved.name, 'balance': '900', 'expires_on': '2027-03-10', 'monthly_due_day': '10',
            })
            self.assertRedirects(result, listing)
            self.assertContains(self.client.get(listing), '$300.00')
            saved.refresh_from_db()
            self.assertEqual(saved.balance_as_of, date(2026, 12, 20))
            self.issuer.refresh_from_db()
            self.assertEqual(self.issuer.balance_cents, 100001)

    def test_linked_payoff_uses_current_card_balance_in_tracker_and_obligation(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 1, 1)
        definition = Definition.objects.create(name='Synthetic linked card')
        other = Definition.objects.create(name='Another account schedule')
        due = {'due': {'day': 10, 'offset': 0}}
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=today, dates=due,
                            route=Route.SETTLEMENT, expected_cents=100001)
        Rule.objects.create(definition=other, account=self.bank, effective_month=today, dates=due)
        self.issuer.balance_cents, self.issuer.balance_as_of = 100001, today
        self.issuer.save()
        generate_through(date(2027, 4, 1))
        obligation = Obligation.objects.get(definition=definition, billing_month=today)
        obligation.interest_target_cents = 1250
        obligation.save()
        obligation_url = reverse('obligation_edit', args=[obligation.pk])
        add = reverse('promotion_new', args=[self.issuer.pk])
        plans = reverse('promotions', args=[self.issuer.pk])
        account = reverse('account_edit', args=[self.issuer.pk])
        tracker = reverse('tracker', query={'month': '2027-01'})
        fields = {'name': 'Synthetic live offer', 'expires_on': '2027-04-10', 'use_account_balance': 'on'}

        with patch('ledger.views.timezone.localdate', return_value=today):
            self.assertEqual(self.client.post(add, {**fields, 'definition': other.pk}).status_code, 200)
            self.assertFalse(Promotion.objects.exists())
            self.assertRedirects(self.client.post(add, {**fields, 'definition': definition.pk}), plans)
            promotion = self.issuer.promotions.get()
            self.assertTrue(promotion.use_account_balance)
            self.assertEqual(promotion.definition, definition)
            self.assertContains(self.client.get(plans), '$250.01')
            self.assertContains(self.client.get(tracker), '<strong>$250.01</strong><small>Interest-avoidance')
            self.assertEqual(self.client.get(reverse('dashboard')).context['cash_to_pay'], 25001)
            self.assertContains(self.client.get(reverse('tracker', query={'month': '2027-04'})), 'Interest-avoidance')
            april = Obligation.objects.get(definition=definition, billing_month=date(2027, 4, 1))
            self.assertEqual(position(april, date(2027, 4, 10)).target, 100001)
            form = self.client.get(obligation_url).context['form']
            self.assertTrue(form.fields['target'].disabled)
            self.assertEqual(str(form['target'].value()), '250.01')

            result = self.client.post(obligation_url, {'label': obligation.label, 'route': Route.SETTLEMENT,
                                                       'due_on': '2027-01-10', 'target': '1.00'})
            self.assertEqual(result.status_code, 302)
            obligation.refresh_from_db()
            self.assertEqual(obligation.interest_target_cents, 1250)

            for saved, target in (('725.00', '181.25'), ('0.00', '0.00')):
                result = self.client.post(account, {'name': self.issuer.name, 'kind': 'credit', 'active': 'on',
                                                     'balance': saved, 'balance_as_of': today.isoformat()})
                self.assertRedirects(result, reverse('accounts'))
                self.assertContains(self.client.get(tracker), f'<strong>${target}</strong><small>Interest-avoidance')
            result = self.client.post(account, {'name': self.issuer.name, 'kind': 'credit', 'active': 'on',
                                                 'balance': '', 'balance_as_of': ''})
            self.assertRedirects(result, reverse('accounts'))
            self.assertContains(self.client.get(plans), 'Enter the card balance')
            self.assertContains(self.client.get(tracker), '<strong>$12.50</strong><small>Interest-avoidance')
            self.assertFalse(self.client.get(obligation_url).context['form'].fields['target'].disabled)

    def test_linked_manual_promotions_add_targets_without_double_counting_a_live_balance(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 1, 1)
        definition = Definition.objects.create(name='Synthetic card due date')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=today,
                            dates={'due': {'day': 5, 'offset': 0}})
        add = reverse('promotion_new', args=[self.issuer.pk])
        plans = reverse('promotions', args=[self.issuer.pk])
        fields = {'expires_on': '2027-03-05', 'definition': definition.pk}
        with patch('ledger.views.timezone.localdate', return_value=today):
            self.assertRedirects(self.client.post(add, {**fields, 'balance': '100.00'}), plans)
            self.assertRedirects(self.client.post(add, {**fields, 'balance': '200.00'}), plans)
            result = self.client.post(add, {**fields, 'use_account_balance': 'on'})
            self.assertContains(result, 'Use separate promotional balances when linking multiple active promotions.')
            self.assertEqual(Promotion.objects.count(), 2)
            self.assertContains(self.client.get(reverse('tracker', query={'month': '2027-01'})),
                                '<strong>$100.01</strong><small>Interest-avoidance')

    def test_next_linked_target_adds_only_balance_outside_active_promotions(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 1, 1)
        definition = Definition.objects.create(name='Synthetic card statement')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=today, route=Route.SETTLEMENT,
                            dates={'due': {'day': 10, 'offset': 0}})
        self.issuer.balance_cents, self.issuer.balance_as_of = 150000, today
        self.issuer.save()
        for expiration, balance, link in ((date(2027, 3, 10), 90000, definition),
                                          (date(2027, 2, 10), 20000, definition),
                                          (date(2027, 4, 10), 30000, None),
                                          (date(2026, 12, 31), 10000, None)):
            Promotion.objects.create(account=self.issuer, definition=link, expires_on=expiration, balance_cents=balance,
                                     monthly_due_day=None if link else 10)

        with patch('ledger.views.timezone.localdate', return_value=today):
            plans = self.client.get(reverse('promotions', args=[self.issuer.pk]))
            self.assertContains(plans, '$400.00 in promotional installments and $100.00 outside promotions')
            self.assertEqual(self.client.get(reverse('dashboard')).context['cash_to_pay'], 50000)
            for month, target in (('2027-01', '$500.00'), ('2027-02', '$400.00'), ('2027-03', '$300.00')):
                tracker = self.client.get(reverse('tracker', query={'month': month}))
                self.assertContains(tracker, f'<strong>{target}</strong><small>Interest-avoidance')

            item = Obligation.objects.get(definition=definition, billing_month=today)
            quick_payment(item.pk, uuid.uuid4(), 50000)
            self.assertEqual(position(item, today).remaining, 0)
            self.assertEqual(position(item, date(2027, 1, 11)).remaining, 0)

    def test_promotion_start_defers_installments_but_keeps_regular_balance_on_next_due_date(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 1, 1)
        definition = Definition.objects.create(name='Synthetic card statement')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=today, route=Route.SETTLEMENT,
                            dates={'due': {'day': 10, 'offset': 0}})
        self.issuer.balance_cents, self.issuer.balance_as_of = 100000, today
        self.issuer.save()
        add = reverse('promotion_new', args=[self.issuer.pk])
        listing = reverse('promotions', args=[self.issuer.pk])
        fields = {'balance': '900', 'expires_on': '2027-03-10', 'definition': definition.pk}

        with patch('ledger.views.timezone.localdate', return_value=today):
            invalid = self.client.post(add, {**fields, 'starts_on': '2027-03-11'})
            self.assertFormError(invalid.context['form'], 'starts_on', 'Choose a start date on or before expiration.')
            self.assertFalse(Promotion.objects.exists())
            self.assertRedirects(self.client.post(add, {**fields, 'starts_on': '2027-02-10'}), listing)
            saved = self.issuer.promotions.get()
            self.assertEqual(saved.starts_on, date(2027, 2, 10))
            self.assertEqual(promotion_payoff(saved, today)['dates'], (date(2027, 2, 10), date(2027, 3, 10)))
            plans = self.client.get(listing)
            self.assertContains(plans, 'Starts Feb 10, 2027')
            self.assertContains(plans, '$0.00 in promotional installments and $100.00 outside promotions')
            self.assertEqual(self.client.get(reverse('dashboard')).context['cash_to_pay'], 10000)
            for month, target in (('2027-01', '$100.00'), ('2027-02', '$450.00'), ('2027-03', '$450.00')):
                tracker = self.client.get(reverse('tracker', query={'month': month}))
                self.assertContains(tracker, f'<strong>{target}</strong><small>Interest-avoidance')

    def test_interest_avoidance_drives_overview_calendar_exports_and_quick_payment(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        item = self.obligation(25000, due_on=self.today, interest_target_cents=5000)
        record_payment(self.payment(1700, PaymentState.POSTED), [(item, 1700)])
        tracker = self.client.get(reverse('tracker'))
        self.assertContains(tracker, 'Post $33.00')
        self.assertNotContains(tracker, '$250.00')
        state = tracker.context['rows'][0]['state']
        self.assertEqual((state.target, state.remaining, state.label), (5000, 3300, 'Partially paid'))
        overview = self.client.get(reverse('dashboard'))
        self.assertEqual(overview.context['cash_to_pay'], 3300)
        self.assertEqual(overview.context['upcoming'][0][1].remaining, 3300)
        self.assertContains(self.client.get(reverse('calendar')), '$33.00')
        self.assertContains(self.client.get(reverse('accounts')), '$33.00')
        payment = self.client.get(reverse('payment_new'), {'obligation': item.pk})
        self.assertEqual(payment.context['form']['amount'].value(), 33)
        self.assertEqual(payment.context['allocations'][0]['amount'].value(), 33)
        contents = self.client.get(reverse('export_data', args=['obligations'])).content.decode()
        row = next(csv.DictReader(io.StringIO(contents)))
        self.assertEqual((row['Confirmed USD'], row['Payment target USD'], row['Remaining USD']), ('250', '50', '33'))

        self.assertRedirects(self.client.post(reverse('obligation_post', args=[item.pk]), {
            'amount': 3300, 'token': tracker.context['rows'][0]['token'],
        }), reverse('tracker', query={'month': self.month.strftime('%Y-%m')}))
        self.assertEqual(position(item, self.today).label, 'Paid')
        item.refresh_from_db()
        self.assertEqual(item.confirmed_cents, 25000)

    def test_posted_promotion_payment_retains_its_target_after_due_date(self):
        today = date(2027, 1, 1)
        due = date(2027, 1, 5)
        definition = Definition.objects.create(name='Synthetic target at payment')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=today, expected_cents=100000,
                            dates={'due': {'day': 5, 'offset': 0}})
        Promotion.objects.create(account=self.issuer, definition=definition, expires_on=date(2027, 3, 4),
                                 balance_cents=100000)
        generate_through(today)
        item = Obligation.objects.get(definition=definition, billing_month=today)
        with patch('ledger.services.timezone.localdate', return_value=today):
            state = position(item, today)
            self.assertEqual((state.target, state.remaining, state.estimated), (50000, 50000, True))
            with self.assertRaises(ValidationError):
                quick_payment(item.pk, uuid.uuid4(), 100000)
            token = uuid.uuid4()
            quick_payment(item.pk, token, 50000)
        after_due = due.replace(day=6)
        state = position(item, after_due)
        self.assertEqual((state.target, state.remaining, state.label), (50000, 0, 'Paid'))
        self.assertEqual(Allocation.objects.get(payment__token=token).promotion_target_cents, 50000)
        with patch('ledger.services.timezone.localdate', return_value=after_due):
            advance_payment(Payment.objects.get(token=token).pk, PaymentState.REVERSED)
        self.assertEqual(position(item, after_due).remaining, 100000)

    def test_split_and_partial_payments_only_reduce_balance_when_posted(self):
        first = self.obligation()
        second = self.obligation(3000)
        scheduled = record_payment(self.payment(7000, PaymentState.SCHEDULED), [(first, 5000), (second, 2000)])
        self.assertEqual(position(first, self.today).remaining, 10000)
        advance_payment(scheduled.pk, PaymentState.PROCESSING, self.today)
        self.assertEqual(position(first, self.today).label, 'Processing')
        advance_payment(scheduled.pk, PaymentState.POSTED, self.today)
        self.assertEqual(position(first, self.today).label, 'Partially paid')
        self.assertEqual(position(second, self.today).remaining, 1000)
        record_payment(self.payment(5000, PaymentState.POSTED), [(first, 5000)])
        self.assertEqual(position(first, self.today).label, 'Paid')
        advance_payment(scheduled.pk, PaymentState.REVERSED)
        self.assertEqual(position(first, self.today).remaining, 5000)

    def test_bad_allocation_rolls_back_and_quick_payment_is_retry_safe(self):
        item = self.obligation()
        with self.assertRaises(ValidationError):
            record_payment(self.payment(1000, PaymentState.POSTED), [(item, 1001)])
        self.assertFalse(Payment.objects.exists())
        token = uuid.uuid4()
        quick_payment(item.pk, token, 10000)
        quick_payment(item.pk, token, 10000)
        with self.assertRaises(ValidationError):
            quick_payment(item.pk, uuid.uuid4(), 10000)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(Allocation.objects.count(), 1)

    def test_unknown_zero_and_unverified_amounts_remain_distinct(self):
        unknown = self.obligation(None)
        zero = self.obligation(0)
        unverified = self.obligation(None, expected_cents=5000, source_unverified=True)
        estimate = self.obligation(None, expected_cents=2700)
        group = totals((item, position(item, self.today)) for item in [unknown, zero, unverified, estimate])[Route.SETTLEMENT]
        self.assertEqual(group, {'confirmed': 0, 'estimate': 2700, 'unknown': 1, 'review': 1})
        self.assertEqual(position(zero, self.today).label, 'No payment due')

    def test_tracker_and_protected_routes_render(self):
        item = self.obligation(due_on=self.today)
        owner = get_user_model().objects.create_user('tester', password='synthetic-only-password')
        self.assertEqual(self.client.get(reverse('tracker')).status_code, 302)
        self.assertEqual(self.client.get(reverse('export_data', args=['json'])).status_code, 302)
        response = self.client.post(reverse('login'), {'username': owner.username, 'password': 'synthetic-only-password'})
        self.assertRedirects(response, reverse('dashboard'))
        names = ['dashboard', 'tracker', 'calendar', 'accounts', 'account_new', 'definitions', 'definition_new',
                 'obligation_new', 'payments', 'payment_new', 'data_tools', 'about']
        for name in names:
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertIn('no-store', response['Cache-Control'])
        self.assertContains(self.client.get(reverse('tracker')), 'Synthetic bill')
        self.assertContains(self.client.get(reverse('tracker')), 'Record payment</a>')
        self.assertContains(self.client.get(reverse('obligation_edit', args=[item.pk])), 'Contractual due date')
        self.assertContains(self.client.get(reverse('calendar'), {'view': 'week'}), 'Synthetic bill')
        self.assertNotContains(self.client.get(reverse('calendar'), {'filter': '1'}), 'Synthetic bill')
        self.assertEqual(Client(enforce_csrf_checks=True).post(reverse('login'), {}).status_code, 403)

    def test_tracker_shows_paid_targets_as_text_and_keeps_editing_unpaid_targets(self):
        self.client.force_login(get_user_model().objects.create_user('tracker-target-owner'))
        paid = self.obligation(12825, due_on=self.today)
        partial = self.obligation(9000, due_on=self.today)
        no_payment_due = self.obligation(0, due_on=self.today)
        record_payment(self.payment(12825, PaymentState.POSTED), [(paid, 12825)])
        record_payment(self.payment(2000, PaymentState.POSTED), [(partial, 2000)])

        page = self.client.get(reverse('tracker'))
        self.assertContains(page, '<td data-label="Payment target">$128.25</td>', html=True)
        self.assertNotContains(page, f'id="amount-{paid.pk}"')
        self.assertContains(page, f'id="amount-{partial.pk}"')
        self.assertContains(page, f'id="amount-{no_payment_due.pk}"')

    def test_tracker_filters_totals_by_destination_and_keeps_account_across_months(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 2, 15)
        fields = {'billing_month': month_of(today), 'due_on': today, 'route': Route.SETTLEMENT}
        matching = Obligation.objects.create(account=self.issuer, funding=self.bank, label='Synthetic card payment',
                                              confirmed_cents=3000, **fields)
        funding_match = Obligation.objects.create(account=self.bank, funding=self.issuer, label='Synthetic transfer',
                                                   confirmed_cents=6000, **fields)
        Obligation.objects.create(account=self.issuer, label='Synthetic completed bill', confirmed_cents=0, **fields)
        Obligation.objects.create(account=self.issuer, label='Synthetic skipped bill', confirmed_cents=9000,
                                  not_applicable=True, **fields)
        self.issuer.active = False
        self.issuer.save(update_fields=['active'])
        tracker = reverse('tracker')
        params = {'month': '2027-02', 'route': Route.SETTLEMENT, 'status': 'open', 'sort': 'name'}

        with patch('ledger.views.timezone.localdate', return_value=today):
            page = self.client.get(tracker, {**params, 'account': self.issuer.pk})
            self.assertEqual([row['item'] for row in page.context['rows']], [matching])
            group = next(group for group in page.context['groups'] if group['route'] == Route.SETTLEMENT)
            self.assertEqual(group['confirmed'], 3000)
            self.assertContains(page, f'<option value="{self.issuer.pk}" selected>{self.issuer}</option>')
            for month in ('2027-01', '2027-03'):
                self.assertContains(page, f'?month={month}&amp;route=settlement&amp;status=open&amp;sort=name'
                                          f'&amp;account={self.issuer.pk}')
            empty = self.client.get(tracker, {**params, 'month': '2027-03', 'account': self.issuer.pk})
            self.assertEqual(empty.context['rows'], [])
            self.assertEqual(empty.context['chosen_account'], self.issuer.pk)
            for account in ('', 'invalid'):
                unfiltered = self.client.get(tracker, {**params, 'account': account})
                self.assertEqual({row['item'] for row in unfiltered.context['rows']}, {matching, funding_match})

    def test_tracker_grand_total_counts_once_and_weekly_totals_follow_payment_dates(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 2, 15)
        fields = {'billing_month': month_of(today), 'account': self.issuer, 'funding': self.bank, 'route': Route.SETTLEMENT}
        partial = Obligation.objects.create(
            label='Synthetic partial payment', due_on=today, preferred_on=date(2027, 2, 14), autopay_on=today,
            confirmed_cents=8000, **fields,
        )
        record_payment(self.payment(2000, PaymentState.POSTED), [(partial, 2000)])
        Obligation.objects.create(label='Synthetic estimate', due_on=date(2027, 2, 21), expected_cents=7000, **fields)
        Obligation.objects.create(label='Synthetic undated bill', confirmed_cents=1000, **fields)
        Obligation.objects.create(label='Synthetic amount review', autopay_on=date(2027, 3, 1),
                                  expected_cents=9000, source_unverified=True, **fields)
        Obligation.objects.create(label='Synthetic skipped bill', due_on=today, confirmed_cents=9900,
                                  not_applicable=True, **fields)
        Obligation.objects.create(label='Synthetic other destination', billing_month=month_of(today), account=self.bank,
                                  route=Route.SETTLEMENT, due_on=today, confirmed_cents=2500)
        Obligation.objects.create(label='Synthetic other route', billing_month=month_of(today), account=self.issuer,
                                  route=Route.CASH, due_on=today, confirmed_cents=3000)

        with patch('ledger.views.timezone.localdate', return_value=today):
            page = self.client.get(reverse('tracker'), {
                'month': '2027-02', 'account': self.issuer.pk, 'route': Route.SETTLEMENT, 'status': 'open',
            })
        self.assertEqual(page.context['grand_total'], {'cents': 14000, 'unknown': 1})
        weeks = page.context['weekly_totals']
        self.assertEqual([(week['start'], week['finish']) for week in weeks], [
            (date(2027, 2, 8), date(2027, 2, 14)),
            (date(2027, 2, 15), date(2027, 2, 21)),
            (date(2027, 3, 1), date(2027, 3, 7)),
        ])
        self.assertEqual([dict(week['amounts']) for week in weeks], [
            {'due': None, 'preferred': {'cents': 6000, 'unknown': 0}, 'autopay': None},
            {'due': {'cents': 13000, 'unknown': 0}, 'preferred': None, 'autopay': {'cents': 6000, 'unknown': 0}},
            {'due': None, 'preferred': None, 'autopay': {'cents': None, 'unknown': 1}},
        ])
        self.assertContains(page, '<dd>$140.00 + 1 unknown</dd>', html=True)
        for option in ('grand', 'weekly-due', 'weekly-preferred', 'weekly-autopay', 'routes'):
            self.assertContains(page, f'value="{option}" checked')
            self.assertContains(page, f'data-total-display="{option}"')

    def test_calendar_combines_destination_and_event_filters_in_month_and_week_views(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 2, 15)
        fields = {'billing_month': month_of(today), 'due_on': today, 'closes_on': today + timedelta(days=1)}
        matching = Obligation.objects.create(account=self.issuer, funding=self.bank, label='Synthetic card payment',
                                              confirmed_cents=3000, **fields)
        Obligation.objects.create(account=self.bank, funding=self.issuer, label='Synthetic transfer',
                                  confirmed_cents=6000, **fields)
        Obligation.objects.create(account=self.issuer, label='Synthetic skipped bill', not_applicable=True, **fields)
        calendar = reverse('calendar')
        params = {'filter': '1', 'event': 'due', 'account': self.issuer.pk}
        suffix = f'&amp;filter=1&amp;event=due&amp;account={self.issuer.pk}'

        with patch('ledger.views.timezone.localdate', return_value=today):
            for view, links in (
                ({'month': '2027-02'}, ('month=2027-01', 'month=2027-03', 'month=2027-02',
                                      'view=week&amp;on=2027-02-15')),
                ({'view': 'week', 'on': '2027-02-15'}, ('view=week&amp;on=2027-02-08', 'view=week&amp;on=2027-02-22',
                                                      'view=week&amp;on=2027-02-15', 'month=2027-02')),
            ):
                with self.subTest(view=view):
                    page = self.client.get(calendar, {**view, **params})
                    events = [event for day in page.context['days'] for event in day['events']]
                    self.assertEqual([(event['item'], event['kind']) for event in events], [(matching, 'due')])
                    self.assertContains(page, f'<option value="{self.issuer.pk}" selected>{self.issuer}</option>')
                    for link in links:
                        self.assertContains(page, f'href="?{link}{suffix}"')
            all_events = self.client.get(calendar, {'account': self.issuer.pk})
            events = [event for day in all_events.context['days'] for event in day['events']]
            self.assertEqual([(event['item'], event['kind']) for event in events], [(matching, 'due'), (matching, 'close')])
            self.assertContains(self.client.get(calendar, {**params, 'account': ''}), 'Synthetic transfer')
            self.assertNotContains(self.client.get(calendar, {**params, 'event': []}), matching.label)

    def test_calendar_shows_remaining_amounts_and_separate_daily_subtotals(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 2, 15)
        tomorrow = today + timedelta(days=1)
        fields = {'billing_month': month_of(today), 'account': self.issuer, 'funding': self.bank, 'route': Route.SETTLEMENT}
        partial = Obligation.objects.create(label='Synthetic partial payment', due_on=today, preferred_on=today,
                                            autopay_on=today, confirmed_cents=6500, interest_target_cents=5000, **fields)
        record_payment(self.payment(800, PaymentState.POSTED), [(partial, 800)])
        Obligation.objects.create(label='Synthetic due bill', due_on=today, confirmed_cents=2000, **fields)
        Obligation.objects.create(label='Synthetic preferred estimate', preferred_on=today, expected_cents=1250, **fields)
        Obligation.objects.create(label='Synthetic unknown autopay', autopay_on=today, preferred_on=tomorrow, **fields)
        Obligation.objects.create(label='Synthetic closed bill', due_on=today, preferred_on=today,
                                  autopay_on=today, legacy_complete=True, expected_cents=9000, **fields)
        Obligation.objects.create(label='Synthetic statement', closes_on=today, confirmed_cents=1000, **fields)
        Obligation.objects.create(label='Synthetic other account', billing_month=month_of(today), account=self.bank,
                                  autopay_on=today, confirmed_cents=90000)
        calendar = reverse('calendar')

        with patch('ledger.views.timezone.localdate', return_value=today):
            for view in ({'month': '2027-02'}, {'view': 'week', 'on': today.isoformat()}):
                with self.subTest(view=view):
                    page = self.client.get(calendar, {**view, 'account': self.issuer.pk})
                    days = {day['date']: day for day in page.context['days']}
                    self.assertEqual(days[today]['subtotals'], [
                        ('due', 'Due', {'cents': 6200, 'unknown': 0}),
                        ('preferred', 'Preferred payment', {'cents': 5450, 'unknown': 0}),
                        ('autopay', 'Autopay', {'cents': 4200, 'unknown': 1}),
                    ])
                    self.assertEqual(days[tomorrow]['subtotals'], [
                        ('preferred', 'Preferred payment', {'cents': None, 'unknown': 1}),
                    ])
                    self.assertEqual(days[today + timedelta(days=2)]['subtotals'], [])
                    self.assertContains(page, '<strong>Preferred payment · $42.00</strong>')
                    self.assertContains(page, '<strong>Autopay · $42.00</strong>')
                    self.assertContains(page, '<strong>Autopay · Amount unknown</strong>')
                    self.assertContains(page, '<strong>Statement close</strong>')
                    self.assertContains(page, '<dd>$42.00 + 1 unknown</dd>', count=3, html=True)
                    self.assertContains(page, '<dd>1 unknown</dd>', count=2, html=True)
                    for option in ('daily-due', 'daily-preferred', 'daily-autopay'):
                        self.assertContains(page, f'value="{option}" checked')
                        self.assertContains(page, f'data-total-display="{option}"')
            filtered = self.client.get(calendar, {'filter': '1', 'event': 'autopay'})
            day = next(day for day in filtered.context['days'] if day['date'] == today)
            self.assertEqual(day['subtotals'], [('autopay', 'Autopay', {'cents': 94200, 'unknown': 1})])

    def test_calendar_weekly_subtotals_match_visible_events_in_month_and_week_views(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 5, 1)
        sunday = date(2027, 5, 2)
        monday = date(2027, 5, 3)
        fields = {'billing_month': month_of(today), 'account': self.issuer}
        Obligation.objects.create(label='Synthetic April bill', billing_month=date(2027, 4, 1),
                                  account=self.issuer, due_on=date(2027, 4, 29), confirmed_cents=4000)
        Obligation.objects.create(label='Synthetic May bill', due_on=today, preferred_on=sunday,
                                  autopay_on=sunday, confirmed_cents=6000, **fields)
        Obligation.objects.create(label='Synthetic unknown autopay', autopay_on=sunday, **fields)
        Obligation.objects.create(label='Synthetic next week', due_on=monday, confirmed_cents=3000, **fields)
        Obligation.objects.create(label='Synthetic excluded destination', billing_month=month_of(today),
                                  account=self.bank, due_on=today, confirmed_cents=9000)
        calendar = reverse('calendar')
        params = {'account': self.issuer.pk}
        first_subtotals = [
            ('due', 'Due', {'cents': 10000, 'unknown': 0}),
            ('preferred', 'Preferred payment', {'cents': 6000, 'unknown': 0}),
            ('autopay', 'Autopay', {'cents': 6000, 'unknown': 1}),
        ]

        with patch('ledger.views.timezone.localdate', return_value=today):
            monthly = self.client.get(calendar, {**params, 'month': '2027-05'})
            weekly = self.client.get(calendar, {**params, 'view': 'week', 'on': today.isoformat()})
            filtered = self.client.get(calendar, {**params, 'filter': '1', 'event': 'preferred'})

        weeks = monthly.context['weeks']
        self.assertEqual(weeks[0]['days'][0]['date'], date(2027, 4, 26))
        self.assertEqual(weeks[0]['days'][-1]['date'], sunday)
        self.assertEqual(weeks[0]['subtotals'], first_subtotals)
        self.assertEqual(weeks[1]['subtotals'], [('due', 'Due', {'cents': 3000, 'unknown': 0})])
        self.assertEqual(weeks[2]['subtotals'], [])
        self.assertEqual(len(weekly.context['weeks']), 1)
        self.assertEqual(weekly.context['weeks'][0]['subtotals'], first_subtotals)
        self.assertEqual(filtered.context['weeks'][0]['subtotals'], first_subtotals[1:2])
        self.assertContains(monthly, 'aria-label="Weekly subtotals, Apr 26 to May 2"')
        self.assertContains(monthly, 'class="calendar-week-subtotals"', count=2)
        self.assertContains(weekly, 'class="calendar-week-subtotals"', count=1)
        for kind in ('due', 'preferred', 'autopay'):
            self.assertContains(monthly, f'value="weekly-{kind}" checked')
            self.assertContains(monthly, f'data-total-display="weekly-{kind}"')

    def test_inactive_obligations_are_hidden_from_calendar_and_overview(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        today = date(2027, 2, 15)
        month = month_of(today)
        following = shift_month(month, 1)
        definition = Definition.objects.create(name='Synthetic paused plan')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=shift_month(month, -1),
                            route=Route.SETTLEMENT, expected_cents=25000,
                            dates={'due': {'day': 16, 'offset': 0}, 'close': {'day': 17, 'offset': 0}})
        generate_through(following)
        preserved = Obligation.objects.get(definition=definition, billing_month=following)
        preserved.edited = True
        preserved.save(update_fields=['edited'])
        inactive_account = Account.objects.create(name='Synthetic inactive card', active=False)
        Obligation.objects.create(account=inactive_account, label='Synthetic inactive account bill', billing_month=month,
                                  due_on=today, confirmed_cents=9000, route=Route.CASH)
        Obligation.objects.create(account=self.bank, label='Synthetic active bill', billing_month=month,
                                  due_on=today, confirmed_cents=1500, route=Route.CASH)
        overview = reverse('dashboard')
        calendar = reverse('calendar')

        with patch('ledger.views.timezone.localdate', return_value=today):
            self.assertContains(self.client.get(overview), definition.name)
            self.assertContains(self.client.get(calendar), definition.name)
            form = {'name': definition.name, 'account': self.issuer.pk, 'route': Route.SETTLEMENT,
                    'effective_month': '2027-03', 'expected': '250.00', 'due_day': '16', 'due_offset': '0',
                    'close_day': '17', 'close_offset': '0'}
            edit_url = reverse('definition_edit', args=[definition.pk])
            self.assertRedirects(self.client.post(edit_url, form), reverse('definitions'))

            dashboard = self.client.get(overview)
            self.assertNotContains(dashboard, definition.name)
            self.assertNotContains(dashboard, 'Synthetic inactive account bill')
            self.assertContains(dashboard, 'Synthetic active bill')
            self.assertEqual(dashboard.context['cash_to_pay'], 1500)
            self.assertEqual(dashboard.context['monthly_count'], 1)
            self.assertEqual(dashboard.context['overdue_count'], 0)
            for params in ({}, {'view': 'week', 'on': today.isoformat()}, {'month': '2027-03'}):
                page = self.client.get(calendar, params)
                self.assertNotContains(page, definition.name)
                self.assertNotContains(page, 'Synthetic inactive account bill')
            self.assertContains(self.client.get(calendar), 'Synthetic active bill')
            self.assertContains(self.client.get(reverse('tracker')), definition.name)
            preserved.refresh_from_db()
            self.assertFalse(preserved.retired)

            self.assertRedirects(self.client.post(edit_url, {**form, 'active': 'on'}), reverse('definitions'))
            self.assertContains(self.client.get(overview), definition.name)
            self.assertContains(self.client.get(calendar, {'month': '2027-03'}), definition.name)

    def test_not_applicable_obligations_are_hidden_from_tracker_and_overview(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        skipped = self.obligation(9000, due_on=self.today, closes_on=self.today)
        skipped.label = 'Synthetic skipped bill'
        skipped.save(update_fields=['label'])
        paid = self.obligation(4000, due_on=self.today)
        quick_payment(paid.pk, uuid.uuid4(), 4000)
        unpaid = self.obligation(3000, due_on=self.today)
        tracker = reverse('tracker')
        due = self.today.isoformat()

        self.assertContains(self.client.get(tracker), skipped.label)
        result = self.client.post(reverse('obligation_edit', args=[skipped.pk]), {
            'label': skipped.label, 'route': Route.SETTLEMENT, 'due_on': due, 'closes_on': due,
            'confirmed': '90.00', 'not_applicable': 'on',
        })
        self.assertRedirects(result, reverse('tracker', query={'month': self.month.strftime('%Y-%m')}))
        skipped.refresh_from_db()
        self.assertTrue(skipped.not_applicable)

        for params, expected in (({}, {paid.pk, unpaid.pk}), ({'status': 'completed'}, {paid.pk})):
            page = self.client.get(tracker, params)
            self.assertNotContains(page, skipped.label)
            self.assertEqual({row['item'].pk for row in page.context['rows']}, expected)
        overview = self.client.get(reverse('dashboard'))
        self.assertNotContains(overview, skipped.label)
        self.assertEqual(overview.context['cash_to_pay'], 3000)
        self.assertEqual(overview.context['monthly_count'], 2)
        self.assertEqual(overview.context['done'], 1)

    def test_accounts_filter_by_active_inactive_all_and_deleted(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        inactive = Account.objects.create(name='Synthetic inactive account', active=False)
        deleted = Account.objects.create(name='Synthetic deleted account', active=False, deleted_at=timezone.now())
        url = reverse('accounts')

        def visible(response):
            return {account.pk for account, _ in response.context['accounts']}

        self.assertEqual(visible(self.client.get(url)), {self.issuer.pk, self.bank.pk})
        self.assertEqual(visible(self.client.get(url, {'status': 'inactive'})), {inactive.pk})
        self.assertEqual(visible(self.client.get(url, {'status': 'all'})), {self.issuer.pk, self.bank.pk, inactive.pk})
        self.assertEqual(visible(self.client.get(url, {'status': 'deleted'})), {deleted.pk})
        self.assertContains(self.client.get(url, {'status': 'deleted'}), f'Restore {deleted.name}')
        self.assertEqual(self.client.get(reverse('account_edit', args=[deleted.pk])).status_code, 404)

    def test_account_deletion_preserves_history_pauses_future_entries_and_is_recoverable(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        definition = Definition.objects.create(name='Synthetic monthly statement')
        Rule.objects.create(definition=definition, account=self.issuer, effective_month=self.month, expected_cents=2000)
        following = shift_month(self.month, 1)
        generate_through(following)
        current = Obligation.objects.get(definition=definition, billing_month=self.month)
        recorded = record_payment(self.payment(1000, PaymentState.POSTED), [(current, 1000)])
        removal = reverse('account_delete', args=[self.issuer.pk])
        self.assertContains(self.client.get(removal), 'Delete account')
        self.issuer.refresh_from_db()
        self.assertIsNone(self.issuer.deleted_at)
        self.assertRedirects(self.client.post(removal), reverse('accounts', query={'status': 'active'}))
        self.issuer.refresh_from_db()
        self.assertIsNotNone(self.issuer.deleted_at)
        self.assertFalse(self.issuer.active)
        self.assertTrue(Obligation.objects.get(definition=definition, billing_month=following).retired)
        self.assertTrue(Allocation.objects.filter(payment=recorded, obligation=current).exists())
        current.refresh_from_db()
        self.assertFalse(current.retired)
        new_payment = self.client.get(reverse('payment_new')).context['form']
        self.assertFalse(new_payment.fields['destination'].queryset.filter(pk=self.issuer.pk).exists())
        historical_payment = self.client.get(reverse('payment_new'), {'obligation': current.pk}).context['form']
        self.assertTrue(historical_payment.fields['destination'].queryset.filter(pk=self.issuer.pk).exists())

        self.assertRedirects(self.client.post(reverse('account_restore', args=[self.issuer.pk])),
                             reverse('accounts', query={'status': 'inactive'}))
        self.issuer.refresh_from_db()
        self.assertFalse(self.issuer.active)
        self.assertIsNone(self.issuer.deleted_at)

    def test_account_forms_hide_irrelevant_fields_and_preserve_stored_details(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        checking_form = self.client.get(reverse('account_edit', args=[self.bank.pk])).context['form']
        for field in ('credit_limit', 'standard_apr', 'default_funding'):
            self.assertTrue(checking_form.fields[field].widget.attrs['data-account-hidden'])
        self.assertNotIn('data-account-hidden', checking_form.fields['balance'].widget.attrs)

        response = self.client.post(reverse('account_new'), {'name': 'Synthetic merchant', 'kind': 'biller',
                                    'active': 'on', 'credit_limit': 'invalid', 'standard_apr': 'invalid',
                                    'balance': 'invalid', 'default_funding': self.bank.pk})
        self.assertRedirects(response, reverse('accounts'))
        merchant = Account.objects.get(name='Synthetic merchant')
        self.assertIsNone(merchant.credit_limit_cents)
        self.assertIsNone(merchant.balance_cents)
        self.assertEqual(merchant.default_funding_id, self.bank.pk)

        self.issuer.credit_limit_cents = 120000
        self.issuer.save(update_fields=['credit_limit_cents'])
        response = self.client.post(reverse('account_edit', args=[self.issuer.pk]), {'name': self.issuer.name,
                                    'kind': 'loan', 'active': 'on', 'standard_apr': '5.25', 'credit_limit': '0'})
        self.assertRedirects(response, reverse('accounts'))
        self.issuer.refresh_from_db()
        self.assertEqual(self.issuer.credit_limit_cents, 120000)
        self.assertEqual(str(self.issuer.standard_apr), '5.2500')
        self.assertNotContains(self.client.get(reverse('accounts')), 'Credit limit')

    def test_utility_category_uses_the_utility_account_form_and_listing(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        add_url = reverse('account_new')
        result = self.client.post(add_url, {'name': 'Synthetic internet provider', 'kind': 'utility', 'active': 'on',
                                           'utility_category': 'internet', 'default_funding': self.bank.pk})
        self.assertRedirects(result, reverse('accounts'))
        utility = Account.objects.get(name='Synthetic internet provider')
        self.assertEqual(utility.utility_category, 'internet')
        self.assertEqual(utility.default_funding_id, self.bank.pk)
        form = self.client.get(reverse('account_edit', args=[utility.pk])).context['form']
        self.assertNotIn('data-account-hidden', form.fields['utility_category'].widget.attrs)
        self.assertTrue(form.fields['credit_limit'].widget.attrs['data-account-hidden'])
        self.assertTrue(form.fields['balance'].widget.attrs['data-account-hidden'])
        self.assertContains(self.client.get(reverse('accounts')), 'Utility provider · Internet (ISP)')

        result = self.client.post(add_url, {'name': 'Synthetic checking with category', 'kind': 'checking', 'active': 'on',
                                           'utility_category': 'electricity'})
        self.assertRedirects(result, reverse('accounts'))
        self.assertEqual(Account.objects.get(name='Synthetic checking with category').utility_category, '')

    def test_buy_now_pay_later_accounts_show_installment_fields(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        response = self.client.post(reverse('account_new'), {
            'name': 'Synthetic installment plan', 'kind': 'bnpl', 'active': 'on', 'balance': '123.45',
            'balance_as_of': self.today.isoformat(), 'standard_apr': '0', 'default_funding': self.bank.pk,
            'credit_limit': 'invalid',
        })
        self.assertRedirects(response, reverse('accounts'))
        plan = Account.objects.get(name='Synthetic installment plan')
        self.assertEqual(plan.balance_cents, 12345)
        self.assertEqual(plan.standard_apr, 0)
        self.assertEqual(plan.default_funding_id, self.bank.pk)
        self.assertIsNone(plan.credit_limit_cents)
        form = self.client.get(reverse('account_edit', args=[plan.pk])).context['form']
        for field in ('balance', 'standard_apr', 'default_funding'):
            self.assertNotIn('data-account-hidden', form.fields[field].widget.attrs)
        self.assertTrue(form.fields['credit_limit'].widget.attrs['data-account-hidden'])
        self.assertContains(self.client.get(reverse('accounts')), 'Buy now, pay later')

    def test_custom_kind_can_be_created_and_reused_from_an_account_form(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        add_url = reverse('account_new')
        response = self.client.post(add_url, {
            'name': 'Synthetic policy', 'kind': 'new', 'active': 'on', 'new_kind_name': 'Insurance provider',
            'new_kind_base': 'biller', 'default_funding': self.bank.pk, 'credit_limit': 'invalid',
        })
        self.assertRedirects(response, reverse('accounts'))
        custom = CustomAccountKind.objects.get()
        policy = Account.objects.get(name='Synthetic policy')
        self.assertEqual((custom.name, policy.kind, policy.custom_kind_id), ('Insurance provider', 'biller', custom.pk))
        self.assertEqual(policy.default_funding_id, self.bank.pk)
        self.assertContains(self.client.get(reverse('accounts')), 'Insurance provider')

        choice = f'biller:{custom.pk}'
        edit_url = reverse('account_edit', args=[policy.pk])
        form = self.client.get(edit_url).context['form']
        self.assertEqual(form['kind'].value(), choice)
        self.assertTrue(form.fields['credit_limit'].widget.attrs['data-account-hidden'])
        self.assertNotIn('data-account-hidden', form.fields['default_funding'].widget.attrs)
        response = self.client.post(add_url, {'name': 'Second policy', 'kind': choice, 'active': 'on'})
        self.assertRedirects(response, reverse('accounts'))
        self.assertEqual(Account.objects.get(name='Second policy').custom_kind_id, custom.pk)

        for name in ('insurance Provider', 'Credit card'):
            response = self.client.post(add_url, {'name': 'Duplicate kind', 'kind': 'new', 'active': 'on',
                                                  'new_kind_name': name, 'new_kind_base': 'biller'})
            self.assertContains(response, 'That name is already in the Kind menu.')
        self.assertEqual(CustomAccountKind.objects.count(), 1)
        response = self.client.post(edit_url, {'name': policy.name, 'kind': 'biller', 'active': 'on'})
        self.assertRedirects(response, reverse('accounts'))
        policy.refresh_from_db()
        self.assertIsNone(policy.custom_kind_id)
        self.assertTrue(CustomAccountKind.objects.filter(pk=custom.pk).exists())

    def test_normal_forms_create_rule_update_amount_and_record_payment(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        month = self.month.strftime('%Y-%m')
        response = self.client.post(reverse('definition_new'), {'name': 'Synthetic statement', 'account': self.issuer.pk,
                                    'route': Route.SETTLEMENT, 'funding': self.bank.pk, 'effective_month': month,
                                    'active': 'on', 'due_day': '31', 'due_offset': '0', 'expected': '18.25'})
        self.assertRedirects(response, reverse('definitions'))
        item = Obligation.objects.get(billing_month=self.month)
        self.client.post(reverse('obligation_amount', args=[item.pk]), {'amount': '22.13'})
        item.refresh_from_db()
        self.assertEqual(item.confirmed_cents, 2213)
        response = self.client.post(f'{reverse("payment_new")}?obligation={item.pk}', {
            'destination': self.issuer.pk, 'funding': self.bank.pk, 'amount': '10.00', 'state': PaymentState.POSTED,
            'posted_on': self.today.isoformat(), 'token': uuid.uuid4(), 'allocation-TOTAL_FORMS': '6',
            'allocation-INITIAL_FORMS': '1', 'allocation-MAX_NUM_FORMS': '30',
            'allocation-0-obligation': item.pk, 'allocation-0-amount': '10.00',
        })
        self.assertRedirects(response, reverse('payments'))
        self.assertEqual(position(item, self.today).remaining, 1213)


@override_settings(SECURE_SSL_REDIRECT=False)
class ImportTests(TestCase):
    def test_native_export_accepts_whole_numbers_serialized_as_decimals(self):
        converted = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(synthetic_workbook())) as source, zipfile.ZipFile(converted, 'w') as target:
            for name in source.namelist():
                data = source.read(name)
                if name == 'xl/worksheets/sheet1.xml':
                    data, count = re.subn(rb'(<c r="A[0-9]+" t="n"><v>[0-9]+)(</v>)', rb'\g<1>.0\2', data)
                    self.assertEqual(count, 32)
                target.writestr(name, data)
        sheet, candidates = parse_workbook(converted.getvalue())
        self.assertEqual(sheet, 'Sheet1')
        self.assertEqual(len(candidates), 15)
        self.assertEqual(candidates[0].tracker[0]['month'], date(2026, 1, 1))

    def test_setup_review_reuses_account_and_schedule_forms(self):
        sheet, candidates = parse_workbook(synthetic_workbook())
        commit_workbook('a' * 64, sheet, candidates, {})
        self.client.force_login(get_user_model().objects.create_user('owner'))
        self.assertRedirects(self.client.get(reverse('setup_guide')), reverse('setup_step', args=['accounts']))
        binding = ImportBinding.objects.get(source_key='Sheet1:B')
        account_url = reverse('account_edit', args=[binding.account_id]) + '?review=accounts'
        self.assertContains(self.client.get(account_url), 'Save and mark reviewed')
        response = self.client.post(account_url, {'name': binding.account.name, 'kind': 'other', 'active': 'on'})
        self.assertRedirects(response, reverse('setup_step', args=['accounts']))
        binding.refresh_from_db()
        self.assertTrue(binding.account_reviewed)

        schedule_url = reverse('definition_edit', args=[binding.definition_id]) + '?review=schedules'
        response = self.client.get(schedule_url)
        self.assertContains(response, 'Day 28')
        self.assertFalse(response.context['form']['active'].value())
        response = self.client.post(schedule_url, {'name': binding.definition.name, 'account': binding.account_id,
                                                   'route': 'unknown', 'effective_month': '2027-01'})
        self.assertRedirects(response, reverse('setup_step', args=['schedules']))
        self.assertFalse(Rule.objects.get(definition=binding.definition).active)
        self.assertContains(self.client.get(reverse('setup_step', args=['guide'])), 'Record and reconcile payments')

    def test_setup_reviews_amounts_and_keeps_existing_tracker_activity(self):
        sheet, candidates = parse_workbook(synthetic_workbook())
        batch, _ = commit_workbook('a' * 64, sheet, candidates, {})
        self.client.force_login(get_user_model().objects.create_user('owner'))
        amount = batch.entries.filter(disposition='amount').first()
        original_value = amount.source_value
        self.assertRedirects(self.client.post(reverse('setup_unknown_amount', args=[amount.obligation_id])),
                             reverse('setup_step', args=['amounts']))
        amount.refresh_from_db()
        self.assertEqual(amount.source_value, original_value)
        self.assertIsNone(amount.obligation.expected_cents)
        self.assertFalse(amount.obligation.source_unverified)

        blank = batch.entries.get(cell='Sheet1!B47')
        url = reverse('setup_entry', args=[blank.pk])
        tracker = reverse('setup_step', args=['exceptions'])
        binding = ImportBinding.objects.get(source_key='Sheet1:B')
        item = Obligation.objects.create(account=binding.account, definition=binding.definition, label='Local edit',
                                         billing_month=date(2026, 12, 1), confirmed_cents=2200, edited=True)
        response = self.client.post(url, {'decision': 'not-applicable'}, follow=True)
        self.assertContains(response, 'This month already has recorded activity.')
        blank.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(blank.disposition, 'blank')
        self.assertEqual(item.confirmed_cents, 2200)
        self.assertFalse(item.not_applicable)
        self.assertRedirects(self.client.post(url, {'decision': 'acknowledged'}), tracker)
        self.assertEqual(self.client.post(url, {'decision': 'unknown-amount'}).status_code, 404)

        other = batch.entries.get(cell='Sheet1!C47')
        self.assertRedirects(self.client.post(reverse('setup_entry', args=[other.pk]), {'decision': 'unknown-amount'}), tracker)
        other.refresh_from_db()
        self.assertEqual(other.disposition, 'unknown-amount')
        self.assertTrue(other.obligation.import_protected)
        self.assertIsNone(other.obligation.expected_cents)
        self.assertIsNone(other.obligation.due_on)

    def test_archived_workbook_remains_read_only_after_excel_upload_removal(self):
        raw = synthetic_workbook()
        owner = get_user_model().objects.create_user('owner')
        self.client.force_login(owner)
        with tempfile.TemporaryDirectory() as directory, override_settings(DATA_DIR=Path(directory)):
            digest, (sheet, candidates) = stage_workbook(raw)
            page = reverse('import_review', args=[digest])
            self.assertEqual(self.client.post(reverse('data_tools'), {
                'format': 'xlsx', 'file': SimpleUploadedFile('test.xlsx', raw),
            }).status_code, 400)
            self.assertEqual(self.client.get(page).status_code, 404)
            self.assertEqual(self.client.post(page).status_code, 405)
            self.assertFalse(Account.objects.exists())
            commit_workbook(digest, sheet, candidates, {})
            self.assertContains(self.client.get(page), '142</strong> Paid markers')
            self.assertNotContains(self.client.get(reverse('data_tools')), 'Preview workbook')
            self.assertEqual(self.client.post(page).status_code, 405)
            self.assertEqual(ImportBatch.objects.count(), 1)
            self.assertEqual(Account.objects.count(), 15)
            self.assertEqual(Obligation.objects.filter(legacy_complete=True, expected_cents=None, due_on=None).count(), 142)
            self.assertEqual(Obligation.objects.filter(source_unverified=True, confirmed_cents=None).count(), 12)
            self.assertEqual(ImportEntry.objects.filter(disposition='blank').count(), 26)
            self.assertEqual(ImportEntry.objects.filter(disposition='calendar-review').count(), 9)
            self.assertFalse(Rule.objects.exists())
            self.assertFalse(Payment.objects.exists())
            self.assertEqual((Path(directory) / 'imports' / f'{digest}.xlsx').read_bytes(), raw)
            amount = Obligation.objects.filter(source_unverified=True).first()
            self.client.post(reverse('setup_unknown_amount', args=[amount.pk]))
            self.assertContains(self.client.get(page), 'Amount reviewed')

    def test_activation_requires_review_and_commit_is_atomic(self):
        sheet, candidate = parse_workbook(synthetic_workbook())
        with self.assertRaises(ValidationError):
            commit_workbook('a' * 64, sheet, candidate, {'B-active': 'on'})
        self.assertFalse(ImportBatch.objects.exists())
        with patch('ledger.workbook.ImportEntry.objects.bulk_create', side_effect=ValidationError('Interrupted')):
            with self.assertRaises(ValidationError):
                commit_workbook('a' * 64, sheet, candidate, {})
        self.assertFalse(Account.objects.exists())
        self.assertFalse(ImportBatch.objects.exists())
        commit_workbook('a' * 64, sheet, candidate, {'B-active': 'on', 'B-reviewed': 'on', 'B-effective': '2027-01',
                                                   'B-due-day': '28', 'B-due-offset': '0', 'B-close-day': '2',
                                                   'B-close-offset': '-1', 'blank-B-2026-12': 'not-applicable'})
        self.assertEqual(Rule.objects.get().dates['close']['offset'], -1)
        self.assertTrue(Obligation.objects.get(definition=Rule.objects.get().definition, billing_month=date(2026, 12, 1)).not_applicable)

    def test_reimport_flags_changed_values_and_headers(self):
        sheet, candidates = parse_workbook(synthetic_workbook())
        commit_workbook('a' * 64, sheet, candidates, {})
        binding = ImportBinding.objects.get(source_key='Sheet1:O')
        item = Obligation.objects.get(definition=binding.definition, billing_month=date(2026, 10, 1))
        item.confirmed_cents, item.edited = 2512, True
        item.save()
        sheet, amended = parse_workbook(synthetic_workbook(('O45', 75), label='Changed header'))
        batch, _ = commit_workbook('b' * 64, sheet, amended, {})
        self.assertEqual(batch.entries.get(cell='Sheet1!O45').disposition, 'conflict')
        self.assertEqual(batch.entries.get(cell='Sheet1!B2').disposition, 'header-conflict')
        item.refresh_from_db()
        self.assertEqual(item.confirmed_cents, 2512)
        self.assertEqual(Account.objects.count(), 15)

    def test_monthly_import_does_not_assign_a_source_cell_to_a_dated_occurrence(self):
        sheet, candidates = parse_workbook(synthetic_workbook())
        commit_workbook('a' * 64, sheet, candidates, {})
        binding = ImportBinding.objects.get(source_key='Sheet1:B')
        month = date(2026, 12, 1)
        Rule.objects.create(definition=binding.definition, account=binding.account, effective_month=month,
                            frequency=Frequency.WEEKLY, first_due_on=month, expected_cents=2500)

        sheet, amended = parse_workbook(synthetic_workbook(('B47', 75)))
        batch, _ = commit_workbook('b' * 64, sheet, amended, {})
        entry = batch.entries.get(cell='Sheet1!B47')
        self.assertEqual(entry.disposition, 'conflict')
        self.assertIsNone(entry.obligation_id)

        generate_through(month)
        sheet, amended = parse_workbook(synthetic_workbook(('B47', 125)))
        batch, _ = commit_workbook('c' * 64, sheet, amended, {})
        self.assertEqual(batch.entries.get(cell='Sheet1!B47').disposition, 'conflict')
        items = Obligation.objects.filter(definition=binding.definition, billing_month=month)
        self.assertEqual(items.count(), 5)
        self.assertFalse(items.exclude(occurrence_on__isnull=False, expected_cents=2500).exists())

    def test_json_round_trip_retains_links_and_has_no_credentials(self):
        checking = Account.objects.create(name='Synthetic bank', kind='checking')
        kind = CustomAccountKind.objects.create(name='Synthetic travel card', base_kind='credit')
        other = Account.objects.create(name='Synthetic card', kind='credit', default_funding=checking, custom_kind=kind)
        definition = Definition.objects.create(name='Synthetic card statement')
        rule = Rule.objects.create(account=other, definition=definition, effective_month=date(2026, 11, 1),
                                   dates={'due': {'day': 24, 'offset': 0}})
        promotion = Promotion.objects.create(account=other, definition=definition, starts_on=date(2027, 1, 1),
                                             expires_on=date(2027, 3, 1),
                                             use_account_balance=True, monthly_due_day=24)
        obligation = Obligation.objects.create(account=other, definition=definition, label='Synthetic card bill',
                                               billing_month=date(2027, 1, 1))
        statement = CardStatement.objects.create(account=other, obligation=obligation, closed_on=date(2027, 1, 2),
                                                  source='Synthetic source', interest_saving_cents=4100)
        owner = get_user_model().objects.create_user('owner', password='synthetic-password')
        self.client.force_login(owner)
        response = self.client.get(reverse('export_data', args=['json']))
        self.assertEqual(response.status_code, 200)
        serialized = response.content
        self.assertNotIn(owner.password.encode(), serialized)
        with self.assertRaises(ValidationError):
            json_import(serialized)
        statement.delete()
        obligation.delete()
        promotion.delete()
        rule.delete()
        definition.delete()
        other.delete()
        checking.delete()
        kind.delete()
        self.assertEqual(json_import(serialized), 8)
        restored = Account.objects.get(name='Synthetic card')
        self.assertEqual(restored.default_funding.name, 'Synthetic bank')
        self.assertEqual(restored.classification, 'Synthetic travel card')
        restored_promotion = restored.promotions.get()
        self.assertIsNone(restored_promotion.balance_cents)
        self.assertTrue(restored_promotion.use_account_balance)
        self.assertEqual(restored_promotion.definition.name, 'Synthetic card statement')
        self.assertEqual(restored_promotion.starts_on, date(2027, 1, 1))
        self.assertEqual(restored_promotion.monthly_due_day, 24)
        self.assertEqual(restored.statements.get().obligation.label, obligation.label)
        self.assertEqual(restored.statements.get().interest_saving_cents, 4100)

    def test_earlier_json_export_imports_with_default_introductory_promotion_type(self):
        records = [
            {'model': 'ledger.account', 'pk': 1, 'fields': {'name': 'Synthetic card', 'kind': 'credit'}},
            {'model': 'ledger.promotion', 'pk': 1, 'fields': {'account': 1, 'expires_on': '2027-03-01',
                                                             'balance_cents': 30000}},
        ]
        self.assertEqual(json_import(json.dumps({'format': 'dueframe', 'version': 1, 'currency': 'USD',
                                                'records': records})), 2)
        self.assertEqual(Promotion.objects.get().kind, PromotionKind.ZERO_APR)

    def test_backup_can_restore_the_database_and_exact_workbook(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            origin, target, backups = root / 'origin', root / 'target', root / 'backup'
            origin.mkdir()
            target.mkdir()
            source_db = origin / 'dueframe.sqlite3'
            with override_settings(DATA_DIR=origin, BACKUP_DIR=backups), patch('ledger.portability.database_path', return_value=source_db):
                raw = synthetic_workbook()
                digest, _ = stage_workbook(raw)
                with closing(sqlite3.connect(source_db)) as db:
                    db.execute('CREATE TABLE ledger_importbatch (digest TEXT)')
                    db.execute('INSERT INTO ledger_importbatch VALUES (?)', [digest])
                    db.execute('CREATE TABLE ledger_reminderpreferences (lead_days INTEGER, ntfy_enabled INTEGER)')
                    db.execute('INSERT INTO ledger_reminderpreferences VALUES (5, 1)')
                    db.execute('CREATE TABLE ledger_bankrefresh (completed_at TEXT)')
                    db.execute("INSERT INTO ledger_bankrefresh VALUES (NULL), ('2026-11-01')")
                    db.commit()
                archive = create_backup()
            restored_db = target / 'dueframe.sqlite3'
            with override_settings(DATA_DIR=target), patch('ledger.portability.database_path', return_value=restored_db), \
                    patch('ledger.portability.connection.close'):
                restore_backup(archive)
                _, candidates = load_workbook_snapshot(digest)
            self.assertEqual(len(candidates), 15)
            with closing(sqlite3.connect(restored_db)) as db:
                self.assertEqual(db.execute('SELECT digest FROM ledger_importbatch').fetchone()[0], digest)
                self.assertEqual(db.execute('SELECT lead_days, ntfy_enabled FROM ledger_reminderpreferences').fetchone(),
                                 (5, 0))
                self.assertEqual(db.execute('SELECT completed_at FROM ledger_bankrefresh').fetchall(), [('2026-11-01',)])
