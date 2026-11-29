from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0097_parametres_conclusions_compteurs'),
    ]

    operations = [
        migrations.AddField(
            model_name='modepaiementreleve',
            name='date_distribution',
            field=models.DateField(blank=True, null=True),
        ),
    ]
