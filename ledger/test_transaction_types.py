import json
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Account, AccountKind, TransactionEntry, TransactionType
from .portability import json_export, json_import


@override_settings(SECURE_SSL_REDIRECT=False)
class TransactionTypeTests(TestCase):
    def setUp(self):
        self.account = Account.objects.create(name='Synthetic bank', kind=AccountKind.CHECKING)
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.on = timezone.localdate().isoformat()

    def test_inline_creation_nested_type_and_archiving_preserve_accounting(self):
        endpoint = reverse('transaction_type_new')
        response = self.client.post(endpoint, {'new-type-name': 'Meals', 'new-type-parent_choice': 'expense'},
                                    HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        token = response.json()['value']
        self.assertTrue(any(item['label'] == 'Expense › Meals' for item in response.json()['options']))
        fields = {'posted_on': self.on, 'account': self.account.pk, 'description': 'Synthetic meal',
                  'amount': '21', 'kind': token}
        add = reverse('transaction_new')
        self.assertRedirects(self.client.post(add, fields), reverse('transactions', query={'month': self.on[:7]}))
        entry = TransactionEntry.objects.get()
        self.assertEqual((entry.kind, entry.type_label), ('expense', 'Expense › Meals'))
        self.assertContains(self.client.get(reverse('transactions')), 'Expense › Meals')
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['spending'], 2100)

        visibility = reverse('transaction_type_visibility')
        def choices():
            return dict(self.client.get(add).context['form'].fields['kind'].choices)

        self.assertRedirects(self.client.post(visibility, {'type': 'expense', 'action': 'remove'}),
                             reverse('transaction_types'))
        self.assertNotIn('expense', choices())
        self.assertIn(token, choices())
        self.client.post(visibility, {'type': token, 'action': 'remove'})
        self.assertNotIn(token, choices())
        self.assertEqual(self.client.post(add, fields).status_code, 200)
        self.assertEqual(TransactionEntry.objects.count(), 1)
        self.assertContains(self.client.get(reverse('transaction_edit', args=[entry.pk])), 'Expense › Meals')
        self.assertEqual(self.client.get(reverse('budgets')).context['summary']['spending'], 2100)
        self.client.post(visibility, {'type': token, 'action': 'restore'})
        self.assertIn(token, choices())

    def test_custom_main_types_and_subtypes_restore_in_dependency_order(self):
        child = TransactionType.objects.create(name='Annual bonus', kind='earned')
        parent = TransactionType.objects.create(name='Work income', kind='earned')
        child.parent = parent
        child.full_clean()
        child.save()
        entry = TransactionEntry.objects.create(account=self.account, posted_on=date(2026, 1, 1),
                                                description='Synthetic bonus', kind='earned',
                                                custom_type=child, amount_cents=2000)
        export = json.dumps(json_export(), default=str)
        entry.delete()
        child.delete()
        parent.delete()
        self.account.delete()
        self.assertEqual(json_import(export), 4)
        self.assertEqual(TransactionEntry.objects.get().type_label, 'Work income › Annual bonus')

    def test_main_type_filter_includes_archived_and_active_children(self):
        parent = TransactionType.objects.create(name='Household', kind='expense')
        child = TransactionType.objects.create(name='Utilities', kind='expense', parent=parent)
        archived = TransactionType.objects.create(name='Internet', kind='expense', parent=parent, archived=True)
        unrelated = TransactionType.objects.create(name='Travel', kind='expense')
        entries = [TransactionEntry.objects.create(account=self.account, posted_on=self.on, description=kind.name,
                                                    kind='expense', custom_type=kind, amount_cents=100)
                   for kind in (parent, child, archived, unrelated)]

        def filtered(types, expected):
            response = self.client.get(reverse('transactions'), {'kind': types})
            self.assertCountEqual(list(response.context['page']), expected)
            self.assertCountEqual(response.context['selected'], types)

        filtered([f'custom:{parent.pk}'], entries[:3])
        filtered([f'custom:{child.pk}'], [entries[1]])
        filtered([f'custom:{parent.pk}', f'custom:{child.pk}'], entries[:3])
        filtered(['expense', f'custom:{parent.pk}'], entries)
