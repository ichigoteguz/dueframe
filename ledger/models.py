import re
import uuid
from datetime import date, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .receivable_schedule import CADENCES, planned_installments, schedule_projection


class AccountKind(models.TextChoices):
    CHECKING = 'checking', 'Checking'
    SAVINGS = 'savings', 'Savings'
    CREDIT = 'credit', 'Credit card'
    LOAN = 'loan', 'Loan'
    BNPL = 'bnpl', 'Buy now, pay later'
    BILLER = 'biller', 'Biller or merchant'
    UTILITY = 'utility', 'Utility provider'
    OTHER = 'other', 'Other / needs review'


BALANCE_ACCOUNT_KINDS = (AccountKind.CHECKING, AccountKind.SAVINGS, AccountKind.CREDIT, AccountKind.LOAN,
                         AccountKind.BNPL, AccountKind.OTHER)
CASH_ACCOUNT_KINDS = (AccountKind.CHECKING, AccountKind.SAVINGS)


class UtilityCategory(models.TextChoices):
    ELECTRICITY = 'electricity', 'Electricity'
    GAS = 'gas', 'Natural gas'
    WATER = 'water', 'Water & sewer'
    INTERNET = 'internet', 'Internet (ISP)'
    PHONE = 'phone', 'Phone service'
    WASTE = 'waste', 'Trash & recycling'
    OTHER = 'other', 'Other utility'


class Route(models.TextChoices):
    CASH = 'cash', 'Cash-funded bill'
    SETTLEMENT = 'settlement', 'Card payment'
    CARD = 'card', 'Card-funded bill'
    UNKNOWN = 'unknown', 'Funding unclassified'


class Institution(models.Model):
    name = models.CharField(max_length=120, unique=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class CustomAccountKind(models.Model):
    name = models.CharField(max_length=80)
    base_kind = models.CharField(max_length=12, choices=AccountKind)

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_custom_account_kind_name')]

    def __str__(self):
        return self.name


class AccountQuerySet(models.QuerySet):
    def available(self, *existing_ids):
        return self.filter(Q(deleted_at__isnull=True) | Q(pk__in=existing_ids))


class Account(models.Model):
    institution = models.ForeignKey(Institution, on_delete=models.PROTECT, null=True, blank=True)
    name = models.CharField(max_length=120)
    nickname = models.CharField(max_length=120, blank=True)
    kind = models.CharField(max_length=12, choices=AccountKind, default=AccountKind.OTHER)
    custom_kind = models.ForeignKey(CustomAccountKind, on_delete=models.PROTECT, null=True, blank=True)
    utility_category = models.CharField(max_length=12, choices=UtilityCategory, blank=True, default='')
    active = models.BooleanField(default=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    credit_limit_cents = models.PositiveBigIntegerField(null=True, blank=True)
    standard_apr = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True)
    balance_cents = models.BigIntegerField(null=True, blank=True)
    balance_as_of = models.DateField(null=True, blank=True)
    default_funding = models.ForeignKey('self', on_delete=models.PROTECT, null=True, blank=True)
    objects = AccountQuerySet.as_manager()

    class Meta:
        ordering = ['name', 'id']
        constraints = [
            models.CheckConstraint(condition=Q(standard_apr__gte=0) | Q(standard_apr__isnull=True),
                                   name='account_nonnegative_apr'),
            models.CheckConstraint(condition=Q(deleted_at__isnull=True) | Q(active=False),
                                   name='deleted_account_is_inactive'),
        ]

    def clean(self):
        if self.custom_kind_id and not CustomAccountKind.objects.filter(pk=self.custom_kind_id, base_kind=self.kind).exists():
            raise ValidationError('Choose the account type that matches the custom kind.')
        if (self.balance_cents is None) != (self.balance_as_of is None):
            raise ValidationError('Enter both the balance and its effective date.')
        if self.pk and self.default_funding_id == self.pk:
            raise ValidationError({'default_funding': 'Choose a different funding account.'})

    def __str__(self):
        return self.nickname or self.name

    @property
    def tracks_balance(self):
        return self.kind in BALANCE_ACCOUNT_KINDS

    @property
    def classification(self):
        label = self.custom_kind.name if self.custom_kind_id else self.get_kind_display()
        if self.kind == AccountKind.UTILITY and self.utility_category:
            return f'{label} · {self.get_utility_category_display()}'
        return label


class PromotionKind(models.TextChoices):
    ZERO_APR = 'zero_apr', 'Introductory 0% APR'
    EQUAL_PAY = 'equal_pay', 'Equal Pay'
    DEFERRED_INTEREST = 'deferred_interest', 'Deferred interest'


class Promotion(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='promotions')
    definition = models.ForeignKey('Definition', on_delete=models.PROTECT, related_name='promotions', null=True, blank=True)
    name = models.CharField(max_length=100, blank=True)
    kind = models.CharField(max_length=20, choices=PromotionKind, default=PromotionKind.ZERO_APR)
    starts_on = models.DateField(null=True, blank=True)
    expires_on = models.DateField()
    target_on = models.DateField(null=True, blank=True)
    installment_cents = models.PositiveBigIntegerField(null=True, blank=True)
    use_account_balance = models.BooleanField(default=False)
    balance_cents = models.PositiveBigIntegerField(null=True, blank=True)
    balance_as_of = models.DateField(default=timezone.localdate)
    monthly_due_day = models.PositiveSmallIntegerField(null=True, blank=True,
                                                      validators=[MinValueValidator(1), MaxValueValidator(31)])

    class Meta:
        ordering = ['expires_on', 'id']
        constraints = [
            models.CheckConstraint(condition=Q(use_account_balance=True) | Q(balance_cents__isnull=False),
                                   name='promotion_has_balance_source'),
            models.CheckConstraint(condition=Q(starts_on__isnull=True) | Q(starts_on__lte=F('expires_on')),
                                   name='promotion_start_not_after_expiration'),
            models.CheckConstraint(condition=Q(target_on__isnull=True) | Q(target_on__lt=F('expires_on')),
                                   name='promotion_target_before_expiration'),
            models.CheckConstraint(condition=Q(target_on__isnull=True) | Q(starts_on__isnull=True)
                                              | Q(target_on__gte=F('starts_on')),
                                   name='promotion_target_on_or_after_start'),
            models.CheckConstraint(condition=Q(kind=PromotionKind.ZERO_APR) | Q(use_account_balance=False),
                                   name='non_intro_promotion_has_separate_balance'),
            models.CheckConstraint(condition=(Q(kind=PromotionKind.EQUAL_PAY, installment_cents__gt=0,
                                                installment_cents__isnull=False)
                                              | (~Q(kind=PromotionKind.EQUAL_PAY) & Q(installment_cents__isnull=True))),
                                   name='equal_pay_has_installment'),
        ]

    def clean(self):
        if self.expires_on and not 1900 <= self.expires_on.year <= 2200:
            raise ValidationError({'expires_on': 'Enter a date between 1900 and 2200.'})
        if self.starts_on:
            if not 1900 <= self.starts_on.year <= 2200:
                raise ValidationError({'starts_on': 'Enter a date between 1900 and 2200.'})
            if self.expires_on and self.starts_on > self.expires_on:
                raise ValidationError({'starts_on': 'Choose a start date on or before expiration.'})
        if self.target_on and (not 1900 <= self.target_on.year <= 2200
                               or self.expires_on and self.target_on >= self.expires_on
                               or self.starts_on and self.target_on < self.starts_on):
            raise ValidationError({'target_on': 'Choose a target on or after the start date and before expiration.'})
        if self.kind != PromotionKind.EQUAL_PAY and self.installment_cents is not None:
            raise ValidationError('Enter a contractual installment only for Equal Pay.')
        if self.kind == PromotionKind.EQUAL_PAY and not self.installment_cents:
            raise ValidationError('Enter the issuer’s installment for Equal Pay.')
        if self.kind != PromotionKind.ZERO_APR and self.use_account_balance:
            raise ValidationError({'use_account_balance': 'Enter a separate balance for this agreement.'})
        today = timezone.localdate()
        if self.expires_on and self.expires_on >= today and (self.use_account_balance or self.balance_cents):
            other_active = Promotion.objects.filter(account_id=self.account_id, expires_on__gte=today).exclude(pk=self.pk)
            if self.use_account_balance and other_active.exclude(kind=PromotionKind.ZERO_APR).filter(balance_cents__gt=0).exists():
                raise ValidationError({'use_account_balance': 'Enter a separate balance when this card has another type of agreement.'})
            if self.kind != PromotionKind.ZERO_APR and other_active.filter(use_account_balance=True).exists():
                raise ValidationError('On this card, switch the 0% APR promotion to its separate balance before adding another agreement.')
        if (self.definition_id and self.expires_on and self.expires_on >= today
                and (self.use_account_balance or self.balance_cents)):
            linked = Promotion.objects.filter(account_id=self.account_id, definition_id=self.definition_id,
                                              expires_on__gte=today).exclude(pk=self.pk)
            if not self.use_account_balance:
                linked = linked.filter(use_account_balance=True)
            if linked.filter(Q(use_account_balance=True) | Q(balance_cents__gt=0)).exists():
                raise ValidationError({'definition': 'Use separate promotional balances when linking multiple active promotions.'})

    @property
    def remaining_balance(self):
        if not self.use_account_balance:
            return self.balance_cents
        balance = self.account.balance_cents
        return max(0, balance) if balance is not None else None

    @property
    def remaining_balance_as_of(self):
        return self.account.balance_as_of if self.use_account_balance else self.balance_as_of

    def __str__(self):
        return self.name or ('0% APR promotion' if self.kind == PromotionKind.ZERO_APR else self.get_kind_display())


EVENT_FIELDS = {
    'due': ('due_on', 'Due'),
    'preferred': ('preferred_on', 'Preferred payment'),
    'close': ('closes_on', 'Statement close'),
    'generate': ('generates_on', 'Statement generation'),
    'autopay': ('autopay_on', 'Autopay'),
}


class Definition(models.Model):
    name = models.CharField(max_length=120)

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        return self.name


class Frequency(models.TextChoices):
    MONTHLY = 'monthly', 'Monthly'
    WEEKLY = 'weekly', 'Weekly'
    BIWEEKLY = 'biweekly', 'Every two weeks'


class IncomeSchedule(models.Model):
    ONCE = 'once'
    name = models.CharField(max_length=120)
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='income_schedules')
    frequency = models.CharField(max_length=12, choices=[*Frequency.choices, (ONCE, 'One time')], default=Frequency.WEEKLY)
    first_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    net_cents = models.PositiveBigIntegerField(null=True, blank=True)
    active = models.BooleanField(default=True)
    participates_in_savings_transfers = models.BooleanField(default=False)

    class Meta:
        ordering = ['name', 'id']
        constraints = [models.CheckConstraint(condition=Q(ends_on__isnull=True) | Q(ends_on__gte=F('first_on')),
                                              name='income_ends_after_start')]

    def clean(self):
        for field in ('first_on', 'ends_on'):
            value = getattr(self, field)
            if value and not 1900 <= value.year <= 2200:
                raise ValidationError({field: 'Enter a date between 1900 and 2200.'})
        if self.first_on and self.ends_on and self.ends_on < self.first_on:
            raise ValidationError({'ends_on': 'Choose an end date on or after the first deposit.'})

    def __str__(self):
        return self.name


