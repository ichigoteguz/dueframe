"""Attach principal and repayments to real transactions without recording duplicate cash flows."""
from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Receivable, ReceivableRepayment, TransactionEntry, TransactionKind
from .services import dollars


def label(debt):
    return f'{debt.debtor} — ${dollars(debt.principal_cents):,.2f} (opened {debt.opened_on})'


def payment_label(repayment):
    return f'{repayment.receivable.debtor} — ${dollars(repayment.amount_cents):,.2f} on {repayment.received_on}'


@transaction.atomic
def record_loan_transaction(entry, *, debt=None, repayment=None, create_new=False):
    """Run after a deliberate transaction save/classification, never during migration or restore."""
    # Fresh instance rechecks reverse one-to-one links rather than trusting a cached form.
    entry = TransactionEntry.objects.select_for_update().select_related('custom_type').get(pk=entry.pk)
    if entry.has_loan_link:
        if debt or repayment:
            raise ValidationError('This transaction is already linked. Unlink it before choosing another record.')
        return entry.loan_receivable or entry.loan_repayment
    if not entry.is_outgoing_loan and entry.kind != TransactionKind.LOAN_RETURN:
        if debt or repayment:
            raise ValidationError('Select Outgoing loan or Incoming loan repayment to link a receivable.')
        return None
    if entry.kind == TransactionKind.LOAN_RETURN and not debt and not repayment:
        return None
    if entry.payment_id or entry.receipt_id or entry.counterparty_id or entry.obligation_links:
        raise ValidationError('A personal loan cannot also be linked to another account, payment, income receipt, or obligation.')
    if create_new and (not entry.is_outgoing_loan or debt or repayment):
        raise ValidationError('Choose either a new outgoing loan receivable or an existing loan record.')
    if entry.is_outgoing_loan:
        if repayment:
            raise ValidationError('An outgoing loan cannot link to an incoming repayment.')
        if debt:
            debt = Receivable.objects.select_for_update().get(pk=debt.pk)
            if debt.source_transaction_id:
                raise ValidationError('The selected receivable already has an outgoing transaction.')
        elif entry.loan_link_detached and not create_new:
            return None
        else:
            debt = Receivable(debtor=entry.description[:120] or 'Unknown borrower',
                              description=entry.description, principal_cents=entry.amount_cents,
                              opened_on=entry.posted_on, debtor_needs_review=True)
        debt.source_transaction = entry
        debt.full_clean()
        debt.save()
        if entry.loan_link_detached:
            TransactionEntry.objects.filter(pk=entry.pk).update(loan_link_detached=False)
        return debt
    if repayment:
        repayment = ReceivableRepayment.objects.select_for_update().select_related('receivable').get(pk=repayment.pk)
        if repayment.source_transaction_id or repayment.voided:
            raise ValidationError('Choose an active, unlinked recorded repayment.')
        if debt and repayment.receivable_id != debt.pk:
            raise ValidationError('The recorded repayment belongs to a different receivable.')
        debt = repayment.receivable
    else:
        debt = Receivable.objects.select_for_update().get(pk=debt.pk)
        if debt.repayments.filter(received_on=entry.posted_on, amount_cents=entry.amount_cents, voided=False).exists():
            raise ValidationError('A repayment with the same date and amount already exists. Choose that recorded repayment to avoid double counting.')
        repayment = ReceivableRepayment(receivable=debt, received_on=entry.posted_on, amount_cents=entry.amount_cents)
    repayment.source_transaction = entry
    repayment.full_clean()
    repayment.save()
    if entry.loan_link_detached:
        TransactionEntry.objects.filter(pk=entry.pk).update(loan_link_detached=False)
    return repayment
