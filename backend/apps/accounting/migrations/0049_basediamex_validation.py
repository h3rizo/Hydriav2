from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounting', '0048_prevision_ddf_usage'),
    ]

    operations = [
        migrations.AddField(
            model_name='basediamex',
            name='validation',
            field=models.CharField(blank=True, help_text="Colonne Validation d'Access : 1.RP ou 2.RAF = ligne validée (montants figés)", max_length=20, null=True, verbose_name='Validation'),
        ),
    ]