class IncomeReceipt(models.Model):
    schedule = models.ForeignKey(IncomeSchedule, on_delete=models.PROTECT, related_name='receipts')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='income_receipts')
    expected_on = models.DateField()
    received_on = models.DateField()
    net_cents = models.PositiveBigIntegerField()

    class Meta:
        ordering = ['-received_on', '-id']
        constraints = [models.UniqueConstraint(fields=['schedule', 'expected_on'], name='one_receipt_per_expected_deposit')]

    def clean(self):
        if self.received_on and self.received_on > timezone.localdate():
            raise ValidationError({'received_on': 'Use a deposit date of today or earlier.'})


class TrackerPreferences(models.Model):
    paycheck_source = models.ForeignKey(IncomeSchedule, null=True, blank=True, on_delete=models.SET_NULL)

    @classmethod
    def current(cls):
        return cls.objects.select_related('paycheck_source__account').filter(pk=1).first() or cls(pk=1)


def percentage_cents(amount_cents, percent):
    if amount_cents is None:
        return None
    return int((amount_cents * percent / 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


class SavingsTransferRule(models.Model):
    source = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='savings_transfer_rules')
    destination = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='incoming_savings_transfer_rules')
    percent = models.DecimalField(max_digits=5, decimal_places=2,
                                  validators=[MinValueValidator(Decimal('0.01')), MaxValueValidator(Decimal('100'))])
    starts_on = models.DateField(default=timezone.localdate)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ['source__name', '-active', 'id']
        constraints = [
            models.CheckConstraint(condition=~Q(source=F('destination')), name='savings_transfer_distinct_accounts'),
            models.CheckConstraint(condition=Q(percent__gte=Decimal('0.01'), percent__lte=100),
                                   name='savings_transfer_valid_percent'),
            models.UniqueConstraint(fields=['source'], condition=Q(active=True),
                                    name='one_active_savings_transfer_per_checking',
                                    violation_error_message='Pause the existing savings transfer before enabling another on this checking account.'),
        ]

