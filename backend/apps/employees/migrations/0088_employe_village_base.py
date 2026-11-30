import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0087_contrat_cdd_documents_rh'),
        ('geography', '0020_photos_multiples'),
    ]

    operations = [
        migrations.AddField(
            model_name='employe',
            name='village_base',
            field=models.ForeignKey(
                blank=True,
                help_text="Village où l'employé est basé, utilisé pour estimer ses déplacements vers les ouvrages.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='employes_base',
                to='geography.village',
                verbose_name='Village de base',
            ),
        ),
    ]
