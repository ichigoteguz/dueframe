from datetime import date, datetime, time, timedelta, timezone as utc_timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Account, Allocation, Definition, Obligation, Payment, PaymentState, ReminderPreferences, Rule
from .reminders import publish_digest, reminder_rows, send_daily_digest
from .services import month_of, shift_month


@override_settings(SECURE_SSL_REDIRECT=False, NTFY_TOPIC_URL='', NTFY_TOKEN='', NTFY_TOKEN_FILE='')
class ReminderTests(TestCase):
    today = date(2026, 11, 29)

    def setUp(self):
        self.account = Account.objects.create(name='Synthetic biller')

    def bill(self, label, offset, **fields):
        due = self.today + timedelta(days=offset)
        return Obligation.objects.create(**{
            'label': label, 'account': self.account, 'confirmed_cents': 10000,
            'due_on': due, 'billing_month': month_of(due), **fields,
        })

    def test_due_window_uses_tracker_payment_and_visibility_rules(self):
        self.bill('Overdue', -1)
        partial = self.bill('Partial today', 0, interest_target_cents=4000)
        self.bill('Unknown amount', 3, confirmed_cents=None)
        self.bill('Outside reminder window', 8)
        self.bill('Waived', 1, not_applicable=True)
        self.bill('Historically paid', 1, legacy_complete=True)
        self.bill('Unverified workbook amount', 1, source_unverified=True)
        self.bill('Archived account', 1, account=Account.objects.create(name='Inactive', active=False))
        paid = self.bill('Fully paid', 0)
        payment = Payment.objects.create(destination=self.account, amount_cents=11500,
                                         state=PaymentState.POSTED, posted_on=self.today)
        Allocation.objects.create(payment=payment, obligation=partial, amount_cents=1500)
        Allocation.objects.create(payment=payment, obligation=paid, amount_cents=10000)
        rows = reminder_rows(ReminderPreferences.current(), self.today)
        self.assertEqual([(item.label, state.remaining) for item, state in rows],
                         [('Overdue', 10000), ('Partial today', 2500), ('Unknown amount', None)])
        self.assertTrue(rows[1][1].uses_interest_target)
        rows = reminder_rows(ReminderPreferences(lead_days=0, include_overdue=False), self.today)
        self.assertEqual([item.pk for item, _ in rows], [partial.pk])

    def test_reminders_generate_cross_month_due_date(self):
        definition = Definition.objects.create(name='Cross-month rule')
        Rule.objects.create(definition=definition, account=self.account,
                            effective_month=shift_month(month_of(self.today), 2), dates={'due': {'day': 30, 'offset': -2}})
        rows = reminder_rows(ReminderPreferences.current(), self.today)
        self.assertEqual([(item.definition, item.due_on) for item, _ in rows],
                         [(definition, self.today + timedelta(days=1))])

    def test_only_signed_in_owner_can_save_preferences(self):
        url = reverse('reminders')
        self.assertRedirects(self.client.get(url), f'{reverse("login")}?next={url}')
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        with patch('django.utils.timezone.localdate', return_value=self.today):
            response = self.client.get(url)
            self.assertContains(response, 'Bills to review')
            self.assertContains(response, 'Phone notifications require a self-hosted ntfy topic')
            response = self.client.post(url, {'lead_days': '31'})
            self.assertContains(response, 'less than or equal to 30')
            self.assertFalse(ReminderPreferences.objects.exists())
            response = self.client.post(url, {'lead_days': '3', 'ntfy_enabled': 'on'})
            self.assertRedirects(response, url)
        preferences = ReminderPreferences.current()
        self.assertEqual(preferences.lead_days, 3)
        self.assertFalse(preferences.include_overdue)
        self.assertFalse(preferences.ntfy_enabled)

    @override_settings(NTFY_TOPIC_URL='https://ntfy.example.test/dueframe')
    def test_enabled_digest_sends_once_on_the_eastern_date(self):
        url = reverse('reminders')
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.assertRedirects(self.client.post(url, {
            'lead_days': 7, 'include_overdue': 'on', 'digest_time': '09:00', 'ntfy_enabled': 'on',
        }), url)
        preferences = ReminderPreferences.current()
        self.assertEqual(preferences.digest_time, time(9))
        before = datetime(2026, 11, 29, 13, 59, tzinfo=utc_timezone.utc)
        at_delivery = before + timedelta(minutes=1)
        with patch('ledger.reminders.publish_digest') as publish:
            self.assertIsNone(send_daily_digest(at_delivery))
            self.bill('Open synthetic bill', 0)
            self.assertIsNone(send_daily_digest(before))
            self.assertEqual(send_daily_digest(at_delivery), ReminderPreferences.DigestStatus.SENT)
            self.assertIsNone(send_daily_digest(at_delivery + timedelta(hours=10)))
            publish.assert_called_once_with()
        preferences.refresh_from_db()
        self.assertEqual(preferences.last_digest_on, self.today)
        self.assertEqual(preferences.last_digest_status, ReminderPreferences.DigestStatus.SENT)

    @override_settings(NTFY_TOPIC_URL='https://ntfy.example.test/dueframe')
    def test_delivery_failure_is_recorded_without_same_day_replay(self):
        ReminderPreferences.objects.create(pk=1, ntfy_enabled=True)
        self.bill('Open synthetic bill', 0)
        now = datetime(2026, 11, 29, 17, tzinfo=utc_timezone.utc)
        with patch('ledger.reminders.publish_digest', side_effect=TimeoutError) as publish:
            self.assertEqual(send_daily_digest(now), ReminderPreferences.DigestStatus.FAILED)
            self.assertIsNone(send_daily_digest(now + timedelta(minutes=1)))
            publish.assert_called_once_with()
        self.assertEqual(ReminderPreferences.current().last_digest_status, ReminderPreferences.DigestStatus.FAILED)

    @override_settings(NTFY_TOPIC_URL='https://ntfy.example.test/dueframe', NTFY_TOKEN='synthetic-token')
    def test_ntfy_message_only_contains_generic_text(self):
        with patch('ledger.reminders.build_opener') as opener:
            opener.return_value.open.return_value.__enter__.return_value.status = 200
            publish_digest()
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(request.data, b'Open Dueframe to review your bill reminders.')
        self.assertEqual(request.get_header('Authorization'), 'Bearer synthetic-token')
        self.assertEqual(request.get_header('Firebase'), 'no')

    @override_settings(NTFY_TOPIC_URL='https://ntfy.example.test/dueframe')
    def test_ntfy_publisher_reads_token_from_private_file(self):
        with TemporaryDirectory() as directory:
            token = Path(directory) / 'publisher.token'
            token.write_text('synthetic-publisher\n', encoding='ascii')
            with self.settings(NTFY_TOKEN_FILE=str(token)), patch('ledger.reminders.build_opener') as opener:
                opener.return_value.open.return_value.__enter__.return_value.status = 200
                publish_digest()
                request = opener.return_value.open.call_args.args[0]
                self.assertEqual(request.get_header('Authorization'), 'Bearer synthetic-publisher')