class DepositSavingsTransfer(models.Model):
    receipt = models.OneToOneField(IncomeReceipt, on_delete=models.CASCADE, related_name='savings_transfer')
    destination = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='deposit_savings_transfers')
    percent = models.DecimalField(max_digits=5, decimal_places=2,
                                  validators=[MinValueValidator(Decimal('0.01')), MaxValueValidator(Decimal('100'))])

    @property
    def amount_cents(self):
        return percentage_cents(self.receipt.net_cents, self.percent)


class Rule(models.Model):
    definition = models.ForeignKey(Definition, on_delete=models.PROTECT, related_name='rules')
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    funding = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='+', null=True, blank=True)
    effective_month = models.DateField()
    end_month = models.DateField(null=True, blank=True)
    frequency = models.CharField(max_length=12, choices=Frequency, default=Frequency.MONTHLY)
    first_due_on = models.DateField(null=True, blank=True)
    active = models.BooleanField(default=True)
    route = models.CharField(max_length=12, choices=Route, default=Route.UNKNOWN)
    expected_cents = models.PositiveBigIntegerField(null=True, blank=True)
    estimate_from_history = models.BooleanField(default=False)
    dates = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-effective_month', '-id']
        constraints = [
            models.UniqueConstraint(fields=['definition', 'effective_month'], name='one_rule_revision_per_month'),
            models.CheckConstraint(
                condition=Q(frequency=Frequency.MONTHLY, first_due_on__isnull=True)
                | Q(frequency__in=(Frequency.WEEKLY, Frequency.BIWEEKLY), first_due_on__isnull=False),
                name='recurrence_has_correct_date_anchor',
            ),
        ]

    def clean(self):
        if self.effective_month and self.effective_month.day != 1:
            raise ValidationError({'effective_month': 'Use the first day of the billing month.'})
        if self.end_month and (self.end_month.day != 1 or self.effective_month and self.end_month < self.effective_month):
            raise ValidationError({'end_month': 'Use the first day of the final billing month.'})
        if self.frequency != Frequency.MONTHLY:
            if not self.first_due_on:
                raise ValidationError({'first_due_on': 'Enter the first due date for this schedule.'})
            if not 1900 <= self.first_due_on.year <= 2200:
                raise ValidationError({'first_due_on': 'Enter a date between 1900 and 2200.'})
            if self.end_month and self.first_due_on.replace(day=1) > self.end_month:
                raise ValidationError({'first_due_on': 'The first due date must be within the schedule.'})
        if self.estimate_from_history and self.expected_cents is not None:
            raise ValidationError('Choose either an automatic estimate or a manual recurring amount.')
        if not isinstance(self.dates, dict):
            raise ValidationError({'dates': 'Invalid date rules.'})
        for kind, rule in self.dates.items():
            if (kind not in EVENT_FIELDS or not isinstance(rule, dict) or set(rule) != {'day', 'offset'}
                    or type(rule['day']) is not int or not 1 <= rule['day'] <= 31
                    or type(rule['offset']) is not int or not -2 <= rule['offset'] <= 2):
                raise ValidationError({'dates': 'Invalid day or month offset.'})
        if self.funding_id == self.account_id and self.funding_id is not None:
            raise ValidationError({'funding': 'Choose a different funding account.'})
        if self.route == Route.CARD and self.funding_id and self.funding.kind != AccountKind.CREDIT:
            raise ValidationError({'funding': 'Choose a credit card for this funding route.'})


class Obligation(models.Model):
    definition = models.ForeignKey(Definition, on_delete=models.PROTECT, null=True, blank=True)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    funding = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='+', null=True, blank=True)
    label = models.CharField(max_length=120)
    billing_month = models.DateField(db_index=True)
    occurrence_on = models.DateField(null=True, blank=True)
    route = models.CharField(max_length=12, choices=Route, default=Route.UNKNOWN)
    due_on = models.DateField(null=True, blank=True, db_index=True)
    preferred_on = models.DateField(null=True, blank=True)
    closes_on = models.DateField(null=True, blank=True)
    generates_on = models.DateField(null=True, blank=True)
    autopay_on = models.DateField(null=True, blank=True)
    expected_cents = models.PositiveBigIntegerField(null=True, blank=True)
    # None is a manual expectation; zero is automatic with no reliable history yet.
    expected_history_count = models.PositiveSmallIntegerField(null=True, blank=True, editable=False)
    confirmed_cents = models.PositiveBigIntegerField(null=True, blank=True)
    minimum_cents = models.PositiveBigIntegerField(null=True, blank=True)
    interest_target_cents = models.PositiveBigIntegerField(null=True, blank=True)
    not_applicable = models.BooleanField(default=False)
    legacy_complete = models.BooleanField(default=False)
    source_unverified = models.BooleanField(default=False)
    edited = models.BooleanField(default=False)
    import_protected = models.BooleanField(default=False)
    retired = models.BooleanField(default=False)

    class Meta:
        ordering = [F('due_on').asc(nulls_last=True), 'label', 'id']
        constraints = [
            models.UniqueConstraint(fields=['definition', 'billing_month'], condition=Q(occurrence_on__isnull=True),
                                    name='one_monthly_obligation_per_period'),
            models.UniqueConstraint(fields=['definition', 'occurrence_on'], condition=Q(occurrence_on__isnull=False),
                                    name='one_obligation_per_due_occurrence'),
        ]

    def clean(self):
        if self.billing_month and self.billing_month.day != 1:
            raise ValidationError({'billing_month': 'Use the first day of the billing month.'})
        if self.occurrence_on and (not self.definition_id or self.occurrence_on.replace(day=1) != self.billing_month):
            raise ValidationError('The scheduled occurrence must belong to its recurring obligation and billing month.')
        if self.funding_id == self.account_id and self.funding_id is not None:
            raise ValidationError({'funding': 'Choose a different funding account.'})
        if self.route == Route.CARD and self.funding_id and self.funding.kind != AccountKind.CREDIT:
            raise ValidationError({'funding': 'Choose a credit card for this funding route.'})
        if self.legacy_complete and self.not_applicable:
            raise ValidationError('A completed obligation cannot also be marked not applicable.')

    def __str__(self):
        if self.occurrence_on:
            return f'{self.label} · {self.due_on or self.occurrence_on:%b %d, %Y}'
        return f'{self.label} · {self.billing_month:%b %Y}'


BANK_STATEMENT_SOURCE = 'Plaid · bank-reported statement'
REVIEWED_BANK_STATEMENT_SOURCE = 'Plaid · manually reviewed statement'


