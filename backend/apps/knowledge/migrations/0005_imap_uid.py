from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge', '0004_gmail_imap')]
    operations = [migrations.AddField(model_name='knowledgeitem', name='imap_uid', field=models.CharField(blank=True, max_length=100))]
