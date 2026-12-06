import sqlite3
import time
import re
from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db.utils import OperationalError
from django.utils import timezone

from ledger.portability import create_backup


def backup_files(root):
    for path in root.iterdir() if root.is_dir() else ():
        if not re.fullmatch(r'dueframe-[0-9]{8}-[0-9]{6}-[0-9]{6}\.zip', path.name):
            continue
        try:
            stamp = datetime.strptime(path.name, 'dueframe-%Y%m%d-%H%M%S-%f.zip')
        except ValueError:
            continue
        if not path.is_symlink() and path.is_file():
            yield stamp, path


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
            self.run_scheduled(timezone.localtime())
            time.sleep(60)

    def run_scheduled(self, now):
        if now.hour < 3:
            return
        try:
            if any(stamp.date() == now.date() for stamp, _ in backup_files(settings.BACKUP_DIR)):
                return
            self.stdout.write(self.style.SUCCESS(str(create_backup())))
        except (ValidationError, OperationalError, sqlite3.Error, OSError) as error:
            self.stderr.write(f'Backup failed and will retry: {error}')
            return
        cutoff = now.date() - timedelta(days=29)
        try:
            for stamp, path in sorted(backup_files(settings.BACKUP_DIR), reverse=True)[2:]:
                if stamp.date() >= cutoff:
                    continue
                try:
                    path.unlink(missing_ok=True)
                except OSError as error:
                    self.stderr.write(f'Backup cleanup failed for {path.name}: {error}')
        except OSError as error:
            self.stderr.write(f'Backup cleanup could not list backups: {error}')
