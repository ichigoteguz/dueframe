import csv
import hashlib
import json
import os
import re
import sqlite3
import shutil
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from django.conf import settings
from django.core import serializers
from django.core.exceptions import ValidationError
from django.core.serializers.base import DeserializationError
from django.db import connection, transaction
from django.db.models import F, Sum
from django.http import HttpResponse
from django.utils import timezone

from .models import (Account, Allocation, ArchivedTransactionKind, BalanceSnapshot, BankAccountMapping, CardStatement, ClassificationRule, CustomAccountKind,
                     DebtPlan, Definition, DepositSavingsTransfer, EarlyPayoff, IncomeReceipt, IncomeSchedule, ImportBatch,
                     ImportBinding, ImportEntry, Institution, MonthlyBudget, Obligation, Payment, PayoffQuote,
                     Promotion, ResolvedImportPattern, Rule, SavingsTransferRule, SpendingCategory, StatementImport, StatementImportRow,
                     TransactionEntry, TransactionPaymentLink, TransactionType, Receivable, ReceivableRepayment)
from .services import active_obligations, dollars, obligation_positions
from .statement_imports import pdf_path
from .workbook import MAX_UPLOAD, workbook_path

DATA_MODELS = (Institution, CustomAccountKind, Account, BankAccountMapping, IncomeSchedule, IncomeReceipt, SavingsTransferRule,
               DepositSavingsTransfer, Definition, Rule, Promotion, Obligation, CardStatement, Payment, Allocation, EarlyPayoff,
               ImportBatch, ImportBinding, ImportEntry, SpendingCategory, TransactionType, ArchivedTransactionKind,
               ClassificationRule, ResolvedImportPattern, TransactionEntry, TransactionPaymentLink,
               MonthlyBudget, BalanceSnapshot, DebtPlan, PayoffQuote, StatementImport, StatementImportRow, Receivable, ReceivableRepayment)
JSON_VERSION = 16
BACKUP_VERSION = 2


def json_export():
    records = []
    with transaction.atomic():
        for model in DATA_MODELS:
            records.extend(serializers.serialize('python', model.objects.order_by('pk').iterator()))
    return {'format': 'dueframe', 'version': JSON_VERSION, 'currency': 'USD', 'records': records}


@transaction.atomic
def json_import(raw):
    if len(raw) > MAX_UPLOAD:
        raise ValidationError('The JSON exceeds the 8 MB import limit.')
    if any(model.objects.exists() for model in DATA_MODELS):
        raise ValidationError('Import JSON into an empty Dueframe instance.')
    try:
        payload = json.loads(raw)
    except (UnicodeError, ValueError) as error:
        raise ValidationError('Choose a Dueframe JSON export.') from error
    if (not isinstance(payload, dict) or payload.get('format') != 'dueframe' or payload.get('version') not in range(1, JSON_VERSION + 1)
            or payload.get('currency') != 'USD' or not isinstance(payload.get('records'), list)):
        raise ValidationError('The JSON format, version, or currency is unsupported.')
    by_model = {model._meta.label_lower: [] for model in DATA_MODELS}
    seen = set()
    for row in payload['records']:
        if (not isinstance(row, dict) or not isinstance(row.get('model'), str) or row['model'] not in by_model
                or type(row.get('pk')) is not int or row['pk'] <= 0 or not isinstance(row.get('fields'), dict)
                or (row['model'], row['pk']) in seen):
            raise ValidationError('The JSON contains an invalid or duplicate record.')
        seen.add((row['model'], row['pk']))
        if payload['version'] < 5 and row['model'] == IncomeSchedule._meta.label_lower:
            row['fields'].setdefault('participates_in_savings_transfers', True)
        by_model[row['model']].append(row)
    funding_links = []
    by_model[TransactionType._meta.label_lower].sort(key=lambda row: row['fields'].get('parent') is not None)
    try:
        for model in DATA_MODELS:
            for entry in serializers.deserialize('python', by_model[model._meta.label_lower]):
                item = entry.object
                if isinstance(item, Account) and item.default_funding_id:
                    funding_links.append((item, item.default_funding_id))
                    item.default_funding_id = None
                item.full_clean()
                entry.save()
        for account, funding_id in funding_links:
            account.default_funding_id = funding_id
            account.full_clean()
            account.save(update_fields=['default_funding'])
    except (DeserializationError, TypeError, ValueError, AttributeError) as error:
        raise ValidationError('The JSON contains invalid fields or relations.') from error
    if Payment.objects.annotate(allocated=Sum('allocations__amount_cents')).filter(allocated__gt=F('amount_cents')).exists():
        raise ValidationError('The JSON contains a payment allocated above its total.')
    return len(seen)


