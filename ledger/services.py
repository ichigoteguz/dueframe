import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from .obligation_estimates import estimate_history, history_estimate
from .models import (AccountKind, Allocation, Definition, EarlyPayoff, EVENT_FIELDS, Frequency, Obligation, Payment, PaymentState,
                     Promotion, PromotionKind, Route, Rule)

MAX_CENTS = 999_999_999_999
PAYMENT_EVENT_FIELDS = {kind: EVENT_FIELDS[kind] for kind in ('due', 'preferred', 'autopay')}


def cents(value):
    if value is None or value == '':
        return None
    try:
        number = Decimal(str(value)) * 100
        if not number.is_finite() or abs(number) > MAX_CENTS or number != number.to_integral_value():
            raise ValueError
        return int(number)
    except (InvalidOperation, ValueError):
        raise ValidationError('Enter a dollar amount with up to two decimal places.') from None


def dollars(value):
    return Decimal(value) / 100 if value is not None else None


def month_of(day):
    return day.replace(day=1)


def shift_month(month, offset):
    year, index = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, index + 1, 1)


def valid_month(value, default=None):
    try:
        result = date.fromisoformat(f'{value}-01')
        if not 1900 <= result.year <= 2200:
            raise ValueError
        return result
    except (TypeError, ValueError):
        return default


def rule_dates(month, rules):
    result = dict.fromkeys(field for field, _ in EVENT_FIELDS.values())
    for kind, rule in rules.items():
        target = shift_month(month, rule['offset'])
        day = min(rule['day'], calendar.monthrange(target.year, target.month)[1])
        result[EVENT_FIELDS[kind][0]] = target.replace(day=day)
    return result


def occurrences_for(rule, month):
    if rule.frequency == Frequency.MONTHLY:
        yield None
        return
    interval = 7 if rule.frequency == Frequency.WEEKLY else 14
    first = max(month, rule.first_due_on)
    first += timedelta(days=(-(first - rule.first_due_on).days) % interval)
    next_month = shift_month(month, 1)
    while first < next_month:
        yield first
        first += timedelta(days=interval)


def snapshot(rule, month, occurrence=None, history=None):
    dates = rule_dates(month, rule.dates) if occurrence is None else dict.fromkeys(field for field, _ in EVENT_FIELDS.values())
    if occurrence is not None:
        dates['due_on'] = occurrence
    amount, count = rule.expected_cents, None
    if rule.estimate_from_history:
        amount, count = history_estimate(estimate_history(rule) if history is None else history,
                                         month, occurrence, dates['due_on'])
    return {
        'label': rule.definition.name, 'account_id': rule.account_id,
        'funding_id': rule.funding_id or rule.account.default_funding_id,
        'route': rule.route, 'expected_cents': amount, 'expected_history_count': count, 'retired': False,
        **dates,
    }


def applies(rule, month):
    return rule and rule.active and rule.account.active and (rule.end_month is None or rule.end_month >= month)


def active_payoffs():
    return EarlyPayoff.objects.filter(undone_at__isnull=True, payment__state=PaymentState.POSTED)


def with_payoff_date(items):
    payoff = active_payoffs().filter(account_id=OuterRef('account_id')).filter(
        Q(obligation_id=OuterRef('pk')) | Q(definition_id=OuterRef('definition_id')),
    )
    return items.annotate(early_payoff_on=Subquery(payoff.order_by().values('payment__posted_on')[:1]))


def visible_installments(items):
    return with_payoff_date(items).alias(installment_on=Coalesce('due_on', 'occurrence_on', 'billing_month')).filter(
        Q(definition__isnull=True) | Q(early_payoff_on__isnull=True) | Q(installment_on__lte=F('early_payoff_on')),
    )


