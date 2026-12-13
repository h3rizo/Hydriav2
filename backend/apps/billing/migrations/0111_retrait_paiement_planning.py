"""Refonte du planning (lot 8) : retrait de paiements_forfaitaires.planning_id (remplacé par recouvrement)."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0110_paiementforfaitaire_recouvrement'),
        ('planning', '0087_retrait_miroir_plannings'),
    ]

    operations = [
        migrations.RemoveField(model_name='paiementforfaitaire', name='planning'),
    ]
