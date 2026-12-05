import json
import sys

from django.contrib.auth import get_user_model, password_validation
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ledger.portability import database_path, restore_backup


class Command(BaseCommand):
    help = 'Create a first owner or restore to an empty installation from the local setup wizard.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['status', 'owner', 'restore'])
        parser.add_argument('backup', nargs='?')

    def handle(self, *args, **options):
        action = options['action']
        if action == 'status':
            if not database_path().exists():
                self.stdout.write('empty')
            elif get_user_model().objects.filter(is_active=True).exists():
                self.stdout.write('ready')
            else:
                self.stdout.write('needs-owner')
        elif action == 'restore':
            if not options['backup'] or database_path().exists():
                raise CommandError('Choose a backup before creating or starting an installation.')
            try:
                restore_backup(options['backup'])
            except (ValidationError, OSError) as error:
                raise CommandError(str(error)) from error
        else:
            self.create_owner()

    @transaction.atomic
    def create_owner(self):
        user_model = get_user_model()
        if user_model.objects.exists():
            raise CommandError('An account already exists. Sign in with your existing login.')
        try:
            credentials = json.loads(sys.stdin.buffer.read(8193))
            username = credentials['username']
            password = credentials['password']
            if not isinstance(username, str) or not isinstance(password, str) or len(password) > 1024:
                raise ValueError
        except (ValueError, TypeError, KeyError) as error:
            raise CommandError('Enter a username and password.') from error
        user = user_model(username=username, is_staff=True, is_superuser=True)
        try:
            user.full_clean(exclude=['password'])
            password_validation.validate_password(password, user)
        except ValidationError as error:
            raise CommandError(' '.join(error.messages)) from error
        user.set_password(password)
        user.save()
        self.stdout.write('Owner created.')
