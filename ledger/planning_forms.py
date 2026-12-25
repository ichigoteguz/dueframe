from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q

from .forms import MoneyFormMixin, MonthField, currency, day_input
from .models import (CASH_ACCOUNT_KINDS, INFLOW_KINDS, Account, AccountKind, ClassificationRule, DebtPlan, MonthlyBudget,
                     PayoffQuote, Receivable, ReceivableRepayment, SpendingCategory, TransactionEntry, TransactionKind)
from .receivable_links import label as debt_label, payment_label
from .planning import matching_rule
from .services import dollars
from .transaction_types import available_types, resolve_type, type_value


def setup_type_field(form, keep='', fixed='', blank=''):
    choices = available_types(keep=keep)
    if fixed and not any(item['value'] == fixed for item in choices):
        choices.extend(item for item in available_types(keep=fixed) if item['value'] == fixed)
    field = form.fields['kind']
    field.choices = [('', blank), *((item['value'], item['label']) for item in choices if not fixed or item['kind'] == fixed)]
    field.widget.attrs.update({'data-transaction-type': True, 'data-fixed-kind': fixed})


def clean_type_field(form, data, keep):
    try:
        kind, custom = resolve_type(data['kind'], keep)
    except ValidationError as error:
        form.add_error('kind', error)
        return
    data['kind'] = kind
    form.instance.custom_type = custom


