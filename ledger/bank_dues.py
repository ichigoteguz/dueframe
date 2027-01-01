"""Bank-reported statement facts, separate from payoff plans and payment history."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import Account, AccountKind, BANK_STATEMENT_SOURCE, CardStatement, Obligation
from .services import cents, visible_installments


def parse_card_statements(payload, account_ids, today=None):
    """No guessing from current balance, statement age, missing dates or foreign currency."""
    today = today or timezone.localdate()
    accounts = payload.get('accounts') or []
    liabilities = payload.get('liabilities') or {}
    if not isinstance(liabilities, dict):
        raise ValidationError('Plaid returned an unsupported statement response.')
    cards = liabilities.get('credit') or []
    if not isinstance(accounts, list) or not isinstance(cards, list):
        raise ValidationError('Plaid returned an unsupported statement response.')
    usd = {row['account_id'] for row in accounts if isinstance(row, dict)
           and isinstance(row.get('account_id'), str)
           and isinstance(row.get('balances'), dict) and row['balances'].get('iso_currency_code') == 'USD'}
    result = {}
    ambiguous = set()
    for card in cards:
        if not isinstance(card, dict):
            continue
        key = card.get('account_id')
        if not isinstance(key, str) or key not in account_ids or key not in usd:
            continue
        try:
            closed = date.fromisoformat(card['last_statement_issue_date'])
            due = date.fromisoformat(card['next_payment_due_date'])
            # Only a current, issued statement with a plausible due date. Never map a stale
            # statement to another billing cycle or change any contractual due date.
            if not today - timedelta(days=62) <= closed <= today <= due <= closed + timedelta(days=62):
                continue
            balance = card.get('last_statement_balance')
            minimum = card.get('minimum_payment_amount')
            if balance is not None and type(balance) not in (int, Decimal):
                continue
            if minimum is not None and type(minimum) not in (int, Decimal):
                continue
            balance, minimum = cents(balance), cents(minimum)
            if minimum is not None and minimum < 0:
                continue
            if balance is None and minimum is None:
                continue
        except (KeyError, TypeError, ValueError, ValidationError, OverflowError):
            continue
        if key in result:
            ambiguous.add(key)
        result[key] = {'closed_on': closed, 'due_on': due, 'balance_cents': balance, 'minimum_cents': minimum}
    return {key: value for key, value in result.items() if key not in ambiguous}


@transaction.atomic
def save_bank_statement(account, facts):
    """Keep manually entered/imported statements; link only an exact unique open cycle."""
    if not Account.objects.filter(pk=account.pk, active=True, deleted_at__isnull=True,
                                  kind=AccountKind.CREDIT).exists():
        return False
    statement = CardStatement.objects.filter(account=account, closed_on=facts['closed_on']).first()
    if statement and statement.source != BANK_STATEMENT_SOURCE:
        return False
    if statement and statement.due_on != facts['due_on']:
        return False
    if not statement:
        statement = CardStatement(account=account, source=BANK_STATEMENT_SOURCE, **facts)
        changed = True
    else:
        changed = False
        # Partial provider responses never erase earlier valid facts.
        for field in ('balance_cents', 'minimum_cents'):
            value = facts[field]
            if value is not None and getattr(statement, field) != value:
                setattr(statement, field, value)
                changed = True
    if not statement.obligation_id:
        candidates = list(visible_installments(Obligation.objects.filter(
            account=account, due_on=facts['due_on'], occurrence_on__isnull=True,
            retired=False, not_applicable=False, legacy_complete=False, card_statement__isnull=True,
            source_unverified=False,
        ))[:2])
        # An exact date alone cannot tell us which of two same-day obligations is a card bill.
        if len(candidates) == 1:
            statement.obligation = candidates[0]
            changed = True
    if changed:
        statement.full_clean()
        statement.save()
    return changed
