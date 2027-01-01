from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from itertools import groupby

from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone

from .models import (CASH_ACCOUNT_KINDS, Account, AccountKind, Frequency, IncomeReceipt, IncomeSchedule, Payment,
                     PaymentState, Route, SavingsTransferRule, TransactionEntry, TransactionKind, percentage_cents)
from .services import month_of, obligation_positions, planning_obligations, rule_dates, shift_month


DEPOSIT_DATE_TOLERANCE = timedelta(days=3)
DEPOSIT_AMOUNT_TOLERANCE = Fraction(1, 10)


@dataclass(frozen=True)
class CashFlow:
    on: date
    label: str
    cents: int | None
    href: str
    income: bool = False
    estimated: bool = False
    transfer: bool = False
    automatic_estimate: bool = False
    payoff_estimate: bool = False


def income_dates(schedule, start, end):
    start = max(start, schedule.first_on)
    end = min(end, schedule.ends_on or end)
    if start > end:
        return
    if schedule.frequency == IncomeSchedule.ONCE:
        if start == schedule.first_on:
            yield start
        return
    if schedule.frequency == Frequency.MONTHLY:
        month = month_of(start)
        rules = {'due': {'day': schedule.first_on.day, 'offset': 0}}
        while month <= end:
            on = rule_dates(month, rules)['due_on']
            if start <= on <= end:
                yield on
            month = shift_month(month, 1)
        return
    interval = 7 if schedule.frequency == Frequency.WEEKLY else 14
    on = start + timedelta(days=(-(start - schedule.first_on).days) % interval)
    while on <= end:
        yield on
        on += timedelta(days=interval)


def posted_income_matches(schedules, received, start, today):
    by_account = defaultdict(list)
    for schedule in schedules:
        if schedule.net_cents:
            by_account[schedule.account_id].append(schedule)
    if not by_account:
        return {}

    recorded = IncomeReceipt.objects.filter(account_id=OuterRef('account_id'), received_on=OuterRef('posted_on'),
                                            net_cents=OuterRef('amount_cents'))
    entries = TransactionEntry.objects.filter(
        account_id__in=by_account, posted_on__range=(start, today), receipt__isnull=True, payment__isnull=True,
        kind__in=(TransactionKind.EARNED, TransactionKind.OTHER_INCOME),
    ).exclude(Exists(recorded)).order_by('pk')
    matches = {}
    for entry in entries:
        candidates = []
        for schedule in by_account[entry.account_id]:
            amount_difference = Fraction(abs(entry.amount_cents - schedule.net_cents), schedule.net_cents)
            if amount_difference <= DEPOSIT_AMOUNT_TOLERANCE:
                for on in income_dates(schedule, entry.posted_on - DEPOSIT_DATE_TOLERANCE,
                                       entry.posted_on + DEPOSIT_DATE_TOLERANCE):
                    score = (amount_difference, abs((entry.posted_on - on).days))
                    candidates.append((score, (schedule.pk, on)))
        if not candidates:
            continue
        candidates.sort(key=lambda candidate: candidate[0])
        score, occurrence = candidates[0]
        # A posted deposit can only clear its best occurrence. An explicit receipt takes priority.
        if occurrence in received or (len(candidates) > 1 and candidates[1][0] == score):
            continue
        if occurrence not in matches or score < matches[occurrence][0]:
            matches[occurrence] = (score, entry)
    return {occurrence: entry for occurrence, (_, entry) in matches.items()}


def income_projection_inputs(start, end, today, opening_since=None):
    # Include competing postings on either side of the earliest occurrence that could affect the balance.
    scan_from = min(start, opening_since or start) - 2 * DEPOSIT_DATE_TOLERANCE
    earliest = scan_from - DEPOSIT_DATE_TOLERANCE
    latest = max(end, today + DEPOSIT_DATE_TOLERANCE)
    schedules = IncomeSchedule.objects.filter(active=True, account__active=True, account__kind__in=CASH_ACCOUNT_KINDS,
                                               first_on__lte=latest).filter(
        Q(ends_on__isnull=True) | Q(ends_on__gte=earliest),
    ).select_related('account')
    received = set(IncomeReceipt.objects.filter(expected_on__range=(earliest, latest))
                   .values_list('schedule_id', 'expected_on'))
    posted = posted_income_matches(schedules, received, scan_from, today)
    return schedules, received, posted


def income_projection(start, end, today, *, opening_since=None):
    schedules, received, posted = income_projection_inputs(start, end, today, opening_since)
    deposits = sorted(((schedule, on) for schedule in schedules for on in income_dates(schedule, start, end)
                       if (schedule.pk, on) not in received and (schedule.pk, on) not in posted),
                      key=lambda pair: pair[1])
    return deposits, posted.values()


def next_expected_deposit(schedule, today):
    if not schedule.active or not schedule.account.active or schedule.account.kind not in CASH_ACCOUNT_KINDS:
        return None
    _, _, posted = income_projection_inputs(today, today, today)
    recorded = set(schedule.receipts.filter(expected_on__gte=today).values_list('expected_on', flat=True))
    return next((on for on in income_dates(schedule, today, date(2200, 12, 31))
                 if on not in recorded and (schedule.pk, on) not in posted), None)


