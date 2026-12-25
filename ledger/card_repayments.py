from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Q

from .models import CASH_ACCOUNT_KINDS, Account, AccountKind, TransactionEntry, TransactionKind


POSTING_BUSINESS_DAYS = 3
POSTING_LOOKAROUND = timedelta(days=POSTING_BUSINESS_DAYS + 2)
FUNDING_KINDS = (TransactionKind.CARD_PAYMENT, TransactionKind.EXPENSE, TransactionKind.TRANSFER)
MERGE_KINDS = (TransactionKind.CARD_PAYMENT, TransactionKind.TRANSFER)


def posting_gap(first, second):
    start, end = sorted((first, second))
    weeks, remaining = divmod((end - start).days, 7)
    return weeks * 5 + sum((start.weekday() + day) % 7 < 5 for day in range(1, remaining + 1))


def repayment_pair(first, second, *, require_close=True):
    funding, card = (second, first) if first.account.kind == AccountKind.CREDIT else (first, second)
    if (funding.account.kind in CASH_ACCOUNT_KINDS and funding.kind in FUNDING_KINDS
            and card.account.kind == AccountKind.CREDIT and card.kind == TransactionKind.CARD_PAYMENT
            and not funding.obligation_links and not card.obligation_links
            and not funding.has_loan_link and not card.has_loan_link and not funding.is_outgoing_loan
            and not funding.receipt_id and not card.receipt_id and not card.payment_id
            and (not funding.payment_id or funding.payment.destination_id == card.account_id)
            and funding.counterparty_id in (None, card.account_id)
            and card.counterparty_id in (None, funding.account_id)
            and funding.amount_cents == card.amount_cents
            and (not require_close or posting_gap(funding.posted_on, card.posted_on) <= POSTING_BUSINESS_DAYS)):
        return funding, card
    return None


def repayment_candidates(entry):
    if entry.account.kind == AccountKind.CREDIT and entry.kind == TransactionKind.CARD_PAYMENT:
        cases = Q(account__kind__in=CASH_ACCOUNT_KINDS, kind__in=FUNDING_KINDS)
    elif entry.account.kind in CASH_ACCOUNT_KINDS and entry.kind in FUNDING_KINDS:
        cases = Q(account__kind=AccountKind.CREDIT, kind=TransactionKind.CARD_PAYMENT)
    else:
        return []
    entries = TransactionEntry.objects.filter(
        cases, amount_cents=entry.amount_cents,
        linked_payments__isnull=True,
        posted_on__range=(entry.posted_on - POSTING_LOOKAROUND, entry.posted_on + POSTING_LOOKAROUND),
    ).select_related('account', 'counterparty', 'custom_type__parent', 'payment').prefetch_related('linked_payments')
    return [other for other in entries if repayment_pair(entry, other)]


def repayment_merge(funding, card):
    # Prefer the funding record when both sides are already in the ledger.
    entry = funding if funding.pk else card
    duplicate = card if funding.pk else funding
    return TransferMatch(funding.account, card.account, funding.posted_on, entry, duplicate, TransactionKind.CARD_PAYMENT)


def save_merge(entry, duplicate, funding, destination, posted_on, kind):
    if entry.kind != kind:
        entry.custom_type_id = None
    if not entry.custom_type_id and duplicate.kind == kind:
        entry.custom_type_id = duplicate.custom_type_id
    entry.kind = kind
    entry.category_id = None
    entry.account = funding
    entry.counterparty = destination
    entry.posted_on = posted_on
    entry.save(update_fields=['account', 'counterparty', 'posted_on', 'custom_type', 'kind', 'category'])
    if duplicate.pk:
        duplicate.imports.update(transaction=entry)
        duplicate.delete()
    return entry


@dataclass(frozen=True)
class TransferMatch:
    funding: Account
    destination: Account
    posted_on: date
    keep: TransactionEntry
    remove: TransactionEntry
    kind: str

    def save(self):
        return save_merge(self.keep, self.remove, self.funding, self.destination, self.posted_on, self.kind)


