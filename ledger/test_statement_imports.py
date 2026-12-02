import hashlib
import io
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from .models import (Account, AccountKind, BalanceSnapshot, CardStatement, StatementImport, StatementImportRow,
                     TransactionEntry, TransactionKind)
from .pdf_statement import transaction_kind
from .portability import create_backup, restore_backup
from .statement_imports import commit_statement, digest_values, extract_pdf, pdf_path, stage_records


def sample_pdf(*pages):
    writer = PdfWriter()
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Courier')})
    for lines in pages:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): font}),
        })
        rendered = ['BT /F1 10 Tf 14 TL 35 740 Td']
        for line in lines:
            line = line.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
            rendered.append(f'({line}) Tj T*')
        rendered.append('ET')
        stream = DecodedStreamObject()
        stream.set_data('\n'.join(rendered).encode('ascii'))
        page[NameObject('/Contents')] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


CHECKING = [
    'Synthetic checking statement',
    'Statement period: 10/01/2026 - 10/31/2026',
    'Ending balance: $1,800.00',
    'Date         Description                      Amount      Balance',
    '10/02        Synthetic paycheck            1,000.00     1,843.00',
    '10/09        Synthetic purchase               -43.00     1,800.00',
]
CARD = [
    'Synthetic credit card statement',
    'Opening/Closing Date 09/30/26 - 10/30/26',
    'Payment Due Date 11/25/2026',
    'New Balance $915.29',
    'Minimum Payment Due $34.00',
    'Interest Saving Balance $125.00',
    'Transaction Date   Post Date   Description                      Amount',
    '10/03              10/04       Synthetic purchase                15.29',
]
CAPITAL_ONE_ACTIVITY_HEADER = 'DATE       DESCRIPTION                  CATEGORY    AMOUNT     BALANCE'
CAPITAL_ONE_PAGES = (
    [
        'STATEMENT PERIOD',
        'Dec 28 - Jan 3, 2026',
        'Total ending balance in all accounts $155.00',
        '360 Checking - 00000000001',
        CAPITAL_ONE_ACTIVITY_HEADER,
        'Dec 28     Opening Balance                                   $100.00',
        'Dec 31     Synthetic deposit                Credit    + $50.00   $150.00',
        'Page 1 of 2',
    ],
    [
        'STATEMENT PERIOD',
        'Dec 28 - Jan 3, 2026',
        CAPITAL_ONE_ACTIVITY_HEADER,
        'Jan 1      Synthetic order                   Debit    - $25.00   $125.00',
        '           Continued description',
        'Jan 3      Closing Balance                                   $125.00',
        '360 Performance Savings - 00000000002',
        CAPITAL_ONE_ACTIVITY_HEADER,
        'Dec 28     Opening Balance                                    $20.00',
        'Jan 1      Synthetic savings deposit        Credit    + $10.00    $30.00',
        'Jan 2      Interest Rate Change from 1.00% to 2.00%                $30.00',
        'Jan 3      Closing Balance                                    $30.00',
    ],
)


