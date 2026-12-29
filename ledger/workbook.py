import hashlib
import io
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from .models import (Account, AccountKind, Definition, EVENT_FIELDS, Frequency, ImportBatch,
                     ImportBinding, ImportEntry, Institution, Obligation, Rule)
from .services import applies, cents, month_of, occurrences_for, snapshot

MAX_UPLOAD = 8 * 1024 * 1024
MONTHS = dict(zip(('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
                   'September', 'October', 'November', 'December'), range(1, 13)))
MARKERS = {'due': 'due', 'close': 'close', 'autopay': 'autopay', 'generate': 'generate',
           'generates': 'generate', 'preferred': 'preferred'}
GENERIC_GROUPS = {'utility', 'utilities', 'loan', 'loans', 'insurance', 'other'}


@dataclass
class Candidate:
    column: str
    group: str
    label: str
    fingerprint: str
    account_cell: str
    events: list = field(default_factory=list)
    tracker: list = field(default_factory=list)


def value_text(value):
    return str(value).strip() if value is not None else ''


def decimal_cell(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    try:
        amount = cents(value)
    except ValidationError:
        return None
    return amount if amount >= 0 else None


def source_reference(sheet, cell):
    return f'{sheet}!{cell}'


def parse_workbook(raw):
    if len(raw) > MAX_UPLOAD:
        raise ValidationError('The workbook exceeds the 8 MB upload limit.')
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 32 * 1024 * 1024:
                raise ValidationError('The workbook expands beyond the supported size.')
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            candidates = [parse_sheet(sheet) for sheet in book.worksheets if sheet.sheet_state == 'visible']
        finally:
            book.close()
    except (zipfile.BadZipFile, InvalidFileException, KeyError, ValueError, OverflowError, OSError, SyntaxError) as error:
        raise ValidationError('Choose a valid .xlsx export of the Monthly Payments workbook.') from error
    matches = [candidate for candidate in candidates if candidate]
    if len(matches) != 1:
        raise ValidationError('Expected one visible tab with days 1–31 and a year above the monthly tracker.')
    return matches[0]


def parse_sheet(sheet):
    rows = list(sheet.iter_rows(min_row=1, max_row=1000, min_col=1, max_col=30, values_only=True))
    if len(rows) < 35 or list(range(1, 32)) != [calendar_day(row[0]) for row in rows[2:33]]:
        return None
    group = ''
    columns = {}
    for col in range(1, 30):
        header = value_text(rows[0][col])
        if header:
            group = header
        label = value_text(rows[1][col])
        if not label or label.casefold() in {'total', 'outstanding'} or label.startswith('='):
            continue
        if len(label) > 120 or len(group) > 120:
            raise ValidationError('A source account or institution name exceeds 120 characters.')
        letter = get_column_letter(col + 1)
        fingerprint = hashlib.sha256(f'{group.casefold()}\0{label.casefold()}'.encode()).hexdigest()
        candidate = columns[col] = Candidate(letter, group, label, fingerprint, source_reference(sheet.title, f'{letter}2'))
        for day, row in enumerate(rows[2:33], start=1):
            value = row[col]
            if value is None:
                continue
            display = value_text(value)
            amount = decimal_cell(value)
            kind = MARKERS.get(display.casefold().replace(' ', ''), 'amount' if amount is not None else 'unknown')
            candidate.events.append({'kind': kind, 'day': day, 'value': display, 'amount': amount,
                                     'cell': source_reference(sheet.title, f'{letter}{day + 2}')})
    year = None
    seen = set()
    for row_number, row in enumerate(rows[33:], start=34):
        label = value_text(row[0])
        source_year = whole_number(row[0])
        if source_year is not None and 1900 <= source_year <= 2200:
            year = source_year
            continue
        if not year or label.title() not in MONTHS:
            continue
        month = date(year, MONTHS[label.title()], 1)
        if month in seen:
            raise ValidationError(f'The billing month {month:%B %Y} appears twice in the source.')
        seen.add(month)
        for col, candidate in columns.items():
            value = row[col]
            display = value_text(value)
            amount = decimal_cell(value)
            if not display:
                kind = 'blank'
            elif display.casefold() == 'paid':
                kind = 'paid'
            elif amount is not None:
                kind = 'amount'
            else:
                kind = 'unknown'
            entry = {'month': month, 'kind': kind, 'amount': amount, 'value': display,
                     'id': f'{candidate.column}-{month:%Y-%m}',
                     'cell': source_reference(sheet.title, f'{candidate.column}{row_number}')}
            candidate.tracker.append(entry)
    return (sheet.title, list(columns.values())) if columns and seen else None


def calendar_day(value):
    if isinstance(value, (date, datetime)):
        return value.day
    return whole_number(value)


def whole_number(value):
    if type(value) is int:
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r'[0-9]+', value.strip()):
        return int(value)
    return None


