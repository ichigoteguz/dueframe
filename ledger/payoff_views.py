import uuid

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from .forms import currency, day_input
from .models import PAYOFF_ACCOUNT_KINDS, Account, Allocation, Definition, EarlyPayoff, Payment, PaymentState
from .navigation import return_location
from .services import active_obligations, active_payoffs, dollars, month_of, record_payment


def scheduled_payoff_rule(definition):
    return definition.rules.filter(effective_month__lte=month_of(timezone.localdate())).select_related('account').first()


class EarlyPayoffForm(forms.Form):
    token = forms.UUIDField(widget=forms.HiddenInput)
    payment = forms.ModelChoiceField(label='Use a posted payment', queryset=Payment.objects.none(), required=False)
    amount = currency('Actual amount paid', minimum='0.01')
    posted_on = forms.DateField(label='Posting date', widget=day_input(), required=False)
    funding = forms.ModelChoiceField(label='Funding account', queryset=Account.objects.none(), required=False)
    scheduled = currency('Remaining scheduled total before payoff')
    settled = forms.BooleanField(label='This payment settled the obligation in full')

    def __init__(self, target, scope, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.target = target
        if 'definition' in scope:
            same_scope = Q(obligation__definition=scope['definition'], obligation__account_id=target.account_id)
        else:
            same_scope = Q(obligation=scope['obligation'])
        # Use the full payment only if its allocations all belong to this obligation or schedule.
        outside_scope = Allocation.objects.exclude(same_scope).order_by().values('payment_id')
        self.fields['payment'].queryset = (Payment.objects.filter(destination_id=target.account_id, state=PaymentState.POSTED)
                                          .exclude(pk__in=active_payoffs().values('payment_id'))
                                          .exclude(pk__in=outside_scope))
        self.fields['payment'].label_from_instance = lambda payment: f'{payment.posted_on:%b %d, %Y} · ${dollars(payment.amount_cents):,.2f}'
        self.fields['funding'].queryset = Account.objects.available().exclude(pk=target.account_id)

    def clean(self):
        data = super().clean()
        payment, amount, on, funding = (data.get(name) for name in ('payment', 'amount', 'posted_on', 'funding'))
        if payment:
            if amount is not None or on or funding:
                raise ValidationError('Clear the new payment fields to use a posted payment.')
        elif not self.has_error('payment'):
            if amount is None:
                self.add_error('amount', 'Enter the amount actually paid.')
            if not on or on.year < 1900 or on > timezone.localdate():
                self.add_error('posted_on', 'Enter a posting date from 1900 through today.')
        return data


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def early_payoff(request, pk, recurring=False):
    if recurring:
        definition = get_object_or_404(Definition, pk=pk)
        target = scheduled_payoff_rule(definition)
        if not target:
            raise Http404
        scope = {'definition': definition}
        label = definition.name
        fallback = reverse('definition_edit', args=[pk])
    else:
        target = get_object_or_404(active_obligations(), pk=pk, not_applicable=False)
        scope = {'definition': target.definition} if target.definition_id else {'obligation': target}
        label = target.definition.name if target.definition_id else target.label
        fallback = reverse('obligation_edit', args=[pk])
    back = return_location(request, fallback)
    payoff = active_payoffs().filter(**scope, account_id=target.account_id).select_related('payment').first()
    if not payoff and target.account.kind not in PAYOFF_ACCOUNT_KINDS:
        raise Http404
    pending_scope = Q(allocations__isnull=True)
    if 'definition' in scope:
        pending_scope |= Q(allocations__obligation__definition=scope['definition'])
    else:
        pending_scope |= Q(allocations__obligation=target)
    pending = Payment.objects.filter(pending_scope, destination_id=target.account_id,
                                     state__in=[PaymentState.SCHEDULED, PaymentState.PROCESSING]).distinct()
    form = None
    if not payoff:
        form = EarlyPayoffForm(target, scope, request.POST if request.method == 'POST' else None,
                               initial={'token': uuid.uuid4()})
        if request.method == 'POST' and form.is_valid():
            try:
                payoff = save_payoff(target, scope, form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                if payoff:
                    messages.success(request, 'Early payoff recorded.')
                return redirect(return_location(request, reverse('payments')))
    return render(request, 'ledger/early_payoff.html', {'form': form, 'payoff': payoff, 'label': label,
                  'account': target.account, 'pending': pending, 'back_href': back})


@transaction.atomic
def save_payoff(target, scope, data):
    if EarlyPayoff.objects.filter(token=data['token']).exists():
        return None
    payment = data['payment']
    if not payment:
        payment = record_payment(Payment(destination=target.account, funding=data['funding'], state=PaymentState.POSTED,
                                         posted_on=data['posted_on'], amount_cents=int(data['amount'] * 100)), [])
    scheduled = data['scheduled']
    payoff = EarlyPayoff(token=data['token'], payment=payment, account_id=target.account_id, **scope,
                         scheduled_cents=int(scheduled * 100) if scheduled is not None else None)
    payoff.full_clean()
    payoff.save()
    return payoff


@login_required
@require_POST
def undo_early_payoff(request, pk):
    if EarlyPayoff.objects.filter(pk=pk, undone_at__isnull=True).update(undone_at=timezone.now()):
        messages.success(request, 'Early payoff undone. The payment remains posted.')
    return redirect(return_location(request, reverse('payments')))