@transaction.atomic
def generate_through(end):
    groups = {}
    for rule in Rule.objects.filter(effective_month__lte=end).select_related('definition', 'account').order_by('effective_month'):
        groups.setdefault(rule.definition_id, []).append(rule)
    existing = set(Obligation.objects.filter(definition_id__in=groups, billing_month__lte=end)
                   .values_list('definition_id', 'billing_month', 'occurrence_on'))
    payoffs = {(definition, account): posted_on for definition, account, posted_on in
               active_payoffs().filter(definition_id__in=groups).values_list('definition_id', 'account_id', 'payment__posted_on')}
    missing = []
    histories = {}
    for definition_id, rules in groups.items():
        month = rules[0].effective_month
        index = 0
        while month <= end:
            if index + 1 < len(rules) and rules[index + 1].effective_month == month:
                index += 1
            rule = rules[index]
            if applies(rule, month):
                paid_on = payoffs.get((definition_id, rule.account_id))
                for occurrence in occurrences_for(rule, month):
                    if (definition_id, month, occurrence) not in existing:
                        if rule.estimate_from_history and rule.pk not in histories:
                            histories[rule.pk] = estimate_history(rule)
                        values = snapshot(rule, month, occurrence, histories.get(rule.pk))
                        if paid_on is None or (values['due_on'] or occurrence or month) <= paid_on:
                            missing.append(Obligation(definition_id=definition_id, billing_month=month,
                                                      occurrence_on=occurrence, **values))
            month = shift_month(month, 1)
    Obligation.objects.bulk_create(missing)

    # The tracker pre-generates future months. Recalculate only pristine automatic
    # expectations, never recorded/confirmed, imported or manually edited data.
    current = month_of(timezone.localdate())
    auto_defs = [definition_id for definition_id, rules in groups.items()
                 if any(rule.estimate_from_history for rule in rules)]
    auto_items = Obligation.objects.filter(
        definition_id__in=auto_defs, billing_month__range=(current, end), expected_history_count__isnull=False,
        edited=False, import_protected=False, allocations__isnull=True, card_statement__isnull=True,
        confirmed_cents__isnull=True, minimum_cents__isnull=True, interest_target_cents__isnull=True,
        not_applicable=False, legacy_complete=False, source_unverified=False, retired=False,
    )
    changed = []
    for item in auto_items:
        effective = next((rule for rule in reversed(groups[item.definition_id])
                          if rule.effective_month <= item.billing_month), None)
        if not applies(effective, item.billing_month) or not effective.estimate_from_history:
            continue
        if effective.pk not in histories:
            histories[effective.pk] = estimate_history(effective)
        amount, count = history_estimate(histories[effective.pk], item.billing_month, item.occurrence_on, item.due_on)
        if (item.expected_cents, item.expected_history_count) != (amount, count):
            item.expected_cents, item.expected_history_count = amount, count
            changed.append(item)
    Obligation.objects.bulk_update(changed, ['expected_cents', 'expected_history_count'])


@transaction.atomic
def refresh_future(definition, current_month):
    future = (Obligation.objects.filter(definition=definition, billing_month__gt=current_month,
                                        edited=False, import_protected=False, allocations__isnull=True,
                                        card_statement__isnull=True))
    rules = list(definition.rules.select_related('definition', 'account'))
    histories = {}
    for item in future:
        effective = next((rule for rule in rules if rule.effective_month <= item.billing_month), None)
        if applies(effective, item.billing_month) and item.occurrence_on in occurrences_for(effective, item.billing_month):
            if effective.estimate_from_history and effective.pk not in histories:
                histories[effective.pk] = estimate_history(effective)
            values = snapshot(effective, item.billing_month, item.occurrence_on, histories.get(effective.pk))
            for field, value in values.items():
                setattr(item, field, value)
            item.save(update_fields=values.keys())
        elif not item.retired:
            item.retired = True
            item.save(update_fields=['retired'])


def active_obligations():
    return with_payoff_date(Obligation.objects.filter(retired=False)).select_related('account', 'funding', 'card_statement').prefetch_related(
        Prefetch('allocations', queryset=Allocation.objects.select_related('payment')),
    )


def planning_obligations():
    latest_rule = Rule.objects.filter(definition_id=OuterRef('pk')).values('pk')[:1]
    inactive_rules = Rule.objects.filter(Q(active=False) | Q(account__active=False))
    inactive_definitions = Definition.objects.alias(latest_rule=Subquery(latest_rule)).filter(
        latest_rule__in=inactive_rules.values('pk'),
    )
    return visible_installments(active_obligations()).filter(account__active=True).exclude(definition__in=inactive_definitions)


