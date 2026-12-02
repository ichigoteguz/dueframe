import time

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError, close_old_connections

from ledger.bank_refresh import process_pending_refresh


class Command(BaseCommand):
    help = 'Process a requested bank refresh, optionally checking for requests every five seconds.'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true')

    def handle(self, *args, **options):
        while True:
            close_old_connections()
            try:
                process_pending_refresh()
            except OperationalError as error:
                if not options['watch']:
                    raise CommandError('Unable to read or save the bank refresh.') from error
                self.stderr.write('Bank refresh storage unavailable. Retrying in five seconds.')
            if not options['watch']:
                return
            time.sleep(5)
