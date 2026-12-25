import time

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, close_old_connections

from ledger.models import ReminderPreferences
from ledger.reminders import send_bank_activity, send_daily_digest


class Command(BaseCommand):
    help = 'Check for an enabled Dueframe reminder digest, optionally every minute.'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true')

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            try:
                status = send_daily_digest()
                bank_status = send_bank_activity()
            except OperationalError as error:
                if not options['watch']:
                    raise CommandError('The reminder settings could not be read or saved.') from error
                self.stderr.write('Reminder storage unavailable. Checking again in one minute.')
            else:
                if status == ReminderPreferences.DigestStatus.FAILED:
                    self.stderr.write('Dueframe could not deliver its daily ntfy reminder.')
                elif status == ReminderPreferences.DigestStatus.SENT:
                    self.stdout.write('Dueframe reminder sent.')
                if bank_status == ReminderPreferences.DigestStatus.FAILED:
                    self.stderr.write('Dueframe could not deliver its bank activity notification.')
                elif bank_status == ReminderPreferences.DigestStatus.SENT:
                    self.stdout.write('Dueframe bank activity notification sent.')
            if not options['watch']:
                return
            time.sleep(60)
