"""Conservative recurring estimates from completed, posted obligation occurrences."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Prefetch
from django.utils import timezone

from .models import Allocation, Frequency, Obligation, PaymentState, Rule

HISTORY_LIMIT = 6


@dataclass(frozen=True)
class Sample:
    billing_month: date
    occurrence_on: date | None
    posted_on: date
    amount_cents: int


def payment_source_current(payment):
    """A tracker record can predate bank reconciliation; never count a stale linked source."""
    transaction = getattr(payment, 'transaction_entry', None)
    link = getattr(payment, 'obligation_transaction_link', None)
    return ((transaction is None or transaction.reconciliation_current)
            and (link is None or link.transaction.reconciliation_current))


def estimate_history(rule, today=None):
    """Select comparable completed occurrences, not raw merchant-name matches.

    Count posted allocations once per occurrence. An explicit confirmed target, or a
    known manual expectation exactly covered by posted payments, establishes a
    completed cycle. Unknown, auto-only, partially paid, overpaid, imported-unverified
    and promotional/early-payoff targets are not independent evidence of a full bill.
    """
    if not rule.definition_id or not rule.account_id:
        return []
    today = today or timezone.localdate()
    revisions = list(Rule.objects.filter(definition_id=rule.definition_id).order_by('-effective_month'))
    items = Obligation.objects.filter(
        definition_id=rule.definition_id, account_id=rule.account_id,
        billing_month__lte=today.replace(day=1), not_applicable=False, legacy_complete=False,
        retired=False, source_unverified=False, interest_target_cents__isnull=True,
        allocations__payment__state=PaymentState.POSTED,
    ).select_related('card_statement').distinct().prefetch_related(
        Prefetch('allocations', queryset=Allocation.objects.select_related(
            'payment__transaction_entry', 'payment__obligation_transaction_link__transaction',
        ).prefetch_related('payment__early_payoffs',
                           'payment__obligation_transaction_link__transaction__linked_payments__payment')),
    ).order_by('-billing_month', '-occurrence_on', '-pk')

    samples = []
    for item in items:
        expected = item.confirmed_cents
        if expected is None and item.expected_history_count is None:
            expected = item.expected_cents
        if expected is None or expected <= 0:
            continue
        revision = next((revision for revision in revisions if revision.effective_month <= item.billing_month), None)
        # Older imported monthly rows can predate the first schedule rule.
        frequency = revision.frequency if revision else Frequency.MONTHLY
        if frequency != rule.frequency or (item.occurrence_on is None) != (rule.frequency == Frequency.MONTHLY):
            continue
        statement = getattr(item, 'card_statement', None)
        if statement and statement.interest_saving_cents is not None:
            continue
        allocations = list(item.allocations.all())
        if any(a.payment.state in (PaymentState.SCHEDULED, PaymentState.PROCESSING)
               for a in allocations):
            continue
        posted = [a for a in allocations if a.payment.state == PaymentState.POSTED]
        if not posted or sum(a.amount_cents for a in posted) != expected:
            continue
        if any(a.promotion_target_cents is not None or not a.payment.posted_on or a.payment.posted_on > today
               or any(p.undone_at is None for p in a.payment.early_payoffs.all())
               or not payment_source_current(a.payment) for a in posted):
            continue
        samples.append(Sample(item.billing_month, item.occurrence_on,
                              max(a.payment.posted_on for a in posted), expected))
    return samples


def history_estimate(history, month=None, occurrence=None, due=None):
    """Use only earlier cycles; round the mean to a cent, never manufacture a zero."""
    samples = history
    if occurrence is not None:
        samples = [s for s in samples if s.occurrence_on and s.occurrence_on < occurrence]
    elif month is not None:
        samples = [s for s in samples if s.billing_month < month]
    if month is not None:
        cutoff = due or occurrence or month
        samples = [s for s in samples if s.posted_on <= cutoff]
    samples = samples[:HISTORY_LIMIT]
    if not samples:
        return None, 0
    return int((Decimal(sum(s.amount_cents for s in samples)) / len(samples)).quantize(
        Decimal('1'), rounding=ROUND_HALF_UP)), len(samples)