def workbook_path(digest):
    if re.fullmatch(r'[a-f0-9]{64}', digest) is None:
        raise ValidationError('Invalid workbook reference.')
    return settings.DATA_DIR / 'imports' / f'{digest}.xlsx'


def stage_workbook(raw):
    parsed = parse_workbook(raw)
    digest = hashlib.sha256(raw).hexdigest()
    destination = workbook_path(digest)
    destination.parent.mkdir(mode=0o700, exist_ok=True)
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            pending = Path(directory) / destination.name
            pending.write_bytes(raw)
            os.replace(pending, destination)
    return digest, parsed


def load_workbook_snapshot(digest):
    try:
        raw = workbook_path(digest).read_bytes()
    except FileNotFoundError as error:
        raise ValidationError('Upload the workbook again to reopen its preview.') from error
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValidationError('The archived workbook failed its integrity check.')
    return parse_workbook(raw)


def binding_key(sheet, candidate):
    return f'{sheet}:{candidate.column}'


def tracker_key(sheet, entry):
    return f'{sheet}:tracker:{entry["id"]}'


def review_conflict(candidate, binding, entry, previous, item):
    if binding and binding.fingerprint != candidate.fingerprint:
        return 'Account header changed'
    if previous and previous.disposition in ('conflict', 'header-conflict'):
        return 'Earlier import conflict requires manual review'
    if previous and previous.source_value == entry['value']:
        return ''
    if item and (item.edited or item.legacy_complete or getattr(item, 'card_statement', None) or item.allocations.exists()):
        return 'Conflicts with tracker activity'
    return ''


def scheduled_dates_in_month(rule, month):
    return applies(rule, month) and next(occurrences_for(rule, month), None) is not None


def prepare_review(sheet, candidates):
    bindings = ImportBinding.objects.in_bulk([binding_key(sheet, item) for item in candidates], field_name='source_key')
    definition_ids = [binding.definition_id for binding in bindings.values()]
    linked = Obligation.objects.filter(definition_id__in=definition_ids)
    items = {(item.definition_id, item.billing_month): item
             for item in linked.filter(occurrence_on__isnull=True).select_related('card_statement').prefetch_related('allocations')}
    dated_months = set(linked.filter(occurrence_on__isnull=False, retired=False).values_list('definition_id', 'billing_month'))
    rules = {}
    for rule in Rule.objects.filter(definition_id__in=definition_ids).select_related('account'):
        rules.setdefault(rule.definition_id, []).append(rule)
    keys = [tracker_key(sheet, entry) for item in candidates for entry in item.tracker]
    previous = {}
    for row in ImportEntry.objects.filter(key__in=keys).order_by('-id'):
        previous.setdefault(row.key, row)
    for item in candidates:
        item.binding = bindings.get(binding_key(sheet, item))
        item.header_conflict = bool(item.binding and item.binding.fingerprint != item.fingerprint)
        for entry in item.tracker:
            entry['previous'] = previous.get(tracker_key(sheet, entry))
            period = (item.binding.definition_id, entry['month']) if item.binding else None
            existing = items.get(period)
            entry['conflict'] = review_conflict(item, item.binding, entry, entry['previous'], existing)
            if item.binding and not entry['conflict'] and not existing and entry['kind'] in ('paid', 'amount'):
                month = entry['month']
                rule = next((rule for rule in rules.get(item.binding.definition_id, ()) if rule.effective_month <= month), None)
                if period in dated_months or scheduled_dates_in_month(rule, month):
                    entry['conflict'] = 'This month has individual due dates. Compare the source cell with the dated entries.'
    return candidates