def card_due_dates(account, start, end, definition_id=None):
    # Monthly rules can move a due date up to two months from its billing month.
    first_month = shift_month(month_of(start), -2)
    last_month = shift_month(month_of(end), 2)
    definitions = Rule.objects.filter(account=account, frequency=Frequency.MONTHLY, active=True,
                                      effective_month__lte=last_month, dates__due__isnull=False)
    if definition_id is not None:
        definitions = definitions.filter(definition_id=definition_id)
    rules_by_definition = {}
    revisions = Rule.objects.filter(definition_id__in=definitions.values('definition_id'),
                                    effective_month__lte=last_month).select_related('account')
    for rule in revisions:
        rules_by_definition.setdefault(rule.definition_id, []).append(rule)
    recorded = {(item.definition_id, item.billing_month): item for item in Obligation.objects.filter(
        account=account, definition_id__in=rules_by_definition, occurrence_on__isnull=True,
        billing_month__range=(first_month, last_month),
    )}

    schedules = []
    for definition_id, rules in rules_by_definition.items():
        dates = set()
        has_schedule = False
        month = first_month
        while month <= last_month:
            rule = next((rule for rule in rules if rule.effective_month <= month), None)
            item = recorded.get((definition_id, month))
            if applies(rule, month) and rule.account_id == account.pk and rule.frequency == Frequency.MONTHLY:
                due = rule_dates(month, rule.dates)['due_on']
                has_schedule = has_schedule or due is not None
                if item and (item.due_on or item.edited or item.not_applicable or item.retired):
                    due = None if item.retired or item.not_applicable else item.due_on
                if due and start <= due <= end:
                    dates.add(due)
            month = shift_month(month, 1)
        if has_schedule:
            schedules.append(dates)

    if len(schedules) == 1:
        return tuple(sorted(schedules[0]))
    return None


def promotion_payoff(promotion, today, *, early=False):
    balance = promotion.remaining_balance
    end = promotion.target_on if early else promotion.expires_on
    if balance == 0 and (end < today or not promotion.definition_id or early):
        return {'status': 'paid'}
    if end < today:
        return {'status': 'expired'}
    if balance is None:
        return {'status': 'needs_balance'}

    start = max(today, promotion.starts_on or today)
    plan = {'days_left': (end - today).days}
    if promotion.monthly_due_day and not promotion.definition_id:
        month = month_of(start)
        dates = []
        while month <= end:
            due = rule_dates(month, {'due': {'day': promotion.monthly_due_day, 'offset': 0}})['due_on']
            if start <= due <= end:
                dates.append(due)
            month = shift_month(month, 1)
    else:
        dates = card_due_dates(promotion.account, today if promotion.definition_id else start, end,
                               promotion.definition_id)
        if dates and promotion.definition_id:
            plan['next_card_due'] = dates[0]
            dates = tuple(due for due in dates if due >= start)
    if balance == 0:
        return {**plan, 'status': 'paid', 'dates': dates or (), 'amount': 0}
    if not dates and end == today:
        return {'status': 'last_day'}
    if dates is None:
        return {'status': 'needs_schedule'}
    if not dates:
        return {**plan, 'status': 'no_dates'}
    count = len(dates)
    amount = (balance + count - 1) // count
    if promotion.kind == PromotionKind.EQUAL_PAY and not early:
        amount = promotion.installment_cents
        plan['shortfall'] = max(0, balance - count * amount)
    return {**plan, 'status': 'ready', 'dates': dates, 'count': count, 'amount': amount}


def linked_promotion_schedule(account, plans, today):
    amounts = {}
    card_dues = []
    covered = 0
    for promo, plan in plans:
        if promo.expires_on < today:
            continue
        covered += promo.remaining_balance or 0
        if promo.definition_id:
            if due := plan.get('next_card_due'):
                card_dues.append((due, promo.definition_id))
            remaining = promo.remaining_balance or 0
            for due in plan.get('dates', ()):
                installment = (due, promo.definition_id)
                amount = plan['amount']
                if promo.kind == PromotionKind.EQUAL_PAY:
                    amount = min(amount, remaining)
                    remaining -= amount
                    if amount == 0:
                        continue
                amounts[installment] = amounts.get(installment, 0) + amount

    outside = max(0, account.balance_cents - covered) if account.balance_cents is not None else None
    # Regular balances can be due before the first promotional installment.
    next_installment = min(card_dues) if outside and card_dues else min(amounts, default=None)
    if next_installment is None:
        return amounts, None

    installment_amount = amounts.get(next_installment, 0)
    amounts[next_installment] = installment_amount + (outside or 0)
    return amounts, {
        'due_on': next_installment[0], 'total': amounts[next_installment],
        'installment': installment_amount, 'outside': outside,
    }