def upcoming_income(start, end):
    return income_projection(start, end, timezone.localdate())[0]


def active_savings_transfers():
    return SavingsTransferRule.objects.filter(active=True, source__active=True, source__kind=AccountKind.CHECKING,
                                             destination__active=True, destination__kind=AccountKind.SAVINGS)


def cash_projection_inputs(accounts, today, end):
    snapshots = {account.pk: account.balance_as_of for account in accounts
                 if account.balance_cents is not None and account.balance_as_of and account.balance_as_of <= today}
    opening = {account.pk: account.balance_cents for account in accounts if account.pk in snapshots}
    oldest = min(snapshots.values(), default=today)
    deposits, posted = income_projection(today, end, today, opening_since=oldest)
    if snapshots:
        receipts = IncomeReceipt.objects.filter(received_on__gt=oldest, received_on__lte=today).filter(
            Q(account_id__in=snapshots) | Q(savings_transfer__destination_id__in=snapshots),
        ).select_related('savings_transfer')
        for receipt in receipts:
            transfer = getattr(receipt, 'savings_transfer', None)
            if receipt.account_id in snapshots and receipt.received_on > snapshots[receipt.account_id]:
                opening[receipt.account_id] += receipt.net_cents
                if transfer:
                    opening[receipt.account_id] -= transfer.amount_cents
            if (transfer and transfer.destination_id in snapshots
                    and receipt.received_on > snapshots[transfer.destination_id]):
                opening[transfer.destination_id] += transfer.amount_cents
        for deposit in posted:
            if deposit.account_id in snapshots and deposit.posted_on > snapshots[deposit.account_id]:
                opening[deposit.account_id] += deposit.amount_cents
        for payment in Payment.objects.filter(funding_id__in=snapshots, state=PaymentState.POSTED,
                                              posted_on__gt=oldest, posted_on__lte=today):
            if payment.posted_on > snapshots[payment.funding_id]:
                opening[payment.funding_id] -= payment.amount_cents
    return opening, deposits


def expected_savings_transfers(deposits, end):
    rules = {rule.source_id: rule for rule in active_savings_transfers().filter(starts_on__lte=end)
             .select_related('source', 'destination')}
    transfers = {}
    for schedule, on in deposits:
        rule = rules.get(schedule.account_id)
        if schedule.participates_in_savings_transfers and rule and on >= rule.starts_on:
            amount = percentage_cents(schedule.net_cents, rule.percent)
            if amount != 0:
                transfers[schedule.pk, on] = (rule, amount)
    return transfers


def checking_deposit_forecast(deposits, balance, transfers):
    rows = []
    for _, same_day in groupby(deposits, key=lambda deposit: deposit[1]):
        savings_cents = 0
        for schedule, on in same_day:
            if balance is not None and schedule.account.kind == AccountKind.CHECKING:
                if schedule.net_cents is None:
                    balance = None
                else:
                    balance += schedule.net_cents
                    if transfer := transfers.get((schedule.pk, on)):
                        savings_cents += transfer[1]
            rows.append((schedule, on, balance))
        # The forecast applies automatic savings transfers after that day's deposits.
        if balance is not None:
            balance -= savings_cents
    return rows


def pending_payment_date(payment):
    if payment.state == PaymentState.SCHEDULED:
        return payment.scheduled_on
    if payment.state == PaymentState.PROCESSING:
        return payment.initiated_on
    return None


def obligation_payment_date(item):
    return item.autopay_on or item.preferred_on or item.due_on


def monthly_cash_payment_dates(monthly, today):
    payments = defaultdict(int)
    for item, state in monthly:
        if state.closed or not state.remaining or item.route not in (Route.CASH, Route.SETTLEMENT):
            continue
        remaining = state.remaining
        pending = []
        for allocation in item.allocations.all():
            if on := pending_payment_date(allocation.payment):
                pending.append((on, allocation.amount_cents))
        for on, cents in sorted(pending):
            applied = min(cents, remaining)
            if not applied:
                break
            payments[max(today, on)] += applied
            remaining -= applied
        if remaining:
            on = obligation_payment_date(item)
            if on is None:
                return None
            payments[max(today, on)] += remaining
    return payments


def savings_needed_for_payments(payments, balance, deposits, transfers):
    if payments is None:
        return None
    if not payments:
        return 0
    if balance is None:
        return None

    checking_income = defaultdict(int)
    last_payment = max(payments)
    for schedule, on in deposits:
        if on >= last_payment:
            break
        if schedule.account.kind != AccountKind.CHECKING:
            continue
        if schedule.net_cents is None:
            return None
        checking_income[on] += schedule.net_cents
        if transfer := transfers.get((schedule.pk, on)):
            checking_income[on] -= transfer[1]

    savings_needed = 0
    for on in sorted(payments.keys() | checking_income.keys()):
        # Bills use the checking funds available before that day's deposits.
        amount = payments.get(on, 0)
        shortfall = max(0, amount - max(0, balance))
        savings_needed += shortfall
        balance += shortfall - amount + checking_income.get(on, 0)
    return savings_needed


