import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Account, Obligation, Payment, Receivable, ReceivableRepayment, TransactionEntry
from .portability import json_import


@override_settings(SECURE_SSL_REDIRECT=False)
class ReceivableWorkflowTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user(username='synthetic-owner', password='not-a-real-password'))
        self.today = timezone.localdate()

    def test_form_workflow_corrections_and_export(self):
        r = self.client.get(reverse('receivable_new'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Original amount owed')
        form = {'debtor': 'Fictional borrower', 'description': 'Example', 'principal': '100.00',
                'opened_on': self.today, 'due_on': self.today + timedelta(days=7)}
        response = self.client.post(reverse('receivable_new'), form, follow=True)
        self.assertContains(response, '$100.00')
        debt = Receivable.objects.get()
        self.assertContains(self.client.get(reverse('receivables')), 'Money owed to you')
        url = reverse('receivable_repayment_new', args=[debt.pk])
        self.assertContains(self.client.get(url), 'Amount received')
        self.assertContains(self.client.post(url, {'amount': '25.00', 'received_on': self.today}, follow=True), '$75.00')
        payment = debt.repayments.get()
        rejected = self.client.post(url, {'amount': '75.01', 'received_on': self.today})
        self.assertContains(rejected, 'Repayment exceeds')
        self.assertEqual(debt.repayments.count(), 1)
        correction = reverse('receivable_repayment_edit', args=[debt.pk, payment.pk])
        self.assertContains(self.client.post(correction, {'amount': '40.00', 'received_on': self.today}, follow=True), '$60.00')
        self.assertContains(self.client.post(reverse('receivable_edit', args=[debt.pk]), dict(form, principal='39.00')), 'Principal cannot be less')
        self.assertContains(self.client.post(url, {'amount': '60.00', 'received_on': self.today}, follow=True), 'Paid in full')
        self.assertEqual(debt.outstanding_cents, 0)
        self.assertContains(self.client.post(correction, {'amount': '40.00', 'received_on': self.today, 'voided': 'on'}, follow=True), 'Voided')
        self.assertEqual(debt.outstanding_cents, 4000)
        self.assertFalse(Account.objects.exists())
        self.assertFalse(Obligation.objects.exists())
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(TransactionEntry.objects.exists())
        payload = self.client.get(reverse('export_data', args=['json'])).content
        records = json.loads(payload)['records']
        self.assertEqual(len([row for row in records if row['model'] == 'ledger.receivablerepayment']), 2)
        ReceivableRepayment.objects.all().delete()
        Receivable.objects.all().delete()
        json_import(payload)
        self.assertEqual(Receivable.objects.get().outstanding_cents, 4000)

    def test_login_and_overdue(self):
        debt = Receivable.objects.create(debtor='Example', principal_cents=5000,
                                        opened_on=self.today-timedelta(days=5), due_on=self.today-timedelta(days=1))
        self.assertContains(self.client.get(reverse('receivables')), 'Overdue')
        self.client.logout()
        self.assertRedirects(self.client.get(reverse('receivable_detail', args=[debt.pk])),
                             '/login/?next=' + reverse('receivable_detail', args=[debt.pk]), fetch_redirect_response=False)

    def test_invalid_dates_amounts_and_old_exports(self):
        old = json.dumps({'format': 'dueframe', 'version': 12, 'currency': 'USD', 'records': []}).encode()
        self.assertEqual(json_import(old), 0)
        self.assertFalse(Receivable.objects.exists())
        new_url = reverse('receivable_new')
        data = {'debtor': 'Fictional borrower', 'principal': '100.00', 'opened_on': self.today,
                'due_on': self.today - timedelta(days=1)}
        self.assertContains(self.client.post(new_url, data), 'Due date must be on or after')
        self.assertFalse(Receivable.objects.exists())
        debt = Receivable.objects.create(debtor='Example', principal_cents=10000, opened_on=self.today)
        other = Receivable.objects.create(debtor='Other', principal_cents=10000, opened_on=self.today)
        url = reverse('receivable_repayment_new', args=[debt.pk])
        for value, day in [('0', self.today), ('-1', self.today),
                           ('10.00', self.today + timedelta(days=1)), ('10.00', self.today - timedelta(days=1))]:
            self.assertEqual(self.client.post(url, {'amount': value, 'received_on': day}).status_code, 200)
            self.assertFalse(debt.repayments.exists())
        self.client.post(url, {'amount': '20.00', 'received_on': self.today})
        repayment = debt.repayments.get()
        self.assertEqual(self.client.post(reverse('receivable_repayment_edit', args=[other.pk, repayment.pk]),
                                          {'amount': '40.00', 'received_on': self.today}).status_code, 404)
        self.assertEqual(debt.outstanding_cents, 8000)
