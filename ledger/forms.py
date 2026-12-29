from datetime import date
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from .models import (BALANCE_ACCOUNT_KINDS, CASH_ACCOUNT_KINDS, Account, AccountKind, Allocation, CardStatement,
                     CustomAccountKind, Definition, EVENT_FIELDS, Frequency, IncomeReceipt, IncomeSchedule, Obligation,
                     Payment, PaymentState, Promotion, PromotionKind, Rule, SavingsTransferRule)
from .services import dollars, month_of, valid_month, with_payoff_date


class MonthField(forms.Field):
    widget = forms.DateInput(format='%Y-%m', attrs={'type': 'month', 'min': '1900-01', 'max': '2200-12'})

    def to_python(self, value):
        if not value:
            return None
        if isinstance(value, date):
            value = value.strftime('%Y-%m')
        parsed = valid_month(value)
        if not parsed:
            raise ValidationError('Enter a billing month between 1900 and 2200.')
        return parsed


def currency(label, minimum=0, required=False):
    return forms.DecimalField(label=label, min_value=Decimal(minimum) if minimum is not None else None,
                              max_digits=12, decimal_places=2, required=required,
                              widget=forms.NumberInput(attrs={'inputmode': 'decimal', 'step': '.01'}))


def day_input():
    return forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})


class MoneyFormMixin:
    money_fields = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for form_name, model_name in self.money_fields.items():
            self.initial.setdefault(form_name, dollars(getattr(self.instance, model_name)))

    def clean(self):
        data = super().clean()
        for form_name, model_name in self.money_fields.items():
            value = data.get(form_name)
            setattr(self.instance, model_name, int(value * 100) if value is not None else None)
        return data