class CardStatement(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='statements')
    obligation = models.OneToOneField(Obligation, on_delete=models.PROTECT, related_name='card_statement', null=True, blank=True)
    closed_on = models.DateField()
    due_on = models.DateField(null=True, blank=True)
    source = models.CharField(max_length=180, default='Issuer statement')
    balance_cents = models.BigIntegerField(null=True, blank=True)
    minimum_cents = models.PositiveBigIntegerField(null=True, blank=True)
    interest_saving_cents = models.PositiveBigIntegerField(null=True, blank=True)

    class Meta:
        ordering = ['-closed_on', '-id']
        constraints = [models.UniqueConstraint(fields=['account', 'closed_on'], name='one_statement_per_account_close')]

    @property
    def is_bank_reported(self):
        return self.source in (BANK_STATEMENT_SOURCE, REVIEWED_BANK_STATEMENT_SOURCE)

    def clean(self):
        if self.obligation_id and Obligation.objects.filter(pk=self.obligation_id).exclude(account_id=self.account_id).exists():
            raise ValidationError({'obligation': 'Choose an obligation for this card.'})
        if self.due_on and self.closed_on and self.due_on < self.closed_on:
            raise ValidationError({'due_on': 'The payment due date must be on or after the statement closing date.'})


class PaymentState(models.TextChoices):
    SCHEDULED = 'scheduled', 'Scheduled'
    PROCESSING = 'processing', 'Processing'
    POSTED = 'posted', 'Posted'
    CANCELED = 'canceled', 'Canceled'
    REVERSED = 'reversed', 'Reversed'


class Payment(models.Model):
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    funding = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='outgoing_payments', null=True, blank=True)
    destination = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='incoming_payments')
    amount_cents = models.PositiveBigIntegerField()
    state = models.CharField(max_length=12, choices=PaymentState)
    scheduled_on = models.DateField(null=True, blank=True)
    initiated_on = models.DateField(null=True, blank=True)
    posted_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True, max_length=2000)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-recorded_at', '-id']
        constraints = [models.CheckConstraint(condition=Q(amount_cents__gt=0), name='payment_positive_amount')]

    def clean(self):
        if self.funding_id == self.destination_id and self.funding_id is not None:
            raise ValidationError({'funding': 'Choose a different funding account.'})
        if self.state == PaymentState.SCHEDULED and not self.scheduled_on:
            raise ValidationError({'scheduled_on': 'Enter the scheduled date.'})
        if self.state == PaymentState.PROCESSING and not self.initiated_on:
            raise ValidationError({'initiated_on': 'Enter the initiation date.'})
        if self.state in (PaymentState.POSTED, PaymentState.REVERSED) and not self.posted_on:
            raise ValidationError({'posted_on': 'Enter the posting date.'})
        if self.posted_on and self.initiated_on and self.posted_on < self.initiated_on:
            raise ValidationError({'posted_on': 'A payment cannot post before it was initiated.'})
        if self.posted_on and self.state not in (PaymentState.POSTED, PaymentState.REVERSED):
            raise ValidationError({'posted_on': 'Use a posting date only for a posted payment.'})
        if self.posted_on and self.posted_on > timezone.localdate():
            raise ValidationError({'posted_on': 'Use a posting date of today or earlier.'})


class Allocation(models.Model):
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name='allocations')
    obligation = models.ForeignKey(Obligation, on_delete=models.PROTECT, related_name='allocations')
    amount_cents = models.PositiveBigIntegerField()
    promotion_target_cents = models.PositiveBigIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(amount_cents__gt=0), name='allocation_positive_amount'),
            models.UniqueConstraint(fields=['payment', 'obligation'], name='one_allocation_per_obligation_per_payment'),
        ]

    def clean(self):
        if self.payment_id and self.obligation_id and self.payment.destination_id != self.obligation.account_id:
            raise ValidationError('An allocation must use the same destination as the obligation.')


PAYOFF_ACCOUNT_KINDS = (AccountKind.LOAN, AccountKind.BNPL)


class EarlyPayoff(models.Model):
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name='early_payoffs')
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    definition = models.ForeignKey(Definition, on_delete=models.PROTECT, null=True, blank=True)
    obligation = models.ForeignKey(Obligation, on_delete=models.PROTECT, null=True, blank=True)
    scheduled_cents = models.PositiveBigIntegerField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(Q(definition__isnull=False, obligation__isnull=True)
                                              | Q(definition__isnull=True, obligation__isnull=False)),
                                   name='early_payoff_one_obligation_scope'),
            models.UniqueConstraint(fields=['definition', 'account'], condition=Q(undone_at__isnull=True),
                                    name='one_active_payoff_per_schedule_account'),
            models.UniqueConstraint(fields=['obligation'], condition=Q(undone_at__isnull=True),
                                    name='one_active_payoff_per_obligation'),
            models.UniqueConstraint(fields=['payment'], condition=Q(undone_at__isnull=True),
                                    name='one_active_payoff_per_payment'),
        ]

    def clean(self):
        if self.obligation_id and (self.obligation.definition_id
                                   or (self.undone_at is None and self.obligation.account_id != self.account_id)):
            raise ValidationError('Choose a one-time obligation for this destination.')
        if self.payment_id and (self.payment.destination_id != self.account_id or not self.payment.posted_on
                                or (self.undone_at is None and self.payment.state != PaymentState.POSTED)):
            raise ValidationError('Choose a posted payment to this destination.')

    @property
    def label(self):
        return self.definition.name if self.definition_id else self.obligation.label

    @property
    def savings_cents(self):
        if self.scheduled_cents is not None:
            return self.scheduled_cents - self.payment.amount_cents
        return None


class TransactionKind(models.TextChoices):
    EXPENSE = 'expense', 'Expense'
    REFUND = 'refund', 'Refund'
    SUPPORT = 'support', 'Regular support'
    ASSISTANCE = 'assistance', 'Exceptional assistance'
    EARNED = 'earned', 'Earned income'
    OTHER_INCOME = 'other_income', 'Other income'
    LOAN_GIVEN = 'loan_given', 'Outgoing loan'
    LOAN_RETURN = 'loan_return', 'Incoming loan repayment'
    TRANSFER = 'transfer', 'Internal transfer'
    CARD_PAYMENT = 'card_payment', 'Credit card repayment'
    DEBT_PAYMENT = 'debt_payment', 'Other debt payment'


SPENDING_KINDS = (TransactionKind.EXPENSE, TransactionKind.REFUND, TransactionKind.SUPPORT, TransactionKind.ASSISTANCE)
INFLOW_KINDS = (TransactionKind.REFUND, TransactionKind.EARNED, TransactionKind.OTHER_INCOME, TransactionKind.LOAN_RETURN)


class ArchivedTransactionKind(models.Model):
    kind = models.CharField(max_length=16, choices=TransactionKind, unique=True)


