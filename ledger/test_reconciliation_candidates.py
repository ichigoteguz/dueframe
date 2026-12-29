from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (Account, AccountKind, Allocation, Obligation, Payment, PaymentState,
                     Route, SpendingCategory, StatementImport, StatementImportRow, TransactionEntry,
                     TransactionKind, TransactionType)
from .services import month_of


@override_settings(SECURE_SSL_REDIRECT=False)
class ReconciliationCandidateTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-reconcile'))
        self.today = timezone.localdate()
        self.date = self.today - timedelta(days=1)
        self.bank = Account.objects.create(name='Checking', kind=AccountKind.CHECKING)
        self.card = Account.objects.create(name='Card', kind=AccountKind.CREDIT)
        self.utility = Account.objects.create(name='Utility', kind=AccountKind.UTILITY)
        self.category = SpendingCategory.objects.create(name='Bills')
        self.subtype = TransactionType.objects.create(name='Internet bill', kind=TransactionKind.EXPENSE)
        self.page = reverse('reconciliation', query={'month': month_of(self.date).isoformat()[:7]})

    def imported(self, n, *, account=None, description='Utility', date=None, amount=4000, kind='expense',
                 category=None, custom=None):
        account = account or self.bank
        date = date or self.date
        row = TransactionEntry.objects.create(account=account, posted_on=date, description=description,
                                              amount_cents=amount, kind=kind, category=category, custom_type=custom)
        batch = StatementImport.objects.create(account=account, origin='bank', source='Synthetic', digest=f'{n:064x}',
                                               committed_at=timezone.now())
        StatementImportRow.objects.create(batch=batch, transaction=row, number=1, posted_on=date, description=description,
                                         amount_cents=amount, kind=kind, outcome='imported')
        return row

    def payment(self, *, date=None, cents=4000, funding=None, destination=None):
        return Payment.objects.create(funding=funding or self.bank, destination=destination or self.utility,
                                      amount_cents=cents, state=PaymentState.POSTED, posted_on=date or self.date)

    def test_default_hides_ordinary_imports_but_preserves_direct_access(self):
        row = self.imported(1, description='Unrelated grocery', amount=2222)
        self.assertNotContains(self.client.get(self.page), row.description)
        self.assertContains(self.client.get(self.page + '&all_linkable=yes'), row.description)
        self.assertEqual(self.client.get(reverse('transaction_obligations', args=[row.pk])).status_code, 200)

    def test_near_date_match_requires_confirmation_preserves_bank_type_and_allocations(self):
        entry = self.imported(2, date=self.today, category=self.category, custom=self.subtype)
        payment = self.payment()
        obligation = Obligation.objects.create(account=self.utility,label='Synthetic bill',billing_month=month_of(self.date),
                                               due_on=self.date,expected_cents=4000, route=Route.CASH)
        allocation = Allocation.objects.create(payment=payment, obligation=obligation, amount_cents=4000)
        response = self.client.get(self.page)
        self.assertContains(response, 'Link existing bank transaction')
        self.assertContains(response, '1 day difference')
        self.assertContains(response, 'Internet bill')
        self.assertContains(response, 'Bills')
        add = reverse('transaction_from_source', args=['payment', payment.pk])
        self.assertEqual(self.client.get(add).status_code, 302)
        self.assertEqual(self.client.post(add, {'description':'Duplicate','kind':'expense'}).status_code,302)
        self.assertEqual(TransactionEntry.objects.count(),1)
        link = reverse('transaction_link', args=['payment',payment.pk])
        self.client.post(link, {'entry':entry.pk})
        entry.refresh_from_db(); self.assertIsNone(entry.payment_id)
        self.client.post(link, {'entry':entry.pk,'confirm_bank_match':'yes'})
        entry.refresh_from_db(); payment.refresh_from_db(); allocation.refresh_from_db()
        self.assertEqual((entry.payment_id, entry.category_id, entry.custom_type_id, entry.posted_on),
                         (payment.pk,self.category.pk,self.subtype.pk,self.today))
        self.assertEqual(payment.posted_on,self.today)
        self.assertTrue(entry.reconciliation_current)
        self.assertEqual(allocation.payment_id,payment.pk)
        self.assertEqual(TransactionEntry.objects.count(),1)
        self.assertEqual(entry.imports.count(),1)
        self.assertNotContains(self.client.get(self.page), 'Link existing bank transaction')
        self.client.post(link, {'entry':entry.pk,'confirm_bank_match':'yes'})
        self.assertEqual(TransactionEntry.objects.count(),1)

    def test_wrong_funding_suggestion_requires_merchant_match(self):
        wrong = self.imported(3, account=self.card, description='Unrelated merchant')
        right = self.imported(4, account=self.card, description='UTILITY', custom=self.subtype)
        payment = self.payment()
        response = self.client.get(self.page)
        self.assertContains(response, 'Funding account will change to Card')
        self.assertNotContains(response,'Unrelated merchant')
        link = reverse('transaction_link', args=['payment',payment.pk])
        self.client.post(link, {'entry':wrong.pk, 'confirm_bank_match':'yes'})
        wrong.refresh_from_db(); self.assertIsNone(wrong.payment_id)
        self.client.post(link, {'entry':right.pk, 'confirm_bank_match':'yes'})
        right.refresh_from_db(); payment.refresh_from_db()
        self.assertEqual(payment.funding_id,self.card.pk)
        self.assertEqual(right.payment_id,payment.pk)
        self.assertEqual(right.account_id,self.card.pk)
        self.assertEqual(right.custom_type_id,self.subtype.pk)
        self.assertTrue(right.reconciliation_current)

    def test_incompatible_import_is_not_recategorized(self):
        entry = self.imported(5, category=self.category)
        payment = self.payment(destination=self.card)
        response=self.client.get(self.page)
        self.assertContains(response,'Review this transaction')
        self.assertNotContains(response,'Link existing bank transaction')
        link=reverse('transaction_link',args=['payment',payment.pk])
        self.client.post(link,{'entry':entry.pk,'confirm_bank_match':'yes'})
        entry.refresh_from_db(); self.assertIsNone(entry.payment_id)
        self.assertEqual(entry.kind,'expense')
        self.assertEqual(entry.category_id,self.category.pk)

    def test_distant_bank_match_not_suggested_and_separate_add_requires_confirmation(self):
        row=self.imported(6,date=self.date-timedelta(days=4))
        payment=self.payment()
        self.assertNotContains(self.client.get(self.page),'Link existing bank transaction')
        near=self.imported(7)
        add=reverse('transaction_from_source',args=['payment',payment.pk])+'?distinct=yes'
        self.assertContains(self.client.get(add),'I verified this is a separate transaction')
        self.client.post(add,{'description':'Separate','kind':'expense'})
        self.assertEqual(TransactionEntry.objects.count(),2)
        self.client.post(add,{'description':'Separate','kind':'expense','confirm_distinct':'yes'})
        self.assertEqual(TransactionEntry.objects.count(),3)
        self.assertTrue(TransactionEntry.objects.filter(payment=payment,description='Separate').exists())
