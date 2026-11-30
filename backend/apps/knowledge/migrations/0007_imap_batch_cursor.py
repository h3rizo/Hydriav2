from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge', '0006_full_text_search')]

    operations = [
        migrations.AddField(
            model_name='gmailconnection',
            name='last_imap_uid',
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]
