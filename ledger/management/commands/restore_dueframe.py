from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from ledger.portability import restore_backup


class Command(BaseCommand):
    help = 'Restore a Dueframe backup while the web, backup, and reminder services are stopped.'

    def add_arguments(self, parser):
        parser.add_argument('backup')
        parser.add_argument('--replace', required=True, action='store_true')

    def handle(self, *args, **options):
        try:
            restore_backup(options['backup'])
        except (ValidationError, OSError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(self.style.SUCCESS('Database and workbook archive restored. Run migrations before serving traffic.'))
