import sqlite3
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .portability import clear_browser_sessions


@override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=True)
class BrowserSessionTests(TestCase):
    password = 'synthetic-test-only-password'

    def setUp(self):
        cache.clear()
        self.owner = get_user_model().objects.create_user('session-test-owner', password=self.password)

    def sign_in(self, remember=True):
        data = {'username': self.owner.username, 'password': self.password}
        if remember:
            data['remember_device'] = 'on'
        return self.client.post(reverse('login'), data, secure=True)

    def test_login_defaults_to_remembering_this_device(self):
        page = self.client.get(reverse('login'), secure=True)
        self.assertTrue(page.context['form']['remember_device'].value())
        self.assertContains(page, 'Keep me signed in for 30 days on this device')

    def test_persistent_cookie_survives_reopened_browser_and_is_bounded(self):
        response = self.sign_in()
        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertGreaterEqual(int(cookie['max-age']), 29 * 86400)
        self.assertLessEqual(int(cookie['max-age']), 30 * 86400)
        self.assertTrue(cookie['expires'])
        self.assertTrue(cookie['secure'])
        self.assertTrue(cookie['httponly'])
        self.assertEqual(cookie['samesite'], 'Lax')
        key = cookie.value
        expiry = Session.objects.get(session_key=key).expire_date
        self.assertGreater(expiry, timezone.now() + timedelta(days=29))
        self.assertLessEqual(expiry, timezone.now() + timedelta(days=30))

        reopened = Client()
        reopened.cookies[settings.SESSION_COOKIE_NAME] = key
        self.assertEqual(reopened.get(reverse('accounts'), secure=True).status_code, 200)
        self.assertEqual(Session.objects.get(session_key=key).expire_date, expiry)

        # A stale cookie is not an authentication bypass after server-side expiry.
        with patch('django.contrib.sessions.backends.db.timezone.now', return_value=expiry + timedelta(seconds=1)):
            self.assertEqual(reopened.get(reverse('accounts'), secure=True).status_code, 302)

    def test_temporary_session_stays_browser_only(self):
        response = self.sign_in(remember=False)
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertEqual(cookie['max-age'], '')
        self.assertEqual(cookie['expires'], '')
        self.assertTrue(self.client.session.get_expire_at_browser_close())
        self.assertLessEqual(Session.objects.get(session_key=cookie.value).expire_date,
                             timezone.now() + timedelta(hours=12))

    def test_logout_invalidates_old_cookie(self):
        key = self.sign_in().cookies[settings.SESSION_COOKIE_NAME].value
        self.assertEqual(self.client.post(reverse('logout'), secure=True).status_code, 302)
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        reopened = Client()
        reopened.cookies[settings.SESSION_COOKIE_NAME] = key
        self.assertEqual(reopened.get(reverse('accounts'), secure=True).status_code, 302)

    def test_password_change_invalidates_old_cookie(self):
        key = self.sign_in().cookies[settings.SESSION_COOKIE_NAME].value
        self.owner.set_password('changed-synthetic-test-password')
        self.owner.save()
        reopened = Client()
        reopened.cookies[settings.SESSION_COOKIE_NAME] = key
        self.assertEqual(reopened.get(reverse('accounts'), secure=True).status_code, 302)

    def test_snapshot_session_cleanup_preserves_other_data_and_is_idempotent(self):
        with sqlite3.connect(':memory:') as snapshot:
            snapshot.execute('CREATE TABLE django_session (session_key text PRIMARY KEY)')
            snapshot.execute('CREATE TABLE ledger_fixture (name text)')
            snapshot.execute("INSERT INTO django_session VALUES ('synthetic-session')")
            snapshot.execute("INSERT INTO ledger_fixture VALUES ('synthetic-ledger')")
            clear_browser_sessions(snapshot)
            clear_browser_sessions(snapshot)
            self.assertEqual(snapshot.execute('SELECT * FROM django_session').fetchall(), [])
            self.assertEqual(snapshot.execute('SELECT * FROM ledger_fixture').fetchall(),
                             [('synthetic-ledger',)])
