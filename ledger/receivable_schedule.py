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


def planned_installments(principal, credit, amount, first, cadence, final_on=None):
    if cadence not in dict(CADENCES) or not first:
        raise ValidationError('Choose a repayment frequency and first payment due date.')
    if not principal or credit is None or credit < 0 or credit >= principal:
        raise ValidationError('The amount to schedule must be positive.')
    balance = principal - credit
    try:
        if final_on:
            if final_on < first:
                raise ValidationError('The final payment due date cannot be before the first payment.')
            dates = []
            for index in range(MAX_INSTALLMENTS):
                due = installment_date(first, cadence, index)
                # Include the final deadline even if it creates a short last interval.
                if due >= final_on:
                    dates.append(final_on)
                    break
                dates.append(due)
            else:
                raise ValidationError(f'This timeframe would exceed {MAX_INSTALLMENTS} installments. Shorten it or choose a less frequent schedule.')
            quotient, remainder = divmod(balance, len(dates))
            if quotient < 1:
                raise ValidationError('The scheduled balance is too small for that many positive installments.')
            return [(due, quotient + (index < remainder)) for index, due in enumerate(dates)]
        if not amount or amount <= 0:
            raise ValidationError('Enter a positive installment amount.')
        count = (balance + amount - 1) // amount
        if count > MAX_INSTALLMENTS:
            raise ValidationError(f'This schedule would exceed {MAX_INSTALLMENTS} installments. Increase the installment amount.')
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
                                debt.repayment_first_on, debt.repayment_frequency, debt.repayment_final_on)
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
                final_on=rows[-1]['due_on'], credit=credit, calculated=bool(debt.repayment_final_on),
                installment_count=len(plan), installment_low=min(a for _,a in plan),
                installment_high=max(a for _,a in plan),
                past_deadline=bool(debt.due_on and debt.due_on < rows[-1]['due_on']))
