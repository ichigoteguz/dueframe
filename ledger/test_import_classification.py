from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Account, AccountKind, ClassificationRule, ResolvedImportPattern, StatementImport, TransactionType
from .planning import matching_rule
from .portability import json_export
from .statement_imports import commit_statement, digest_values, stage_records
from .transaction_types import type_value


@override_settings(SECURE_SSL_REDIRECT=False)
class ImportClassificationTests(TestCase):
    def setUp(self):
        self.account = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        self.other = Account.objects.create(name='Synthetic savings', kind=AccountKind.SAVINGS)
        self.custom = TransactionType.objects.create(name='Synthetic payroll', kind='earned', under_builtin=True)
        self.client.force_login(get_user_model().objects.create_user('synthetic-owner'))
        self.rules_url = reverse('classification')
        self.suggestions_url = self.rules_url + '#suggested-rules'

    def stage(self, number, origin=StatementImport.Origin.BANK, *, description='Synthetic deposit',
              source_kind='other_income', account=None):
        day = date(2026, 1, 1) + timedelta(days=number)
        record = {'posted_on': day.isoformat(), 'amount_cents': 10000 + number, 'kind': source_kind,
                  'description': description}
        batch = stage_records(account or self.account, origin, 'Synthetic source', digest_values(origin, number), [record])
        return batch.rows.get()

    def confirm(self, row, value=None):
        commit_statement(row.batch_id, {row.pk: ('add', value or row.kind)}, False)
        row.refresh_from_db()
        return row.transaction

    def review_url(self, row):
        return reverse('statement_import_review', args=[row.batch_id])

    def prefill(self, row):
        return self.client.get(self.review_url(row)).context['items'][0][-2:]

    def test_manual_rules_prefill_all_sources_by_priority_and_allow_override(self):
        ClassificationRule.objects.create(contains='deposit', kind='earned', priority=20)
        response = self.client.post(reverse('classification_new', args=['rule']), {
            'contains': 'SYNTHETIC DEPOSIT', 'account': self.account.pk, 'kind': f'custom:{self.custom.pk}',
            'priority': 10, 'reconciliation_days': 0, 'active': 'on',
        })
        self.assertRedirects(response, self.rules_url)
        self.assertEqual(ClassificationRule.objects.get(account=self.account).custom_type, self.custom)

        for number, origin in enumerate(StatementImport.Origin.values):
            with self.subTest(origin=origin):
                row = self.stage(number, origin)
                self.assertEqual(self.prefill(row), (f'custom:{self.custom.pk}', 'Prefilled by a classification rule'))
                self.assertContains(self.client.get(self.review_url(row)),
                                    f'<option value="custom:{self.custom.pk}" selected>Earned income › Synthetic payroll</option>',
                                    html=True)
                fields = {f'action-{row.pk}': 'add', f'kind-{row.pk}': 'other_income'}
                invalid = self.client.post(self.review_url(row), fields)
                self.assertEqual(invalid.context['items'][0][-2:], ('other_income', ''))
                fields['reviewed'] = 'yes'
                self.assertRedirects(self.client.post(self.review_url(row), fields), self.review_url(row))
                row.refresh_from_db()
                self.assertEqual(type_value(row.transaction), 'other_income')
                self.assertEqual(row.kind, 'other_income')

        row = self.stage(10, account=self.other)
        self.assertEqual(self.prefill(row), ('earned', 'Prefilled by a classification rule'))

    def test_corrections_are_learned_and_owner_can_edit_and_approve_a_rule(self):
        value = f'custom:{self.custom.pk}'
        first = self.stage(0, StatementImport.Origin.AGENT)
        self.confirm(first, value)
        self.confirm(self.stage(1, StatementImport.Origin.PDF, description='SYNTHETIC   DEPOSIT'), value)
        corrected = self.confirm(self.stage(2))
        pending = self.stage(3, description='synthetic deposit')
        self.assertEqual(self.prefill(pending), ('other_income', ''))
        self.assertFalse(self.client.get(self.rules_url).context['suggestions'])

        corrected.kind = self.custom.kind
        corrected.custom_type = self.custom
        corrected.save(update_fields=['kind', 'custom_type'])
        self.assertEqual(self.prefill(pending), (value, 'Prefilled from past reviews'))
        self.assertEqual(self.prefill(self.stage(4, account=self.other)), ('other_income', ''))
        self.assertEqual(self.prefill(self.stage(5, source_kind='refund')), ('refund', ''))
        suggestion, account, label, source = self.client.get(self.rules_url).context['suggestions'][0]
        self.assertEqual((suggestion.row_id, suggestion.date_count, account.pk, label, source),
                         (first.pk, 3, self.account.pk, self.custom.label, 'Other income'))
        url = reverse('classification_suggestion', args=[first.pk])
        form = self.client.get(url).context['form']
        self.assertEqual((form['contains'].value(), form['kind'].value(), form['import_source_kind'].value()),
                         ('Synthetic deposit', value, 'other_income'))
        fields = {'contains': '  Synthetic deposit  ', 'account': self.account.pk, 'kind': 'earned',
                  'import_source_kind': 'other_income', 'priority': 3, 'reconciliation_days': 0, 'active': 'on'}
        self.assertRedirects(self.client.post(url, fields), self.suggestions_url)
        rule = ClassificationRule.objects.get()
        self.assertEqual((rule.contains, rule.kind, rule.priority), ('Synthetic deposit', 'earned', 3))
        self.assertIsNone(matching_rule(self.account, pending.description, choosing_type=True))
        selected, hint = self.prefill(pending)
        self.assertEqual((selected, hint), ('earned', 'Prefilled by a classification rule'))
        review = self.review_url(pending)
        self.assertRedirects(self.client.post(review, {
            'reviewed': 'yes', f'action-{pending.pk}': 'add', f'kind-{pending.pk}': selected,
        }), review)
        pending.refresh_from_db()
        self.assertEqual((pending.transaction.kind, pending.kind), ('earned', 'other_income'))
        self.assertEqual(self.prefill(self.stage(6, description='Synthetic deposit reversal')), ('other_income', ''))
        self.assertFalse(self.client.get(self.rules_url).context['suggestions'])
        self.assertRedirects(self.client.post(url, fields), self.suggestions_url)
        self.assertEqual(ClassificationRule.objects.count(), 1)

    def test_dismissal_stops_prefilling_and_is_exported(self):
        rows = [self.stage(number) for number in range(4)]
        for row in rows[:3]:
            self.confirm(row)
        self.assertEqual(self.prefill(rows[3]), ('other_income', 'Prefilled from past reviews'))
        self.assertRedirects(self.client.post(reverse('classification_suggestion', args=[rows[0].pk]),
                                              {'decision': 'dismiss'}), self.suggestions_url)
        self.assertEqual(self.prefill(rows[3]), ('other_income', ''))
        self.assertFalse(self.client.get(self.rules_url).context['suggestions'])
        decision = ResolvedImportPattern.objects.get()
        exported = next(row for row in json_export()['records'] if row['model'] == 'ledger.resolvedimportpattern')
        self.assertEqual((decision.description_key, exported['fields']['source_kind']), ('synthetic deposit', 'other_income'))
        ClassificationRule.objects.create(contains='synthetic deposit', kind='earned')
        self.assertEqual(self.prefill(rows[3]), ('earned', 'Prefilled by a classification rule'))

    def test_duplicate_reviews_and_deleted_batches_do_not_inflate_confidence(self):
        first = self.stage(0)
        original = self.confirm(first, 'earned')
        repeated = stage_records(self.account, StatementImport.Origin.PDF, 'Repeated transaction', digest_values('repeat'), [{
            'posted_on': (original.posted_on + timedelta(days=1)).isoformat(), 'amount_cents': original.amount_cents,
            'description': original.description, 'kind': first.kind,
        }]).rows.get()
        commit_statement(repeated.batch_id, {repeated.pk: (f'link:{original.pk}', first.kind)}, False)
        self.confirm(self.stage(2), 'earned')
        deleted = self.stage(3)
        self.confirm(deleted, 'earned')
        self.client.post(reverse('statement_import_delete', args=[deleted.batch_id]))
        pending = self.stage(4)
        self.assertEqual(self.prefill(pending), ('other_income', ''))
