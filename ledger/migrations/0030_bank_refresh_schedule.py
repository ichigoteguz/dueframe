from datetime import time

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('ledger', '0029_receivable_transaction_links')]

    operations = [
        migrations.CreateModel(
            name='BankRefreshSchedule',
            fields=[
                ('mode', models.CharField(max_length=8, primary_key=True, serialize=False)),
                ('enabled', models.BooleanField(default=False)),
                ('refresh_time', models.TimeField(default=time(5))),
                ('notify_enabled', models.BooleanField(default=False)),
                ('notify_time', models.TimeField(default=time(8))),
                ('first_refresh_on', models.DateField(blank=True, null=True)),
                ('last_notification_on', models.DateField(blank=True, null=True)),
                ('last_notification_status', models.CharField(blank=True, choices=[('started', 'Delivery unconfirmed'), ('sent', 'Sent'), ('failed', 'Delivery failed')], max_length=8)),
            ],
        ),
        migrations.AddField(model_name='bankrefresh', name='automatic_for', field=models.DateField(blank=True, null=True)),
        migrations.AddField(model_name='bankrefresh', name='new_batches', field=models.JSONField(blank=True, default=list)),
        migrations.AddConstraint(
            model_name='bankrefresh',
            constraint=models.UniqueConstraint(fields=('mode', 'automatic_for'), condition=models.Q(automatic_for__isnull=False), name='one_automatic_refresh_per_day'),
        ),
    ]