def proposed_rule(candidate, submitted):
    prefix = f'{candidate.column}-'
    if submitted.get(prefix + 'active') != 'on':
        return None
    if candidate.binding:
        raise ValidationError(f'Edit the existing rule for {candidate.label} in Obligations.')
    if submitted.get(prefix + 'reviewed') != 'on':
        raise ValidationError(f'Confirm the dates and amount for {candidate.label} before activating it.')
    try:
        effective = date.fromisoformat(f'{submitted[prefix + "effective"]}-01')
        if not 1900 <= effective.year <= 2200:
            raise ValueError
        expected = cents(submitted.get(prefix + 'amount'))
        if expected is not None and expected < 0:
            raise ValueError
        dates = {}
        for kind in EVENT_FIELDS:
            day = submitted.get(f'{prefix}{kind}-day')
            offset = submitted.get(f'{prefix}{kind}-offset')
            if day:
                if offset not in ('-2', '-1', '0', '1', '2') or not 1 <= int(day) <= 31:
                    raise ValueError
                dates[kind] = {'day': int(day), 'offset': int(offset)}
    except (KeyError, ValueError, ValidationError) as error:
        raise ValidationError(f'Enter a valid activation month, amount, and offsets for {candidate.label}.') from error
    return {'effective_month': effective, 'dates': dates, 'expected_cents': expected}


@transaction.atomic
def commit_workbook(digest, sheet, candidates, submitted):
    batch = ImportBatch.objects.filter(digest=digest).first()
    if batch:
        return batch, False
    candidates = prepare_review(sheet, candidates)
    pending_rules = {item.column: proposed_rule(item, submitted) for item in candidates if not item.header_conflict}
    batch = ImportBatch.objects.create(digest=digest)
    for item in candidates:
        binding = item.binding
        if not binding:
            institution = None
            if item.group and item.group.casefold() not in GENERIC_GROUPS:
                institution, _ = Institution.objects.get_or_create(name=item.group)
            account = Account.objects.create(name=item.label, institution=institution, kind=AccountKind.OTHER)
            definition = Definition.objects.create(name=item.label)
            binding = ImportBinding.objects.create(source_key=binding_key(sheet, item), fingerprint=item.fingerprint,
                                                  account=account, definition=definition)
            if pending_rules[item.column]:
                rule = Rule(account=account, definition=definition, **pending_rules[item.column])
                rule.full_clean()
                rule.save()
        sources = [ImportEntry(batch=batch, key=f'{sheet}:account:{item.column}', cell=item.account_cell,
                               source_value={'group': item.group, 'label': item.label},
                               disposition='header-conflict' if item.header_conflict else 'account')]
        for event in item.events:
            sources.append(ImportEntry(batch=batch, key=f'{sheet}:calendar:{item.column}-{event["day"]:02d}',
                                       cell=event['cell'], source_value=event['value'], disposition='calendar-review'))
        for entry in item.tracker:
            obligation, disposition = import_tracker(binding, entry, entry['previous'], submitted)
            sources.append(ImportEntry(batch=batch, key=tracker_key(sheet, entry), cell=entry['cell'],
                                       source_value=entry['value'], disposition=disposition, obligation=obligation))
        ImportEntry.objects.bulk_create(sources)
    return batch, True


def import_tracker(binding, entry, previous, submitted):
    if entry['conflict']:
        return previous.obligation if previous else None, 'conflict'
    classification = submitted.get(f'blank-{entry["id"]}') if entry['kind'] == 'blank' else None
    if previous and previous.source_value == entry['value'] and not classification:
        return previous.obligation, previous.disposition
    kind = entry['kind']
    period = Obligation.objects.filter(definition=binding.definition, billing_month=entry['month'])
    item = period.filter(occurrence_on__isnull=True).select_related('card_statement').first()
    if item and getattr(item, 'card_statement', None):
        return item, 'conflict'
    if kind == 'unknown' or kind == 'blank' and classification not in ('unknown-amount', 'not-applicable'):
        if item and item.import_protected and kind == 'blank':
            item.retired = True
            item.save(update_fields=['retired'])
        return item if item and item.import_protected else None, kind
    if item and (item.edited or item.allocations.exists()):
        return item, 'conflict'
    if not item:
        month = month_of(entry['month'])
        rule = binding.definition.rules.filter(effective_month__lte=month).select_related('account').first()
        if period.filter(occurrence_on__isnull=False, retired=False).exists() or scheduled_dates_in_month(rule, month):
            return None, 'conflict'
        item = Obligation(definition=binding.definition, account=binding.account,
                          billing_month=month, label=binding.definition.name)
        if month >= month_of(timezone.localdate()) and applies(rule, month) and rule.frequency == Frequency.MONTHLY:
            for key, value in snapshot(rule, month).items():
                setattr(item, key, value)
    item.expected_cents = entry['amount'] if kind == 'amount' else None
    item.expected_history_count = None
    item.confirmed_cents = None
    item.source_unverified = kind == 'amount'
    item.legacy_complete = kind == 'paid'
    item.not_applicable = classification == 'not-applicable'
    item.retired = False
    item.import_protected = True
    item.save()
    return item, classification or kind