class TransactionForm(MoneyFormMixin, forms.ModelForm):
    amount = currency('Amount', minimum='0.01', required=True)
    money_fields = {'amount': 'amount_cents'}
    kind = forms.ChoiceField(label='Type', required=False)
    loan_receivable = forms.ModelChoiceField(queryset=Receivable.objects.none(), required=False,
        label='Link existing receivable',
        help_text='For outgoing loans, leave blank to automatically create a receivable; choose an existing receivable to link instead. For incoming loan repayments, pick the receivable to record a payment.')
    loan_new_record = forms.BooleanField(required=False, label='Create a new receivable',
        help_text='Only use this if the previously unlinked loan record should remain separate. Otherwise select the existing record.')
    loan_repayment = forms.ModelChoiceField(queryset=ReceivableRepayment.objects.none(), required=False,
        label='Link an already recorded repayment',
        help_text='For incoming loan repayments already recorded in Money owed to you, choose the existing payment instead of recording it again.')

    class Meta:
        model = TransactionEntry
        fields = ('posted_on', 'account', 'description', 'amount', 'kind', 'category', 'counterparty')
        widgets = {'posted_on': day_input()}
        labels = {'posted_on': 'Posted date', 'description': 'Merchant or description', 'counterparty': 'Other account'}
        help_texts = {'category': 'Optional for expenses, support, assistance, and refunds.',
                      'counterparty': 'For a transfer or repayment, choose the account on the other side.'}

    def __init__(self, *args, source=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.source = source
        if not self.instance.loan_link_detached or self.instance.has_loan_link or source:
            self.fields.pop('loan_new_record')
        if self.instance.has_loan_link or source:
            self.fields.pop('loan_receivable')
            self.fields.pop('loan_repayment')
        else:
            self.fields['loan_receivable'].queryset = Receivable.objects.all()
            self.fields['loan_receivable'].label_from_instance = debt_label
            self.fields['loan_repayment'].queryset = ReceivableRepayment.objects.filter(
                voided=False, source_transaction__isnull=True).select_related('receivable')
            self.fields['loan_repayment'].label_from_instance = payment_label
        self.original_type = type_value(self.instance) if self.instance.pk else ''
        self.linked_obligations = bool(self.instance.obligation_links)
        self.fixed_kind = source.kind if source and source.fixed_kind else self.instance.kind if self.linked_obligations else ''
        fixed = self.fixed_kind
        self.initial['kind'] = self.original_type if not fixed or fixed == self.instance.kind else fixed
        setup_type_field(self, self.original_type, fixed, 'Use a matching rule' if not fixed else 'Use the linked payment type')
        if fixed and self.is_bound and self.data.get('kind') not in dict(self.fields['kind'].choices):
            self.data = self.data.copy()
            self.data['kind'] = self.initial['kind'] or fixed
        account_id = source.account.pk if source else self.instance.account_id
        self.fields['account'].queryset = Account.objects.available(account_id, self.instance.counterparty_id)
        self.fields['counterparty'].queryset = Account.objects.available(account_id, self.instance.counterparty_id)
        self.fields['kind'].help_text = ('Use the linked payment type or choose one of its subtypes.' if fixed else
                                         'Choose a type to override a rule. Expense is the default when available.')
        if self.linked_obligations:
            for name in ('account', 'counterparty', 'posted_on', 'amount'):
                self.fields[name].disabled = True
        if source:
            self.initial.update(account=account_id, posted_on=source.posted_on, amount=dollars(source.cents))
            for name in ('account', 'posted_on', 'amount'):
                self.fields[name].disabled = True
            if not self.instance.pk:
                self.initial['description'] = source.description
            if source.fixed_kind:
                self.initial.update(category=None, counterparty=source.record.destination_id)
                self.fields['counterparty'].queryset = Account.objects.available(source.record.destination_id)
                for name in ('category', 'counterparty'):
                    self.fields[name].disabled = True

    def clean(self):
        data = super().clean()
        account, description = data.get('account'), data.get('description')
        fixed = self.fixed_kind
        if self.has_error('kind'):
            return data
        if not data.get('kind') and not fixed:
            rule = matching_rule(account, description, choosing_type=True) if account and description else None
            default = self.source.kind if self.source else TransactionKind.EXPENSE
            if rule and (not self.source or ((rule.kind in INFLOW_KINDS) == (default in INFLOW_KINDS))):
                data['kind'] = type_value(rule)
                data['category'] = data.get('category') or rule.category
            else:
                data['kind'] = default
        elif not data.get('kind'):
            data['kind'] = fixed
        keep = fixed if fixed and data['kind'] == fixed else self.original_type
        clean_type_field(self, data, keep)
        if data.get('kind') and self.source and ((data['kind'] in INFLOW_KINDS) != (self.source.kind in INFLOW_KINDS)):
            self.add_error('kind', 'Choose a transaction type with the same direction as the linked record.')
        counterparty = data.get('counterparty')
        if (data.get('kind') == TransactionKind.LOAN_GIVEN or
                (data.get('kind') == TransactionKind.EXPENSE and self.instance.custom_type_id
                 and self.instance.custom_type.name.strip().casefold() == 'outgoing loan')):
            if self.source or counterparty:
                self.add_error(None, 'An outgoing personal loan cannot be linked to a separate payment or account.')
        if (not self.source and data.get('kind') == TransactionKind.CARD_PAYMENT and account and counterparty
                and account.kind == AccountKind.CREDIT and counterparty.kind in CASH_ACCOUNT_KINDS):
            data['account'], data['counterparty'] = counterparty, account
        return data


class SpendingCategoryForm(forms.ModelForm):
    class Meta:
        model = SpendingCategory
        fields = ('name',)


class ClassificationRuleForm(forms.ModelForm):
    kind = forms.ChoiceField(label='Transaction type')

    class Meta:
        model = ClassificationRule
        fields = ('contains', 'account', 'import_source_kind', 'kind', 'category', 'priority', 'reconciliation_days', 'active')
        labels = {'contains': 'Description to match', 'import_source_kind': 'Exact import match by source type',
                  'kind': 'Transaction type', 'reconciliation_days': 'Reconciliation date tolerance'}
        help_texts = {'priority': 'Lower numbers apply first.', 'account': 'Leave blank to match any account.',
                      'contains': 'Match part of the description, or the whole description for an exact import rule.',
                      'import_source_kind': 'Choose the type supplied by the source for an exact rule limited to imports.',
                      'reconciliation_days': 'Allow this many days of difference when matching a posted record. Default is 0.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['account'].queryset = Account.objects.available(self.instance.account_id)
        self.original_type = type_value(self.instance) if self.instance.pk else ''
        self.initial['kind'] = type_value(self.instance)
        setup_type_field(self, self.original_type)

    def clean(self):
        data = super().clean()
        if data.get('kind'):
            clean_type_field(self, data, self.original_type)
        return data


class MonthlyBudgetForm(MoneyFormMixin, forms.ModelForm):
    amount = currency('Monthly budget', required=True)
    month = MonthField(label='Month')
    money_fields = {'amount': 'limit_cents'}

    class Meta:
        model = MonthlyBudget
        fields = ('month', 'category', 'amount')


class DebtPlanForm(MoneyFormMixin, forms.ModelForm):
    payment = currency('Monthly payment', minimum='0.01')
    money_fields = {'payment': 'payment_cents'}

    class Meta:
        model = DebtPlan
        fields = ('account', 'kind', 'apr', 'payment', 'remaining_installments')
        labels = {'kind': 'Debt type', 'apr': 'Annual interest rate (%)'}
        help_texts = {
            'apr': 'Used for revolving and conventional debt. Blank uses the account’s standard APR.',
            'remaining_installments': 'For a precomputed loan, enter the installments left on your lender’s schedule.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['account'].queryset = Account.objects.filter(
            Q(kind__in=(AccountKind.CREDIT, AccountKind.LOAN, AccountKind.BNPL), deleted_at__isnull=True,
              debt_plan__isnull=True) | Q(pk=self.instance.account_id),
        )
        self.fields['account'].disabled = bool(self.instance.pk)


class PayoffQuoteForm(MoneyFormMixin, forms.ModelForm):
    amount = currency('Quoted payoff amount', required=True)
    money_fields = {'amount': 'amount_cents'}

    class Meta:
        model = PayoffQuote
        fields = ('issued_on', 'valid_through', 'amount', 'source')
        widgets = {'issued_on': day_input(), 'valid_through': day_input()}
        labels = {'issued_on': 'Issue date', 'valid_through': 'Valid through', 'source': 'Source or reference'}


class DebtScenarioForm(forms.Form):
    payment = currency('Try a monthly payment', minimum='0.01')
