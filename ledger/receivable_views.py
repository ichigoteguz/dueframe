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
    first_on = forms.DateField(widget=day_input(), required=False, label='First payment due date')
    method = forms.ChoiceField(choices=[('fixed', 'Set installment amount'), ('timeframe', 'Calculate from final due date')],
                               label='Installment calculation', required=False)
    installment = currency('Fixed installment amount (USD)', minimum='0.01')
    final_on = forms.DateField(widget=day_input(), required=False, label='Final payment due date',
                               help_text='For automatic calculation. All recurring payment dates through this date are included. A shorter final interval ends on this date.')
    basis = forms.ChoiceField(choices=[('original', 'Plan the original principal'),
                                      ('remaining', 'Plan only the outstanding balance')],
                              label='Schedule basis', required=False,
                              help_text='Existing actual repayments are retained. Calculated installments divide the chosen balance exactly; fixed installments have a smaller final payment if needed.')

    def __init__(self, *args, debt, **kwargs):
        self.debt = debt
        # Ignore the inactive calculation input, even when a browser submits both.
        if args and args[0] is not None:
            data = args[0].copy()
            if not data.get('frequency'):
                for key in ('first_on', 'installment', 'final_on'):
                    data[key] = ''
            elif data.get('method') == 'timeframe':
                data['installment'] = ''
            else:
                data['final_on'] = ''
            args = (data, *args[1:])
        super().__init__(*args, **kwargs)
        if debt.repayment_frequency:
            self.fields['basis'].choices = [('keep', 'Keep the existing schedule basis'), *self.fields['basis'].choices]
        self.initial.update(frequency=debt.repayment_frequency,
                            first_on=debt.repayment_first_on or max(timezone.localdate(), debt.opened_on),
                            installment=dollars(debt.repayment_installment_cents),
                            final_on=debt.repayment_final_on or debt.due_on,
                            method='timeframe' if debt.repayment_final_on or (not debt.repayment_frequency and debt.due_on) else 'fixed',
                            basis='keep' if debt.repayment_frequency else 'remaining' if debt.repaid_cents else 'original')

    def clean(self):
        data = super().clean()
        cadence = data.get('frequency')
        if not cadence:
            data.update(first_on=None, final_on=None, installment_cents=None, credit=0, plan=[])
            return data
        if not data.get('first_on'):
            self.add_error('first_on', 'Choose the first installment due date.')
        elif data['first_on'] < self.debt.opened_on:
            self.add_error('first_on', 'Choose a date on or after the receivable opening date.')
        method = data.get('method') or 'fixed'
        if method == 'timeframe':
            if not data.get('final_on'):
                self.add_error('final_on', 'Choose the final payment due date.')
            elif data.get('first_on') and data['final_on'] < data['first_on']:
                self.add_error('final_on', 'Choose a final due date on or after the first payment.')
        elif data.get('installment') is None:
            self.add_error('installment', 'Enter an installment amount.')
        basis = data.get('basis')
        if not basis:
            self.add_error('basis', 'Choose how to handle existing repayments.')
        if self.errors:
            return data
        data['credit'] = (self.debt.repayment_credit_cents if basis == 'keep' else
                          self.debt.repaid_cents if basis == 'remaining' else 0)
        data['installment_cents'] = int(data['installment'] * 100) if method == 'fixed' else None
        data['final_on'] = data['final_on'] if method == 'timeframe' else None
        data['plan'] = planned_installments(self.debt.principal_cents, data['credit'], data['installment_cents'],
                                            data['first_on'], cadence, data['final_on'])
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
                                                              'plan': debt.repayment_plan,
                                                              'back_href': return_location(request, reverse('receivables'))})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_receivable_schedule(request, pk):
    debt = get_object_or_404(Receivable.objects.select_for_update(), pk=pk)
    form = ReceivableScheduleForm(request.POST if request.method == 'POST' else None, debt=debt)
    preview = None
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        plan = data['plan']
        if request.POST.get('preview') == '1':
            if plan:
                preview = dict(count=len(plan), total=sum(a for _,a in plan), first=plan[0][0], final=plan[-1][0],
                               low=min(a for _,a in plan), high=max(a for _,a in plan), calculated=bool(data['final_on']))
        else:
            debt.repayment_frequency = data['frequency']
            debt.repayment_first_on = data['first_on']
            debt.repayment_final_on = data['final_on']
            debt.repayment_installment_cents = data['installment_cents']
            debt.repayment_credit_cents = data['credit']
            try:
                debt.full_clean()
            except ValidationError as error:
                form.add_error(None, ValidationError(error.messages))
            else:
                debt.save(update_fields=['repayment_frequency', 'repayment_first_on', 'repayment_final_on',
                                         'repayment_installment_cents', 'repayment_credit_cents'])
                messages.success(request, 'Repayment schedule saved.' if debt.repayment_frequency else 'Repayment schedule removed. Actual repayments were retained.')
                return redirect(return_location(request, reverse('receivable_detail', args=[debt.pk])))
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Repayment schedule', 'back_href': return_location(request, reverse('receivable_detail', args=[debt.pk])),
        'schedule_calculator': True, 'schedule_preview': preview,
        'instruction': 'Set a fixed installment or calculate from a start and final due date. Actual payments count toward installments oldest first. Choose No schedule to remove the plan without changing any actual repayments.',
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
        return redirect(return_location(request, reverse('receivable_detail', args=[debt.pk])))
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Edit receivable' if pk else 'Add receivable',
        'back_href': return_location(request, reverse('receivable_detail', args=[pk]) if pk else reverse('receivables')),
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
        return redirect(return_location(request, reverse('receivable_detail', args=[debt.pk])))
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Edit repayment' if pk else 'Record repayment',
        'back_href': return_location(request, reverse('receivable_detail', args=[debt.pk])),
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
