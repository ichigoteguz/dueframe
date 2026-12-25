from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('ledger', '0028_receivable_receivablerepayment')]

    operations = [
        migrations.AddField(model_name='transactionentry', name='loan_link_detached', field=models.BooleanField(default=False)),
        migrations.AddField(model_name='receivable', name='source_transaction',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                     related_name='originated_receivable', to='ledger.transactionentry')),
        migrations.AddField(model_name='receivable', name='debtor_needs_review', field=models.BooleanField(default=False)),
        migrations.AddField(model_name='receivablerepayment', name='source_transaction',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                     related_name='receivable_repayment', to='ledger.transactionentry')),
        migrations.AlterField(model_name='archivedtransactionkind', name='kind', field=models.CharField(choices=[('expense', 'Expense'), ('refund', 'Refund'), ('support', 'Regular support'), ('assistance', 'Exceptional assistance'), ('earned', 'Earned income'), ('other_income', 'Other income'), ('loan_given', 'Outgoing loan'), ('loan_return', 'Incoming loan repayment'), ('transfer', 'Internal transfer'), ('card_payment', 'Credit card repayment'), ('debt_payment', 'Other debt payment')], max_length=16, unique=True)),
        migrations.AlterField(model_name='transactiontype', name='kind', field=models.CharField(choices=[('expense', 'Expense'), ('refund', 'Refund'), ('support', 'Regular support'), ('assistance', 'Exceptional assistance'), ('earned', 'Earned income'), ('other_income', 'Other income'), ('loan_given', 'Outgoing loan'), ('loan_return', 'Incoming loan repayment'), ('transfer', 'Internal transfer'), ('card_payment', 'Credit card repayment'), ('debt_payment', 'Other debt payment')], max_length=16)),
        migrations.AlterField(model_name='classificationrule', name='import_source_kind', field=models.CharField(choices=[('expense', 'Expense'), ('refund', 'Refund'), ('support', 'Regular support'), ('assistance', 'Exceptional assistance'), ('earned', 'Earned income'), ('other_income', 'Other income'), ('loan_given', 'Outgoing loan'), ('loan_return', 'Incoming loan repayment'), ('transfer', 'Internal transfer'), ('card_payment', 'Credit card repayment'), ('debt_payment', 'Other debt payment')], max_length=16, blank=True)),
        migrations.AlterField(model_name='classificationrule', name='kind', field=models.CharField(choices=[('expense', 'Expense'), ('refund', 'Refund'), ('support', 'Regular support'), ('assistance', 'Exceptional assistance'), ('earned', 'Earned income'), ('other_income', 'Other income'), ('loan_given', 'Outgoing loan'), ('loan_return', 'Incoming loan repayment'), ('transfer', 'Internal transfer'), ('card_payment', 'Credit card repayment'), ('debt_payment', 'Other debt payment')], max_length=16)),
        migrations.AlterField(model_name='resolvedimportpattern', name='source_kind', field=models.CharField(choices=[('expense', 'Expense'), ('refund', 'Refund'), ('support', 'Regular support'), ('assistance', 'Exceptional assistance'), ('earned', 'Earned income'), ('other_income', 'Other income'), ('loan_given', 'Outgoing loan'), ('loan_return', 'Incoming loan repayment'), ('transfer', 'Internal transfer'), ('card_payment', 'Credit card repayment'), ('debt_payment', 'Other debt payment')], max_length=16)),
        migrations.AlterField(model_name='transactionentry', name='kind', field=models.CharField(choices=[('expense', 'Expense'), ('refund', 'Refund'), ('support', 'Regular support'), ('assistance', 'Exceptional assistance'), ('earned', 'Earned income'), ('other_income', 'Other income'), ('loan_given', 'Outgoing loan'), ('loan_return', 'Incoming loan repayment'), ('transfer', 'Internal transfer'), ('card_payment', 'Credit card repayment'), ('debt_payment', 'Other debt payment')], max_length=16)),
        migrations.AlterField(model_name='statementimportrow', name='kind', field=models.CharField(choices=[('expense', 'Expense'), ('refund', 'Refund'), ('support', 'Regular support'), ('assistance', 'Exceptional assistance'), ('earned', 'Earned income'), ('other_income', 'Other income'), ('loan_given', 'Outgoing loan'), ('loan_return', 'Incoming loan repayment'), ('transfer', 'Internal transfer'), ('card_payment', 'Credit card repayment'), ('debt_payment', 'Other debt payment')], max_length=16)),
    ]