def safe_csv(value):
    return "'" + value if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')) else value


def csv_export(kind):
    response = HttpResponse(content_type='text/csv; charset=utf-8',
                            headers={'Content-Disposition': f'attachment; filename="dueframe-{kind}.csv"'})
    writer = csv.writer(response)
    if kind == 'obligations':
        writer.writerow(['Billing month', 'Obligation', 'Account', 'Route', 'Due', 'Expected USD', 'Confirmed USD',
                         'Posted USD', 'Remaining USD', 'Status', 'Payment target USD'])
        today = timezone.localdate()
        items = active_obligations().order_by('billing_month', 'label')
        for item, state in obligation_positions(items, today):
            writer.writerow([item.billing_month, safe_csv(item.label), safe_csv(str(item.account)), item.get_route_display(),
                             item.due_on, dollars(item.expected_cents), dollars(item.confirmed_cents),
                             None if item.legacy_complete and not state.posted else dollars(state.posted),
                             dollars(state.remaining), state.label, dollars(state.target)])
    elif kind == 'statements':
        writer.writerow(['Account', 'Closed', 'Due', 'Source', 'Statement balance USD', 'Minimum payment USD',
                         'Issuer Interest Saving Balance USD', 'Linked obligation ID'])
        for statement in CardStatement.objects.select_related('account'):
            writer.writerow([safe_csv(str(statement.account)), statement.closed_on, statement.due_on, safe_csv(statement.source),
                             dollars(statement.balance_cents), dollars(statement.minimum_cents),
                             dollars(statement.interest_saving_cents), statement.obligation_id])
    elif kind == 'transactions':
        writer.writerow(['Posted', 'Account', 'Other account', 'Description', 'Type', 'Category', 'Amount USD', 'Record'])
        entries = TransactionEntry.objects.select_related('account', 'counterparty', 'category', 'payment', 'receipt',
                                                           'custom_type__parent').prefetch_related('linked_payments__payment')
        for entry in entries:
            status = 'Manual'
            if entry.payment_id or entry.receipt_id or entry.obligation_links:
                status = 'Reconciled' if entry.reconciliation_current else 'Source changed'
            writer.writerow([entry.posted_on, safe_csv(str(entry.account)),
                             safe_csv(str(entry.counterparty)) if entry.counterparty else '', safe_csv(entry.description),
                             safe_csv(entry.type_label), safe_csv(str(entry.category)) if entry.category else '',
                             dollars(entry.signed_cents), status])
    else:
        writer.writerow(['Payment ID', 'Funding', 'Destination', 'Amount USD', 'State', 'Scheduled', 'Initiated',
                         'Posted', 'Allocated USD', 'Notes'])
        for payment in Payment.objects.select_related('funding', 'destination').annotate(total=Sum('allocations__amount_cents')):
            writer.writerow([payment.pk, safe_csv(str(payment.funding)) if payment.funding else '',
                             safe_csv(str(payment.destination)), dollars(payment.amount_cents), payment.get_state_display(),
                             payment.scheduled_on, payment.initiated_on, payment.posted_on,
                             dollars(payment.total), safe_csv(payment.notes)])
    return response


def database_path():
    return Path(settings.DATABASES['default']['NAME'])


def archive_sources(db):
    sources = {f'imports/{digest}.xlsx': (digest, workbook_path(digest))
               for digest, in db.execute('SELECT digest FROM ledger_importbatch')}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_statementimport'").fetchone():
        for digest, in db.execute("SELECT digest FROM ledger_statementimport WHERE origin='pdf'"):
            sources[f'pdfs/{digest}.pdf'] = (digest, pdf_path(digest))
    return sources


def clear_browser_sessions(db):
    # Only call this on an offline backup snapshot, never the live session store.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='django_session'").fetchone():
        db.execute('PRAGMA secure_delete = ON')
        db.execute('DELETE FROM django_session')