def account_promotion_amounts(account, promotions, today):
    """Single source of truth for dated payoff targets and schedule previews."""
    plans = [(promo, promotion_payoff(promo, today) if promo.definition_id else {}) for promo in promotions]
    amounts, _ = linked_promotion_schedule(account, plans, today)
    return amounts


def recurring_promotion_preview(rule, today):
    if not rule or rule.account.kind != AccountKind.CREDIT or not rule.active or not rule.account.active:
        return []
    promotions = list(Promotion.objects.filter(account=rule.account, expires_on__gte=today))
    if not any(promo.definition_id == rule.definition_id for promo in promotions):
        return []
    amounts = account_promotion_amounts(rule.account, promotions, today)
    return [{'due_on': due, 'amount': amount}
            for (due, definition_id), amount in sorted(amounts.items())
            if definition_id == rule.definition_id]


def promotional_interest_targets(items, today):
    candidates = {(item.account_id, item.definition_id, item.due_on): item.pk for item in items
                  if (item.definition_id and item.occurrence_on is None and item.due_on and item.due_on >= today
                      and not (item.retired or item.not_applicable or item.legacy_complete))}
    if not candidates:
        return {}
    promos_by_account = {}
    promos = Promotion.objects.filter(account_id__in={key[0] for key in candidates}, account__kind=AccountKind.CREDIT,
                                      expires_on__gte=today).select_related('account')
    for promo in promos:
        promos_by_account.setdefault(promo.account_id, []).append(promo)

    targets = {}
    for account_id, promotions in promos_by_account.items():
        amounts = account_promotion_amounts(promotions[0].account, promotions, today)
        for (due, definition_id), amount in amounts.items():
            item_id = candidates.get((account_id, definition_id, due))
            if item_id is not None:
                targets[item_id] = amount
    return targets


@dataclass(frozen=True)
class Position:
    label: str
    tone: str
    posted: int
    target: int | None
    remaining: int | None
    closed: bool
    overdue: bool = False
    target_source: str = ''

    @property
    def uses_interest_target(self):
        return self.target_source in ('interest', 'promotion', 'recorded_promotion', 'statement')

    @property
    def estimated(self):
        return self.target_source in ('estimate', 'automatic_estimate', 'promotion', 'recorded_promotion')

    @property
    def automatic_estimate(self):
        return self.target_source == 'automatic_estimate'


