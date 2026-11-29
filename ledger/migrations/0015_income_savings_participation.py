from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ledger', '0014_deposit_savings_transfers')]

    operations = [
        # Existing income sources participated before this setting was available.
        migrations.AddField(
            model_name='incomeschedule',
            name='participates_in_savings_transfers',
            field=models.BooleanField(default=True),
        ),
        migrations.AlterField(
            model_name='incomeschedule',
            name='participates_in_savings_transfers',
            field=models.BooleanField(default=False),
        ),
    ]
