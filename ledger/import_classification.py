from collections import defaultdict
from dataclasses import dataclass

from django.db.models import F, Q

from .models import ClassificationRule, ResolvedImportPattern, StatementImportRow
from .transaction_types import type_value


MIN_CONFIRMATION_DATES = 3


def pattern_key(account_id, description, source_kind):
    return account_id, ' '.join(description.casefold().split()), source_kind


@dataclass(frozen=True)
class ImportPattern:
    row_id: int
    account_id: int
    description: str
    source_kind: str
    type_value: str
    date_count: int

    @property
    def key(self):
        return pattern_key(self.account_id, self.description, self.source_kind)


def applicable_rules(types, account_id=None):
    rules = ClassificationRule.objects.filter(active=True)
    if account_id is not None:
        rules = rules.filter(Q(account_id=account_id) | Q(account__isnull=True))
    return [rule for rule in rules if type_value(rule) in types]


def import_rule(rules, account_id, description, source_kind):
    key = pattern_key(account_id, description, source_kind)
    folded = description.casefold()
    for rule in rules:
        if rule.account_id not in (None, account_id):
            continue
        if rule.import_source_kind:
            if pattern_key(rule.account_id, rule.contains, rule.import_source_kind) == key:
                return rule
        elif rule.contains.casefold() in folded:
            return rule
    return None


def recurring_patterns(types, *, account_id=None, keys=None):
    if keys is not None and not keys:
        return {}
    resolved = ResolvedImportPattern.objects.all()
    rows = StatementImportRow.objects.filter(
        batch__committed_at__isnull=False, batch__deleted_at__isnull=True, batch__account__deleted_at__isnull=True,
        outcome__in=(StatementImportRow.Outcome.IMPORTED, StatementImportRow.Outcome.LINKED),
        transaction__account_id=F('batch__account_id'),
    )
    if account_id is not None:
        rows = rows.filter(batch__account_id=account_id)
        resolved = resolved.filter(account_id=account_id)
    excluded = set(resolved.values_list('account_id', 'description_key', 'source_kind'))
    dates_by_type = defaultdict(lambda: defaultdict(set))
    examples = {}
    reviewed = rows.order_by('pk').values_list('pk', 'batch__account_id', 'description', 'kind',
                                               'transaction__kind', 'transaction__custom_type_id',
                                               'transaction__posted_on')
    for row_id, account, description, source_kind, kind, custom_type_id, posted_on in reviewed.iterator():
        key = pattern_key(account, description, source_kind)
        if key in excluded or (keys is not None and key not in keys):
            continue
        value = f'custom:{custom_type_id}' if custom_type_id else kind
        dates_by_type[key][value].add(posted_on)
        examples.setdefault(key, (row_id, description))
    patterns = {}
    for key, dates in dates_by_type.items():
        if len(dates) == 1:
            value, confirmed = next(iter(dates.items()))
            if value in types and len(confirmed) >= MIN_CONFIRMATION_DATES:
                row_id, description = examples[key]
                account, _, source_kind = key
                patterns[key] = ImportPattern(row_id, account, description, source_kind, value, len(confirmed))
    return patterns


def suggested_rules(types, account_id=None, keys=None):
    rules = applicable_rules(types, account_id)
    return [pattern for pattern in recurring_patterns(types, account_id=account_id, keys=keys).values()
            if not import_rule(rules, pattern.account_id, pattern.description, pattern.source_kind)]


def import_type_defaults(account_id, rows, types):
    rules = applicable_rules(types, account_id)
    defaults = {}
    unmatched = []
    for row in rows:
        rule = import_rule(rules, account_id, row.description, row.kind)
        if rule:
            defaults[row.pk] = (type_value(rule), 'Prefilled by a classification rule')
        else:
            unmatched.append(row)
    keys = {pattern_key(account_id, row.description, row.kind) for row in unmatched}
    patterns = recurring_patterns(types, account_id=account_id, keys=keys)
    for row in unmatched:
        pattern = patterns.get(pattern_key(account_id, row.description, row.kind))
        defaults[row.pk] = (pattern.type_value, 'Prefilled from past reviews') if pattern else (row.kind, '')
    return defaults
