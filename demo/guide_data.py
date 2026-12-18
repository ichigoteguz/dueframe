"""Fictional records for setup guide screenshots, extending the Pages demo."""

from datetime import date, datetime, time, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.urls import reverse
from openpyxl import Workbook

from demo.build import SAMPLE_DATE, seed
from ledger.models import (
    Account, AccountKind, AgentGrant, BalanceSnapshot, CardStatement, ClassificationRule,
    DebtKind, DebtPlan, DepositSavingsTransfer, ImportBinding, IncomeReceipt, IncomeSchedule,
    Obligation, PayoffQuote, Promotion, SavingsTransferRule, StatementImport, TransactionEntry,
    TransactionKind, UtilityCategory,
)
from ledger.statement_imports import digest_values, stage_records
from ledger.workbook import commit_workbook, stage_workbook


def _workbook():
    # Use the actual importer to provide all four legacy review queues.
    book = Workbook()
    sheet = book.active
    sheet.title = 'Bills'
    sheet.append(['', 'Utilities'])
    sheet.append(['', 'Oak Street Gas', 'Willow Cable'])
    for day in range(1, 32):
        sheet.append([day, 'Due' if day == 18 else None, 'Autopay' if day == 20 else None])
    sheet.append([SAMPLE_DATE.year])
    sheet.append(['April', 'Paid', 45])
    sheet.append(['May', 62.50, None])
    data = BytesIO()
    book.save(data)
    digest, (title, columns) = stage_workbook(data.getvalue())
    commit_workbook(digest, title, columns, {})
    return digest


def seed_guide():
    """After migrate, populate an empty review DB and return paths to specific examples.

    Use a new TemporaryDirectory(prefix='dueframe-guide-') as DUEFRAME_DATA_DIR
    and keep django.utils.timezone.localdate pinned to SAMPLE_DATE when rendering.
    """
    database = Path(connection.settings_dict['NAME']).resolve()
    if (not settings.DEBUG or not settings.REVIEW_MODE or database.parent != settings.DATA_DIR
            or not database.parent.name.startswith('dueframe-guide-')):
        raise RuntimeError('Guide screenshots require a dedicated dueframe-guide- temporary review database.')

    sample_time = datetime.combine(SAMPLE_DATE, time(14, 30), timezone.utc)
    with transaction.atomic(), patch('django.utils.timezone.now', return_value=sample_time):
        ledger_models = apps.get_app_config('ledger').get_models()
        if get_user_model().objects.exists() or any(model.objects.exists() for model in ledger_models):
            raise RuntimeError('Refusing to use an existing ledger for guide screenshots.')
        seed()
        return _add_examples()


