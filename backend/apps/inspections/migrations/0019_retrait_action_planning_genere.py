"""Refonte du planning (lot 8) : retrait de actions_correctives.planning_genere_id (remplacé par activite_generee)."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('inspections', '0018_actioncorrective_activite_generee'),
        ('planning', '0087_retrait_miroir_plannings'),
    ]

    operations = [
        migrations.RemoveField(model_name='actioncorrective', name='planning_genere'),
    ]
