"""Refonte du planning (lot 8) : retrait des liens recuperations -> plannings (remplacés par activite_travail / activite_recup)."""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0090_recuperation_activites'),
        ('planning', '0087_retrait_miroir_plannings'),
    ]

    operations = [
        migrations.RemoveField(model_name='recuperation', name='planning_travail'),
        migrations.RemoveField(model_name='recuperation', name='planning_recup'),
    ]