def create_backup():
    source = database_path()
    if not source.is_file():
        raise ValidationError('Run migrations before backing up Dueframe.')
    root = settings.BACKUP_DIR
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = root / f'dueframe-{timezone.localtime():%Y%m%d-%H%M%S-%f}.zip'
    with tempfile.TemporaryDirectory(dir=root) as work:
        snapshot = Path(work) / 'dueframe.sqlite3'
        with closing(sqlite3.connect(source)) as original, closing(sqlite3.connect(snapshot)) as backup:
            original.backup(backup)
            clear_browser_sessions(backup)
            backup.commit()
            sources = archive_sources(backup)
        pending = Path(work) / 'pending.zip'
        with zipfile.ZipFile(pending, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(snapshot, 'dueframe.sqlite3')
            for name, (_, file) in sources.items():
                try:
                    original_file = file.open('rb')
                except FileNotFoundError:
                    continue
                with original_file, archive.open(name, 'w') as archived_file:
                    shutil.copyfileobj(original_file, archived_file)
            archive.writestr('manifest.json', json.dumps({'format': 'dueframe-backup', 'version': BACKUP_VERSION}))
        os.replace(pending, destination)
    return destination


def restore_backup(path):
    destination = database_path()
    connection.close()
    with tempfile.TemporaryDirectory(dir=settings.DATA_DIR) as work:
        working = Path(work)
        try:
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
                names = {entry.filename for entry in entries}
                required = {'dueframe.sqlite3', 'manifest.json'}
                if (len(entries) != len(names) or not required <= names or any(
                        re.fullmatch(r'(?:imports/[a-f0-9]{64}\.xlsx|pdfs/[a-f0-9]{64}\.pdf)', name) is None
                        for name in names - required
                ) or sum(entry.file_size for entry in entries) > 2 * 1024 ** 3):
                    raise ValidationError('The backup has an unexpected structure or size.')
                manifest = json.loads(archive.read('manifest.json'))
                if manifest not in ({'format': 'dueframe-backup', 'version': 1},
                                    {'format': 'dueframe-backup', 'version': BACKUP_VERSION}):
                    raise ValidationError('The backup format or version is unsupported.')
                snapshot = Path(archive.extract('dueframe.sqlite3', working))
                with closing(sqlite3.connect(snapshot)) as restored:
                    integrity = restored.execute('PRAGMA quick_check').fetchone()[0]
                    sources = archive_sources(restored)
                    if integrity != 'ok' or restored.execute('PRAGMA foreign_key_check').fetchone() is not None:
                        raise ValidationError('The database snapshot failed its integrity check.')
                for name in names - required:
                    target = Path(archive.extract(name, working))
                    if name not in sources or hashlib.sha256(target.read_bytes()).hexdigest() != sources[name][0]:
                        raise ValidationError('An archived source file failed its integrity check.')
                with closing(sqlite3.connect(snapshot)) as restored:
                    clear_browser_sessions(restored)
                    if restored.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_agentgrant'").fetchone():
                        restored.execute('UPDATE ledger_agentgrant SET revoked_at = ? WHERE revoked_at IS NULL',
                                         (timezone.now().isoformat(sep=' '),))
                    if restored.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_reminderpreferences'").fetchone():
                        restored.execute('UPDATE ledger_reminderpreferences SET ntfy_enabled = 0')
                    if restored.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_bankrefreshschedule'").fetchone():
                        restored.execute('UPDATE ledger_bankrefreshschedule SET enabled = 0, notify_enabled = 0')
                    if restored.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_bankrefresh'").fetchone():
                        restored.execute('DELETE FROM ledger_bankrefresh WHERE completed_at IS NULL')
                    restored.commit()
        except (zipfile.BadZipFile, sqlite3.Error, KeyError, ValueError, OSError) as error:
            raise ValidationError('Unable to read or validate this Dueframe backup.') from error
        if any(Path(f'{destination}{suffix}').exists() for suffix in ('-wal', '-shm', '-journal')):
            raise ValidationError('Stop Dueframe and close its database before restoring.')
        if destination.exists():
            create_backup()
        for name in names - required:
            _, target = sources[name]
            target.parent.mkdir(mode=0o700, exist_ok=True)
            os.replace(working / name, target)
        for name in sources.keys() - names:
            if manifest['version'] >= 2 or name.startswith('imports/'):
                sources[name][1].unlink(missing_ok=True)
        os.replace(snapshot, destination)
