from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Account, BankRefreshSchedule, StatementImport, StatementImportRow


@override_settings(SECURE_SSL_REDIRECT=False, NTFY_TOPIC_URL='', PLAID_MODE='')
class BankReviewNoticeTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('synthetic-notice-owner')
        self.account = Account.objects.create(name='Synthetic account', kind='checking')
        self.url = reverse('bank_review_status')

    def batch(self, number, *, origin='bank', committed=False, deleted=False, rows=1,
              outcome=StatementImportRow.Outcome.PENDING):
        batch = StatementImport.objects.create(
            account=self.account, origin=origin, source='Synthetic import', digest=f'{number:064x}',
            committed_at=timezone.now() if committed else None,
            deleted_at=timezone.now() if deleted else None,
        )
        StatementImportRow.objects.bulk_create([
            StatementImportRow(batch=batch, number=i+1, posted_on=timezone.localdate(),
                               description='Synthetic transaction', amount_cents=100,
                               kind='expense', outcome=outcome)
            for i in range(rows)
        ])
        return batch

    def test_private_notice_and_status_exclude_nonbank_deleted_reviewed_and_nonpending(self):
        pending = self.batch(1, rows=2)
        self.batch(2, origin='pdf', rows=3)
        self.batch(3, origin='agent', rows=4)
        self.batch(4, committed=True)
        self.batch(5, deleted=True)
        self.batch(6, outcome=StatementImportRow.Outcome.SKIPPED)
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertNotContains(self.client.get(reverse('login')), 'data-bank-review-notice')
        self.client.force_login(self.owner)
        response = self.client.get(reverse('data_tools'))
        self.assertContains(response, '2 bank transactions awaiting review.')
        self.assertContains(response, f'href="{reverse("import_history")}?status=pending"')
        self.assertNotContains(response, 'data-bank-review-notice="' + self.url + '" hidden')
        response = self.client.get(self.url)
        self.assertEqual(response.json(), {'count': 2})
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(self.client.post(self.url).status_code, 405)
        # A completed review removes the notice; no notification state or ntfy is required.
        pending.committed_at = timezone.now()
        pending.save(update_fields=['committed_at'])
        self.assertEqual(self.client.get(self.url).json(), {'count': 0})
        self.assertContains(self.client.get(reverse('data_tools')), 'data-bank-review-notice="' + self.url + '" hidden')
        self.assertFalse(BankRefreshSchedule.objects.exists())

    def test_existing_and_new_pending_rows_are_visible_even_without_scheduled_refresh(self):
        first = self.batch(7)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse('data_tools')), '1 bank transaction awaiting review.')
        self.batch(8, rows=2)
        self.assertEqual(self.client.get(self.url).json(), {'count': 3})
        first.deleted_at = timezone.now()
        first.save(update_fields=['deleted_at'])
        self.assertEqual(self.client.get(self.url).json(), {'count': 2})
        self.assertContains(self.client.get(reverse('transactions')), '2 bank transactions awaiting review.')
