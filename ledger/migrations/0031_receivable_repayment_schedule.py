from django.db import migrations, models
import django.core.validators


class Migration(migrations.Migration):
    dependencies = [('ledger', '0030_bank_refresh_schedule')]

    operations = [
        migrations.AddField(model_name='receivable', name='repayment_frequency',
                            field=models.CharField(blank=True, choices=[('weekly', 'Weekly'), ('biweekly', 'Every two weeks'),
                                ('monthly', 'Monthly'), ('quarterly', 'Quarterly')], default='', max_length=12)),
        migrations.AddField(model_name='receivable', name='repayment_first_on',
                            field=models.DateField(blank=True, null=True)),
        migrations.AddField(model_name='receivable', name='repayment_installment_cents',
                            field=models.PositiveBigIntegerField(blank=True, null=True, validators=[django.core.validators.MinValueValidator(1)])),
        migrations.AddField(model_name='receivable', name='repayment_credit_cents',
                            field=models.PositiveBigIntegerField(default=0)),
    ]
