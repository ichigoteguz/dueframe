from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_safe

from .forms import MoneyFormMixin, currency, day_input
from .models import Receivable, ReceivableRepayment, TransactionEntry
from .navigation import return_location
from .receivable_schedule import CADENCES, planned_installments
from .services import dollars
from django.views.decorators.http import require_POST


class ReceivableForm(MoneyFormMixin, forms.ModelForm):
    principal = currency('Original amount owed (USD)', minimum='0.01', required=True)
    money_fields = {'principal': 'principal_cents'}

    class Meta:
        model = Receivable
        fields = ('debtor', 'description', 'principal', 'opened_on', 'due_on', 'notes')
        widgets = {'opened_on': day_input(), 'due_on': day_input()}


class ReceivableScheduleForm(forms.Form):
    frequency = forms.ChoiceField(choices=[('', 'No schedule'), *CADENCES], required=False,
                                  label='Repayment frequency')
    first_on = forms.DateField(widget=day_input(), required=False, label='First installment due')
    installment = currency('Expected installment (USD)', minimum='0.01')
    basis = forms.ChoiceField(choices=[('original', 'Plan the original principal'),
                                      ('remaining', 'Plan only the outstanding balance')],
                              label='Schedule basis', required=False,
                              help_text='Existing actual repayments are retained. A smaller final installment is calculated automatically.')

    def __init__(self, *args, debt, **kwargs):
        self.debt = debt
        super().__init__(*args, **kwargs)
        if debt.repayment_frequency:
            self.fields['basis'].choices = [('keep', 'Keep the existing schedule basis'), *self.fields['basis'].choices]
        self.initial.update(frequency=debt.repayment_frequency,
                            first_on=debt.repayment_first_on or max(timezone.localdate(), debt.opened_on),
                            installment=dollars(debt.repayment_installment_cents),
                            basis='keep' if debt.repayment_frequency else 'remaining' if debt.repaid_cents else 'original')

    def clean(self):
        data = super().clean()
        cadence = data.get('frequency')
        if not cadence:
            data.update(first_on=None, installment_cents=None, credit=0)
            return data
        if not data.get('first_on'):
            self.add_error('first_on', 'Choose the first installment due date.')
        elif data['first_on'] < self.debt.opened_on:
            self.add_error('first_on', 'Choose a date on or after the receivable opening date.')
        if data.get('installment') is None:
            self.add_error('installment', 'Enter an installment amount.')
        basis = data.get('basis')
        if not basis:
            self.add_error('basis', 'Choose how to handle existing repayments.')
        if self.errors:
            return data
        data['credit'] = (self.debt.repayment_credit_cents if basis == 'keep' else
                          self.debt.repaid_cents if basis == 'remaining' else 0)
        data['installment_cents'] = int(data['installment'] * 100)
        planned_installments(self.debt.principal_cents, data['credit'], data['installment_cents'],
                             data['first_on'], cadence)
        return data


class RepaymentForm(MoneyFormMixin, forms.ModelForm):
    amount = currency('Amount received (USD)', minimum='0.01', required=True)
    money_fields = {'amount': 'amount_cents'}

    class Meta:
        model = ReceivableRepayment
        fields = ('amount', 'received_on', 'notes', 'voided')
        widgets = {'received_on': day_input()}
        help_texts = {'voided': 'Exclude a mistaken entry from the balance without deleting its history.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.fields.pop('voided')


@login_required
@require_safe
def receivables(request):
    debts = list(Receivable.objects.all())
    return render(request, 'ledger/receivables.html', {
        'debts': debts, 'outstanding': sum(debt.outstanding_cents for debt in debts),
        'repaid': sum(debt.repaid_cents for debt in debts),
    })


@login_required
@require_safe
def receivable_detail(request, pk):
    debt = get_object_or_404(Receivable, pk=pk)
    return render(request, 'ledger/receivable_detail.html', {'debt': debt, 'repayments': debt.repayments.all(),
                                                              'plan': debt.repayment_plan})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_receivable_schedule(request, pk):
    debt = get_object_or_404(Receivable.objects.select_for_update(), pk=pk)
    form = ReceivableScheduleForm(request.POST if request.method == 'POST' else None, debt=debt)
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        debt.repayment_frequency = data['frequency']
        debt.repayment_first_on = data['first_on']
        debt.repayment_installment_cents = data['installment_cents']
        debt.repayment_credit_cents = data['credit']
        try:
            debt.full_clean()
        except ValidationError as error:
            form.add_error(None, ValidationError(error.messages))
        else:
            debt.save(update_fields=['repayment_frequency', 'repayment_first_on',
                                     'repayment_installment_cents', 'repayment_credit_cents'])
            messages.success(request, 'Repayment schedule saved.' if debt.repayment_frequency else 'Repayment schedule removed. Actual repayments were retained.')
            return redirect('receivable_detail', pk=debt.pk)
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Repayment schedule', 'back_href': reverse('receivable_detail', args=[debt.pk]),
        'instruction': 'Plan expected repayments for this receivable. Actual payments count toward installments oldest first. Choose No schedule to remove the plan without changing any actual repayments.',
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_receivable(request, pk=None):
    debt = get_object_or_404(Receivable, pk=pk) if pk else Receivable()
    form = ReceivableForm(request.POST if request.method == 'POST' else None, instance=debt)
    if request.method == 'POST' and form.is_valid():
        saved = form.save(commit=False)
        saved.debtor_needs_review = False
        saved.save()
        messages.success(request, 'Receivable saved.')
        return redirect('receivable_detail', pk=debt.pk)
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Edit receivable' if pk else 'Add receivable',
        'back_href': reverse('receivable_detail', args=[pk]) if pk else reverse('receivables'),
        'instruction': 'Track money owed to you. This does not change bank balances, transactions, income, obligations or forecasts.',
    })


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_repayment(request, debt_pk, pk=None):
    debt = get_object_or_404(Receivable, pk=debt_pk)
    payment = get_object_or_404(debt.repayments, pk=pk) if pk else ReceivableRepayment(receivable=debt)
    form = RepaymentForm(request.POST if request.method == 'POST' else None, instance=payment)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Repayment saved.')
        return redirect('receivable_detail', pk=debt.pk)
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Edit repayment' if pk else 'Record repayment',
        'back_href': reverse('receivable_detail', args=[debt.pk]),
        'instruction': 'Record money actually received. Repayments do not create transactions or deposit records.',
    })


@login_required
@require_POST
@transaction.atomic
def unlink_loan_transaction(request, pk):
    entry = get_object_or_404(TransactionEntry, pk=pk)
    record = entry.loan_receivable or entry.loan_repayment
    if record:
        record.source_transaction = None
        record.save(update_fields=['source_transaction'])
        entry.loan_link_detached = True
        entry.save(update_fields=['loan_link_detached'])
        messages.success(request, 'Transaction unlinked. The receivable or repayment history was retained; correct it separately if needed.')
    return redirect(return_location(request, reverse('transaction_edit', args=[pk])))
