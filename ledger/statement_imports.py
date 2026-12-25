import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .card_repayments import (FUNDING_KINDS, POSTING_BUSINESS_DAYS, POSTING_LOOKAROUND, merge_match, posting_gap,
                              repayment_merge, repayment_pair)
from .models import (CASH_ACCOUNT_KINDS, AccountKind, BalanceSnapshot, CardStatement, StatementImport,
                     StatementImportRow, TransactionEntry, TransactionKind)
from .pdf_statement import MAX_PDF_BYTES, MAX_ROWS
from .services import MAX_CENTS
from .receivable_links import record_loan_transaction
from .transaction_types import resolve_type

PDF_ACCOUNT_KINDS = (*CASH_ACCOUNT_KINDS, AccountKind.CREDIT)
SUMMARY_LABELS = {'closed_on': 'Statement closing date', 'balance_cents': 'Statement balance',
                  'due_on': 'Payment due date', 'minimum_cents': 'Minimum payment',
                  'interest_saving_cents': 'Issuer Interest Saving Balance'}
TRANSFER_KINDS = (TransactionKind.CARD_PAYMENT, TransactionKind.TRANSFER, TransactionKind.DEBT_PAYMENT)


def digest_values(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def pdf_path(digest):
    if not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValidationError('Invalid PDF archive reference.')
    return settings.DATA_DIR / 'pdfs' / f'{digest}.pdf'


def extract_pdf(raw, kind):
    if len(raw) > MAX_PDF_BYTES or not raw.startswith(b'%PDF-'):
        raise ValidationError('Choose a PDF statement of 8 MB or less.')
    try:
        result = subprocess.run(
            [sys.executable, '-m', 'ledger.pdf_statement', kind, timezone.localdate().isoformat()],
            cwd=settings.BASE_DIR, input=raw, capture_output=True, check=True, timeout=15,
        )
        data = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise ValidationError('Dueframe could not read this PDF within its processing limits.') from error
    if 'error' in data:
        raise ValidationError(data['error'])
    return data


def save_pdf(digest, raw):
    destination = pdf_path(digest)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValidationError('The archived statement failed its integrity check.')
        return
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        pending = Path(temp) / destination.name
        pending.write_bytes(raw)
        os.replace(pending, destination)


def pdf_imports(digest):
    return StatementImport.objects.filter(origin=StatementImport.Origin.PDF, digest=digest)


def existing_pdf(digest, account, section=None):
    imports = pdf_imports(digest)
    if batch := imports.filter(account=account).first():
        return batch
    if imports.filter(source_section='').exists() or (section is not None and imports.filter(source_section=section).exists()):
        raise ValidationError('This statement section is already filed under a different account.')
    return None


def stage_pdf(account, raw):
    digest = hashlib.sha256(raw).hexdigest()
    with transaction.atomic():
        if batch := existing_pdf(digest, account):
            save_pdf(digest, raw)
            return batch
    data = extract_pdf(raw, account.kind)
    section = data.get('section', '')
    source = f'Capital One 360 {section} section' if section else 'Downloaded PDF statement'
    with transaction.atomic():
        if batch := existing_pdf(digest, account, section):
            save_pdf(digest, raw)
            return batch
        save_pdf(digest, raw)
        try:
            return stage_records(account, StatementImport.Origin.PDF, source, digest,
                                 data['rows'], data['summary'], data['warnings'], source_section=section)
        except ValidationError:
            if not pdf_imports(digest).exists():
                pdf_path(digest).unlink(missing_ok=True)
            raise


@transaction.atomic
def stage_records(account, origin, source, digest, records, summary=None, warnings=None, namespace='', source_section=''):
    if not records and not summary:
        raise ValidationError('This import contains no usable records.')
    if len(records) > MAX_ROWS:
        raise ValidationError(f'A batch may contain up to {MAX_ROWS} transactions.')
    prepared = []
    seen = set()
    today = timezone.localdate()
    for number, data in enumerate(records, 1):
        try:
            on = date.fromisoformat(data['posted_on'])
            amount, kind, description = data['amount_cents'], data['kind'], data['description'].strip()
        except (AttributeError, ValueError, TypeError, KeyError) as error:
            raise ValidationError(f'Row {number} is missing a valid posted date, amount, type, or description.') from error
        if (not date(1900, 1, 1) <= on <= today or type(amount) is not int or not 0 < amount <= MAX_CENTS
                or kind not in TransactionKind.values or not 1 <= len(description) <= 180):
            raise ValidationError(f'Row {number} has an invalid date, amount, type, or description.')
        external_id = data.get('external_id')
        external_key = digest_values(account.pk, namespace, external_id) if external_id else ''
        if external_key and external_key in seen:
            raise ValidationError(f'Row {number} repeats a transaction identifier in this batch.')
        seen.add(external_key)
        prepared.append(StatementImportRow(number=number, page=data.get('page'), posted_on=on, description=description,
                                           amount_cents=amount, kind=kind, external_key=external_key))
    batch = StatementImport(account=account, origin=origin, source=source, digest=digest, source_section=source_section,
                           summary=summary or {}, warnings=warnings or [])
    batch.full_clean()
    batch.save()
    for row in prepared:
        row.batch = batch
    StatementImportRow.objects.bulk_create(prepared)
    return batch


def match_candidates(batch, rows):
    if not rows:
        return {}
    lower = min(row.posted_on for row in rows) - POSTING_LOOKAROUND
    upper = max(row.posted_on for row in rows) + POSTING_LOOKAROUND
    same_account = Q(account=batch.account) | Q(counterparty=batch.account, kind__in=TRANSFER_KINDS)
    opposite_side = Q()
    if batch.account.kind == AccountKind.CREDIT:
        opposite_side = Q(account__kind__in=CASH_ACCOUNT_KINDS, kind__in=FUNDING_KINDS)
    elif batch.account.kind in CASH_ACCOUNT_KINDS:
        opposite_side = Q(account__kind=AccountKind.CREDIT, kind=TransactionKind.CARD_PAYMENT)
        transfer_kinds = [TransactionKind.TRANSFER]
        if any(row.kind == TransactionKind.TRANSFER for row in rows):
            transfer_kinds.extend((TransactionKind.EXPENSE, TransactionKind.OTHER_INCOME))
        opposite_side |= Q(account__kind__in=CASH_ACCOUNT_KINDS, kind__in=transfer_kinds)
    transaction_rows = TransactionEntry.objects.filter(
        same_account | opposite_side,
        posted_on__range=(lower, upper), amount_cents__in={row.amount_cents for row in rows},
    ).select_related('account', 'counterparty', 'payment').prefetch_related('linked_payments')
    by_amount = defaultdict(list)
    for entry in transaction_rows:
        by_amount[entry.amount_cents].append(entry)
    keys = {row.external_key for row in rows if row.external_key}
    identities = {row.canonical_key: row for row in StatementImportRow.objects.filter(canonical_key__in=keys)
                  .select_related('transaction__account', 'transaction__counterparty')}
    matches = {}
    for row in rows:
        exact = identities.get(row.external_key)
        if exact:
            matches[row.pk] = ([exact.transaction] if exact.transaction_id else [], exact, {})
            continue
        incoming = TransactionEntry(account=batch.account, posted_on=row.posted_on, amount_cents=row.amount_cents,
                                    kind=row.kind, description=row.description)
        entries, pairs = [], {}
        for entry in by_amount[row.amount_cents]:
            if posting_gap(entry.posted_on, row.posted_on) > POSTING_BUSINESS_DAYS:
                continue
            if repayment := repayment_pair(entry, incoming):
                pairs[entry.pk] = repayment_merge(*repayment)
            elif (entry.account_id != batch.account_id and entry.account.kind in CASH_ACCOUNT_KINDS
                  and batch.account.kind in CASH_ACCOUNT_KINDS):
                transfer, other = (incoming, entry) if row.kind == TransactionKind.TRANSFER else (entry, incoming)
                if transfer.kind == TransactionKind.TRANSFER and (match := merge_match(transfer, other)):
                    pairs[entry.pk] = match
            if (entry.pk in pairs or entry.account_id == batch.account_id
                    or (entry.counterparty_id == batch.account_id and entry.kind in TRANSFER_KINDS
                        and row.kind != TransactionKind.CARD_PAYMENT)):
                entries.append(entry)
        entries.sort(key=lambda entry: abs(entry.posted_on - row.posted_on))
        matches[row.pk] = (entries, None, pairs)
    return matches


def statement_summary(batch):
    data = {key: item['value'] for key, item in batch.summary.items() if key in SUMMARY_LABELS}
    if not data.get('closed_on'):
        return None, None
    closed = date.fromisoformat(data.pop('closed_on'))
    if closed > timezone.localdate() or closed.year < 1900:
        return None, None
    if batch.account.kind == AccountKind.CREDIT and data:
        if data.get('due_on'):
            data['due_on'] = date.fromisoformat(data['due_on'])
        draft = CardStatement(account=batch.account, closed_on=closed, source=batch.source, **data)
        return draft, CardStatement.objects.filter(account=batch.account, closed_on=closed).first()
    if batch.account.kind in CASH_ACCOUNT_KINDS and data.get('balance_cents') is not None:
        draft = BalanceSnapshot(account=batch.account, as_of=closed, balance_cents=data['balance_cents'])
        return draft, BalanceSnapshot.objects.filter(account=batch.account, as_of=closed).first()
    return None, None


@transaction.atomic
def commit_statement(batch_id, selections, include_summary):
    batch = StatementImport.objects.select_related('account').get(pk=batch_id)
    if batch.deleted_at:
        raise ValidationError('Restore this statement import before saving it.')
    if batch.committed_at:
        return batch
    if (batch.account.deleted_at
            or (batch.origin == StatementImport.Origin.PDF and batch.account.kind not in PDF_ACCOUNT_KINDS)
            or (batch.origin == StatementImport.Origin.BANK and not batch.account.active)):
        raise ValidationError('This import’s account is unavailable.')
    rows = list(batch.rows.all())
    matches = match_candidates(batch, rows)
    linked = set()
    summary, existing = statement_summary(batch)
    if include_summary and summary:
        if existing:
            selected = existing
        else:
            summary.full_clean()
            summary.save()
            selected = summary
        if isinstance(selected, CardStatement):
            batch.statement = selected
        else:
            batch.snapshot = selected
    for row in rows:
        action, kind = selections.get(row.pk, ('', ''))
        entries, exact, pairs = matches[row.pk]
        entry = None
        if action == 'skip':
            row.outcome = StatementImportRow.Outcome.SKIPPED
        elif (action == 'distinct' or action == 'add' and not entries) and not exact:
            try:
                kind, custom_type = resolve_type(kind)
            except ValidationError as error:
                raise ValidationError(f'Choose an available transaction type for row {row.number}.') from error
            entry = TransactionEntry(account=batch.account, posted_on=row.posted_on, description=row.description,
                                     amount_cents=row.amount_cents, kind=kind, custom_type=custom_type)
            entry.full_clean()
            entry.save()
            record_loan_transaction(entry)
            row.outcome = StatementImportRow.Outcome.IMPORTED
        elif action.startswith('pair:'):
            match = next((match for pk, match in pairs.items() if str(pk) == action[5:]), None)
            if not match or match.keep.pk in linked:
                raise ValidationError(f'Row {row.number} needs a valid, distinct transfer or repayment match.')
            entry = match.save()
            linked.add(entry.pk)
            row.outcome = StatementImportRow.Outcome.LINKED
        elif action.startswith('link:'):
            entry = next((item for item in entries if str(item.pk) == action[5:]), None)
            if (not entry or entry.pk in linked or entry.pk in pairs
                    or (exact and (exact.amount_cents != row.amount_cents or exact.posted_on != row.posted_on))):
                raise ValidationError(f'Row {row.number} needs a valid, distinct existing match. Skip a changed source record for manual review.')
            linked.add(entry.pk)
            row.outcome = StatementImportRow.Outcome.LINKED
        else:
            raise ValidationError(f'Choose an action for row {row.number}. A previously imported source identifier cannot be added again.')
        row.transaction = entry
        if entry and row.external_key and not exact:
            row.canonical_key = row.external_key
        row.save(update_fields=['transaction', 'outcome', 'canonical_key'])
    batch.committed_at = timezone.now()
    batch.save(update_fields=['statement', 'snapshot', 'committed_at'])
    return batch