def position(item, today, promotional_targets=None):
    allocations = list(item.allocations.all())
    posted = sum(a.amount_cents for a in allocations if a.payment.state == PaymentState.POSTED)
    if promotional_targets is None:
        promotional_targets = promotional_interest_targets([item], today)
    target = item.confirmed_cents if item.confirmed_cents is not None else item.expected_cents
    source = ('confirmed' if item.confirmed_cents is not None else
              'automatic_estimate' if item.expected_history_count is not None else 'estimate')
    statement = getattr(item, 'card_statement', None)
    if statement and statement.is_bank_reported and item.confirmed_cents is None:
        # A credit card's statement balance is not its current balance or its
        # contractual minimum. When a promotion exists, don't demand the entire
        # promotional principal; retain a scheduled target (below) or minimum.
        has_promotion = Promotion.objects.filter(account_id=item.account_id, expires_on__gte=item.due_on or today).filter(
            Q(starts_on__isnull=True) | Q(starts_on__lte=item.due_on or today)).exists()
        if statement.balance_cents is not None and not has_promotion:
            target, source = max(0, statement.balance_cents), 'bank_statement'
        elif statement.minimum_cents is not None:
            target, source = statement.minimum_cents, 'bank_minimum'
    if statement and statement.interest_saving_cents is not None:
        target, source = statement.interest_saving_cents, 'statement'
    if item.interest_target_cents is not None:
        target, source = item.interest_target_cents, 'interest'
    if item.pk in promotional_targets:
        target, source = promotional_targets[item.pk], 'promotion'
    else:
        recorded = [a for a in allocations if a.promotion_target_cents is not None
                    and a.payment.state in (PaymentState.SCHEDULED, PaymentState.PROCESSING, PaymentState.POSTED)]
        if recorded:
            latest = max(recorded, key=lambda a: (a.payment.recorded_at, a.pk))
            target, source = latest.promotion_target_cents, 'recorded_promotion'
    if (statement and statement.is_bank_reported and statement.minimum_cents is not None
            and source in ('bank_statement', 'bank_minimum', 'promotion', 'recorded_promotion')
            and (target is None or target < statement.minimum_cents)):
        # Minimum is part of the target, not an additional charge.
        target = statement.minimum_cents
    balance = max(0, target - posted) if target is not None else None
    overdue = item.due_on is not None and item.due_on < today
    if item.not_applicable:
        return Position('Not applicable', 'neutral', posted, target, None, True, target_source=source)
    if item.legacy_complete:
        return Position('Paid · amount unknown' if not posted else 'Paid', 'green', posted, target, None, True,
                        target_source=source)
    if getattr(item, 'early_payoff_on', None) and (balance != 0 or not posted):
        return Position('Paid off', 'green', posted, target, 0, True, target_source=source)
    if item.source_unverified and source in ('estimate', 'automatic_estimate', 'confirmed'):
        return Position('Imported · review', 'amber', posted, target, None, False)
    if balance == 0:
        closed = bool(posted or source not in ('estimate', 'automatic_estimate'))
        status = 'Paid' if posted else ('No payment due' if closed else 'Estimate · check amount')
        return Position(status, 'green' if closed else 'neutral', posted, target, 0, closed, target_source=source)
    states = {a.payment.state for a in allocations}
    if PaymentState.PROCESSING in states:
        label, tone = 'Processing', 'blue'
    elif PaymentState.SCHEDULED in states:
        label, tone = 'Scheduled', 'blue'
    elif posted:
        label, tone = 'Partially paid', 'amber'
    elif target is None:
        label, tone = 'Amount unknown', 'amber'
    elif overdue:
        label, tone = 'Overdue', 'red'
    elif item.due_on and item.due_on > today:
        label, tone = 'Upcoming', 'neutral'
    else:
        label, tone = 'Unpaid', 'neutral'
    return Position(label, tone, posted, target, balance, False, overdue, source)


def obligation_positions(items, today):
    items = list(items)
    targets = promotional_interest_targets(items, today)
    return [(item, position(item, today, targets)) for item in items]


def totals(rows):
    groups = {key: {'confirmed': 0, 'estimate': 0, 'unknown': 0, 'review': 0} for key in Route.values}
    for item, state in rows:
        if state.closed:
            continue
        group = groups[item.route]
        if item.source_unverified and not state.uses_interest_target:
            group['review'] += 1
        elif state.remaining is None:
            group['unknown'] += 1
        elif state.estimated:
            group['estimate'] += state.remaining
        else:
            group['confirmed'] += state.remaining
    return groups


@transaction.atomic
def record_payment(payment, allocations, today=None):
    existing = Payment.objects.filter(token=payment.token).first()
    if existing:
        return existing
    payment.full_clean()
    if sum(amount for _, amount in allocations) > payment.amount_cents:
        raise ValidationError('Allocated amounts cannot exceed the payment amount.')
    current = with_payoff_date(Obligation.objects.all()).in_bulk(obligation.pk for obligation, _ in allocations)
    targets = promotional_interest_targets(current.values(), today or timezone.localdate())
    payment.save()
    seen = set()
    for selected, amount in allocations:
        obligation = current.get(selected.pk)
        if obligation is None or obligation.pk in seen or obligation.retired or obligation.not_applicable:
            raise ValidationError('Choose a distinct, applicable obligation for each allocation.')
        if obligation.early_payoff_on:
            raise ValidationError('This obligation has an early payoff. Review it before recording a new payment.')
        seen.add(obligation.pk)
        allocation = Allocation(payment=payment, obligation=obligation, amount_cents=amount,
                                promotion_target_cents=targets.get(obligation.pk))
        allocation.full_clean()
        allocation.save()
    return payment


TRANSITIONS = {
    PaymentState.SCHEDULED: [PaymentState.PROCESSING, PaymentState.POSTED, PaymentState.CANCELED],
    PaymentState.PROCESSING: [PaymentState.POSTED, PaymentState.CANCELED],
    PaymentState.POSTED: [PaymentState.REVERSED],
}