class TransactionType(models.Model):
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=16, choices=TransactionKind)
    parent = models.ForeignKey('self', on_delete=models.PROTECT, null=True, blank=True, related_name='subtypes')
    under_builtin = models.BooleanField(default=False)
    archived = models.BooleanField(default=False)

    class Meta:
        ordering = ['name', 'id']
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_transaction_type_name')]

    def clean(self):
        # The legacy custom Outgoing Loan (expense) remains valid on existing installations and JSON imports.
        if (self.name.casefold() in {label.casefold() for label in TransactionKind.labels}
                and not (self.kind == TransactionKind.EXPENSE and self.name.casefold() == 'outgoing loan')):
            raise ValidationError({'name': 'Choose a name different from the built-in transaction types.'})
        if (self.pk and self.name.strip().casefold() != 'outgoing loan'
                and TransactionType.objects.filter(pk=self.pk, name__iexact='outgoing loan', kind=TransactionKind.EXPENSE).exists()
                and TransactionEntry.objects.filter(custom_type_id=self.pk, originated_receivable__isnull=False).exists()):
            raise ValidationError({'name': 'Unlink associated receivables before renaming this legacy outgoing loan type.'})
        if self.parent_id:
            parent = TransactionType.objects.filter(pk=self.parent_id).first()
            if (parent is None or parent.pk == self.pk or parent.parent_id or parent.under_builtin
                    or parent.kind != self.kind or self.under_builtin):
                raise ValidationError('Choose a main type with the same accounting behavior.')
        if (self.parent_id or self.under_builtin) and self.pk and self.subtypes.exists():
            raise ValidationError('Move this type’s subtypes first.')

    @property
    def label(self):
        if self.parent_id:
            return f'{self.parent.name} › {self.name}'
        if self.under_builtin:
            return f'{self.get_kind_display()} › {self.name}'
        return self.name

    def __str__(self):
        return self.label


class SpendingCategory(models.Model):
    name = models.CharField(max_length=80)

    class Meta:
        ordering = ['name', 'id']
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_spending_category_name')]

    def __str__(self):
        return self.name


class ClassificationRule(models.Model):
    contains = models.CharField(max_length=180)
    account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True)
    import_source_kind = models.CharField(max_length=16, choices=TransactionKind, blank=True)
    kind = models.CharField(max_length=16, choices=TransactionKind)
    custom_type = models.ForeignKey(TransactionType, on_delete=models.PROTECT, null=True, blank=True)
    category = models.ForeignKey(SpendingCategory, on_delete=models.PROTECT, null=True, blank=True)
    priority = models.PositiveSmallIntegerField(default=10)
    reconciliation_days = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(7)])
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ['priority', 'id']
        constraints = [
            models.CheckConstraint(condition=Q(category__isnull=True) | Q(kind__in=SPENDING_KINDS),
                                   name='classification_category_for_spending'),
            models.CheckConstraint(condition=Q(import_source_kind='') | Q(account__isnull=False),
                                   name='import_classification_requires_account'),
        ]

    def clean(self):
        if self.import_source_kind and not self.account_id:
            raise ValidationError({'account': 'Choose an account for an exact import rule.'})
        if self.category_id and self.kind not in SPENDING_KINDS:
            raise ValidationError({'category': 'Categories apply to spending and refunds.'})
        if self.custom_type_id and not TransactionType.objects.filter(pk=self.custom_type_id, kind=self.kind).exists():
            raise ValidationError({'kind': 'Choose a transaction type with matching accounting behavior.'})

    @property
    def type_label(self):
        return self.custom_type.label if self.custom_type_id else self.get_kind_display()


class ResolvedImportPattern(models.Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE)
    description_key = models.TextField()
    source_kind = models.CharField(max_length=16, choices=TransactionKind)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['account', 'description_key', 'source_kind'],
                                               name='unique_resolved_import_pattern')]


class TransactionEntry(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    posted_on = models.DateField(db_index=True)
    description = models.CharField(max_length=180)
    kind = models.CharField(max_length=16, choices=TransactionKind)
    custom_type = models.ForeignKey(TransactionType, on_delete=models.PROTECT, null=True, blank=True)
    amount_cents = models.PositiveBigIntegerField()
    category = models.ForeignKey(SpendingCategory, on_delete=models.PROTECT, null=True, blank=True)
    counterparty = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT, null=True, blank=True, related_name='transaction_entry')
    receipt = models.OneToOneField(IncomeReceipt, on_delete=models.PROTECT, null=True, blank=True, related_name='transaction_entry')
    loan_link_detached = models.BooleanField(default=False)

    class Meta:
        ordering = ['-posted_on', '-id']
        constraints = [
            models.CheckConstraint(condition=Q(amount_cents__gt=0), name='transaction_positive_amount'),
            models.CheckConstraint(condition=Q(payment__isnull=True) | Q(receipt__isnull=True), name='transaction_one_source'),
            models.CheckConstraint(condition=Q(category__isnull=True) | Q(kind__in=SPENDING_KINDS),
                                   name='transaction_category_for_spending'),
        ]

    def clean(self):
        if self.posted_on and (self.posted_on > timezone.localdate() or self.posted_on.year < 1900):
            raise ValidationError({'posted_on': 'Enter a posted date from 1900 through today.'})
        if self.category_id and self.kind not in SPENDING_KINDS:
            raise ValidationError({'category': 'Categories apply to spending and refunds.'})
        if self.counterparty_id and self.counterparty_id == self.account_id:
            raise ValidationError({'counterparty': 'Choose a different account.'})
        if self.custom_type_id and not TransactionType.objects.filter(pk=self.custom_type_id, kind=self.kind).exists():
            raise ValidationError({'kind': 'Choose a transaction type with matching accounting behavior.'})
        if self.has_loan_link:
            debt, repayment = self.loan_receivable, self.loan_repayment
            if (self.payment_id or self.receipt_id or self.counterparty_id or self.obligation_links
                    or debt and (not self.is_outgoing_loan or self.amount_cents != debt.principal_cents
                                 or self.posted_on != debt.opened_on)
                    or repayment and (self.kind != TransactionKind.LOAN_RETURN or self.amount_cents != repayment.amount_cents
                                      or self.posted_on != repayment.received_on)):
                raise ValidationError('This transaction is linked to money owed to you. Unlink it before changing its type, amount, date, or source.')

    @property
    def type_label(self):
        return self.custom_type.label if self.custom_type_id else self.get_kind_display()

    @property
    def is_outgoing_loan(self):
        return (self.kind == TransactionKind.LOAN_GIVEN
                or (self.kind == TransactionKind.EXPENSE and self.custom_type_id
                    and self.custom_type.name.strip().casefold() == 'outgoing loan'))

    @property
    def loan_receivable(self):
        return getattr(self, 'originated_receivable', None) if self.pk else None

    @property
    def loan_repayment(self):
        return getattr(self, 'receivable_repayment', None) if self.pk else None

    @property
    def has_loan_link(self):
        return bool(self.loan_receivable or self.loan_repayment)

    @property
    def obligation_links(self):
        if not self.pk:
            return ()
        return tuple(self.linked_payments.all())

    @property
    def reconciliation_current(self):
        if self.payment_id:
            payment = self.payment
            return (payment.state == PaymentState.POSTED
                    and (payment.funding_id, payment.posted_on, payment.amount_cents)
                    == (self.account_id, self.posted_on, self.amount_cents))
        if self.receipt_id:
            receipt = self.receipt
            return ((receipt.account_id, receipt.received_on, receipt.net_cents)
                    == (self.account_id, self.posted_on, self.amount_cents))
        links = self.obligation_links
        return not links or (sum(link.amount_cents for link in links) == self.amount_cents and all(
            link.payment.state == PaymentState.POSTED
            and (link.payment.funding_id, link.payment.destination_id, link.payment.posted_on, link.payment.amount_cents)
            == (self.account_id, self.counterparty_id, link.posted_on, link.amount_cents) for link in links
        ))

    @property
    def signed_cents(self):
        return self.amount_cents if self.kind in INFLOW_KINDS else -self.amount_cents


