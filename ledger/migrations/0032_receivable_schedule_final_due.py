from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ledger', '0031_receivable_repayment_schedule')]

    operations = [
        migrations.AddField(model_name='receivable', name='repayment_final_on',
                            field=models.DateField(blank=True, null=True)),
    ]