def overview_checking_projection(today, end, monthly):
    payments = monthly_cash_payment_dates(monthly, today)
    forecast_end = max(end, max(payments or (), default=today))
    checking = list(Account.objects.filter(active=True, kind=AccountKind.CHECKING))
    opening, deposits = cash_projection_inputs(checking, today, forecast_end)
    balance = sum(opening.values()) if checking and len(opening) == len(checking) else None
    transfers = expected_savings_transfers(deposits, forecast_end)
    savings_needed = savings_needed_for_payments(payments, balance, deposits, transfers)
    expected_deposits = checking_deposit_forecast(((schedule, on) for schedule, on in deposits if on <= end),
                                                  balance, transfers)
    return expected_deposits, savings_needed


def cash_forecast(today, end):
    accounts = list(Account.objects.filter(active=True, kind__in=CASH_ACCOUNT_KINDS))
    opening, deposits = cash_projection_inputs(accounts, today, end)
    flows = {account.pk: [] for account in accounts}
    issues = defaultdict(list)
    for schedule, on in deposits:
        href = reverse('income_receive', args=[schedule.pk, on.isoformat()])
        flows[schedule.account_id].append(CashFlow(on, schedule.name, schedule.net_cents, href, income=True,
                                                   estimated=True))
    for (_, on), (rule, amount) in expected_savings_transfers(deposits, end).items():
        link = reverse('savings_transfer_edit', args=[rule.pk])
        debit = -amount if amount is not None else None
        flows[rule.source_id].append(CashFlow(on, f'To {rule.destination}', debit, link, transfer=True))
        flows[rule.destination_id].append(CashFlow(on, f'From {rule.source}', amount, link, transfer=True))

    # Count each actual payment once, then forecast only any uncovered obligation amount.
    pending_by_obligation = defaultdict(int)
    pending = (Payment.objects.filter(Q(state=PaymentState.SCHEDULED, scheduled_on__lte=end)
                                      | Q(state=PaymentState.PROCESSING, initiated_on__lte=end))
               .select_related('funding', 'destination').prefetch_related('allocations'))
    for payment in pending:
        for allocation in payment.allocations.all():
            pending_by_obligation[allocation.obligation_id] += allocation.amount_cents
        on = max(today, pending_payment_date(payment))
        href = reverse('payments', query={'state': payment.state})
        if payment.funding_id in flows:
            flows[payment.funding_id].append(CashFlow(on, str(payment.destination), -payment.amount_cents, href))
        elif payment.funding is None or payment.funding.kind != AccountKind.CREDIT:
            issues[None].append((str(payment.destination), 'Payment needs an active cash funding account', href))

    planned = planning_obligations().filter(not_applicable=False).exclude(route=Route.CARD).filter(
        Q(due_on__lte=end) | Q(preferred_on__lte=end) | Q(autopay_on__lte=end)
        | Q(billing_month__range=(month_of(today), month_of(end))),
    )
    for item, state in obligation_positions(planned, today):
        if state.closed:
            continue
        on = obligation_payment_date(item)
        if on and on > end:
            continue
        remaining = None if state.remaining is None else max(0, state.remaining - pending_by_obligation[item.pk])
        if remaining == 0:
            continue
        href = reverse('obligation_edit', args=[item.pk])
        if item.route == Route.UNKNOWN or item.funding_id not in flows:
            issues[None].append((item.label, 'Choose a cash payment route and active funding account', href))
        elif on is None:
            issues[item.funding_id].append((item.label, 'Payment date unknown', href))
        else:
            amount = -remaining if remaining is not None else None
            flows[item.funding_id].append(CashFlow(max(today, on), item.label, amount, href, estimated=state.estimated,
                                                   automatic_estimate=state.automatic_estimate,
                                                   payoff_estimate=state.target_source in ("promotion", "recorded_promotion")))

    reports = [account_projection(account, opening.get(account.pk), flows[account.pk], issues[account.pk], today)
               for account in accounts]
    return reports, issues[None]


def account_projection(account, opening, flows, issues, today):
    # Place bills first so a before-payday gap stays visible, then transfer once deposits are available.
    ordered = sorted(flows, key=lambda flow: (flow.on, flow.transfer, flow.income, flow.label.casefold()))
    balance = opening
    first_shortfall = (today, balance) if balance is not None and balance < 0 else None
    rows = []
    for flow in ordered:
        before = balance
        if balance is not None and flow.cents is not None:
            balance += flow.cents
            if balance < 0 and first_shortfall is None:
                first_shortfall = (flow.on, balance)
        rows.append((flow, before, balance))
    return {
        'account': account, 'opening': opening, 'closing': balance, 'rows': rows, 'shortfall': first_shortfall,
        'stale': opening is not None and (today - account.balance_as_of).days > 7,
        'income': sum(flow.cents or 0 for flow in ordered if flow.income),
        'expenses': -sum(flow.cents or 0 for flow in ordered if not (flow.income or flow.transfer)),
        'unknown': sum(flow.cents is None for flow in ordered), 'issues': issues,
    }
