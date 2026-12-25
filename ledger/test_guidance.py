from datetime import date
from xml.etree.ElementTree import fromstring

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.validators import URLValidator
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import resolve, reverse
from django.utils.html import escape

from .form_help import FORM_HELP
from .models import Account, AccountKind, DebtKind, DebtPlan, IncomeSchedule, Receivable
from .setup_guidance import GUIDE, WORKBOOK
from .setup_review import REVIEW_STEPS
from .templatetags.guidance import ILLUSTRATIONS, TOPICS, field_topic, form_topic, help_tip


def render_tip(context):
    return fromstring('<div>' + render_to_string('ledger/help_tip.html', context) + '</div>')


class HelpControlTests(SimpleTestCase):
    def test_controls_label_and_target_their_own_help(self):
        for key, (title, body, _) in TOPICS.items():
            with self.subTest(topic=key):
                tip = help_tip(key)
                self.assertNotEqual(tip['id'], help_tip(key)['id'])
                fragment = render_tip(tip)
                trigger = fragment.find('button')
                panel = fragment.find('*[@popover]')
                close = panel.find('.//button[@popovertargetaction="hide"]')
                self.assertEqual(panel.get('id'), tip['id'])
                for button in (trigger, close):
                    self.assertEqual(button.get('type'), 'button')
                    self.assertEqual(button.get('popovertarget'), panel.get('id'))
                    self.assertTrue(button.get('aria-label', '').strip())
                self.assertIn(title, trigger.get('aria-label'))
                heading_id = panel.get('aria-labelledby')
                self.assertEqual(panel.findtext(f'.//*[@id="{heading_id}"]'), title)
                self.assertIn(body, ''.join(panel.itertext()))

    def test_related_links_resolve_locally_or_use_https(self):
        validate_https = URLValidator(schemes=['https'])
        for key, (_, _, destinations) in TOPICS.items():
            with self.subTest(topic=key):
                fragment = render_tip(help_tip(key))
                if key in ILLUSTRATIONS:
                    example = fragment.find('.//a[@class="help-example"]')
                    self.assertEqual(example.get('href'), reverse('setup_step', args=['guide']) + '#' + ILLUSTRATIONS[key])
                links = (a for a in fragment.iter('a') if not a.get('class'))
                for link, (path, label) in zip(links, destinations, strict=True):
                    self.assertTrue(label.strip())
                    self.assertIn(label, ''.join(link.itertext()))
                    url = link.get('href')
                    if url.startswith('/'):
                        self.assertEqual(resolve(url).url_name, path)
                    else:
                        validate_https(url)
                        self.assertEqual(url, path)
                        self.assertIn('noreferrer', link.get('rel', '').split())


@override_settings(SECURE_SSL_REDIRECT=False)
class GuidancePageTests(TestCase):
    def test_each_task_has_its_own_static_example_and_links(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        tasks = [task for topic in GUIDE for task in topic.tasks]
        self.assertLessEqual(set(ILLUSTRATIONS.values()), {task.image for task in tasks})
        self.assertLessEqual(set(ILLUSTRATIONS), set(TOPICS))
        pages = {'guide': tasks, **{key: [task] for key, task in WORKBOOK.items()}}
        self.assertEqual(set(pages), set(REVIEW_STEPS))
        images = set()
        for key, entries in pages.items():
            response = self.client.get(reverse('setup_step', args=[key]))
            self.assertContains(response, 'class="guide-image"', count=len(entries))
            self.assertContains(response, 'class="guide-preview"', count=1)
            for task in entries:
                with self.subTest(task=task.image):
                    self.assertNotIn(task.image, images)
                    images.add(task.image)
                    asset = f'ledger/guide/{task.image}.png'
                    self.assertTrue(finders.find(asset))
                    self.assertContains(response, f'src="/static/{asset}"')
                    self.assertContains(response, f'alt="{escape(task.alt)}"')
                    if key == 'guide':
                        self.assertContains(response, f'id="{task.image}"')
                    for target, label in task.links:
                        url = target if target.startswith('https://') else reverse(target)
                        self.assertContains(response, f'href="{url}"')
                        self.assertContains(response, escape(label))

    def test_setup_requires_sign_in_including_direct_links(self):
        setup = reverse('setup_guide')
        for url in [setup, *(reverse('setup_step', args=[step]) for step in REVIEW_STEPS)]:
            with self.subTest(url=url):
                self.assertRedirects(self.client.get(url), reverse('login', query={'next': url}),
                                     fetch_redirect_response=False)
        self.client.force_login(get_user_model().objects.create_user('owner'))
        self.assertRedirects(self.client.get(setup), reverse('setup_step', args=['guide']))

    def test_shared_edit_pages_include_their_form_and_field_topics(self):
        self.client.force_login(get_user_model().objects.create_user('owner'))
        checking = Account.objects.create(name='Example checking', kind=AccountKind.CHECKING)
        card = Account.objects.create(name='Example card', kind=AccountKind.CREDIT)
        income = IncomeSchedule.objects.create(name='Paycheck', account=checking, first_on=date(2026, 6, 5))
        debt = DebtPlan.objects.create(account=card, kind=DebtKind.REVOLVING)
        receivable = Receivable.objects.create(debtor='Fictional borrower', principal_cents=1000)
        pages = [
            ('receivable_new',), ('receivable_repayment_new', receivable.pk), ('receivable_schedule', receivable.pk), ('account_new',), ('definition_new',), ('obligation_new',), ('promotion_new', card.pk),
            ('statement_new', card.pk), ('income_new',), ('income_receive', income.pk, income.first_on.isoformat()),
            ('savings_transfer_new',), ('transaction_new',), ('transaction_type_new',), ('classification_new', 'rule'),
            ('classification_new', 'category'), ('budget_new',), ('debt_new',), ('quote_new', debt.pk), ('agent_new',),
        ]
        seen = set()
        for name, *args in pages:
            with self.subTest(view=name, args=args):
                response = self.client.get(reverse(name, args=args))
                self.assertTemplateUsed(response, 'ledger/form.html')
                form = response.context['form']
                topics = {form_topic(form), *(field_topic(field) for field in form)} - {None}
                for topic in topics:
                    self.assertContains(response, escape(FORM_HELP[topic][1]))
                seen.update(topics)
        for key in FORM_HELP:
            if key.partition('.')[0].endswith('Form'):
                self.assertIn(key, seen)
