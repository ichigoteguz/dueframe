import sqlite3
import time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db.utils import OperationalError
from django.utils import timezone

from ledger.portability import create_backup


class Command(BaseCommand):
    help = 'Create a database and workbook snapshot, or run the nightly backup service.'

    def add_arguments(self, parser):
        parser.add_argument('--watch', action='store_true')

    def handle(self, *args, **options):
        if not options['watch']:
            try:
                self.stdout.write(self.style.SUCCESS(str(create_backup())))
            except (ValidationError, OperationalError, sqlite3.Error, OSError) as error:
                raise CommandError(str(error)) from error
            return
        while True:
            now = timezone.localtime()
            pattern = f'dueframe-{now:%Y%m%d}-*.zip'
            if now.hour >= 3 and not any(settings.BACKUP_DIR.glob(pattern)):
                try:
                    self.stdout.write(self.style.SUCCESS(str(create_backup())))
                except (ValidationError, OperationalError, sqlite3.Error, OSError) as error:
                    self.stderr.write(f'Backup failed and will retry: {error}')
            time.sleep(60)
