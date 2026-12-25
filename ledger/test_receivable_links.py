import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Account, AccountKind, Receivable, ReceivableRepayment, StatementImport, TransactionEntry, TransactionKind, TransactionType
from .portability import json_export, json_import
from .receivable_links import record_loan_transaction
from .statement_imports import commit_statement, digest_values, stage_records
from .transaction_types import available_types


@override_settings(SECURE_SSL_REDIRECT=False)
class ReceivableLinksTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.account = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        self.today = timezone.localdate()
        self.opened = self.today - timedelta(days=2)
        self.base = {'account':self.account.pk,'posted_on':self.opened,'description':'Fictional borrower ABC','amount':'100.00'}

    def save_transaction(self, **extra):
        return self.client.post(reverse('transaction_new'), dict(self.base, **extra))

    def test_outgoing_and_existing_legacy_are_idempotent(self):
        legacy = TransactionType.objects.create(name='Outgoing Loan', kind='expense')
        old = TransactionEntry.objects.create(account=self.account,posted_on=self.opened,kind='expense',
                                             custom_type=legacy,description='Historical',amount_cents=123)
        self.assertFalse(Receivable.objects.exists())  # no retroactive migration
        self.assertNotIn(TransactionKind.LOAN_GIVEN, [x['value'] for x in available_types()])
        self.assertEqual(self.save_transaction(kind=f'custom:{legacy.pk}').status_code,302)
        entry = TransactionEntry.objects.latest('pk')
        debt = Receivable.objects.get()
        self.assertEqual((entry.kind,debt.source_transaction_id,debt.principal_cents),('expense',entry.pk,10000))
        self.assertTrue(debt.debtor_needs_review)
        record_loan_transaction(entry)
        self.assertEqual(Receivable.objects.count(),1)
        self.assertFalse(old.has_loan_link)
        self.assertEqual(self.client.post(reverse('transaction_edit',args=[entry.pk]),dict(self.base,kind=f'custom:{legacy.pk}')).status_code,302)
        self.assertEqual(Receivable.objects.count(),1)
        self.assertContains(self.client.get(reverse('receivable_detail',args=[debt.pk])), 'Review or edit it.')
        self.assertContains(self.client.get(reverse('transactions',query={'month':self.opened.strftime('%Y-%m')})),'Linked receivable')

    def test_existing_principal_link_and_preserved_loan_on_unlink(self):
        debt=Receivable.objects.create(debtor='Example',principal_cents=10000,opened_on=self.opened)
        self.assertEqual(self.save_transaction(kind='loan_given',loan_receivable=debt.pk).status_code,302)
        entry=TransactionEntry.objects.get()
        debt.refresh_from_db()
        self.assertEqual(debt.source_transaction_id,entry.pk)
        self.assertEqual(self.save_transaction(kind='loan_given',loan_receivable=debt.pk).status_code,200)
        self.assertEqual(TransactionEntry.objects.count(),1)
        edit=reverse('transaction_edit',args=[entry.pk])
        self.assertContains(self.client.post(edit,dict(self.base,kind='expense')),'Unlink it before')
        self.assertContains(self.client.post(edit,dict(self.base,kind='loan_given',amount='120')),'Unlink it before')
        self.client.post(reverse('transaction_delete',args=[entry.pk]))
        self.assertTrue(TransactionEntry.objects.filter(pk=entry.pk).exists())
        self.client.post(reverse('transaction_unlink_loan',args=[entry.pk]))
        debt.refresh_from_db()
        self.assertIsNone(debt.source_transaction_id)
        self.assertEqual(self.client.post(edit,dict(self.base,kind='loan_given')).status_code,302)
        self.assertEqual(Receivable.objects.count(),1)  # detaching cannot silently create another debt on save
        self.assertEqual(self.client.post(edit,dict(self.base,kind='loan_given',loan_receivable=debt.pk)).status_code,302)
        self.client.post(reverse('transaction_unlink_loan',args=[entry.pk]))
        self.assertEqual(self.client.post(edit,dict(self.base,kind='expense')).status_code,302)
        self.assertEqual(Receivable.objects.count(),1)

    def test_repayments_and_portability(self):
        self.assertEqual(self.save_transaction(kind='loan_given').status_code,302)
        debt=Receivable.objects.get()
        incoming=dict(posted_on=self.today,description='Synthetic repayment',kind='loan_return',amount='30',loan_receivable=debt.pk)
        self.assertEqual(self.save_transaction(**incoming).status_code,302)
        self.assertEqual(debt.outstanding_cents,7000)
        self.assertContains(self.save_transaction(**dict(incoming,amount='71')), 'Repayment exceeds')
        self.assertContains(self.save_transaction(**incoming),'A repayment with the same date and amount already exists')
        self.assertEqual(TransactionEntry.objects.count(),2)
        recorded=ReceivableRepayment.objects.create(receivable=debt,received_on=self.today,amount_cents=4000)
        self.assertEqual(self.save_transaction(**dict(incoming,amount='40',loan_repayment=recorded.pk)).status_code,302)
        self.assertEqual(debt.outstanding_cents,3000)
        self.assertEqual(debt.repayments.count(),2)
        self.assertEqual(self.save_transaction(**dict(incoming,amount='10',loan_receivable='')).status_code,302)
        self.assertEqual(debt.repayments.count(),2)
        payload=json.dumps(json_export(),default=str)
        ReceivableRepayment.objects.all().delete()
        Receivable.objects.all().delete()
        TransactionEntry.objects.all().delete()
        self.account.delete()
        json_import(payload)
        restored=Receivable.objects.get()
        self.assertEqual(restored.outstanding_cents,3000)
        self.assertIsNotNone(restored.source_transaction)
        self.assertEqual(restored.repayments.filter(source_transaction__isnull=False).count(),2)

    def test_import_classification_and_retry(self):
        legacy = TransactionType.objects.create(name='Outgoing Loan', kind='expense')
        entry={'posted_on':self.opened.isoformat(),'amount_cents':2500,'kind':'expense',
               'description':'Synthetic bank advance','external_id':'fake-123'}
        batch=stage_records(self.account,StatementImport.Origin.BANK,'Synthetic bank',digest_values('loan-import'),
                            [entry],namespace='synthetic-bank')
        row=batch.rows.get()
        commit_statement(batch.pk,{row.pk:('add',f'custom:{legacy.pk}')},False)
        row.refresh_from_db()
        self.assertEqual(Receivable.objects.get().source_transaction_id,row.transaction_id)
        commit_statement(batch.pk,{row.pk:('add',f'custom:{legacy.pk}')},False)
        self.assertEqual(Receivable.objects.count(),1)
        self.assertEqual(TransactionEntry.objects.count(),1)
        repeat=stage_records(self.account,StatementImport.Origin.BANK,'Synthetic bank',digest_values('loan-import-retry'),
                            [entry],namespace='synthetic-bank')
        repeat_row=repeat.rows.get()
        commit_statement(repeat.pk,{repeat_row.pk:(f'link:{row.transaction_id}',f'custom:{legacy.pk}')},False)
        self.assertEqual(Receivable.objects.count(),1)
        self.assertEqual(TransactionEntry.objects.count(),1)
