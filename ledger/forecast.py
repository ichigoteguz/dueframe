from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import groupby

from django.db.models import Q
from django.urls import reverse

from .models import (CASH_ACCOUNT_KINDS, Account, AccountKind, Frequency, IncomeReceipt, IncomeSchedule, Payment,
                     PaymentState, Route, SavingsTransferRule, percentage_cents)
from .services import month_of, obligation_positions, planning_obligations, rule_dates, shift_month


@dataclass(frozen=True)
class CashFlow:
    on: date
    label: str
    cents: int | None
    href: str
    income: bool = False
    estimated: bool = False
    transfer: bool = False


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


def upcoming_income(start, end):
    received = set(IncomeReceipt.objects.filter(expected_on__range=(start, end)).values_list('schedule_id', 'expected_on'))
    schedules = IncomeSchedule.objects.filter(active=True, account__active=True, account__kind__in=CASH_ACCOUNT_KINDS,
                                               first_on__lte=end).select_related('account')
    return sorted(((schedule, on) for schedule in schedules for on in income_dates(schedule, start, end)
                   if (schedule.pk, on) not in received), key=lambda pair: pair[1])


def active_savings_transfers():
    return SavingsTransferRule.objects.filter(active=True, source__active=True, source__kind=AccountKind.CHECKING,
                                             destination__active=True, destination__kind=AccountKind.SAVINGS)


def opening_cash_balances(accounts, today):
    snapshots = {account.pk: account.balance_as_of for account in accounts
                 if account.balance_cents is not None and account.balance_as_of and account.balance_as_of <= today}
    opening = {account.pk: account.balance_cents for account in accounts if account.pk in snapshots}
    if snapshots:
        oldest = min(snapshots.values())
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
        for payment in Payment.objects.filter(funding_id__in=snapshots, state=PaymentState.POSTED,
                                              posted_on__gt=oldest, posted_on__lte=today):
            if payment.posted_on > snapshots[payment.funding_id]:
                opening[payment.funding_id] -= payment.amount_cents
    return opening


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


def checking_deposit_forecast(today, end):
    deposits = upcoming_income(today, end)
    if not deposits:
        return []
    checking = list(Account.objects.filter(active=True, kind=AccountKind.CHECKING))
    opening = opening_cash_balances(checking, today)
    if not opening or len(opening) != len(checking):
        return [(schedule, on, None) for schedule, on in deposits]

    balance = sum(opening.values())
    transfers = expected_savings_transfers(deposits, end)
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


def cash_forecast(today, end):
    accounts = list(Account.objects.filter(active=True, kind__in=CASH_ACCOUNT_KINDS))
    opening = opening_cash_balances(accounts, today)
    flows = {account.pk: [] for account in accounts}
    issues = defaultdict(list)
    deposits = upcoming_income(today, end)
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
        on = max(today, payment.scheduled_on if payment.state == PaymentState.SCHEDULED else payment.initiated_on)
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
        on = item.autopay_on or item.preferred_on or item.due_on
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
            flows[item.funding_id].append(CashFlow(max(today, on), item.label, amount, href, estimated=state.estimated))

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
