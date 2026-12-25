from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import plaid
from .bank_refresh import process_pending_refresh, queue_due_refresh
from .models import Account, BankRefresh, BankRefreshSchedule, ReminderPreferences, StatementImport, StatementImportRow
from .reminders import publish_bank_activity, send_bank_activity


@override_settings(SECURE_SSL_REDIRECT=False, PLAID_MODE='trial', PLAID_CLIENT_ID='synthetic-client',
                   PLAID_SECRET_FILE='synthetic.secret', NTFY_TOPIC_URL='https://ntfy.example.test/dueframe')
class BankScheduleTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.before = timezone.make_aware(datetime.combine(self.today, time(4, 59)))
        self.at_refresh = self.before + timedelta(minutes=1)
        self.at_notification = self.at_refresh + timedelta(hours=3)
        self.owner = get_user_model().objects.create_user('synthetic-bank-schedule-owner')

    def enable(self):
        return BankRefreshSchedule.objects.create(mode='trial', enabled=True, notify_enabled=True,
                                                  first_refresh_on=self.today)

    def test_opt_in_and_activation_after_refresh_time_wait_until_tomorrow(self):
        self.assertIsNone(queue_due_refresh(self.at_refresh))
        self.assertFalse(BankRefresh.objects.exists())
        url = reverse('bank_connection')
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.owner)
        with patch('ledger.plaid.connections', return_value=[]), patch('django.utils.timezone.now',
                                                                     return_value=self.at_notification):
            self.assertRedirects(self.client.post(url, {
                'action': 'save_schedule', 'enabled': 'on', 'refresh_time': '05:00',
                'notify_enabled': 'on', 'notify_time': '08:00',
            }), url)
            self.assertContains(self.client.get(url), 'Next scheduled refresh')
        schedule = BankRefreshSchedule.current('trial')
        self.assertEqual(schedule.first_refresh_on, self.today + timedelta(days=1))
        self.assertIsNone(queue_due_refresh(self.at_notification))
        self.assertIsNotNone(queue_due_refresh(self.at_refresh + timedelta(days=1)))

    def test_uses_pending_manual_request_and_only_one_automatic_refresh_per_day(self):
        self.enable()
        self.assertIsNone(queue_due_refresh(self.before))
        job = BankRefresh.objects.create(mode='trial')
        self.assertEqual(queue_due_refresh(self.at_refresh), job.pk)
        job.refresh_from_db()
        self.assertEqual(job.automatic_for, self.today)
        self.assertIsNone(queue_due_refresh(self.at_refresh + timedelta(hours=1)))
        self.assertIsNone(queue_due_refresh(self.at_refresh + timedelta(days=1)))
        self.assertEqual(BankRefresh.objects.count(), 1)
        job.completed_at = self.at_refresh
        job.save(update_fields=['completed_at'])
        self.assertIsNone(queue_due_refresh(self.at_notification))
        self.assertIsNotNone(queue_due_refresh(self.at_refresh + timedelta(days=1)))
        self.assertEqual(BankRefresh.objects.count(), 2)

    def test_rows_are_attributed_atomically_and_existing_batches_not_counted(self):
        self.enable()
        account = Account.objects.create(name='Synthetic checking', kind='checking')
        bank = {'id': 'one', 'name': 'Synthetic checking', 'mask': None, 'kind': 'checking'}
        connection = plaid.BankConnection('one', 'Synthetic bank', 'private-synthetic-token')
        def row(number):
            return {'external_id': str(number), 'posted_on': self.today.isoformat(),
                    'description': f'Synthetic purchase {number}', 'amount_cents': 123, 'kind': 'expense'}
        plaid.stage_preview(bank, account, [row(1)], queue_only=True)
        job_id = queue_due_refresh(self.at_refresh)
        with patch('ledger.bank_refresh.queue_due_refresh'), patch('ledger.plaid.connections', return_value=[connection]), \
                patch('ledger.plaid.bank_accounts', return_value=[bank]), \
                patch('ledger.plaid.current_balances', return_value={bank['id']: (1000, self.today)}), \
                patch('ledger.plaid.posted_transactions', return_value=[row(1), row(2), row(3)]):
            process_pending_refresh()
        job = BankRefresh.objects.get(pk=job_id)
        self.assertEqual(job.result['new_rows'], 2)
        self.assertEqual(len(job.new_batches), 1)
        self.assertEqual(StatementImportRow.objects.filter(batch_id__in=job.new_batches).count(), 2)
        self.assertEqual(StatementImportRow.objects.count(), 3)
        self.assertEqual(StatementImport.objects.filter(committed_at__isnull=True).count(), 2)
        with patch('ledger.reminders.publish_bank_activity') as publisher:
            self.assertIsNone(send_bank_activity(self.at_notification - timedelta(minutes=1)))
            self.assertEqual(send_bank_activity(self.at_notification), ReminderPreferences.DigestStatus.SENT)
            self.assertIsNone(send_bank_activity(self.at_notification + timedelta(hours=1)))
            publisher.assert_called_once_with()
        self.assertFalse(ReminderPreferences.objects.exists())
        # Next day the identical batch still awaits review, but must not trigger the new activity notification.
        other = queue_due_refresh(self.at_refresh + timedelta(days=1))
        with patch('ledger.bank_refresh.queue_due_refresh'), patch('ledger.plaid.connections', return_value=[connection]), \
                patch('ledger.plaid.bank_accounts', return_value=[bank]), \
                patch('ledger.plaid.current_balances', return_value={bank['id']: (1000, self.today)}), \
                patch('ledger.plaid.posted_transactions', return_value=[row(1), row(2), row(3)]):
            process_pending_refresh()
        self.assertEqual(BankRefresh.objects.get(pk=other).result['new_rows'], 0)
        with patch('ledger.reminders.publish_bank_activity') as publisher:
            self.assertIsNone(send_bank_activity(self.at_notification + timedelta(days=1)))
            publisher.assert_not_called()

    def test_restart_preserves_created_rows_and_records_notification_failure_once(self):
        self.enable()
        accounts = [Account.objects.create(name=f'Synthetic account {i}', kind='checking') for i in (1, 2)]
        banks = [{'id': str(i), 'name': f'Synthetic account {i}', 'mask': None, 'kind': 'checking'} for i in (1, 2)]
        connection = plaid.BankConnection('one', 'Synthetic bank', 'private-token')
        for account, bank in zip(accounts, banks):
            plaid.save_account_match(bank, account)
        def fetch(access, bank, days):
            return [{'external_id': bank['id'], 'posted_on': self.today.isoformat(), 'description': 'Synthetic purchase',
                     'amount_cents': 123, 'kind': 'expense'}]
        def fail_second(access, bank, days):
            if bank == banks[1]:
                raise OperationalError('Synthetic interruption')
            return fetch(access, bank, days)
        job_id = queue_due_refresh(self.at_refresh)
        with patch('ledger.bank_refresh.queue_due_refresh'), patch('ledger.plaid.connections', return_value=[connection]), \
                patch('ledger.plaid.bank_accounts', return_value=banks), \
                patch('ledger.plaid.current_balances', return_value={}):
            with patch('ledger.plaid.posted_transactions', side_effect=fail_second):
                with self.assertRaises(OperationalError):
                    process_pending_refresh()
            partial = BankRefresh.objects.get(pk=job_id)
            self.assertIsNone(partial.completed_at)
            self.assertEqual(len(partial.new_batches), 1)
            with patch('ledger.plaid.posted_transactions', side_effect=fetch):
                process_pending_refresh()
        finished = BankRefresh.objects.get(pk=job_id)
        self.assertEqual(finished.result['new_rows'], 2)
        self.assertEqual(len(finished.new_batches), 2)
        with patch('ledger.reminders.publish_bank_activity', side_effect=TimeoutError) as publisher:
            self.assertEqual(send_bank_activity(self.at_notification), ReminderPreferences.DigestStatus.FAILED)
            self.assertIsNone(send_bank_activity(self.at_notification + timedelta(minutes=1)))
            publisher.assert_called_once_with()

    def test_already_reviewed_new_rows_and_stale_reviews_do_not_notify(self):
        self.enable()
        account = Account.objects.create(name='Synthetic checking', kind='checking')
        bank = {'id': 'one', 'name': 'Synthetic checking', 'mask': None, 'kind': 'checking'}
        def row(number):
            return {'external_id': str(number), 'posted_on': self.today.isoformat(),
                    'description': 'Synthetic purchase', 'amount_cents': 123, 'kind': 'expense'}
        stale = plaid.stage_preview(bank, account, [row(1)], queue_only=True)
        fresh = plaid.stage_preview(bank, account, [row(2)], queue_only=True)
        fresh.committed_at = self.at_refresh
        fresh.save(update_fields=['committed_at'])
        BankRefresh.objects.create(mode='trial', automatic_for=self.today, completed_at=self.at_refresh,
                                   new_batches=[fresh.pk], result={'new_rows': 1})
        with patch('ledger.reminders.publish_bank_activity') as publisher:
            self.assertIsNone(send_bank_activity(self.at_notification))
            self.assertIsNone(send_bank_activity(self.at_notification + timedelta(hours=1)))
            publisher.assert_not_called()
        self.assertIsNone(stale.committed_at)

    def test_notification_body_is_generic_and_no_financial_details(self):
        with patch('ledger.reminders.build_opener') as opener:
            opener.return_value.open.return_value.__enter__.return_value.status = 200
            publish_bank_activity()
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.data, b'New bank transactions are ready for review in Dueframe.')
        self.assertEqual(request.get_header('Title'), 'Dueframe bank activity')
        self.assertEqual(request.get_header('Firebase'), 'no')