class TransactionPaymentLink(models.Model):
    transaction = models.ForeignKey(TransactionEntry, on_delete=models.CASCADE, related_name='linked_payments')
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT, related_name='obligation_transaction_link')
    posted_on = models.DateField()
    amount_cents = models.PositiveBigIntegerField()

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount_cents__gt=0), name='transaction_link_positive_amount')]

    def clean(self):
        if self.transaction_id and (self.transaction.payment_id or self.transaction.receipt_id
                                    or not self.transaction.counterparty_id):
            raise ValidationError('Choose a transaction with a destination and no other source.')
        if self.payment_id and TransactionEntry.objects.filter(payment_id=self.payment_id).exists():
            raise ValidationError('This payment already belongs to another transaction.')


class MonthlyBudget(models.Model):
    month = models.DateField()
    category = models.ForeignKey(SpendingCategory, on_delete=models.PROTECT)
    limit_cents = models.PositiveBigIntegerField()

    class Meta:
        ordering = ['month', 'category__name', 'id']
        constraints = [models.UniqueConstraint(fields=['month', 'category'], name='one_budget_per_category_month',
                                              violation_error_message='A budget already exists for this category and month.')]

    def clean(self):
        if self.month and self.month.day != 1:
            raise ValidationError({'month': 'Choose a calendar month.'})


class BalanceSnapshot(models.Model):
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='balance_history')
    as_of = models.DateField()
    balance_cents = models.BigIntegerField()

    class Meta:
        ordering = ['-as_of', 'account__name', 'id']
        constraints = [models.UniqueConstraint(fields=['account', 'as_of'], name='one_balance_per_account_date')]


class DebtKind(models.TextChoices):
    REVOLVING = 'revolving', 'Revolving credit'
    AMORTIZING = 'amortizing', 'Conventional amortizing loan'
    PRECOMPUTED = 'precomputed', 'Precomputed installment loan'


class DebtPlan(models.Model):
    account = models.OneToOneField(Account, on_delete=models.PROTECT, related_name='debt_plan')
    kind = models.CharField(max_length=12, choices=DebtKind)
    apr = models.DecimalField(max_digits=7, decimal_places=4, null=True, blank=True, validators=[MinValueValidator(0)])
    payment_cents = models.PositiveBigIntegerField(null=True, blank=True)
    remaining_installments = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])

    class Meta:
        ordering = ['account__name', 'id']

    def __str__(self):
        return str(self.account)


class PayoffQuote(models.Model):
    debt = models.ForeignKey(DebtPlan, on_delete=models.PROTECT, related_name='quotes')
    issued_on = models.DateField()
    valid_through = models.DateField()
    amount_cents = models.PositiveBigIntegerField()
    source = models.CharField(max_length=150, default='Lender payoff quote')

    class Meta:
        ordering = ['-issued_on', '-id']
        constraints = [models.CheckConstraint(condition=Q(valid_through__gte=F('issued_on')), name='payoff_quote_valid_dates')]

    def clean(self):
        if self.issued_on and self.issued_on > timezone.localdate():
            raise ValidationError({'issued_on': 'Enter an issue date of today or earlier.'})
        if self.issued_on and self.valid_through and self.valid_through < self.issued_on:
            raise ValidationError({'valid_through': 'Use an end date on or after the date issued.'})


class ImportBatch(models.Model):
    digest = models.CharField(max_length=64, unique=True)
    committed_at = models.DateTimeField(auto_now_add=True)


class ImportBinding(models.Model):
    source_key = models.CharField(max_length=120, unique=True)
    fingerprint = models.CharField(max_length=64)
    definition = models.ForeignKey(Definition, on_delete=models.PROTECT)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    account_reviewed = models.BooleanField(default=False)