class AccountForm(MoneyFormMixin, forms.ModelForm):
    kind = forms.ChoiceField(label='Kind')
    new_kind_name = forms.CharField(label='New kind name', max_length=80, required=False)
    new_kind_base = forms.ChoiceField(label='Use fields for', choices=AccountKind.choices, initial=AccountKind.BILLER,
                                     required=False, widget=forms.Select(attrs={'data-account-kind-base': True}),
                                     help_text='Choose the account type that supplies the fields for your new kind.')
    balance = currency('Current balance', minimum=None)
    credit_limit = currency('Credit limit')
    money_fields = {'balance': 'balance_cents', 'credit_limit': 'credit_limit_cents'}
    field_kinds = {
        'new_kind_name': ('new',),
        'new_kind_base': ('new',),
        'utility_category': (AccountKind.UTILITY,),
        'balance': BALANCE_ACCOUNT_KINDS,
        'balance_as_of': BALANCE_ACCOUNT_KINDS,
        'credit_limit': (AccountKind.CREDIT,),
        'standard_apr': (AccountKind.CREDIT, AccountKind.LOAN, AccountKind.BNPL),
        'default_funding': (AccountKind.CREDIT, AccountKind.LOAN, AccountKind.BNPL, AccountKind.BILLER,
                            AccountKind.UTILITY, AccountKind.OTHER),
    }

    class Meta:
        model = Account
        fields = ('name', 'nickname', 'institution', 'kind', 'utility_category', 'active', 'balance', 'balance_as_of', 'credit_limit',
                  'standard_apr', 'default_funding')
        widgets = {'balance_as_of': day_input()}
        labels = {'standard_apr': 'Standard APR (%)', 'default_funding': 'Default funding account'}
        help_texts = {
            'nickname': 'Optional. This shorter name appears in lists.',
            'balance_as_of': 'Enter the balance and its date together, or leave both blank.',
            'default_funding': 'Which account do you usually pay this bill from?',
        }

    new_institution = forms.CharField(label='Or add an institution', max_length=120, required=False)
    field_order = ('name', 'nickname', 'institution', 'new_institution', 'kind', 'new_kind_name', 'new_kind_base',
                   'utility_category', 'active', 'balance', 'balance_as_of', 'credit_limit', 'standard_apr', 'default_funding')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.custom_kinds = {f'{custom.base_kind}:{custom.pk}': custom for custom in CustomAccountKind.objects.all()}
        self.fields['kind'].choices = [*AccountKind.choices,
                                       *((key, custom.name) for key, custom in self.custom_kinds.items()),
                                       ('new', 'Add a new kind…')]
        self.fields['default_funding'].queryset = Account.objects.available(self.instance.default_funding_id).exclude(pk=self.instance.pk)
        if self.instance.pk:
            if self.instance.custom_kind_id:
                self.initial['kind'] = f'{self.instance.kind}:{self.instance.custom_kind_id}'
        else:
            self.initial.setdefault('kind', self.instance.kind)
        selection = self['kind'].value() or ''
        base_kind = self['new_kind_base'].value() if selection == 'new' else selection.split(':', 1)[0]
        self.fields['kind'].widget.attrs['data-account-kind'] = True
        for name, allowed_kinds in self.field_kinds.items():
            field = self.fields[name]
            field.widget.attrs['data-account-kinds'] = ' '.join(allowed_kinds)
            if selection not in allowed_kinds and base_kind not in allowed_kinds:
                field.widget.attrs['data-account-hidden'] = True
                field.disabled = self.is_bound

    def clean(self):
        data = super().clean()
        if data.get('institution') and data.get('new_institution'):
            self.add_error('new_institution', 'Select an existing institution or enter a new one.')
        selection = data.get('kind')
        self.instance.custom_kind = self.custom_kinds.get(selection)
        if self.instance.custom_kind:
            data['kind'] = self.instance.custom_kind.base_kind
        if selection == 'new':
            name = data.get('new_kind_name', '')
            if not name:
                self.add_error('new_kind_name', 'Enter a name for the new kind.')
            elif any(name.casefold() == label.casefold() for _, label in self.fields['kind'].choices):
                self.add_error('new_kind_name', 'That name is already in the Kind menu.')
            if base_kind := data.get('new_kind_base'):
                data['kind'] = base_kind
            else:
                self.add_error('new_kind_base', 'Choose which fields the new kind uses.')
                data.pop('kind', None)
        return data


