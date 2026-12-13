"""Refonte du planning (lot 4) : un seul pointage validé par activité et par type (arrivée / départ).

Remplace l'index unique partiel uniq_pointage_valide_par_creneau (planning_id, type_pointage) par le
même sur (activite_id, type_pointage). Accepté par l'utilisateur le 2026-12-13. Avant le VPS, vérifier
l'absence de doublons :
    SELECT activite_id, type_pointage, count(*) FROM pointages_gps
    WHERE statut_validation = 'valide' AND activite_id IS NOT NULL
    GROUP BY 1, 2 HAVING count(*) > 1;
"""
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):

    dependencies = [
        ('planning', '0085_registre_colonnes_communes'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='pointagegps',
            name='uniq_pointage_valide_par_creneau',
        ),
        migrations.AddConstraint(
            model_name='pointagegps',
            constraint=models.UniqueConstraint(
                fields=['activite', 'type_pointage'],
                condition=Q(statut_validation='valide'),
                name='uniq_pointage_valide_par_activite',
            ),
        ),
    ]
