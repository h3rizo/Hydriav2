from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('knowledge', '0003_multiple_gmail_accounts')]
    operations = [
        migrations.AddField(model_name='gmailconnection', name='auth_mode', field=models.CharField(choices=[('oauth', 'OAuth'), ('imap', 'Mot de passe d’application')], default='oauth', max_length=10)),
        migrations.AddField(model_name='gmailconnection', name='imap_password_encrypted', field=models.TextField(blank=True)),
    ]