class PromotionForm(MoneyFormMixin, forms.ModelForm):
    balance = currency('Remaining promotional balance')
    installment = currency('Contractual installment', minimum='0.01')
    money_fields = {'balance': 'balance_cents', 'installment': 'installment_cents'}

    class Meta:
        model = Promotion
        fields = ('name', 'kind', 'definition', 'starts_on', 'expires_on', 'target_on', 'use_account_balance',
                  'balance', 'installment', 'monthly_due_day')
        labels = {'name': 'Promotion name', 'starts_on': 'Promotion start date', 'expires_on': 'Promotion expiration date',
                  'use_account_balance': 'Use current card balance', 'definition': 'Link to recurring obligation',
                  'monthly_due_day': 'Monthly due day override', 'kind': 'Agreement type', 'target_on': 'Early payoff target date'}
        widgets = {'starts_on': day_input(), 'expires_on': day_input(),
                   'target_on': day_input(), 'kind': forms.Select(attrs={'data-promotion-kind': True}),
                   'use_account_balance': forms.CheckboxInput(attrs={'data-promotion-balance-source': True}),
                   'definition': forms.Select(attrs={'data-promotion-definition': True})}
        help_texts = {
            'starts_on': 'Enter the earliest date to count toward the payoff schedule, or leave blank to use the next due date.',
            'target_on': 'Optional. Show a separate payoff goal before the issuer’s expiration date.',
            'use_account_balance': 'The target follows the saved card balance. Choose this when the full balance is covered by this promotion.',
            'definition': 'Choose a monthly obligation for this card to supply its interest-avoidance payment on eligible due dates.',
            'monthly_due_day': 'Enter a day from 1 to 31 to use that day each month, or leave blank to use the card’s recurring due dates.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        schedules = Rule.objects.filter(account_id=self.instance.account_id, frequency=Frequency.MONTHLY,
                                        dates__due__isnull=False).values('definition_id')
        self.fields['definition'].queryset = Definition.objects.filter(
            Q(pk__in=schedules) | Q(pk=self.instance.definition_id),
        )
        # Earlier form submissions predate the agreement-type field.
        if self.is_bound and 'kind' not in self.data:
            self.data = self.data.copy()
            self.data['kind'] = self.instance.kind
        equal_pay = self['kind'].value() == PromotionKind.EQUAL_PAY
        intro = self['kind'].value() == PromotionKind.ZERO_APR
        self.fields['installment'].help_text = 'Enter the recurring amount specified by your Equal Pay agreement.'
        for name, hidden in (('balance', intro and self['use_account_balance'].value()),
                             ('monthly_due_day', self['definition'].value()), ('installment', not equal_pay),
                             ('use_account_balance', not intro)):
            field = self.fields[name]
            field.widget.attrs['data-promotion-field'] = name
            if hidden:
                field.widget.attrs['data-promotion-hidden'] = True
                field.disabled = self.is_bound

    def clean(self):
        data = super().clean()
        if data.get('kind') != PromotionKind.ZERO_APR:
            data['use_account_balance'] = False
        if data.get('kind') != PromotionKind.EQUAL_PAY:
            self.instance.installment_cents = None
        if not data.get('use_account_balance') and data.get('balance') is None and not self.has_error('balance'):
            self.add_error('balance', 'Enter a promotional balance or use the current card balance.')
        if data.get('kind') == PromotionKind.EQUAL_PAY and data.get('installment') is None and not self.has_error('installment'):
            self.add_error('installment', 'Enter the issuer’s installment for Equal Pay.')
        return data


class CardStatementForm(MoneyFormMixin, forms.ModelForm):
    balance = currency('Statement balance', minimum=None)
    minimum = currency('Minimum payment')
    interest_saving = currency('Issuer Interest Saving Balance')
    money_fields = {'balance': 'balance_cents', 'minimum': 'minimum_cents', 'interest_saving': 'interest_saving_cents'}

    class Meta:
        model = CardStatement
        fields = ('closed_on', 'due_on', 'source', 'balance', 'minimum', 'interest_saving', 'obligation')
        widgets = {'closed_on': day_input(), 'due_on': day_input()}
        labels = {'closed_on': 'Statement closing date', 'due_on': 'Issuer payment due date',
                  'source': 'Source or reference', 'obligation': 'Link to monthly tracker entry'}
        help_texts = {
            'source': 'Enter a reference such as the issuer or statement month.',
            'obligation': 'Optional. Use the issuer’s Interest Saving Balance as the payment target for this entry when no manual or promotional target is set.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['obligation'].queryset = Obligation.objects.filter(account_id=self.instance.account_id).filter(
            Q(retired=False, not_applicable=False, card_statement__isnull=True) | Q(pk=self.instance.obligation_id),
        ).order_by('-billing_month', 'label')

    def clean_closed_on(self):
        closed_on = self.cleaned_data['closed_on']
        if CardStatement.objects.filter(account_id=self.instance.account_id, closed_on=closed_on).exclude(pk=self.instance.pk).exists():
            raise ValidationError('A statement already exists for this closing date.')
        return closed_on


