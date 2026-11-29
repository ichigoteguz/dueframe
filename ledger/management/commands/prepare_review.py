from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from ledger.models import Account, AccountKind, Definition, IncomeSchedule, Obligation, Payment, PaymentState, Route, Rule
from ledger.services import month_of, record_payment


def date_rule(on, period):
    offset = (on.year - period.year) * 12 + on.month - period.month
    return {'day': on.day, 'offset': offset}


class Command(BaseCommand):
    help = 'Prepare a local review database with synthetic records.'

    def handle(self, *args, **options):
        if not settings.REVIEW_MODE or not settings.DEBUG:
            raise CommandError('Review setup requires review mode and an isolated development database.')

        with transaction.atomic():
            if not get_user_model().objects.exists():
                if Account.objects.exists():
                    raise CommandError('Review setup requires an empty database on the first start.')
                self.seed_review()

    def seed_review(self):
        get_user_model().objects.create_user('review', password='dueframe-demo-only')
        today = timezone.localdate()
        period = month_of(today)
        checking = Account.objects.create(name='Everyday checking', kind=AccountKind.CHECKING,
                                          balance_cents=264528, balance_as_of=today)
        IncomeSchedule.objects.create(name='Example paycheck', account=checking, first_on=today + timedelta(days=4),
                                      net_cents=95000)
        examples = [
            ('Harbor Rewards', AccountKind.CREDIT, Route.SETTLEMENT, 24890, 24890, 2, PaymentState.SCHEDULED),
            ('Northline Fiber', AccountKind.BILLER, Route.CASH, 6500, None, 1, None),
            ('Cedar Electric', AccountKind.BILLER, Route.CASH, None, None, 4, None),
            ('Avenue Auto', AccountKind.LOAN, Route.CASH, 31875, 10000, 7, PaymentState.POSTED),
            ('Bluewater Insurance', AccountKind.BILLER, Route.CARD, 12480, None, 6, None),
            ('Pine Mobile', AccountKind.BILLER, Route.CASH, 4400, 4400, -2, PaymentState.PROCESSING),
            ('City Water', AccountKind.BILLER, Route.CASH, 2536, 2536, -5, PaymentState.POSTED),
        ]
        accounts = {name: Account.objects.create(name=name, kind=kind) for name, kind, *_ in examples}
        for name, kind, route, amount, payment_amount, days, state in examples:
            destination = accounts[name]
            funding = accounts['Harbor Rewards'] if route == Route.CARD else checking
            due = today + timedelta(days=days)
            close = today + timedelta(days=5) if kind == AccountKind.CREDIT else None
            scheduled = today + timedelta(days=1) if state == PaymentState.SCHEDULED else None
            definition = Definition.objects.create(name=name)
            dates = {'due': date_rule(due, period)}
            if close:
                dates['close'] = date_rule(close, period)
            if scheduled:
                dates['autopay'] = date_rule(scheduled, period)
            Rule.objects.create(definition=definition, account=destination, funding=funding, route=route,
                                effective_month=period, dates=dates, expected_cents=amount)
            item = Obligation.objects.create(definition=definition, account=destination, funding=funding,
                                              label=name, billing_month=period, route=route, due_on=due,
                                              closes_on=close, autopay_on=scheduled, confirmed_cents=amount)
            if state:
                payment = Payment(destination=destination, funding=funding, amount_cents=payment_amount,
                                  state=state, posted_on=today if state == PaymentState.POSTED else None,
                                  initiated_on=today - timedelta(days=1) if state == PaymentState.PROCESSING else None,
                                  scheduled_on=scheduled)
                record_payment(payment, [(item, payment_amount)])
