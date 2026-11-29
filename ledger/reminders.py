from datetime import timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from .models import ReminderPreferences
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
    headers = {'Content-Type': 'text/plain; charset=utf-8', 'Title': 'Dueframe reminders', 'Firebase': 'no'}
    token = settings.NTFY_TOKEN
    if settings.NTFY_TOKEN_FILE:
        token = Path(settings.NTFY_TOKEN_FILE).read_text(encoding='ascii').strip()
        if not token:
            raise ValueError('The ntfy publishing token file is empty.')
    if token:
        if urlsplit(settings.NTFY_TOPIC_URL).scheme != 'https':
            raise ValueError('An ntfy token requires HTTPS.')
        headers['Authorization'] = f'Bearer {token}'
    request = Request(settings.NTFY_TOPIC_URL, data=b'Open Dueframe to review your bill reminders.', headers=headers)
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
