from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forecast import next_expected_deposit
from .management.commands.backup_dueframe import Command
from .models import (Account, AccountKind, ImportBatch, ImportEntry, IncomeReceipt, IncomeSchedule,
                     Obligation, Route, StatementImport, TrackerPreferences, TransactionEntry, TransactionKind)
from .portability import create_backup, restore_backup
from .statement_imports import pdf_path
from .workbook import workbook_path


class BackupRetentionTests(SimpleTestCase):
    def test_cutoff_exclusions_and_two_newest_minimum(self):
        with TemporaryDirectory() as directory, override_settings(BACKUP_DIR=Path(directory)):
            root = Path(directory)
            filenames = ['dueframe-20261107-030000-000000.zip', 'dueframe-20261106-030000-000000.zip',
                         'dueframe-20261105-030000-000000.zip', 'personal.zip', 'dueframe-20261131-000000-000000.zip']
            for name in filenames:
                (root / name).touch()
            folder = root / 'dueframe-20250901-030000-000000.zip'
            folder.mkdir()
            new = root / 'dueframe-20261206-030000-000000.zip'

            def create_new():
                new.touch()
                return new

            with patch('ledger.management.commands.backup_dueframe.create_backup', side_effect=create_new):
                Command().run_scheduled(datetime(2026, 12, 6, 3))
            self.assertEqual({path.name for path in root.iterdir()}, {new.name, folder.name, filenames[0], *filenames[3:]})
            later = root / 'dueframe-20270301-030000-000000.zip'
            with patch('ledger.management.commands.backup_dueframe.create_backup', side_effect=lambda: later.touch() or later):
                Command().run_scheduled(datetime(2027, 3, 1, 3))
            self.assertTrue(new.exists())
            self.assertFalse((root / filenames[0]).exists())

    def test_failed_backup_skips_cleanup_and_unlink_failure_keeps_processing(self):
        with TemporaryDirectory() as directory, override_settings(BACKUP_DIR=Path(directory)):
            paths = [Path(directory) / f'dueframe-2026100{day}-030000-000000.zip' for day in (1, 2, 3)]
            for path in paths:
                path.touch()
            now = datetime(2026, 12, 6, 3)
            with patch('ledger.management.commands.backup_dueframe.create_backup', side_effect=OSError):
                Command().run_scheduled(now)
            self.assertTrue(all(path.exists() for path in paths))
            new = Path(directory) / 'dueframe-20261206-031000-000000.zip'
            unlink = type(new).unlink

            def fail_one(path, **kwargs):
                if path == paths[1]:
                    raise PermissionError('Synthetic cleanup failure')
                unlink(path, **kwargs)

            with patch('ledger.management.commands.backup_dueframe.create_backup', side_effect=lambda: new.touch() or new), \
                    patch.object(type(new), 'unlink', fail_one):
                Command().run_scheduled(now)
            self.assertFalse(paths[0].exists())
            self.assertTrue(paths[1].exists())