class ImportEntry(models.Model):
    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='entries')
    key = models.CharField(max_length=180, db_index=True)
    cell = models.CharField(max_length=120)
    source_value = models.JSONField(null=True)
    disposition = models.CharField(max_length=32)
    obligation = models.ForeignKey(Obligation, on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch', 'key'], name='one_source_entry_per_batch')]


class AgentGrant(models.Model):
    name = models.CharField(max_length=100)
    token_digest = models.CharField(max_length=64, null=True, blank=True, unique=True, editable=False)
    oauth_client = models.CharField(max_length=200, blank=True)
    oauth_subject = models.CharField(max_length=200, blank=True)
    accounts = models.ManyToManyField(Account, blank=True)
    future_account_cutoff_id = models.PositiveBigIntegerField(null=True, editable=False)
    datasets = models.JSONField(default=list, blank=True)
    write_modes = models.JSONField(default=dict, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['name', 'id']
        constraints = [
            models.UniqueConstraint(fields=['oauth_client', 'oauth_subject'],
                                    condition=Q(revoked_at__isnull=True) & ~Q(oauth_client=''),
                                    name='one_active_oauth_agent'),
        ]

    def __str__(self):
        return self.name


class StatementImport(models.Model):
    class Origin(models.TextChoices):
        PDF = 'pdf', 'PDF statement'
        AGENT = 'agent', 'Agent import'
        BANK = 'bank', 'Bank connection'

    account = models.ForeignKey(Account, on_delete=models.PROTECT)
    origin = models.CharField(max_length=12, choices=Origin)
    source = models.CharField(max_length=180)
    digest = models.CharField(max_length=64)
    source_section = models.CharField(max_length=12, blank=True, default='')
    summary = models.JSONField(default=dict, blank=True)
    warnings = models.JSONField(default=list, blank=True)
    statement = models.ForeignKey(CardStatement, on_delete=models.PROTECT, null=True, blank=True)
    snapshot = models.ForeignKey(BalanceSnapshot, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    committed_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['origin', 'digest', 'source_section'],
                                               name='one_statement_import_per_source_section')]

    def __str__(self):
        return self.source

    def clean(self):
        if not re.fullmatch(r'[a-f0-9]{64}', self.digest):
            raise ValidationError({'digest': 'Use a valid import digest.'})
        if self.source_section and (self.origin != self.Origin.PDF or self.source_section not in CASH_ACCOUNT_KINDS):
            raise ValidationError({'source_section': 'Invalid account section for this source.'})
        dates = {'closed_on', 'due_on'}
        amounts = {'balance_cents', 'minimum_cents', 'interest_saving_cents'}
        if not isinstance(self.summary, dict) or not set(self.summary) <= dates | amounts:
            raise ValidationError({'summary': 'Invalid statement fields.'})
        for key, field in self.summary.items():
            if (not isinstance(field, dict) or set(field) != {'value', 'page'}
                    or type(field['page']) is not int or not 1 <= field['page'] <= 60):
                raise ValidationError({'summary': 'Invalid statement source page.'})
            value = field['value']
            if key in dates:
                try:
                    if date.fromisoformat(value).isoformat() != value:
                        raise ValueError
                except (ValueError, TypeError):
                    raise ValidationError({'summary': 'Invalid statement date.'}) from None
            elif type(value) is not int or abs(value) >= 2**63 or (key != 'balance_cents' and value < 0):
                raise ValidationError({'summary': 'Invalid statement amount.'})
        if not isinstance(self.warnings, list) or any(not isinstance(item, str) for item in self.warnings):
            raise ValidationError({'warnings': 'Invalid import warnings.'})


class StatementImportRow(models.Model):
    class Outcome(models.TextChoices):
        PENDING = 'pending', 'Pending'
        IMPORTED = 'imported', 'Imported'
        LINKED = 'linked', 'Linked'
        SKIPPED = 'skipped', 'Skipped'

    batch = models.ForeignKey(StatementImport, on_delete=models.CASCADE, related_name='rows')
    number = models.PositiveIntegerField()
    page = models.PositiveIntegerField(null=True, blank=True)
    posted_on = models.DateField()
    description = models.CharField(max_length=180)
    amount_cents = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=16, choices=TransactionKind)
    external_key = models.CharField(max_length=64, blank=True)
    canonical_key = models.CharField(max_length=64, null=True, blank=True, unique=True)
    outcome = models.CharField(max_length=12, choices=Outcome, default=Outcome.PENDING)
    transaction = models.ForeignKey(TransactionEntry, on_delete=models.PROTECT, null=True, blank=True, related_name='imports')

    class Meta:
        ordering = ['number']
        constraints = [models.UniqueConstraint(fields=['batch', 'number'], name='one_import_row_number')]


class AgentChange(models.Model):
    class State(models.TextChoices):
        PENDING = 'pending', 'Awaiting review'
        APPLIED = 'applied', 'Applied'
        REJECTED = 'rejected', 'Rejected'
        CONFLICT = 'conflict', 'Needs a new request'

    grant = models.ForeignKey(AgentGrant, on_delete=models.PROTECT, related_name='changes')
    request_id = models.CharField(max_length=80)
    operation = models.CharField(max_length=32)
    mode = models.CharField(max_length=12)
    arguments = models.JSONField()
    state = models.CharField(max_length=12, choices=State, default=State.PENDING)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    message = models.CharField(max_length=220, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['grant', 'request_id'], name='one_agent_change_per_request')]


class ReminderPreferences(models.Model):
    class DigestStatus(models.TextChoices):
        STARTED = 'started', 'Delivery unconfirmed'
        SENT = 'sent', 'Sent'
        FAILED = 'failed', 'Delivery failed'

    LEAD_MAX = 30
    lead_days = models.PositiveSmallIntegerField(default=7, validators=[MaxValueValidator(LEAD_MAX)])
    include_overdue = models.BooleanField(default=True)
    ntfy_enabled = models.BooleanField(default=False)
    digest_time = models.TimeField(default=time(9))
    last_digest_on = models.DateField(null=True, blank=True)
    last_digest_status = models.CharField(max_length=8, choices=DigestStatus, blank=True)

    @classmethod
    def current(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)


class BankAccountMapping(models.Model):
    fingerprint = models.CharField(max_length=64, unique=True)
    account = models.ForeignKey(Account, on_delete=models.PROTECT)


class StatementAccessStatus(models.TextChoices):
    UNKNOWN = 'unknown', 'Coverage not checked'
    ENABLED = 'enabled', 'Statement access enabled'
    AUTHORIZED = 'authorized', 'Authorized · refresh needed'
    NOT_OFFERED = 'not_offered', 'Not offered by institution'
    PERMISSION_REQUIRED = 'permission_required', 'Additional consent needed'


class BankStatementAccess(models.Model):
    # Local connection metadata only. No access tokens, account identifiers or financial data.
    mode = models.CharField(max_length=8)
    connection_key = models.CharField(max_length=64)
    linked_status = models.CharField(max_length=24, choices=StatementAccessStatus, default=StatementAccessStatus.UNKNOWN)
    linked_checked_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=24, choices=StatementAccessStatus, default=StatementAccessStatus.UNKNOWN)
    checked_at = models.DateTimeField(null=True, blank=True)
    approved_for_activation = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['mode', 'connection_key'], name='unique_statement_connection_access')]

    @property
    def can_enable(self):
        return (self.status in (StatementAccessStatus.NOT_OFFERED, StatementAccessStatus.PERMISSION_REQUIRED)
                and self.matched_cards.exists())


class BankStatementAccountAccess(models.Model):
    mapping = models.OneToOneField(BankAccountMapping, on_delete=models.CASCADE, related_name='statement_access')
    connection = models.ForeignKey(BankStatementAccess, on_delete=models.CASCADE, related_name='matched_cards')
    # Provider coverage is connection-level; absence of an individual current statement is a separate fact.
    data_status = models.CharField(max_length=16, choices=[('unknown', 'Not checked'), ('received', 'Statement received'),
        ('not_returned', 'No current statement returned')], default='unknown')
    checked_at = models.DateTimeField(null=True, blank=True)