class RuleForm(MoneyFormMixin, forms.ModelForm):
    name = forms.CharField(label='Obligation name', max_length=120)
    frequency = forms.ChoiceField(choices=Frequency.choices, required=False,
                                  widget=forms.Select(attrs={'data-recurrence-frequency': True}))
    effective_month = MonthField(label='Start or change month', required=False)
    end_month = MonthField(label='Final billing month', required=False)
    estimate_from_history = forms.BooleanField(label='Automatically estimate from payment history', required=False,
        help_text='Average of up to six recent fully paid occurrences. Uncheck to use a manual recurring amount or leave it unknown.')
    expected = currency('Manual recurring amount per occurrence')
    money_fields = {'expected': 'expected_cents'}

    class Meta:
        model = Rule
        fields = ('account', 'funding', 'frequency', 'first_due_on', 'effective_month', 'end_month', 'active',
                  'route', 'estimate_from_history', 'expected')
        labels = {'account': 'Destination account', 'funding': 'Funding account', 'route': 'Payment route',
                  'first_due_on': 'First due date'}
        widgets = {'first_due_on': day_input()}
        help_texts = {
            'account': 'The company, card or lender you pay.',
            'funding': 'The account or card the payment comes from.',
            'end_month': 'Includes this month. Leave blank for an ongoing bill.',
        }

    field_order = ('name', 'account', 'route', 'funding', 'frequency', 'first_due_on', 'estimate_from_history', 'expected', 'effective_month',
                   'end_month', 'active')

    def __init__(self, *args, definition=None, earliest=None, **kwargs):
        self.earliest = earliest
        super().__init__(*args, **kwargs)
        self.fields['expected'].help_text = 'Leave blank if unknown. Ignored when automatic estimates are enabled.'
        self.fields['account'].queryset = Account.objects.available(self.instance.account_id)
        self.fields['funding'].queryset = Account.objects.available(self.instance.funding_id)
        for key, (_, label) in EVENT_FIELDS.items():
            self.fields[f'{key}_day'] = forms.IntegerField(label=f'{label} day', min_value=1, max_value=31,
                                                           required=False, widget=forms.NumberInput())
            self.fields[f'{key}_offset'] = forms.TypedChoiceField(
                label=f'{label} month offset', choices=[(0, 'Billing month'), (-1, 'Previous month'),
                                                       (1, 'Next month'), (-2, 'Two months before'),
                                                       (2, 'Two months after')], coerce=int, required=False,
            )
            rule = (self.instance.dates or {}).get(key, {})
            self.initial[f'{key}_day'] = rule.get('day')
            self.initial[f'{key}_offset'] = rule.get('offset', 0)

        self.initial.setdefault('frequency', self.instance.frequency)
        frequency = self['frequency'].value() or self.instance.frequency
        monthly_fields = [f'{key}_{part}' for key in EVENT_FIELDS for part in ('day', 'offset')]
        if self.earliest is None:
            monthly_fields.append('effective_month')
        scopes = [(name, (Frequency.MONTHLY,)) for name in monthly_fields]
        scopes.append(('first_due_on', (Frequency.WEEKLY, Frequency.BIWEEKLY)))
        for name, frequencies in scopes:
            field = self.fields[name]
            field.widget.attrs['data-recurrence-frequencies'] = ' '.join(frequencies)
            if frequency not in frequencies:
                field.widget.attrs['data-recurrence-hidden'] = True
                field.disabled = self.is_bound
        if not self.initial.get('effective_month'):
            self.initial['effective_month'] = month_of(timezone.localdate())
        if definition:
            self.initial['name'] = definition.name
        if earliest and (not self.initial.get('effective_month') or self.initial['effective_month'] < earliest):
            self.initial['effective_month'] = earliest

    @property
    def general_fields(self):
        return [self[name] for name in self.field_order]

    @property
    def date_pairs(self):
        return [(self[f'{key}_day'], self[f'{key}_offset']) for key in EVENT_FIELDS]

    def clean(self):
        data = super().clean()
        if data.get('estimate_from_history'):
            self.instance.expected_cents = None
            data['expected'] = None
        frequency = data['frequency'] = data.get('frequency') or self.instance.frequency
        if frequency == Frequency.MONTHLY:
            data['first_due_on'] = None
        elif not self.earliest:
            first_due = data.get('first_due_on')
            data['effective_month'] = month_of(first_due) if first_due else None
        if (frequency == Frequency.MONTHLY or self.earliest) and not data.get('effective_month') and not self.has_error('effective_month'):
            self.add_error('effective_month', 'Choose a start or change month.')
        if self.earliest and data.get('effective_month') and data['effective_month'] < self.earliest:
            self.add_error('effective_month', 'Changes to established rules start next billing month or later.')
        self.instance.dates = {}
        if frequency != Frequency.MONTHLY:
            return data
        for key in EVENT_FIELDS:
            day = data.get(f'{key}_day')
            offset = data.get(f'{key}_offset')
            if day and offset in (None, ''):
                self.add_error(f'{key}_offset', 'Choose the month for this date.')
            elif day:
                self.instance.dates[key] = {'day': day, 'offset': offset}
        return data


