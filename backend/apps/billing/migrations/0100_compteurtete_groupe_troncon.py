from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0099_facturation_periodique'),
    ]

    operations = [
        migrations.AddField(
            model_name='compteurtete',
            name='groupe_troncon',
            field=models.CharField(
                blank=True,
                default='',
                help_text="Les compteurs de tête d'un même réseau (ouvrage et ses extensions AEPG) qui portent le même groupe desservent le même tronçon : leurs volumes sont additionnés pour calculer l'écart avec les compteurs aval.",
                max_length=100,
                verbose_name='Groupe de tronçon',
            ),
        ),
    ]