from django.db import migrations, models


class Migration(migrations.Migration):
    """Memorise l'empreinte de l'ecriture et le couple pose sur la facture, pour reprendre une ligne modifiee."""

    dependencies = [
        ('accounting', '0043_liaison_libelle_diamex'),
    ]

    operations = [
        migrations.AddField(
            model_name='liaisonlibellediamex',
            name='empreinte',
            field=models.CharField(blank=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='liaisonlibellediamex',
            name='numero_lie',
            field=models.CharField(blank=True, default='', max_length=50),
        ),
        migrations.AddField(
            model_name='liaisonlibellediamex',
            name='base_lie',
            field=models.CharField(blank=True, default='', max_length=50),
        ),
    ]
