from django.db import migrations, models


class Migration(migrations.Migration):
    """Une ligne DiameX volume peut regler plusieurs factures : liste des factures liees."""

    dependencies = [
        ('accounting', '0044_liaison_libelle_empreinte'),
    ]

    operations = [
        migrations.AddField(
            model_name='liaisonlibellediamex',
            name='cibles',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
