"""Refonte du planning (lot 8) : les widgets d'intervention pointent vers le registre des activités
(même UUID que l'ancienne ligne plannings, mêmes colonnes current_planning_id / planning_id)."""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0020_constat_realisation'),
        ('planning', '0087_retrait_miroir_plannings'),
    ]

    operations = [
        migrations.RemoveConstraint(model_name='interventionwidgetread', name='unique_intervention_widget_read'),
        migrations.RenameField(model_name='interventionwidgetstate', old_name='current_planning', new_name='current_activite'),
        migrations.RenameField(model_name='interventionwidgetread', old_name='planning', new_name='activite'),
        migrations.AlterField(
            model_name='interventionwidgetstate', name='current_activite',
            field=models.ForeignKey(blank=True, db_column='current_planning_id', null=True,
                                    on_delete=django.db.models.deletion.SET_NULL, related_name='+',
                                    to='planning.activiteregistre'),
        ),
        migrations.AlterField(
            model_name='interventionwidgetread', name='activite',
            field=models.ForeignKey(db_column='planning_id', on_delete=django.db.models.deletion.CASCADE,
                                    related_name='widget_reads', to='planning.activiteregistre'),
        ),
        migrations.AddConstraint(
            model_name='interventionwidgetread',
            constraint=models.UniqueConstraint(fields=('user', 'activite'), name='unique_intervention_widget_read'),
        ),
    ]