@transaction.atomic
def advance_payment(payment_id, state, event_on=None):
    payment = Payment.objects.get(pk=payment_id)
    if state not in TRANSITIONS.get(payment.state, []):
        raise ValidationError('This payment can no longer move to that state.')
    payment.state = state
    if state == PaymentState.PROCESSING:
        payment.initiated_on = event_on
    if state == PaymentState.POSTED:
        payment.posted_on = event_on
    payment.full_clean()
    payment.save(update_fields=['state', 'initiated_on', 'posted_on'])
    if state == PaymentState.REVERSED:
        payment.early_payoffs.filter(undone_at__isnull=True).update(undone_at=timezone.now())
    if state == PaymentState.POSTED:
        allocations = list(payment.allocations.select_related('obligation'))
        targets = promotional_interest_targets((a.obligation for a in allocations), timezone.localdate())
        updated = [a for a in allocations if a.obligation_id in targets]
        for allocation in updated:
            allocation.promotion_target_cents = targets[allocation.obligation_id]
        Allocation.objects.bulk_update(updated, ['promotion_target_cents'])
    return payment


@transaction.atomic
def quick_payment(obligation_id, token, shown_cents, today=None):
    if Payment.objects.filter(token=token).exists():
        return
    today = today or timezone.localdate()
    item = active_obligations().get(pk=obligation_id)
    state = position(item, today)
    if state.closed or not state.remaining or state.remaining != shown_cents:
        raise ValidationError('The remaining amount changed. Review it before recording a payment.')
    if any(a.payment.state in (PaymentState.SCHEDULED, PaymentState.PROCESSING) for a in item.allocations.all()):
        raise ValidationError('Update the existing scheduled or processing payment from Payment history.')
    record_payment(Payment(token=token, amount_cents=state.remaining, destination=item.account,
                           funding=item.funding, state=PaymentState.POSTED, posted_on=today),
                   [(item, state.remaining)], today=today)


def dated_obligation_events(positions, enabled):
    for item, state in positions:
        if item.not_applicable:
            continue
        for kind, (field, label) in EVENT_FIELDS.items():
            on = getattr(item, field)
            if kind in enabled and on:
                open_payment = kind in PAYMENT_EVENT_FIELDS and not state.closed
                yield on, {
                    'kind': kind, 'type': label, 'item': item,
                    'remaining': state.remaining if open_payment else None,
                    'amount_unknown': open_payment and state.remaining is None,
                    'automatic_estimate': open_payment and state.automatic_estimate,
                }


def payment_event_subtotals(events):
    subtotals = {}
    for kind in PAYMENT_EVENT_FIELDS:
        matches = [event for event in events if event['kind'] == kind]
        if matches:
            known = [event['remaining'] for event in matches if event['remaining'] is not None]
            unknown = sum(event['amount_unknown'] for event in matches)
            subtotals[kind] = {'cents': sum(known) if known or not unknown else None, 'unknown': unknown}
    return subtotals


def weekly_payment_subtotals(positions):
    weeks = {}
    for on, event in dated_obligation_events(positions, PAYMENT_EVENT_FIELDS):
        monday = on - timedelta(days=on.weekday())
        weeks.setdefault(monday, []).append(event)
    for monday, events in sorted(weeks.items()):
        subtotals = payment_event_subtotals(events)
        sunday = monday + timedelta(days=min(6, (date.max - monday).days))
        yield {'start': monday, 'finish': sunday,
               'amounts': [(kind, subtotals.get(kind)) for kind in PAYMENT_EVENT_FIELDS]}


def calendar_days(first, last, positions, enabled):
    events = {}
    for on, event in dated_obligation_events(positions, enabled):
        if first <= on <= last:
            events.setdefault(on, []).append(event)
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        day_events = sorted(events.get(day, []), key=lambda event: (event['kind'], event['item'].label))
        yield {'date': day, 'events': day_events, 'subtotals': calendar_payment_subtotals(day_events)}


def calendar_payment_subtotals(events):
    return [(kind, PAYMENT_EVENT_FIELDS[kind][1], subtotal)
            for kind, subtotal in payment_event_subtotals(events).items()]


def calendar_weeks(days):
    for offset in range(0, len(days), 7):
        week = days[offset:offset + 7]
        events = [event for day in week for event in day['events']]
        yield {'days': week, 'subtotals': calendar_payment_subtotals(events)}