class ObligationForm(MoneyFormMixin, forms.ModelForm):
    billing_month = MonthField(label='Billing month')
    expected = currency('Expected amount')
    confirmed = currency('Confirmed amount')
    minimum = currency('Minimum required')
    target = currency('Interest-avoidance payment')
    money_fields = {'expected': 'expected_cents', 'confirmed': 'confirmed_cents', 'minimum': 'minimum_cents',
                    'target': 'interest_target_cents'}

    class Meta:
        model = Obligation
        fields = ('label', 'account', 'funding', 'route', 'billing_month', 'due_on', 'preferred_on', 'closes_on',
                  'generates_on', 'autopay_on', 'expected', 'confirmed', 'minimum', 'target', 'not_applicable')
        widgets = {field: day_input() for field, _ in EVENT_FIELDS.values()}
        labels = {'label': 'Obligation name', 'account': 'Destination account', 'funding': 'Funding account',
                  'due_on': 'Contractual due date', 'preferred_on': 'Preferred payment date',
                  'closes_on': 'Statement closing date', 'generates_on': 'Statement generation date',
                  'autopay_on': 'Autopay date', 'route': 'Payment route'}
        help_texts = {
            'preferred_on': 'When you plan to pay. The contractual date is still the deadline.',
            'autopay_on': 'When the biller will withdraw funds, if you’ve arranged autopay.',
        }

    def __init__(self, *args, promotional_target=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['account'].queryset = Account.objects.available(self.instance.account_id)
        self.fields['funding'].queryset = Account.objects.available(self.instance.funding_id)
        if self.instance.pk:
            self.fields['account'].disabled = True
            self.fields['billing_month'].disabled = True
            if self.instance.definition_id:
                self.fields['expected'].help_text = 'Applies only to this occurrence. Use the recurring obligation settings to change future amounts.'
            if promotional_target is not None:
                self.money_fields = {name: attr for name, attr in self.money_fields.items() if name != 'target'}
                self.initial['target'] = dollars(promotional_target)
                self.fields['target'].disabled = True
                self.fields['target'].help_text = 'Calculated from the card’s linked promotions.'
            if self.instance.legacy_complete:
                self.fields['not_applicable'].disabled = True
            if self.instance.source_unverified:
                self.fields['verify_amount'] = forms.BooleanField(label='Confirm this imported amount', required=False)

    def clean(self):
        data = super().clean()
        if 'expected' in self.changed_data:
            self.instance.expected_history_count = None
        if data.get('verify_amount') and data.get('confirmed') is None:
            self.add_error('confirmed', 'Enter the amount you verified.')
        return data


class QuickAmountForm(forms.Form):
    amount = currency('Confirmed amount')


class PaymentForm(MoneyFormMixin, forms.ModelForm):
    amount = currency('Payment amount', minimum='0.01', required=True)
    token = forms.UUIDField(widget=forms.HiddenInput)
    money_fields = {'amount': 'amount_cents'}

    class Meta:
        model = Payment
        fields = ('destination', 'funding', 'amount', 'state', 'scheduled_on', 'initiated_on', 'posted_on', 'notes')
        widgets = {'scheduled_on': day_input(), 'initiated_on': day_input(), 'posted_on': day_input(),
                   'notes': forms.Textarea(attrs={'rows': 3})}
        help_texts = {'state': 'Use Scheduled on for a planned payment, Initiated on for Processing and Posted on once it clears.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ('destination', 'funding'):
            self.fields[field].queryset = Account.objects.available(self.initial.get(field))
        self.fields['state'].choices = [(key, label) for key, label in PaymentState.choices
                                        if key not in (PaymentState.CANCELED, PaymentState.REVERSED)]


class AllocationForm(forms.Form):
    obligation = forms.ModelChoiceField(
        with_payoff_date(Obligation.objects.filter(retired=False, not_applicable=False)).filter(early_payoff_on__isnull=True),
        required=False,
    )
    amount = currency('Allocate', minimum='0.01')

    def clean(self):
        data = super().clean()
        if bool(data.get('obligation')) != bool(data.get('amount')):
            raise ValidationError('Choose an obligation and enter its allocation amount.')
        return data


AllocationsFormSet = forms.formset_factory(AllocationForm, extra=5, max_num=30, validate_max=True, absolute_max=30)


class JsonUploadForm(forms.Form):
    file = forms.FileField(widget=forms.FileInput(attrs={'accept': '.json,application/json'}))


class IncomeScheduleForm(MoneyFormMixin, forms.ModelForm):
    net = currency('Expected net deposit')
    money_fields = {'net': 'net_cents'}

    class Meta:
        model = IncomeSchedule
        fields = ('name', 'account', 'frequency', 'first_on', 'ends_on', 'net', 'participates_in_savings_transfers', 'active')
        widgets = {'first_on': day_input(), 'ends_on': day_input(),
                   'participates_in_savings_transfers': forms.CheckboxInput(attrs={'data-full-width-check': True}),
                   'active': forms.CheckboxInput(attrs={'data-full-width-check': True})}
        labels = {'name': 'Income source', 'account': 'Deposit account', 'first_on': 'First expected deposit',
                  'ends_on': 'Last date to expect income',
                  'participates_in_savings_transfers': 'Include in automatic savings transfers'}
        help_texts = {'ends_on': 'Optional for recurring income.', 'first_on': 'Use your expected deposit date.',
                      'participates_in_savings_transfers': 'Apply your savings rule to deposits from this source.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['account'].queryset = Account.objects.filter(
            Q(kind__in=CASH_ACCOUNT_KINDS, active=True) | Q(pk=self.instance.account_id),
        )
        self.fields['net'].help_text = 'Enter the take-home amount for each deposit, or leave it blank if it varies and is unknown.'


class IncomeReceiptForm(MoneyFormMixin, forms.ModelForm):
    net = currency('Net amount received', required=True)
    money_fields = {'net': 'net_cents'}

    class Meta:
        model = IncomeReceipt
        fields = ('received_on', 'net')
        widgets = {'received_on': day_input()}
        labels = {'received_on': 'Date received'}


class SavingsTransferForm(forms.ModelForm):
    class Meta:
        model = SavingsTransferRule
        fields = ('source', 'destination', 'percent', 'starts_on', 'active')
        labels = {'source': 'From checking', 'destination': 'To savings', 'percent': 'Percent of each eligible deposit',
                  'starts_on': 'First eligible deposit date'}
        widgets = {'starts_on': day_input()}
        help_texts = {'percent': 'Choose which deposits participate in each income source’s settings.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field, kind in (('source', AccountKind.CHECKING), ('destination', AccountKind.SAVINGS)):
            current = getattr(self.instance, f'{field}_id')
            self.fields[field].queryset = Account.objects.filter(Q(kind=kind, active=True) | Q(pk=current))
