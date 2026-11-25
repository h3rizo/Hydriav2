import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Réparations en plusieurs missions : phases par activité + lien mission -> première mission.

    Purement additive : une table et deux colonnes facultatives sur plannings.
    """

    dependencies = [
        ('employees', '0086_contrat_quotite_temps_travail'),
        ('planning', '0071_concours_terrain'),
    ]

    operations = [
        migrations.CreateModel(
            name='PhaseActivite',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('nom', models.CharField(max_length=120, verbose_name='Phase')),
                ('ordre', models.PositiveIntegerField(default=0, verbose_name='Ordre')),
                ('est_finale', models.BooleanField(
                    default=False, help_text='Une mission terminée sur cette phase clôt la réparation.',
                    verbose_name='Phase finale')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('fiche_poste', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE, related_name='phases',
                    to='employees.ficheposte', verbose_name='Activité')),
            ],
            options={
                'verbose_name': "Phase d'activité",
                'verbose_name_plural': "Phases d'activité",
                'db_table': 'phases_activites',
                'ordering': ['fiche_poste', 'ordre', 'nom'],
            },
        ),
        migrations.AddConstraint(
            model_name='phaseactivite',
            constraint=models.UniqueConstraint(
                fields=('fiche_poste', 'nom'), name='phase_activite_nom_unique_par_fiche'),
        ),
        migrations.AddConstraint(
            model_name='phaseactivite',
            constraint=models.UniqueConstraint(
                condition=models.Q(('est_finale', True)), fields=('fiche_poste',),
                name='phase_activite_une_finale_par_fiche'),
        ),
        migrations.AddField(
            model_name='planning',
            name='reparation_parente',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='missions_suivantes', to='planning.planning',
                verbose_name='Première mission de la réparation'),
        ),
        migrations.AddField(
            model_name='planning',
            name='phase',
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='plannings', to='planning.phaseactivite', verbose_name='Phase réalisée'),
        ),
    ]
