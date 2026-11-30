from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge', '0002_gmail_oauth'),
    ]

    operations = [
        migrations.AlterField(
            model_name='gmailconnection',
            name='user',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='knowledge_gmail_connections', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddConstraint(
            model_name='gmailconnection',
            constraint=models.UniqueConstraint(fields=('user', 'email'), name='knowledge_gmail_user_email_uniq'),
        ),
    ]