class BankRefreshSchedule(models.Model):
    mode = models.CharField(max_length=8, primary_key=True)
    enabled = models.BooleanField(default=False)
    refresh_time = models.TimeField(default=time(5))
    notify_enabled = models.BooleanField(default=False)
    notify_time = models.TimeField(default=time(8))
    first_refresh_on = models.DateField(null=True, blank=True)
    last_notification_on = models.DateField(null=True, blank=True)
    last_notification_status = models.CharField(max_length=8, choices=ReminderPreferences.DigestStatus, blank=True)

    @classmethod
    def current(cls, mode):
        return cls.objects.filter(mode=mode).first() or cls(mode=mode)


class BankRefresh(models.Model):
    mode = models.CharField(max_length=8)
    requested_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    result = models.JSONField(default=dict, blank=True)
    automatic_for = models.DateField(null=True, blank=True)
    new_batches = models.JSONField(default=list, blank=True)

    @property
    def last_progress_at(self):
        value = self.result.get('progress', {}).get('updated_at')
        try:
            parsed = parse_datetime(value) if value else None
            if parsed and timezone.is_aware(parsed):
                return parsed
        except (TypeError, ValueError):
            pass
        return self.requested_at

    @property
    def progress_delayed(self):
        # A slow provider cannot be distinguished from a stopped worker from the web process.
        return not self.completed_at and timezone.now() - self.last_progress_at > timedelta(minutes=5)

    class Meta:
        ordering = ['-pk']
        constraints = [models.UniqueConstraint(fields=['mode'], condition=Q(completed_at__isnull=True),
                                              name='one_pending_refresh_per_bank_mode'),
                       models.UniqueConstraint(fields=['mode', 'automatic_for'],
                                               condition=Q(automatic_for__isnull=False),
                                               name='one_automatic_refresh_per_day')]


class Receivable(models.Model):
    """A manually tracked amount owed to the owner, never a liability or bank balance."""
    debtor = models.CharField(max_length=120)
    description = models.CharField(max_length=200, blank=True)
    principal_cents = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    opened_on = models.DateField(default=timezone.localdate)
    due_on = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    source_transaction = models.OneToOneField(TransactionEntry, on_delete=models.PROTECT, null=True, blank=True,
                                             related_name='originated_receivable')
    debtor_needs_review = models.BooleanField(default=False)
    repayment_frequency = models.CharField(max_length=12, choices=CADENCES, blank=True, default='')
    repayment_first_on = models.DateField(null=True, blank=True)
    repayment_final_on = models.DateField(null=True, blank=True)
    repayment_installment_cents = models.PositiveBigIntegerField(null=True, blank=True, validators=[MinValueValidator(1)])
    repayment_credit_cents = models.PositiveBigIntegerField(default=0)

    class Meta:
        ordering = ['debtor', 'pk']
        constraints = [models.CheckConstraint(condition=Q(principal_cents__gt=0), name='receivable_positive_principal')]

    @property
    def repaid_cents(self):
        if not self.pk:
            return 0
        return self.repayments.filter(voided=False).aggregate(total=models.Sum('amount_cents'))['total'] or 0

    @property
    def outstanding_cents(self):
        return self.principal_cents - self.repaid_cents

    @property
    def repayment_plan(self):
        return schedule_projection(self)

    @property
    def status(self):
        paid = self.repaid_cents
        if self.principal_cents == paid:
            return 'Paid in full'
        if self.due_on and self.due_on < timezone.localdate():
            return 'Overdue'
        plan = schedule_projection(self, paid=paid)
        if plan and (plan['overdue_cents'] or plan['credit_shortfall']):
            return 'Overdue'
        return 'Partially repaid' if paid else 'Outstanding'

    def clean(self):
        if self.repayment_frequency:
            if self.repayment_first_on and self.opened_on and self.repayment_first_on < self.opened_on:
                raise ValidationError('First scheduled repayment must be on or after the opening date.')
            if self.repayment_final_on and self.repayment_installment_cents is not None:
                raise ValidationError('Choose either a fixed installment amount or a final payment due date.')
            planned_installments(self.principal_cents, self.repayment_credit_cents,
                                 self.repayment_installment_cents, self.repayment_first_on, self.repayment_frequency,
                                 self.repayment_final_on)
        elif self.repayment_first_on or self.repayment_final_on or self.repayment_installment_cents or self.repayment_credit_cents:
            raise ValidationError('Clear all repayment schedule fields when no schedule is selected.')
        if self.source_transaction_id:
            source = self.source_transaction
            if (not source.is_outgoing_loan or source.payment_id or source.receipt_id or source.counterparty_id
                    or source.obligation_links or source.loan_repayment
                    or self.principal_cents != source.amount_cents or self.opened_on != source.posted_on):
                raise ValidationError('The amount and opening date must match the outgoing loan transaction. Unlink it before correcting those fields.')
        if self.principal_cents is not None and self.principal_cents < self.repaid_cents:
            raise ValidationError('Principal cannot be less than the amount already repaid.')
        if self.due_on and self.opened_on and self.due_on < self.opened_on:
            raise ValidationError({'due_on': 'Due date must be on or after the opening date.'})
        if self.pk and self.opened_on and self.repayments.filter(received_on__lt=self.opened_on, voided=False).exists():
            raise ValidationError({'opened_on': 'Opening date cannot follow an active repayment.'})

    def __str__(self):
        return self.debtor


class ReceivableRepayment(models.Model):
    receivable = models.ForeignKey(Receivable, on_delete=models.PROTECT, related_name='repayments')
    amount_cents = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    received_on = models.DateField(default=timezone.localdate)
    notes = models.TextField(blank=True)
    voided = models.BooleanField(default=False)
    source_transaction = models.OneToOneField(TransactionEntry, on_delete=models.PROTECT, null=True, blank=True,
                                             related_name='receivable_repayment')

    class Meta:
        ordering = ['-received_on', '-pk']
        constraints = [models.CheckConstraint(condition=Q(amount_cents__gt=0), name='receivable_positive_repayment')]

    def clean(self):
        if not self.receivable_id or not self.received_on or self.amount_cents is None:
            return
        if self.source_transaction_id:
            source = self.source_transaction
            if (source.kind != TransactionKind.LOAN_RETURN or source.payment_id or source.receipt_id
                    or source.counterparty_id or source.obligation_links or source.loan_receivable
                    or self.amount_cents != source.amount_cents or self.received_on != source.posted_on):
                raise ValidationError('The amount and date must match the incoming loan repayment transaction. Unlink it before correcting those fields.')
        if self.voided:
            return
        if self.received_on < self.receivable.opened_on or self.received_on > timezone.localdate():
            raise ValidationError({'received_on': 'Enter a date between opening and today.'})
        other = self.receivable.repayments.filter(voided=False).exclude(pk=self.pk).aggregate(total=models.Sum('amount_cents'))['total'] or 0
        if other + self.amount_cents > self.receivable.principal_cents:
            raise ValidationError('Repayment exceeds the remaining principal.')