def merge_match(entry, other):
    if (entry.pk == other.pk or entry.amount_cents != other.amount_cents or entry.kind not in MERGE_KINDS
            or entry.receipt_id or other.receipt_id or (entry.payment_id and other.payment_id)
            or entry.obligation_links or other.obligation_links
            or entry.has_loan_link or other.has_loan_link or entry.is_outgoing_loan or other.is_outgoing_loan):
        return None
    if entry.account_id == other.account_id:
        if (entry.kind != other.kind or not entry.counterparty_id or entry.counterparty_id != other.counterparty_id):
            return None
        funding, destination = entry, entry.counterparty
    else:
        if (entry.counterparty_id not in (None, other.account_id)
                or other.counterparty_id not in (None, entry.account_id)):
            return None
        require_close = not (entry.counterparty_id and other.counterparty_id)
        if entry.kind == TransactionKind.CARD_PAYMENT:
            pair = repayment_pair(entry, other, require_close=require_close)
            if not pair:
                return None
            funding, card = pair
            destination = card.account
        else:
            if (other.kind not in (TransactionKind.TRANSFER, TransactionKind.EXPENSE, TransactionKind.OTHER_INCOME)
                    or (other.kind != TransactionKind.TRANSFER and not (entry.counterparty_id or other.counterparty_id))
                    or (require_close and posting_gap(entry.posted_on, other.posted_on) > POSTING_BUSINESS_DAYS)):
                return None
            funding, receiving = ((other, entry) if other.payment_id or other.kind == TransactionKind.EXPENSE
                                  else (entry, other))
            destination = receiving.account
    source = funding.account
    if entry.kind == TransactionKind.CARD_PAYMENT and source.kind == AccountKind.CREDIT and destination.kind in CASH_ACCOUNT_KINDS:
        source, destination = destination, source
    linked = entry if entry.payment_id else other if other.payment_id else None
    if linked and (linked.payment.funding_id, linked.payment.destination_id) != (source.pk, destination.pk):
        return None
    dated_entry = linked or funding
    keep = dated_entry if dated_entry.pk else (other if entry is dated_entry else entry)
    remove = other if keep.pk == entry.pk else entry
    return TransferMatch(source, destination, dated_entry.posted_on, keep, remove, entry.kind)


def merge_candidates(entry):
    if entry.kind not in MERGE_KINDS:
        return []
    days = Q(posted_on__range=(entry.posted_on - POSTING_LOOKAROUND, entry.posted_on + POSTING_LOOKAROUND))
    if entry.counterparty_id:
        days |= (Q(account_id=entry.account_id, counterparty_id=entry.counterparty_id)
                 | Q(account_id=entry.counterparty_id, counterparty_id=entry.account_id))
    candidates = TransactionEntry.objects.filter(days, amount_cents=entry.amount_cents,
                                                 linked_payments__isnull=True).exclude(pk=entry.pk)
    candidates = candidates.select_related('account', 'counterparty', 'payment').prefetch_related('linked_payments')
    matches = [(other, match) for other in candidates if (match := merge_match(entry, other))]
    return sorted(matches, key=lambda item: abs(item[0].posted_on - entry.posted_on))


def review_merge_candidates(first, end):
    entries = TransactionEntry.objects.filter(
        posted_on__gte=first - POSTING_LOOKAROUND, posted_on__lt=end + POSTING_LOOKAROUND,
        kind__in=(*FUNDING_KINDS, TransactionKind.OTHER_INCOME), receipt__isnull=True, linked_payments__isnull=True,
    ).select_related('account', 'counterparty', 'payment').prefetch_related('linked_payments').order_by('posted_on', 'pk')
    by_amount = defaultdict(list)
    for entry in entries:
        by_amount[entry.amount_cents].append(entry)
    matches = []
    for same_amount in by_amount.values():
        for index, earlier in enumerate(same_amount):
            for later_index in range(index + 1, len(same_amount)):
                later = same_amount[later_index]
                if later.posted_on - earlier.posted_on > POSTING_LOOKAROUND:
                    break
                if not (first <= earlier.posted_on < end or first <= later.posted_on < end):
                    continue
                gap = posting_gap(earlier.posted_on, later.posted_on)
                if gap > POSTING_BUSINESS_DAYS:
                    continue
                for entry, other in ((earlier, later), (later, earlier)):
                    if merge_match(entry, other):
                        matches.append((entry, other, gap))
                        break
    return sorted(matches, key=lambda pair: max(pair[0].posted_on, pair[1].posted_on), reverse=True)
