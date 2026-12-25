from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Q

from .card_repayments import repayment_pair
from .models import (INFLOW_KINDS, SPENDING_KINDS, Account, AccountKind, ArchivedTransactionKind, ClassificationRule,
                     DebtKind, IncomeReceipt, Payment, TransactionEntry, TransactionKind)
from .services import month_of, shift_month


def matching_rule(account, description, *, choosing_type=False):
    description = description.casefold()
    rules = ClassificationRule.objects.filter(Q(account=account) | Q(account__isnull=True), active=True,
                                              import_source_kind='')
    if choosing_type:
        hidden_kinds = ArchivedTransactionKind.objects.values('kind')
        rules = rules.exclude(Q(custom_type__archived=True) | Q(custom_type__isnull=True, kind__in=hidden_kinds))
        rules = rules.select_related('custom_type')
    return next((rule for rule in rules if rule.contains.casefold() in description), None)


@dataclass(frozen=True)
class TransactionSource:
    record: Payment | IncomeReceipt
    account: Account
    posted_on: date
    cents: int
    description: str
    kind: str

    @property
    def type(self):
        return 'payment' if isinstance(self.record, Payment) else 'receipt'

    @property
    def match_key(self):
        return self.account.pk, self.cents, self.kind in INFLOW_KINDS

    @property
    def fixed_kind(self):
        return self.kind in (TransactionKind.CARD_PAYMENT, TransactionKind.TRANSFER, TransactionKind.DEBT_PAYMENT)


def payment_kind(destination):
    return {
        AccountKind.CREDIT: TransactionKind.CARD_PAYMENT,
        AccountKind.CHECKING: TransactionKind.TRANSFER,
        AccountKind.SAVINGS: TransactionKind.TRANSFER,
        AccountKind.LOAN: TransactionKind.DEBT_PAYMENT,
        AccountKind.BNPL: TransactionKind.DEBT_PAYMENT,
    }.get(destination.kind, TransactionKind.EXPENSE)


def payment_source(payment):
    return TransactionSource(payment, payment.funding, payment.posted_on, payment.amount_cents, str(payment.destination),
                             payment_kind(payment.destination))


def receipt_source(receipt):
    return TransactionSource(receipt, receipt.account, receipt.received_on, receipt.net_cents,
                             receipt.schedule.name, TransactionKind.OTHER_INCOME)


def transaction_match_key(entry):
    return entry.account_id, entry.amount_cents, entry.kind in INFLOW_KINDS


def reconciliation_days(entry):
    rule = matching_rule(entry.account, entry.description)
    return rule.reconciliation_days if rule else 0


def matches_transaction_source(entry, source):
    if entry.has_loan_link or entry.is_outgoing_loan:
        return False
    if source.kind == TransactionKind.CARD_PAYMENT:
        funding = TransactionEntry(account=source.account, counterparty_id=source.record.destination_id,
                                   kind=source.kind, posted_on=source.posted_on, amount_cents=source.cents)
        if repayment_pair(funding, entry):
            return True
        if entry.counterparty_id and entry.counterparty_id != source.record.destination_id:
            return False
    return (transaction_match_key(entry) == source.match_key
            and abs((source.posted_on - entry.posted_on).days) <= reconciliation_days(entry))


def monthly_history(entries, first, last):
    totals = {}
    categories = defaultdict(int)
    month = first
    while month <= last:
        totals[month] = dict.fromkeys(['spending', 'earned', 'other_income', 'loan_returns', 'regular_support',
                                      'assistance', 'card_payments', 'review'], 0)
        month = shift_month(month, 1)
    for entry in entries:
        month = month_of(entry.posted_on)
        summary = totals[month]
        if not entry.reconciliation_current:
            summary['review'] += 1
            continue
        if entry.kind in SPENDING_KINDS:
            spending = -entry.signed_cents
            summary['spending'] += spending
            if month == last:
                categories[entry.category_id] += spending
        field = {
            TransactionKind.EARNED: 'earned',
            TransactionKind.OTHER_INCOME: 'other_income',
            TransactionKind.LOAN_RETURN: 'loan_returns',
            TransactionKind.SUPPORT: 'regular_support',
            TransactionKind.ASSISTANCE: 'assistance',
            TransactionKind.CARD_PAYMENT: 'card_payments',
        }.get(entry.kind)
        if field:
            summary[field] += entry.amount_cents
    return totals, categories


def simulate_debt(debt, payment):
    if debt.kind == DebtKind.PRECOMPUTED:
        if debt.remaining_installments and debt.payment_cents is not None:
            return {'status': 'scheduled', 'total': debt.remaining_installments * debt.payment_cents,
                    'count': debt.remaining_installments}
        return {'status': 'needs_terms'}

    balance = debt.account.balance_cents
    apr = debt.apr if debt.apr is not None else debt.account.standard_apr
    if balance is None:
        return {'status': 'needs_balance'}
    if balance <= 0:
        return {'status': 'paid'}
    if apr is None or payment is None:
        return {'status': 'needs_inputs'}

    monthly_rate = Decimal(apr) / 1200
    total_interest = 0
    total_paid = 0
    rows = []
    for number in range(1, 601):
        interest = int((balance * monthly_rate).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        if payment <= interest:
            return {'status': 'insufficient', 'interest': interest}
        paid = min(payment, balance + interest)
        balance += interest - paid
        total_interest += interest
        total_paid += paid
        if number <= 12:
            rows.append((number, paid, interest, balance))
        if not balance:
            return {'status': 'ready', 'months': number, 'interest': total_interest, 'total': total_paid, 'rows': rows}
    return {'status': 'long', 'rows': rows}