@override_settings(SECURE_SSL_REDIRECT=False)
class ArchivedOriginalTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user('owner')
        self.client.force_login(self.owner)
        self.directory = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(DATA_DIR=Path(self.directory)))

    def test_shared_pdf_is_removed_from_every_import_and_restored_by_reupload(self):
        from .statement_imports import save_pdf, stage_pdf

        raw = b'%PDF-synthetic-archive'
        digest = sha256(raw).hexdigest()
        checking = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        savings = Account.objects.create(name='Synthetic savings', kind=AccountKind.SAVINGS)
        first = StatementImport.objects.create(account=checking, origin='pdf', digest=digest, source_section='checking',
                                               committed_at=timezone.now())
        second = StatementImport.objects.create(account=savings, origin='pdf', digest=digest, source_section='savings',
                                                deleted_at=timezone.now())
        save_pdf(digest, raw)
        for batch in (first, second):
            self.assertContains(self.client.get(reverse('statement_import_review', args=[batch.pk])), 'Delete original PDF')
        url = reverse('statement_original_delete', args=[second.pk])
        confirmation = self.client.get(url)
        self.assertContains(confirmation, checking.name)
        self.assertContains(confirmation, savings.name)
        self.assertTrue(pdf_path(digest).is_file())
        secured = Client(enforce_csrf_checks=True)
        secured.force_login(self.owner)
        self.assertEqual(secured.post(url).status_code, 403)
        with patch.object(type(pdf_path(digest)), 'unlink', side_effect=PermissionError):
            self.assertContains(self.client.post(url), 'Try again', status_code=503)
        for _ in range(2):
            self.assertEqual(self.client.post(url).status_code, 302)
        self.assertEqual(self.client.get(reverse('statement_import_download', args=[first.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse('statement_import_restore', args=[second.pk])).status_code, 302)
        self.assertNotContains(self.client.get(reverse('statement_import_review', args=[second.pk])), 'Delete original PDF')
        self.assertEqual(stage_pdf(checking, raw).pk, first.pk)
        self.assertEqual(pdf_path(digest).read_bytes(), raw)
        self.assertEqual(StatementImport.objects.count(), 2)

    def test_workbook_delete_keeps_source_cells_and_setup_link(self):
        digest = 'a' * 64
        batch = ImportBatch.objects.create(digest=digest)
        ImportEntry.objects.create(batch=batch, key='source:H9', cell='H9', source_value='Synthetic cell', disposition='amount')
        path = workbook_path(digest)
        path.parent.mkdir()
        path.touch()
        url = reverse('workbook_original_delete', args=[digest])
        self.assertEqual(self.client.post(url).status_code, 302)
        detail = self.client.get(reverse('import_review', args=[digest]))
        self.assertContains(detail, 'Synthetic cell')
        self.assertContains(detail, 'H9')
        self.assertContains(detail, reverse('setup_guide'))
        self.assertFalse(path.exists())

    def test_backup_restores_archive_presence_and_absence_for_both_types(self):
        origin = Path(self.directory) / 'origin'
        origin.mkdir()
        target = Path(self.directory) / 'target'
        target.mkdir()
        database = origin / 'test.sqlite3'
        payload = b'synthetic archive'
        digest = sha256(payload).hexdigest()
        with (override_settings(DATA_DIR=origin, BACKUP_DIR=origin / 'backups'),
              patch('ledger.portability.database_path', return_value=database)):
            with closing(sqlite3.connect(database)) as db:
                db.execute('CREATE TABLE ledger_importbatch (digest TEXT)')
                db.execute('CREATE TABLE ledger_statementimport (digest TEXT, origin TEXT)')
                db.execute('INSERT INTO ledger_importbatch VALUES (?)', [digest])
                db.execute("INSERT INTO ledger_statementimport VALUES (?, 'pdf')", [digest])
                db.commit()
            originals = [workbook_path(digest), pdf_path(digest)]
            for path in originals:
                path.parent.mkdir()
                path.write_bytes(payload)
            earlier = create_backup()
            for path in originals:
                path.unlink()
            later = create_backup()
        with ZipFile(later) as archive:
            self.assertEqual(set(archive.namelist()), {'dueframe.sqlite3', 'manifest.json'})
        with (override_settings(DATA_DIR=target, BACKUP_DIR=target / 'backups'),
              patch('ledger.portability.database_path', return_value=target / 'test.sqlite3'),
              patch('ledger.portability.connection.close')):
            restore_backup(earlier)
            originals = [workbook_path(digest), pdf_path(digest)]
            self.assertEqual([path.read_bytes() for path in originals], [payload, payload])
            restore_backup(later)
            self.assertFalse(any(path.exists() for path in originals))


@override_settings(SECURE_SSL_REDIRECT=False)
class PaydayTrackerTests(TestCase):
    def test_tracker_highlights_open_due_dates_across_billing_months(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        checking = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        today, payday = date(2026, 11, 29), date(2026, 12, 2)
        source = IncomeSchedule.objects.create(name='Synthetic paycheck', account=checking, first_on=payday,
                                               frequency='weekly', net_cents=90000)
        biller = Account.objects.create(name='Synthetic biller', kind=AccountKind.BILLER)
        for name, on, paid in [('Today', today, False), ('Tomorrow', date(2026, 11, 30), False),
                               ('Payday', payday, False), ('After', date(2026, 12, 3), False),
                               ('Overdue', date(2026, 11, 28), False), ('Paid', today, True), ('Undated', None, False)]:
            Obligation.objects.create(account=biller, label=name, route=Route.CASH, due_on=on, confirmed_cents=500,
                                      billing_month=(on or today).replace(day=1), legacy_complete=paid)
        with patch('ledger.views.timezone.localdate', return_value=today):
            self.assertNotContains(self.client.get(reverse('tracker')), 'Due by payday')
            self.assertEqual(self.client.post(reverse('income'), {'paycheck_source': source.pk}).status_code, 302)
            for month, expected in [('2026-11', {'Today', 'Tomorrow'}), ('2026-12', {'Payday'})]:
                rows = self.client.get(reverse('tracker'), {'month': month}).context['rows']
                self.assertEqual({row['item'].label for row in rows if row['due_by_payday']}, expected)
            self.client.post(reverse('income'), {'paycheck_source': ''})
            self.assertIsNone(TrackerPreferences.current().paycheck_source)

    def test_next_deposit_skips_posted_and_recorded_income(self):
        checking = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        day = date(2026, 12, 7)
        today = date(2026, 12, 6)
        source = IncomeSchedule.objects.create(name='Synthetic paycheck', account=checking, first_on=day,
                                               frequency='weekly', net_cents=90000)
        TransactionEntry.objects.create(account=checking, posted_on=today, description='Synthetic deposit',
                                        kind=TransactionKind.EARNED, amount_cents=90000)
        IncomeReceipt.objects.create(account=checking, schedule=source, received_on=date(2026, 12, 5),
                                     expected_on=date(2026, 12, 14), net_cents=90000)
        self.assertEqual(next_expected_deposit(source, today), date(2026, 12, 21))
        source.ends_on = date(2026, 12, 14)
        self.assertIsNone(next_expected_deposit(source, today))
        source.active = False
        self.assertIsNone(next_expected_deposit(source, today))


    def test_archive_preserves_income_history_and_hides_from_active_selection(self):
        self.client.force_login(get_user_model().objects.create_user('archive-owner'))
        checking = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        today = date(2026, 12, 25)
        source = IncomeSchedule.objects.create(name='Synthetic retired source', account=checking,
                                               first_on=today, frequency='weekly', net_cents=90000)
        receipt = IncomeReceipt.objects.create(account=checking, schedule=source,
                                               received_on=today, expected_on=today, net_cents=90000)
        entry = TransactionEntry.objects.create(account=checking, posted_on=today, description='Synthetic historical income',
                                                kind=TransactionKind.EARNED, amount_cents=90000, receipt=receipt)
        TrackerPreferences.objects.update_or_create(pk=1, defaults={'paycheck_source': source})
        url = reverse('income_visibility', args=[source.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {'action': 'invalid'}).status_code, 400)
        with patch('django.utils.timezone.localdate', return_value=today):
            self.assertEqual(self.client.post(url, {'action': 'archive'}).status_code, 302)
            source.refresh_from_db()
            self.assertFalse(source.active)
            self.assertIsNone(TrackerPreferences.current().paycheck_source)
            self.assertTrue(IncomeReceipt.objects.filter(pk=receipt.pk, schedule=source).exists())
            self.assertTrue(TransactionEntry.objects.filter(pk=entry.pk, receipt=receipt).exists())
            self.assertIsNone(next_expected_deposit(source, today))
            page = self.client.get(reverse('income'))
            self.assertNotIn(source, list(page.context['schedules']))
            self.assertIn(source, list(page.context['archived_schedules']))
            self.assertNotIn(source, list(page.context['paycheck_source_form'].fields['paycheck_source'].queryset))
            self.assertEqual(self.client.post(reverse('income'), {'paycheck_source': source.pk}).status_code, 200)
            self.assertIsNone(TrackerPreferences.current().paycheck_source)
            self.assertContains(page, 'Archived / paused income sources (1)')
            self.assertContains(page, 'Restore')
            self.assertTrue(all(s.pk != source.pk for s, _ in page.context['upcoming']))
            self.assertContains(self.client.get(reverse('income_receive', args=[source.pk, today.isoformat()])), 'Edit deposit')
            self.assertEqual(self.client.post(url, {'action': 'restore'}).status_code, 302)
            source.refresh_from_db()
            self.assertTrue(source.active)
            self.assertIsNone(TrackerPreferences.current().paycheck_source)
            self.assertEqual(source.receipts.count(), 1)
            self.assertEqual(next_expected_deposit(source, today), today + timedelta(days=7))

    def test_inactive_income_archive_is_reversible_and_requires_authentication(self):
        checking = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        source = IncomeSchedule.objects.create(name='Synthetic paused source', account=checking,
                                               first_on=date(2026, 12, 1), active=False,
                                               frequency='weekly', net_cents=90000)
        url = reverse('income_visibility', args=[source.pk])
        response = self.client.post(url, {'action': 'restore'})
        self.assertEqual(response.status_code, 302)
        source.refresh_from_db()
        self.assertFalse(source.active)
        self.client.force_login(get_user_model().objects.create_user('archive-owner-2'))
        page = self.client.get(reverse('income'))
        self.assertNotIn(source, list(page.context['schedules']))
        self.assertIn(source, list(page.context['archived_schedules']))
        self.assertEqual(self.client.post(url, {'action': 'restore'}).status_code, 302)
        source.refresh_from_db()
        self.assertTrue(source.active)


@override_settings(SECURE_SSL_REDIRECT=False)
class UpdateRequestTests(TestCase):
    def test_owner_csrf_queue_and_maintenance_gate(self):
        with TemporaryDirectory() as directory, override_settings(UPDATE_DIR=Path(directory)):
            root = Path(directory)
            (root / 'public').mkdir()
            (root / 'requests').mkdir()
            (root / 'public' / 'status.json').write_text('{"phase":"idle","installed":"v1.0.0"}')
            owner = get_user_model().objects.create_superuser('owner')
            member = get_user_model().objects.create_user('member')
            url = reverse('about')
            self.client.force_login(member)
            self.assertEqual(self.client.post(url, {'action': 'check'}).status_code, 403)
            secured = Client(enforce_csrf_checks=True)
            secured.force_login(owner)
            self.assertEqual(secured.post(url, {'action': 'check'}).status_code, 403)
            self.client.force_login(owner)
            self.assertEqual(self.client.post(url, {'action': 'install', 'version': 'v9.0.0'}).status_code, 302)
            self.assertFalse(list((root / 'requests').iterdir()))
            for _ in range(2):
                self.assertEqual(self.client.post(url, {'action': 'check'}).status_code, 302)
            self.assertEqual(len(list((root / 'requests').glob('request-*.json'))), 1)
            (root / 'public' / 'maintenance').touch()
            self.assertEqual(self.client.get(reverse('tracker')).status_code, 503)
            self.assertEqual(self.client.get(reverse('update_progress')).status_code, 200)
            self.assertEqual(self.client.get(reverse('health')).status_code, 200)