@override_settings(SECURE_SSL_REDIRECT=False)
class StatementImportTests(TestCase):
    def setUp(self):
        self.bank = Account.objects.create(name='Synthetic checking', kind=AccountKind.CHECKING)
        self.card = Account.objects.create(name='Synthetic credit card', kind=AccountKind.CREDIT)
        self.client.force_login(get_user_model().objects.create_user('statement-owner'))
        self.path = reverse('statement_imports')

    def upload(self, account, raw):
        return self.client.post(self.path, {'account': account.pk, 'file': SimpleUploadedFile('statement.pdf', raw)})

    def test_checking_review_links_manual_entry_and_archives_exact_pdf(self):
        manual = TransactionEntry.objects.create(account=self.bank, posted_on=date(2026, 10, 9), description='Manual purchase',
                                                 kind=TransactionKind.EXPENSE, amount_cents=4300)
        raw = sample_pdf(CHECKING)
        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            self.assertEqual(self.upload(self.bank, raw).status_code, 302)
            batch = StatementImport.objects.get()
            url = reverse('statement_import_review', args=[batch.pk])
            self.assertContains(self.client.get(url), 'Possible overlap')
            self.assertEqual(TransactionEntry.objects.count(), 1)
            first, second = batch.rows.all()
            self.assertEqual((first.kind, first.amount_cents, first.page), (TransactionKind.OTHER_INCOME, 100000, 1))
            self.assertContains(self.client.post(url, {'reviewed': 'yes', f'action-{first.pk}': 'add'}),
                                'Choose an action for row 2')
            self.assertEqual(TransactionEntry.objects.count(), 1)
            data = {'reviewed': 'yes', 'include_summary': 'yes', f'action-{first.pk}': 'add',
                    f'action-{second.pk}': f'link:{manual.pk}'}
            self.assertRedirects(self.client.post(url, data), url)
            self.assertRedirects(self.upload(self.bank, raw), url)
            self.client.post(url, data)
            self.assertEqual(TransactionEntry.objects.count(), 2)
            self.assertEqual(BalanceSnapshot.objects.get().balance_cents, 180000)
            result = self.client.get(reverse('statement_import_download', args=[batch.pk]))
            self.assertEqual(b''.join(result.streaming_content), raw)
            self.assertContains(self.upload(self.card, raw), 'already filed under a different account')

    def test_card_summary_preserves_issuer_values_and_uses_posted_date(self):
        raw = sample_pdf(CARD, ['10/08              10/09       Payment Thank You               -100.00'])
        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            self.assertEqual(self.upload(self.card, raw).status_code, 302)
            batch = StatementImport.objects.get()
            first, second = batch.rows.all()
            self.assertEqual((first.posted_on, first.amount_cents), (date(2026, 10, 4), 1529))
            self.assertEqual((second.kind, second.page), (TransactionKind.CARD_PAYMENT, 2))
            url = reverse('statement_import_review', args=[batch.pk])
            self.assertContains(self.client.get(url), '$125.00')
            self.assertRedirects(self.client.post(url, {'reviewed': 'yes', 'include_summary': 'yes',
                                                       f'action-{first.pk}': 'add', f'action-{second.pk}': 'add'}), url)
            statement = CardStatement.objects.get()
            self.assertEqual((statement.closed_on, statement.balance_cents, statement.minimum_cents,
                              statement.interest_saving_cents), (date(2026, 10, 30), 91529, 3400, 12500))
            self.card.refresh_from_db()
            self.assertEqual(self.card.balance_cents, None)

    def stage_bank_row(self, account, row, batch_number):
        batch = stage_records(account, StatementImport.Origin.BANK, 'Synthetic bank', digest_values(batch_number),
                              [row], namespace='synthetic-bank')
        return batch, batch.rows.get()

    def test_card_repayment_import_pairs_in_either_order(self):
        card_record = {'posted_on': '2026-10-09', 'amount_cents': 58668, 'external_id': 'synthetic-card-payment',
                       'description': 'Quicksilver payment', 'kind': transaction_kind('Quicksilver payment', -58668, False)}
        bank_record = {**card_record, 'posted_on': '2026-10-07', 'external_id': 'synthetic-funding-payment',
                       'description': 'Synthetic transfer debit', 'kind': TransactionKind.EXPENSE}
        sources = [(self.card, card_record), (self.bank, bank_record)]
        for index, ((first_account, first_record), (second_account, second_record)) in enumerate((sources, sources[::-1])):
            with self.subTest(first=first_account.name):
                first, item = self.stage_bank_row(first_account, first_record, (index, 'first'))
                commit_statement(first.pk, {item.pk: ('add', item.kind)}, False)
                entry = TransactionEntry.objects.get()
                second, other = self.stage_bank_row(second_account, second_record, (index, 'second'))
                url = reverse('statement_import_review', args=[second.pk])
                self.assertContains(self.client.get(url), 'Possible repayment match')
                self.assertContains(self.client.get(url), f'value="pair:{entry.pk}"')
                self.assertRedirects(self.client.post(url, {'reviewed': 'yes', f'action-{other.pk}': f'pair:{entry.pk}'}), url)
                self.assertEqual(TransactionEntry.objects.count(), 1)
                entry.refresh_from_db()
                self.assertEqual((entry.account, entry.counterparty, entry.kind, entry.posted_on),
                                 (self.bank, self.card, TransactionKind.CARD_PAYMENT, date(2026, 10, 7)))
                self.assertEqual(entry.imports.count(), 2)
                repeat, same_id = self.stage_bank_row(first_account, {**first_record, 'description': 'Updated label'},
                                                      (index, 'repeat'))
                commit_statement(repeat.pk, {same_id.pk: (f'link:{entry.pk}', same_id.kind)}, False)
                self.assertEqual(entry.imports.count(), 3)
                StatementImport.objects.all().delete()
                entry.delete()

    def test_merge_keeps_import_sources_and_deleting_blocks_the_same_identity(self):
        today = date(2026, 10, 9)
        record = {'posted_on': today.isoformat(), 'amount_cents': 58668,
                  'external_id': 'synthetic-payment', 'description': 'Quicksilver payment',
                  'kind': TransactionKind.CARD_PAYMENT}
        first, funding = self.stage_bank_row(self.bank, record, 'funding')
        commit_statement(first.pk, {funding.pk: ('add', funding.kind)}, False)
        second, card = self.stage_bank_row(self.card, {**record, 'posted_on': (today + timedelta(days=1)).isoformat()}, 'card')
        commit_statement(second.pk, {card.pk: ('distinct', card.kind)}, False)
        funding.refresh_from_db()
        card.refresh_from_db()
        self.client.post(reverse('transaction_merge_repayment', args=[card.transaction_id]), {'entry': funding.transaction_id})
        card.refresh_from_db()
        self.assertEqual(card.transaction_id, funding.transaction_id)
        self.client.post(reverse('transaction_delete', args=[funding.transaction_id]))
        self.assertFalse(TransactionEntry.objects.exists())
        self.assertSetEqual(set(StatementImportRow.objects.values_list('transaction_id', flat=True)), {None})
        self.assertContains(self.client.get(reverse('statement_import_review', args=[second.pk])), 'Transaction deleted')
        retry, row = self.stage_bank_row(self.bank, {**record, 'description': 'Updated label'}, 'retry')
        url = reverse('statement_import_review', args=[retry.pk])
        self.assertContains(self.client.get(url), 'Transaction deleted')
        self.assertContains(self.client.post(url, {'reviewed': 'yes', f'action-{row.pk}': 'distinct'}), 'cannot be added again')
        self.assertFalse(TransactionEntry.objects.exists())

    def test_import_review_lists_a_transfer_match_across_a_weekend(self):
        savings = Account.objects.create(name='Synthetic savings', kind=AccountKind.SAVINGS)
        funding = TransactionEntry.objects.create(account=self.bank, counterparty=savings, posted_on=date(2026, 10, 23),
                                                  description='Transfer to savings', amount_cents=3010,
                                                  kind=TransactionKind.TRANSFER)
        deposit = {'posted_on': '2026-10-28', 'amount_cents': 3010, 'external_id': 'savings-credit',
                   'description': 'Transfer received', 'kind': TransactionKind.OTHER_INCOME}
        batch, row = self.stage_bank_row(savings, deposit, 'within-window')
        url = reverse('statement_import_review', args=[batch.pk])
        response = self.client.get(url)
        self.assertContains(response, 'Possible transfer match')
        self.assertContains(response, '3 business days')
        self.assertContains(response, f'Merge as {self.bank} → {savings}')
        outside, _ = self.stage_bank_row(savings, {**deposit, 'posted_on': '2026-10-29', 'external_id': 'later-credit'},
                                         'outside-window')
        self.assertNotContains(self.client.get(reverse('statement_import_review', args=[outside.pk])), 'Possible transfer match')
        self.assertRedirects(self.client.post(url, {'reviewed': 'yes', f'action-{row.pk}': f'pair:{funding.pk}'}), url)
        self.assertEqual(TransactionEntry.objects.get().pk, funding.pk)
        row.refresh_from_db()
        self.assertEqual(row.transaction_id, funding.pk)

    def test_scan_and_unknown_layout_do_not_create_records(self):
        self.assertContains(self.upload(self.card, sample_pdf([])), 'no selectable text')
        self.assertContains(self.upload(self.bank, sample_pdf(['unrelated text'])), 'layout is unsupported')
        self.assertFalse(StatementImport.objects.exists())

    def test_debit_and_credit_columns_are_distinguished_with_blank_cells(self):
        headings = f'{"Date":<12}{"Description":<30}{"Debits":>10}{"Credits":>10}'
        debit = f'{"10/05":<12}{"Synthetic withdrawal":<30}{"12.30":>10}'
        credit = f'{"10/08":<12}{"Synthetic deposit":<30}{"":>10}{"100.00":>10}'
        raw = sample_pdf(['Statement date: October 31, 2026', 'Ending balance: $100.00', headings, debit, credit])
        result = extract_pdf(raw, 'checking')
        self.assertEqual([(row['kind'], row['amount_cents']) for row in result['rows']],
                         [('expense', 1230), ('other_income', 10000)])

    def test_capital_one_statement_import_keeps_checking_and_savings_separate(self):
        savings = Account.objects.create(name='Synthetic savings', kind=AccountKind.SAVINGS)
        other_checking = Account.objects.create(name='Other checking', kind=AccountKind.CHECKING)
        raw = sample_pdf(*CAPITAL_ONE_PAGES)
        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            self.assertEqual(self.upload(self.bank, raw).status_code, 302)
            checking_batch = StatementImport.objects.get(source_section='checking')
            first, second = checking_batch.rows.all()
            self.assertEqual((first.posted_on, first.kind, first.page), (date(2025, 12, 31), 'other_income', 1))
            self.assertEqual((second.posted_on, second.kind, second.page), (date(2026, 1, 1), 'expense', 2))
            self.assertEqual(second.description, 'Synthetic order Continued description')
            self.assertEqual(checking_batch.summary['balance_cents'], {'page': 2, 'value': 12500})
            checking_url = reverse('statement_import_review', args=[checking_batch.pk])
            self.assertContains(self.client.get(checking_url), 'Capital One 360 checking section')
            self.assertNotContains(self.client.get(checking_url), 'Synthetic savings deposit')
            self.assertRedirects(self.upload(self.bank, raw), checking_url)
            self.assertContains(self.upload(other_checking, raw), 'already filed under a different account')

            self.assertEqual(self.upload(savings, raw).status_code, 302)
            savings_batch = StatementImport.objects.get(source_section='savings')
            self.assertEqual(savings_batch.digest, checking_batch.digest)
            self.assertEqual(savings_batch.rows.get().description, 'Synthetic savings deposit')
            self.assertEqual(savings_batch.summary['balance_cents']['value'], 3000)
            self.assertFalse(TransactionEntry.objects.exists())

    def test_capital_one_statement_with_unbalanced_row_is_not_staged(self):
        changed = [line.replace('- $25.00', '- $30.00') for line in CAPITAL_ONE_PAGES[1]]
        raw = sample_pdf(CAPITAL_ONE_PAGES[0], changed)
        self.assertContains(self.upload(self.bank, raw), 'could not verify the running balance')
        self.assertFalse(StatementImport.objects.exists())

    def test_import_custom_subtype_and_restore_deleted_statement(self):
        raw = sample_pdf(CHECKING)
        with tempfile.TemporaryDirectory() as tmp, override_settings(DATA_DIR=Path(tmp)):
            result = self.upload(self.bank, raw)
            self.assertEqual(result.status_code, 302)
            batch = StatementImport.objects.get()
            review = reverse('statement_import_review', args=[batch.pk])
            self.assertContains(self.client.get(review), 'data-type-dialog')
            created = self.client.post(reverse('transaction_type_new'),
                                       {'new-type-name': 'Groceries', 'new-type-parent_choice': 'expense'},
                                       HTTP_ACCEPT='application/json')
            token = created.json()['value']
            deposit, expense = batch.rows.all()
            self.assertRedirects(self.client.post(review, {'reviewed': 'yes', f'action-{deposit.pk}': 'skip',
                                                           f'action-{expense.pk}': 'add', f'kind-{expense.pk}': token}), review)
            self.assertContains(self.client.get(review), 'Expense › Groceries')
            delete = reverse('statement_import_delete', args=[batch.pk])
            self.assertContains(self.client.get(delete), 'Transactions and balances already saved')
            history = reverse('import_history')
            self.assertRedirects(self.client.post(delete), history)
            self.assertNotContains(self.client.get(history), review)
            self.assertContains(self.client.get(history + '?status=deleted'), review)
            self.assertContains(self.client.get(review), 'Restore statement import')
            self.assertEqual(TransactionEntry.objects.get().type_label, 'Expense › Groceries')
            self.assertEqual(self.client.get(reverse('statement_import_download', args=[batch.pk])).status_code, 404)
            self.assertRedirects(self.client.post(reverse('statement_import_restore', args=[batch.pk])), review)
            self.assertContains(self.client.get(review), 'Expense › Groceries')

    def test_archived_pdf_survives_backup_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, target = root / 'source', root / 'restored'
            source.mkdir()
            target.mkdir()
            raw = sample_pdf(CHECKING)
            digest = hashlib.sha256(raw).hexdigest()
            paths = {'DATA_DIR': source, 'BACKUP_DIR': root / 'backup'}
            with override_settings(**paths), patch('ledger.portability.database_path', return_value=source / 'dueframe.sqlite3'):
                with closing(sqlite3.connect(source / 'dueframe.sqlite3')) as db:
                    db.execute('CREATE TABLE ledger_importbatch (digest TEXT)')
                    db.execute('CREATE TABLE ledger_statementimport (digest TEXT, origin TEXT)')
                    db.execute('INSERT INTO ledger_statementimport VALUES (?, ?)', (digest, 'pdf'))
                    db.commit()
                pdf_path(digest).parent.mkdir()
                pdf_path(digest).write_bytes(raw)
                backup = create_backup()
                with zipfile.ZipFile(backup) as archive:
                    self.assertEqual(archive.read(f'pdfs/{digest}.pdf'), raw)
            with override_settings(DATA_DIR=target, BACKUP_DIR=root / 'backup'), \
                    patch('ledger.portability.database_path', return_value=target / 'dueframe.sqlite3'):
                restore_backup(backup)
                self.assertEqual(pdf_path(digest).read_bytes(), raw)
