import json
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Account, IncomeReceipt, Obligation, Receivable, ReceivableRepayment, TransactionEntry
from .portability import json_export, json_import
from .receivable_schedule import planned_installments, schedule_projection


@override_settings(SECURE_SSL_REDIRECT=False)
class ReceivableScheduleTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username='synthetic-schedule-owner', password='synthetic-only'))
        self.today = timezone.localdate()
        self.debt = Receivable.objects.create(debtor='Example borrower', principal_cents=10000,
                                              opened_on=self.today-timedelta(days=30))
        self.url = reverse('receivable_schedule', args=[self.debt.pk])
        self.detail = reverse('receivable_detail', args=[self.debt.pk])
        self.first = self.today-timedelta(days=8)
        self.form = dict(frequency='weekly', first_on=self.first, installment='30.00', basis='original')

    def save_schedule(self, **values):
        response = self.client.post(self.url, dict(self.form, **values), follow=True)
        self.debt.refresh_from_db()
        return response

    def test_form_and_installment_status(self):
        self.assertContains(self.client.get(self.detail), 'Set schedule')
        self.assertContains(self.client.get(self.url), 'First payment due date')
        self.assertContains(self.save_schedule(), 'Repayment schedule saved.')
        plan = schedule_projection(self.debt, self.today)
        self.assertEqual([r['expected'] for r in plan['rows']], [3000,3000,3000,1000])
        self.assertEqual(plan['overdue_cents'], 6000)
        self.assertEqual(self.debt.status, 'Overdue')
        self.assertContains(self.client.get(reverse('receivables')), 'Next unpaid installment')
        self.assertFalse(self.debt.repayments.exists())
        self.assertFalse(TransactionEntry.objects.exists())
        self.assertFalse(IncomeReceipt.objects.exists())
        self.assertFalse(Obligation.objects.exists())
        self.assertFalse(Account.objects.exists())

    def test_actual_partial_early_and_voided_payments(self):
        self.save_schedule()
        payment = ReceivableRepayment.objects.create(receivable=self.debt, amount_cents=4500,
                                                     received_on=self.today)
        plan = schedule_projection(self.debt, self.today)
        self.assertEqual([r['applied'] for r in plan['rows']], [3000,1500,0,0])
        self.assertEqual(plan['overdue_cents'], 1500)
        self.assertEqual(self.debt.outstanding_cents, 5500)
        payment.voided=True
        payment.save()
        self.assertEqual(schedule_projection(self.debt, self.today)['overdue_cents'], 6000)
        ReceivableRepayment.objects.create(receivable=self.debt, amount_cents=10000, received_on=self.today)
        self.assertIsNone(schedule_projection(self.debt, self.today)['next_installment'])
        self.assertEqual(self.debt.status, 'Paid in full')

    def test_remaining_balance_and_edit_without_rebasing(self):
        prior = ReceivableRepayment.objects.create(receivable=self.debt, amount_cents=2500, received_on=self.today)
        self.assertContains(self.save_schedule(basis='remaining', first_on=self.today), 'Repayment schedule saved.')
        self.assertEqual(self.debt.repayment_credit_cents,2500)
        plan = schedule_projection(self.debt,self.today)
        self.assertEqual([r['expected'] for r in plan['rows']], [3000,3000,1500])
        self.assertEqual(plan['next_installment']['status'],'Due today')
        ReceivableRepayment.objects.create(receivable=self.debt, amount_cents=1000, received_on=self.today)
        self.save_schedule(basis='keep', first_on=self.today, installment='25.00')
        self.assertEqual(self.debt.repayment_credit_cents,2500)
        self.assertEqual(schedule_projection(self.debt,self.today)['rows'][0]['applied'],1000)
        prior.voided=True
        prior.save()
        plan = schedule_projection(self.debt,self.today)
        self.assertEqual(plan['credit_shortfall'],1500)
        self.assertEqual(sum(r['remaining'] for r in plan['rows'])+plan['credit_shortfall'],self.debt.outstanding_cents)
        self.assertContains(self.client.get(self.detail),'prior credit is now unpaid')
        self.assertContains(self.save_schedule(frequency='', first_on='', installment='', basis=''), 'Repayment schedule removed.')
        self.assertFalse(self.debt.repayment_frequency)
        self.assertEqual(self.debt.repayments.count(),2)
        self.assertEqual(self.debt.outstanding_cents,9000)

    def test_monthly_end_of_month_and_leap_year(self):
        plan=planned_installments(10000,0,3000,date(2028,1,31),'monthly')
        self.assertEqual([d for d,_ in plan],[date(2028,1,31),date(2028,2,29),date(2028,3,31),date(2028,4,30)])
        self.assertEqual([a for _,a in plan],[3000,3000,3000,1000])
        self.assertEqual(planned_installments(2000,0,1000,date(2027,1,31),'quarterly')[1][0],date(2027,4,30))
        self.assertEqual(planned_installments(2000,0,1000,date(2027,1,1),'biweekly')[1][0],date(2027,1,15))

    def test_validation_and_portability(self):
        for data in (dict(first_on=self.debt.opened_on-timedelta(days=1)),dict(installment='0'),dict(installment='.01'),
                     dict(first_on=''),dict(basis='')):
            response=self.save_schedule(**data)
            self.assertEqual(response.status_code,200)
            self.assertFalse(self.debt.repayment_frequency)
        self.assertContains(self.save_schedule(), 'Repayment schedule saved.')
        payload=json.dumps(json_export(),default=str)
        self.debt.delete()
        json_import(payload)
        restored=Receivable.objects.get()
        self.assertEqual(restored.repayment_first_on,self.first)
        self.assertEqual(restored.repayment_installment_cents,3000)
        self.assertEqual(restored.repayment_frequency,'weekly')
        # Previous exports omit these fields and import with no schedule.
        prior=json.loads(payload)
        prior['version']=14
        for row in prior['records']:
            if row['model']=='ledger.receivable':
                for field in ('repayment_frequency','repayment_first_on','repayment_final_on','repayment_installment_cents','repayment_credit_cents'):
                    row['fields'].pop(field)
        restored.delete()
        json_import(json.dumps(prior))
        self.assertFalse(Receivable.objects.get().repayment_frequency)

    def test_timeframe_monthly_exact_division_and_preview(self):
        self.debt.due_on = date(2027,12,10)
        self.debt.save()
        self.assertEqual(self.client.get(self.url).context['form'].initial['final_on'],date(2027,12,10))
        self.assertEqual(self.client.get(self.url).context['form'].initial['method'],'timeframe')
        data=dict(frequency='monthly', first_on=date(2027,1,10), final_on=date(2027,12,10),
                  method='timeframe', installment='', basis='original')
        result=self.client.post(self.url,dict(data,preview='1'))
        self.assertContains(result,'12 installments')
        self.assertContains(result,'$8.33')
        self.assertContains(result,'$8.34')
        self.assertContains(result,'Preview only')
        self.debt.refresh_from_db()
        self.assertFalse(self.debt.repayment_frequency)
        self.assertContains(self.save_schedule(**data),'12 installments')
        self.assertEqual(self.debt.repayment_final_on,date(2027,12,10))
        self.assertIsNone(self.debt.repayment_installment_cents)
        plan=schedule_projection(self.debt,self.today)
        self.assertEqual([r['due_on'] for r in plan['rows']],[date(2027,m,10) for m in range(1,13)])
        self.assertEqual([r['expected'] for r in plan['rows']],[834]*4+[833]*8)
        self.assertEqual(sum(r['expected'] for r in plan['rows']),10000)
        self.assertFalse(self.debt.repayments.exists())
        # Explicitly return to fixed amounts; final date does not constrain fixed plans.
        self.save_schedule(method='fixed',first_on=date(2027,1,10),final_on=date(2027,12,10),installment='25.00')
        self.assertIsNone(self.debt.repayment_final_on)
        self.assertEqual(self.debt.repayment_installment_cents,2500)

    def test_timeframe_short_last_interval_and_validation(self):
        plan=planned_installments(1000,0,None,date(2028,1,31),'monthly',date(2028,3,15))
        self.assertEqual(plan,[(date(2028,1,31),334),(date(2028,2,29),333),(date(2028,3,15),333)])
        self.assertEqual(planned_installments(1000,0,None,date(2027,1,10),'monthly',date(2027,1,10)),
                         [(date(2027,1,10),1000)])
        for first,final,principal in [(date(2027,1,10),date(2027,1,9),1000),
                                      (date(2027,1,10),date(2027,2,10),1),
                                      (date(2027,1,10),date(2040,1,10),10000)]:
            with self.assertRaises(ValidationError):
                planned_installments(principal,0,None,first,'weekly',final)
        self.assertContains(self.save_schedule(method='timeframe',installment='',final_on=''), 'Choose the final payment due date.')
        self.assertFalse(self.debt.repayment_frequency)

    def test_timeframe_remaining_and_portability(self):
        ReceivableRepayment.objects.create(receivable=self.debt,amount_cents=2500,received_on=self.today)
        self.save_schedule(frequency='monthly',method='timeframe',first_on=date(2027,1,10),
                           final_on=date(2027,3,10),installment='',basis='remaining')
        self.assertEqual(self.debt.repayment_credit_cents,2500)
        self.assertEqual([r['expected'] for r in self.debt.repayment_plan['rows']],[2500,2500,2500])
        data=json.dumps(json_export(),default=str)
        self.debt.repayments.all().delete()
        self.debt.delete()
        json_import(data)
        restored=Receivable.objects.get()
        self.assertEqual(restored.repayment_final_on,date(2027,3,10))
        self.assertEqual(restored.repayment_plan['installment_count'],3)
        self.assertEqual(restored.outstanding_cents,7500)

    def test_schedule_permission(self):
        self.client.logout()
        response=self.client.post(self.url,self.form)
        self.assertEqual(response.status_code,302)
        self.debt.refresh_from_db()
        self.assertFalse(self.debt.repayment_frequency)
