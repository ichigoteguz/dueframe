from datetime import timedelta

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone

from .forms import currency
from .models import (Account, AccountKind, Allocation, Payment, PaymentState, TransactionEntry, TransactionPaymentLink)
from .planning import payment_kind, reconciliation_days
from .services import dollars, obligation_positions, planning_obligations, record_payment


PENDING = (PaymentState.SCHEDULED, PaymentState.PROCESSING)
PAYMENT_KINDS = frozenset(payment_kind(Account(kind=kind)) for kind in AccountKind.values)


def linkable_transactions():
    return TransactionEntry.objects.filter(payment__isnull=True, receipt__isnull=True, linked_payments__isnull=True,
                                           kind__in=PAYMENT_KINDS, originated_receivable__isnull=True,
                                           receivable_repayment__isnull=True).exclude(kind='expense', custom_type__name__iexact='outgoing loan')


def destination_matches(entry, destination):
    return (destination.pk != entry.account_id and entry.counterparty_id in (None, destination.pk)
            and payment_kind(destination) == entry.kind)


class DestinationForm(forms.Form):
    destination = forms.ModelChoiceField(label='Destination account', queryset=Account.objects.none())

    def __init__(self, entry, *args, **kwargs):
        super().__init__(*args, **kwargs)
        accounts = Account.objects.available(entry.counterparty_id)
        self.fields['destination'].queryset = accounts.filter(pk__in=[account.pk for account in accounts
                                                                     if destination_matches(entry, account)])


def open_allocations(destination):
    items = planning_obligations().filter(account=destination, not_applicable=False)
    return [(item, state, any(a.payment.state in PENDING for a in item.allocations.all()))
            for item, state in obligation_positions(items, timezone.localdate()) if not state.closed]


def recorded_payments(entry, destination):
    margin = timedelta(days=reconciliation_days(entry))
    return Payment.objects.filter(
        funding_id=entry.account_id, destination=destination, state=PaymentState.POSTED,
        posted_on__range=(entry.posted_on - margin, entry.posted_on + margin), amount_cents__lte=entry.amount_cents,
        transaction_entry__isnull=True, obligation_transaction_link__isnull=True, allocations__isnull=False,
    ).distinct().order_by('-posted_on', '-pk').prefetch_related(
        Prefetch('allocations', queryset=Allocation.objects.select_related('obligation')),
    )


class AllocateObligationsForm(forms.Form):
    def __init__(self, entry, destination, data=None):
        super().__init__(data)
        self.entry = entry
        self.options = open_allocations(destination)
        self.eligible = {}
        for item, state, pending in self.options:
            if not pending and state.remaining:
                self.eligible[f'amount_{item.pk}'] = item
                field = currency(str(item), minimum='0.01')
                maximum = dollars(state.remaining)
                field.validators.append(MaxValueValidator(maximum))
                field.widget.attrs['max'] = str(maximum)
                self.fields[f'amount_{item.pk}'] = field

    def rows(self):
        for item, state, pending in self.options:
            field = f'amount_{item.pk}'
            yield item, state, pending, self[field] if field in self.fields else None

    def clean(self):
        data = super().clean()
        if any(name.startswith('amount_') and value and name not in self.eligible for name, value in self.data.items()):
            raise ValidationError('An obligation is no longer available. Review remaining balances and existing payments.')
        self.allocations = [(item, int(data[name] * 100)) for name, item in self.eligible.items() if data.get(name)]
        if self.errors:
            return data
        if not self.allocations:
            raise ValidationError('Enter an allocation for at least one obligation.')
        if sum(amount for _, amount in self.allocations) > self.entry.amount_cents:
            raise ValidationError('Allocated amounts cannot exceed the transaction total.')
        return data


class RecordedPaymentsForm(forms.Form):
    payments = forms.ModelMultipleChoiceField(queryset=Payment.objects.none(), widget=forms.CheckboxSelectMultiple)

    def __init__(self, entry, destination, data=None):
        super().__init__(data)
        self.entry = entry
        self.fields['payments'].queryset = recorded_payments(entry, destination)

    def rows(self):
        selected = set(self.data.getlist('payments')) if self.is_bound else set()
        return [(payment, str(payment.pk) in selected) for payment in self.fields['payments'].queryset]

    def clean_payments(self):
        payments = list(self.cleaned_data['payments'])
        if len(payments) < 2 or len({a.obligation_id for p in payments for a in p.allocations.all()}) < 2:
            raise ValidationError('Select at least two posted payments covering at least two obligations.')
        if sum(payment.amount_cents for payment in payments) != self.entry.amount_cents:
            raise ValidationError('Recorded payments must add up to the transaction total.')
        return payments


@transaction.atomic
def save_obligation_links(entry, destination, form):
    # The caller validates inside an immediate database transaction, including any existing links and balances.
    if entry.has_loan_link or entry.is_outgoing_loan:
        raise ValidationError('A personal loan transaction cannot also be an obligation payment.')
    if isinstance(form, AllocateObligationsForm):
        payment = record_payment(Payment(funding=entry.account, destination=destination,
                                         amount_cents=entry.amount_cents, state=PaymentState.POSTED,
                                         posted_on=entry.posted_on), form.allocations)
        payments = [payment]
    else:
        payments = form.cleaned_data['payments']
    if entry.counterparty_id is None:
        entry.counterparty = destination
        entry.save(update_fields=['counterparty'])
    TransactionPaymentLink.objects.bulk_create([
        TransactionPaymentLink(transaction=entry, payment=payment, posted_on=payment.posted_on,
                               amount_cents=payment.amount_cents) for payment in payments
    ])
