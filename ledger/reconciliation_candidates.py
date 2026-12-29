"""Review candidate links without recategorizing or recreating imported transactions."""
from dataclasses import dataclass
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef

from .models import CASH_ACCOUNT_KINDS, INFLOW_KINDS, StatementImport, StatementImportRow, TransactionEntry, TransactionKind
from .planning import matches_transaction_source, reconciliation_days


BANK_REVIEW_DAYS = 3


def bank_import_annotation():
    return Exists(StatementImportRow.objects.filter(
        transaction_id=OuterRef('pk'), batch__origin=StatementImport.Origin.BANK,
        batch__committed_at__isnull=False, batch__deleted_at__isnull=True,
    ))


def available_matches():
    return TransactionEntry.objects.filter(payment__isnull=True, receipt__isnull=True, linked_payments__isnull=True)        .annotate(from_bank=bank_import_annotation()).select_related('account', 'counterparty', 'custom_type__parent', 'category')


@dataclass(frozen=True)
class BankMatch:
    entry: TransactionEntry
    gap: int
    account_change: bool
    can_link: bool
    date_change: bool


def bank_match(entry, source):
    """Bank-side suggestions are separate from strict manual and card-side matching."""
    if (not getattr(entry, 'from_bank', False) or entry.has_loan_link or entry.is_outgoing_loan
            or entry.payment_id or entry.receipt_id or entry.obligation_links
            or entry.amount_cents != source.cents
            or (entry.kind in INFLOW_KINDS) != (source.kind in INFLOW_KINDS)):
        return None
    gap = abs((entry.posted_on - source.posted_on).days)
    if gap > max(BANK_REVIEW_DAYS, reconciliation_days(entry)):
        return None
    account_change = entry.account_id != source.account.pk
    if source.type == 'payment':
        destination = source.record.destination_id
        if entry.account_id == destination or entry.counterparty_id not in (None, destination):
            return None
        if account_change:
            # Never infer a different funding account solely from an equal amount.
            names_match = ' '.join(entry.description.casefold().split()) == ' '.join(source.description.casefold().split())
            if not (names_match or entry.counterparty_id == destination):
                return None
            if not entry.account.active or entry.account.deleted_at:
                return None
    elif account_change:
        return None
    can_link = (not source.fixed_kind or entry.kind == source.kind) and (
        source.kind != TransactionKind.CARD_PAYMENT or entry.account.kind in CASH_ACCOUNT_KINDS)
    if source.type == 'payment' and (gap or account_change) and source.record.early_payoffs.exists():
        can_link = False
    return BankMatch(entry, gap, account_change, can_link, bool(gap))


def legacy_match(entry, source):
    if not matches_transaction_source(entry, source):
        return False
    if not entry.from_bank:
        return True
    return (source.type == 'payment' and source.kind == entry.kind == TransactionKind.CARD_PAYMENT
            and entry.account_id == source.record.destination_id)


def review_matches(source, entries=None):
    if entries is None:
        margin = timedelta(days=7)
        entries = available_matches().filter(amount_cents=source.cents,
            posted_on__range=(source.posted_on-margin, source.posted_on+margin))
    strict, bank = [], []
    for entry in entries:
        if entry.amount_cents != source.cents:
            continue
        candidate = bank_match(entry, source)
        if candidate:
            bank.append(candidate)
        elif legacy_match(entry, source):
            strict.append(entry)
    bank.sort(key=lambda item: (item.account_change, item.gap, item.entry.pk))
    return strict, bank


def link_bank_match(source, match):
    """Keep the imported transaction/date/type and align the tracker record to it."""
    entry = match.entry
    if not match.can_link:
        raise ValidationError('Review the imported transaction type or payment details before linking.')
    record = source.record
    if source.type == 'payment':
        record.funding = entry.account
        record.posted_on = entry.posted_on
        record.full_clean()
        record.save(update_fields=['funding', 'posted_on'])
        if source.fixed_kind and not entry.counterparty_id:
            entry.counterparty_id = record.destination_id
    else:
        record.received_on = entry.posted_on
        record.full_clean()
        record.save(update_fields=['received_on'])
    setattr(entry, source.type, record)
    entry.full_clean()
    entry.save(update_fields=[source.type, 'counterparty'])
