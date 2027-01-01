from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .forecast import cash_forecast
from .models import Account, AccountKind, Definition, Obligation, Payment, PaymentState, Promotion, Route, Rule
from .services import generate_through, position, record_payment


@override_settings(SECURE_SSL_REDIRECT=False)
class PromotionEstimateTests(TestCase):
    def test_payoff_supersedes_history_without_changing_stored_expectation(self):
        today=date(2027,1,1)
        self.client.force_login(get_user_model().objects.create_user('owner'))
        bank=Account.objects.create(name='Checking', kind=AccountKind.CHECKING, balance_cents=200000, balance_as_of=today)
        card=Account.objects.create(name='Credit', kind=AccountKind.CREDIT, balance_cents=150000, balance_as_of=today)
        definition=Definition.objects.create(name='Card bill')
        Rule.objects.create(definition=definition, account=card, funding=bank, effective_month=date(2026,12,1),
            route=Route.SETTLEMENT, dates={'due':{'day':10,'offset':0}}, estimate_from_history=True)
        old=Obligation.objects.create(definition=definition, account=card, funding=bank, label=definition.name,
            billing_month=date(2026,12,1), due_on=date(2026,12,10), route=Route.SETTLEMENT, confirmed_cents=12000)
        with patch('django.utils.timezone.localdate',return_value=today):
            record_payment(Payment(destination=card,funding=bank,state=PaymentState.POSTED,
                posted_on=old.due_on,amount_cents=12000),[(old,12000)])
            for expiry,balance,link in ((date(2027,3,10),90000,definition),
                                        (date(2027,2,10),20000,definition),
                                        (date(2027,4,10),30000,None)):
                Promotion.objects.create(account=card, definition=link, expires_on=expiry,balance_cents=balance,
                    monthly_due_day=None if link else 10)
            generate_through(date(2027,4,1))
            dates=[date(2027,m,1) for m in range(1,5)]
            rows=[Obligation.objects.get(definition=definition,billing_month=m) for m in dates]
            self.assertEqual([position(row,today).target for row in rows],[50000,40000,30000,12000])
            self.assertEqual([row.expected_cents for row in rows],[12000]*4)
            self.assertEqual([position(row,today).target_source for row in rows],
                             ['promotion','promotion','promotion','automatic_estimate'])
            definitions=self.client.get(reverse('definitions'))
            self.assertContains(definitions,'$500.00')
            self.assertContains(definitions,'0% APR payoff estimate')
            detail=self.client.get(reverse('definition_edit',args=[definition.pk]))
            for amount in ('$500.00','$400.00','$300.00'):
                self.assertContains(detail,amount)
            self.assertContains(detail,'History-based fallback estimate')
            occurrence=self.client.get(reverse('obligation_edit',args=[rows[0].pk]))
            self.assertContains(occurrence,'Automatic estimate from your linked 0% APR payoff schedule.')
            self.assertContains(occurrence,'History-based fallback estimate (not the current payment target)')
            self.assertContains(occurrence,'$500.00')
            tracker=self.client.get(reverse('tracker',query={'month':'2027-01'}))
            self.assertContains(tracker,'<strong>$500.00</strong><small>Interest-avoidance')
            reports,_=cash_forecast(today,today+timedelta(days=60))
            flows=[flow for flow,_,_ in reports[0]['rows'] if flow.label==definition.name]
            self.assertEqual([flow.cents for flow in flows],[-50000,-40000])
            self.assertTrue(all(flow.payoff_estimate and not flow.automatic_estimate for flow in flows))
            self.assertContains(self.client.get(reverse('forecast',query={'days':60})),'0% APR payoff estimate')
            # A change in saved balance recalculates next target, but never rewrites history.
            card.balance_cents=155000
            card.save(update_fields=['balance_cents'])
            self.assertEqual(position(rows[0],today).target,55000)
            old.refresh_from_db()
            self.assertEqual(old.confirmed_cents,12000)