def _add_examples():
    month = SAMPLE_DATE.replace(day=1)
    Obligation.objects.filter(billing_month__lt=month, allocations__isnull=True).update(legacy_complete=True)
    bills = Obligation.objects.filter(billing_month=month)
    checking = Account.objects.get(name='Everyday checking')
    fiber = bills.get(label='Northline Fiber')
    Account.objects.filter(pk=fiber.account_id).update(
        kind=AccountKind.UTILITY, utility_category=UtilityCategory.INTERNET, default_funding=checking,
    )
    card_bill = bills.get(label='Harbor Rewards')
    card = card_bill.account
    card.credit_limit_cents = 400000
    loan = Account.objects.get(name='Avenue Auto')
    savings = Account(name='Rainy day savings', kind=AccountKind.SAVINGS)
    for account, balance in ((card, 84890), (loan, 618120), (savings, 125000)):
        account.balance_cents, account.balance_as_of = balance, SAMPLE_DATE
        account.save()
        BalanceSnapshot.objects.create(account=account, balance_cents=balance, as_of=SAMPLE_DATE)

    # Four $200 installments plus $48.90 outside the promotion match the demo's scheduled payment.
    promotion = Promotion.objects.create(
        account=card, definition=card_bill.definition, name='Sample furniture purchase', balance_cents=80000,
        starts_on=month, balance_as_of=SAMPLE_DATE, expires_on=date(2026, 9, 30),
    )
    statement = CardStatement.objects.create(
        account=card, obligation=card_bill, closed_on=date(2026, 5, 20), due_on=card_bill.due_on,
        balance_cents=84890, minimum_cents=2500, interest_saving_cents=24890,
    )
    debt = DebtPlan.objects.create(account=loan, kind=DebtKind.AMORTIZING, apr='5.50', payment_cents=31875)
    PayoffQuote.objects.create(debt=debt, issued_on=SAMPLE_DATE, valid_through=date(2026, 6, 25), amount_cents=618990)

    income = IncomeSchedule.objects.get(account=checking)
    income.first_on = date(2026, 6, 5)
    income.participates_in_savings_transfers = True
    income.save()
    transfer = SavingsTransferRule.objects.create(source=checking, destination=savings, percent=10, starts_on=month)
    payday = date(2026, 6, 12)
    receipt = IncomeReceipt.objects.create(schedule=income, account=checking, received_on=payday,
                                           expected_on=payday, net_cents=income.net_cents)
    DepositSavingsTransfer.objects.create(receipt=receipt, destination=savings, percent=transfer.percent)
    TransactionEntry.objects.create(account=checking, posted_on=payday, description=income.name,
                                    kind=TransactionKind.EARNED, amount_cents=income.net_cents)
    market = TransactionEntry.objects.get(description='Sample Market', posted_on__gte=month)
    rule = ClassificationRule.objects.create(contains=market.description, kind=market.kind, category=market.category)
    rows = [
        dict(page=2, posted_on=market.posted_on.isoformat(), description=market.description,
             kind=market.kind, amount_cents=market.amount_cents),
        dict(page=2, posted_on='2026-06-11', description='Corner Bakery', kind=TransactionKind.EXPENSE, amount_cents=915),
    ]
    batch = stage_records(card, StatementImport.Origin.PDF, 'Sample card statement', digest_values(rows), rows)
    agent = AgentGrant.objects.create(name='Sample spending review', datasets=['transactions'])
    agent.accounts.add(checking)

    digest = _workbook()
    binding = ImportBinding.objects.get(source_key='Bills:B')
    amount = Obligation.objects.get(definition=binding.definition, source_unverified=True)
    return {
        'account_edit': reverse('account_edit', args=[checking.pk]),
        'account_delete': reverse('account_delete', args=[checking.pk]),
        'card_edit': reverse('account_edit', args=[card.pk]),
        'definition_edit': reverse('definition_edit', args=[fiber.definition_id]),
        'obligation_edit': reverse('obligation_edit', args=[fiber.pk]),
        'payment_new': reverse('payment_new', query={'obligation': fiber.pk}),
        'statements': reverse('statements', args=[card.pk]),
        'statement_edit': reverse('statement_edit', args=[card.pk, statement.pk]),
        'promotions': reverse('promotions', args=[card.pk]),
        'promotion_edit': reverse('promotion_edit', args=[card.pk, promotion.pk]),
        'debt_detail': reverse('debt_detail', args=[debt.pk]),
        'income_edit': reverse('income_edit', args=[income.pk]),
        'savings_transfer_edit': reverse('savings_transfer_edit', args=[transfer.pk]),
        'transaction_edit': reverse('transaction_edit', args=[market.pk]),
        'transaction_delete': reverse('transaction_delete', args=[market.pk]),
        'classification_edit': reverse('classification_edit', args=['rule', rule.pk]),
        'statement_import_review': reverse('statement_import_review', args=[batch.pk]),
        'statement_import_delete': reverse('statement_import_delete', args=[batch.pk]),
        'agent_edit': reverse('agent_edit', args=[agent.pk]),
        'import_review': reverse('import_review', args=[digest]),
        'review_accounts': reverse('account_edit', args=[binding.account_id], query={'review': 'accounts'}),
        'review_schedules': reverse('definition_edit', args=[binding.definition_id], query={'review': 'schedules'}),
        'review_amounts': reverse('obligation_edit', args=[amount.pk], query={'review': 'amounts'}),
    }
