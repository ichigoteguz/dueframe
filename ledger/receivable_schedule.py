"""Expected personal-loan installments; actual repayments are never generated here."""
from calendar import monthrange
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

CADENCES = (
    ('weekly', 'Weekly'),
    ('biweekly', 'Every two weeks'),
    ('monthly', 'Monthly'),
    ('quarterly', 'Quarterly'),
)
MAX_INSTALLMENTS = 600


def installment_date(first, cadence, index):
    if cadence in ('weekly', 'biweekly'):
        return first + timedelta(days=index * (7 if cadence == 'weekly' else 14))
    months = first.year * 12 + first.month - 1 + index * (1 if cadence == 'monthly' else 3)
    year, month = divmod(months, 12)
    month += 1
    return date(year, month, min(first.day, monthrange(year, month)[1]))


def planned_installments(principal, credit, amount, first, cadence):
    if cadence not in dict(CADENCES) or not first or not amount or amount <= 0:
        raise ValidationError('Choose a repayment frequency, first due date, and positive installment amount.')
    if not principal or credit is None or credit < 0 or credit >= principal:
        raise ValidationError('The amount to schedule must be positive.')
    balance = principal - credit
    count = (balance + amount - 1) // amount
    if count > MAX_INSTALLMENTS:
        raise ValidationError(f'This schedule would exceed {MAX_INSTALLMENTS} installments. Increase the installment amount.')
    try:
        return [(installment_date(first, cadence, index), min(amount, balance - index * amount))
                for index in range(count)]
    except (OverflowError, ValueError) as error:
        raise ValidationError('The planned repayment dates exceed the supported calendar.') from error


def schedule_projection(debt, today=None, paid=None):
    if not debt.repayment_frequency:
        return None
    today = today or timezone.localdate()
    paid = debt.repaid_cents if paid is None else paid
    credit = debt.repayment_credit_cents
    available = max(0, paid - credit)
    shortfall = max(0, credit - paid)
    plan = planned_installments(debt.principal_cents, credit, debt.repayment_installment_cents,
                                debt.repayment_first_on, debt.repayment_frequency)
    rows = []
    overdue = 0
    for due, expected in plan:
        applied = min(available, expected)
        available -= applied
        remaining = expected - applied
        if remaining and due < today:
            status = 'Overdue'
            overdue += remaining
        elif not remaining:
            status = 'Paid'
        elif due == today:
            status = 'Due today'
        elif applied:
            status = 'Partially paid'
        else:
            status = 'Upcoming'
        rows.append(dict(due_on=due, expected=expected, applied=applied, remaining=remaining, status=status))
    return dict(rows=rows, next_installment=next((r for r in rows if r['remaining']), None),
                overdue_cents=overdue, credit_shortfall=shortfall, planned_total=debt.principal_cents-credit,
                final_on=rows[-1]['due_on'], credit=credit,
                past_deadline=bool(debt.due_on and debt.due_on < rows[-1]['due_on']))
