# Hydria Quest 3D - mode Gestionnaire (docs/HYDRIA_GESTIONNAIRE_SPEC.md §8.1).
# Compatible Django 4.2 (VPS) : pas de db_comment ni de GeneratedField.

import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


MANAGER_BADGES = [
    # (code, nom, icone, description, valeur de condition)
    ("gestion_premier_mois", "Premier mois", "fa-calendar-check",
     "Terminer le scénario « Premier mois de facturation » du mode Gestionnaire.", 1),
    ("gestion_recouvrement", "As du recouvrement", "fa-hand-holding-dollar",
     "Obtenir la 2e étoile du scénario « Premier mois de facturation ».", 2),
    ("gestion_bon_gestionnaire", "Bon gestionnaire", "fa-user-tie",
     "Atteindre le rang « Responsable de secteur » en carrière Gestionnaire.", 2),
    ("gestion_12_etoiles", "Douze étoiles de gestion", "fa-star",
     "Réunir les 12 étoiles des scénarios du mode Gestionnaire.", 12),
]


def seed_manager_badges(apps, schema_editor):
    QuizBadge = apps.get_model("serious_game", "QuizBadge")
    for code, nom, icon, description, condition_value in MANAGER_BADGES:
        QuizBadge.objects.get_or_create(
            code=code,
            defaults={
                "nom": nom,
                "icon": icon,
                "description": description,
                "condition_type": "jeu3d_gestion",
                "condition_value": condition_value,
                "actif": True,
            },
        )


def unseed_manager_badges(apps, schema_editor):
    QuizBadge = apps.get_model("serious_game", "QuizBadge")
    QuizBadge.objects.filter(code__in=[badge[0] for badge in MANAGER_BADGES], condition_type="jeu3d_gestion").delete()


class Migration(migrations.Migration):

    dependencies = [
        ('serious_game', '0010_game3d'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ManagerCareer',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('map_code', models.CharField(default='anjahambe', max_length=40)),
                ('rank', models.PositiveSmallIntegerField(default=1)),
                ('month_index', models.PositiveIntegerField(default=0)),
                ('cash', models.BigIntegerField(default=0)),
                ('state', models.JSONField(blank=True, default=dict)),
                ('state_version', models.PositiveSmallIntegerField(default=1)),
                ('revision', models.PositiveIntegerField(default=0)),
                ('kpi_history', models.JSONField(blank=True, default=list)),
                ('ranks_rewarded', models.PositiveSmallIntegerField(default=1)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('last_saved_at', models.DateTimeField(blank=True, null=True)),
                ('last_month_closed_at', models.DateTimeField(blank=True, null=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='manager_career', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Carrière Gestionnaire',
                'verbose_name_plural': 'Carrières Gestionnaire',
                'db_table': 'game3d_manager_career',
            },
        ),
        migrations.CreateModel(
            name='ManagerCareerMonth',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('month_index', models.PositiveIntegerField()),
                ('map_code', models.CharField(max_length=40)),
                ('kpis', models.JSONField(default=dict)),
                ('exemplary', models.BooleanField(default=False)),
                ('xp_pratique', models.PositiveIntegerField(default=0)),
                ('xp_rang', models.PositiveIntegerField(default=0)),
                ('closed_at', models.DateTimeField(auto_now_add=True)),
                ('career', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='months', to='serious_game.managercareer')),
            ],
            options={
                'verbose_name': 'Mois de carrière Gestionnaire',
                'verbose_name_plural': 'Mois de carrière Gestionnaire',
                'db_table': 'game3d_manager_career_month',
                'unique_together': {('career', 'month_index')},
            },
        ),
        migrations.CreateModel(
            name='ManagerScenarioBest',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('scenario', models.CharField(max_length=40)),
                ('best_stars_mask', models.PositiveSmallIntegerField(default=0)),
                ('best_score', models.PositiveIntegerField(default=0)),
                ('best_kpis', models.JSONField(blank=True, default=dict)),
                ('runs_completed', models.PositiveIntegerField(default=0)),
                ('first_completed_at', models.DateTimeField(blank=True, null=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='manager_bests', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Record Gestionnaire',
                'verbose_name_plural': 'Records Gestionnaire',
                'db_table': 'game3d_manager_best',
                'unique_together': {('user', 'scenario')},
            },
        ),
        migrations.CreateModel(
            name='ManagerScenarioRun',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('scenario', models.CharField(max_length=40)),
                ('scenario_version', models.CharField(default='1', max_length=20)),
                ('map_code', models.CharField(max_length=40)),
                ('seed', models.PositiveIntegerField()),
                ('statut', models.CharField(choices=[('en_cours', 'En cours'), ('termine', 'Terminé'), ('abandonne', 'Abandonné'), ('rejete', 'Rejeté')], default='en_cours', max_length=20)),
                ('started_at', models.DateTimeField(auto_now_add=True)),
                ('finished_at', models.DateTimeField(blank=True, null=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('client_duration_ms', models.PositiveIntegerField(default=0)),
                ('sim_days', models.PositiveSmallIntegerField(default=0)),
                ('advisor', models.CharField(blank=True, default='', max_length=10)),
                ('kpis', models.JSONField(blank=True, default=dict)),
                ('events', models.JSONField(blank=True, default=dict)),
                ('commands', models.JSONField(blank=True, default=list)),
                ('player_commands', models.PositiveIntegerField(default=0)),
                ('stars_mask', models.PositiveSmallIntegerField(default=0)),
                ('new_stars_mask', models.PositiveSmallIntegerField(default=0)),
                ('score', models.PositiveIntegerField(default=0)),
                ('xp_etoiles', models.PositiveIntegerField(default=0)),
                ('xp_pratique', models.PositiveIntegerField(default=0)),
                ('xp_bonus', models.PositiveIntegerField(default=0)),
                ('xp_gagne', models.PositiveIntegerField(default=0)),
                ('rewards_processed', models.BooleanField(default=False)),
                ('quality_tier', models.CharField(blank=True, default='', max_length=12)),
                ('client_version', models.CharField(blank=True, default='', max_length=20)),
                ('rejected_reason', models.CharField(blank=True, default='', max_length=120)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='manager_runs', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Partie Gestionnaire',
                'verbose_name_plural': 'Parties Gestionnaire',
                'db_table': 'game3d_manager_runs',
                'ordering': ['-started_at'],
                'indexes': [models.Index(fields=['user', 'scenario', '-started_at'], name='g3d_mgr_run_user_sc_idx')],
            },
        ),
        migrations.RunPython(seed_manager_badges, unseed_manager_badges),
    ]
