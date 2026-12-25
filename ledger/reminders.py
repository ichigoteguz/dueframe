from datetime import timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .models import BankRefresh, BankRefreshSchedule, ReminderPreferences, StatementImportRow
from .services import generate_through, month_of, obligation_positions, planning_obligations, shift_month


def reminder_rows(preferences, today):
    through = today + timedelta(days=preferences.lead_days)
    generate_through(shift_month(month_of(through), 2))
    items = planning_obligations().filter(not_applicable=False, due_on__lte=through)
    if not preferences.include_overdue:
        items = items.filter(due_on__gte=today)
    return [(item, state) for item, state in obligation_positions(items.order_by('due_on', 'label', 'pk'), today)
            if not state.closed and (not item.source_unverified or state.uses_interest_target)]


def ntfy_configured():
    try:
        url = urlsplit(settings.NTFY_TOPIC_URL)
        return (url.scheme in ('http', 'https') and bool(url.hostname) and bool(url.path.strip('/'))
                and url.username is None and not url.query and not url.fragment
                and (url.port is None or 1 <= url.port <= 65535))
    except ValueError:
        return False


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def publish_digest():
    publish_ntfy('Dueframe reminders', b'Open Dueframe to review your bill reminders.')


def publish_bank_activity():
    publish_ntfy('Dueframe bank activity', b'New bank transactions are ready for review in Dueframe.')


def publish_ntfy(title, body):
    headers = {'Content-Type': 'text/plain; charset=utf-8', 'Title': title, 'Firebase': 'no'}
    token = settings.NTFY_TOKEN
    if settings.NTFY_TOKEN_FILE:
        token = Path(settings.NTFY_TOKEN_FILE).read_text(encoding='ascii').strip()
        if not token:
            raise ValueError('The ntfy publishing token file is empty.')
    if token:
        if urlsplit(settings.NTFY_TOPIC_URL).scheme != 'https':
            raise ValueError('An ntfy token requires HTTPS.')
        headers['Authorization'] = f'Bearer {token}'
    request = Request(settings.NTFY_TOPIC_URL, data=body, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        if not 200 <= response.status < 300:
            raise OSError('ntfy did not accept the notification.')


def send_daily_digest(now=None):
    if not ntfy_configured():
        return None
    local_now = timezone.localtime(now)
    today = local_now.date()
    preferences = ReminderPreferences.current()
    if (not preferences.ntfy_enabled or local_now.time() < preferences.digest_time
            or (preferences.last_digest_on is not None and preferences.last_digest_on >= today)
            or not reminder_rows(preferences, today)):
        return None

    # Claim the date before publishing so a restart or a second worker cannot send it twice.
    claimed = ReminderPreferences.objects.filter(
        Q(last_digest_on__lt=today) | Q(last_digest_on__isnull=True), pk=preferences.pk,
        ntfy_enabled=True, digest_time=preferences.digest_time, lead_days=preferences.lead_days,
        include_overdue=preferences.include_overdue,
    ).update(last_digest_on=today, last_digest_status=ReminderPreferences.DigestStatus.STARTED)
    if not claimed:
        return None
    try:
        publish_digest()
    except (OSError, HTTPException, ValueError):
        status = ReminderPreferences.DigestStatus.FAILED
    else:
        status = ReminderPreferences.DigestStatus.SENT
    ReminderPreferences.objects.filter(pk=preferences.pk, last_digest_on=today).update(last_digest_status=status)
    return status


def send_bank_activity(now=None):
    if not ntfy_configured():
        return None
    local_now = timezone.localtime(now)
    today = local_now.date()
    # The reminders service intentionally has only ntfy credentials, not Plaid credentials.
    for preferences in BankRefreshSchedule.objects.filter(enabled=True, notify_enabled=True):
        if (local_now.time() < preferences.notify_time
                or (preferences.last_notification_on and preferences.last_notification_on >= today)):
            continue
        job = BankRefresh.objects.filter(mode=preferences.mode, automatic_for=today,
                                         completed_at__isnull=False).first()
        if not job or not StatementImportRow.objects.filter(
                batch_id__in=job.new_batches, batch__origin='bank',
                batch__committed_at__isnull=True, batch__deleted_at__isnull=True).exists():
            continue
        # At-most-once: do not resend an ambiguous HTTP timeout or after process restart.
        claimed = BankRefreshSchedule.objects.filter(
            Q(last_notification_on__lt=today) | Q(last_notification_on__isnull=True),
            mode=preferences.mode, enabled=True, notify_enabled=True, notify_time=preferences.notify_time,
        ).update(last_notification_on=today, last_notification_status=ReminderPreferences.DigestStatus.STARTED)
        if not claimed:
            continue
        try:
            publish_bank_activity()
        except (OSError, HTTPException, ValueError):
            status = ReminderPreferences.DigestStatus.FAILED
        else:
            status = ReminderPreferences.DigestStatus.SENT
        BankRefreshSchedule.objects.filter(mode=preferences.mode, last_notification_on=today).update(
            last_notification_status=status,
        )
        return status
    return None
