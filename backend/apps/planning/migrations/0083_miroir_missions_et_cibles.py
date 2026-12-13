import importlib

from django.db import migrations

_M0078 = importlib.import_module('apps.planning.migrations.0078_miroir_activites_vers_plannings')
FONCTION_0078 = _M0078.MIROIR_SQL[_M0078.MIROIR_SQL.index('CREATE OR REPLACE FUNCTION activite_vers_planning()'):
                                   _M0078.MIROIR_SQL.index('-- Participants')]

# Même fonction, avec la mission parente et la phase (colonnes ajoutées en 0082).
FONCTION_0083 = FONCTION_0078.replace(
    "cible_equipement_id, cible_point_eau_id, prevu_matinee, prevu_apres_midi, prevu_nuitee)",
    "cible_equipement_id, cible_point_eau_id, prevu_matinee, prevu_apres_midi, prevu_nuitee,\n"
    "                           reparation_parente_id, phase_id)",
).replace(
    "NEW.prevu_matinee, NEW.prevu_apres_midi, NEW.prevu_nuitee)",
    "NEW.prevu_matinee, NEW.prevu_apres_midi, NEW.prevu_nuitee,\n"
    "            (j ->> 'activite_parente_id')::uuid, (j ->> 'phase_id')::uuid)",
).replace(
    "prevu_nuitee = EXCLUDED.prevu_nuitee;",
    "prevu_nuitee = EXCLUDED.prevu_nuitee, reparation_parente_id = EXCLUDED.reparation_parente_id,\n"
    "        phase_id = EXCLUDED.phase_id;",
)
assert FONCTION_0083.count('phase_id') == 4, 'remplacement incomplet'

TABLES = {'activites_suivi_ouvrage': 'suiviouvrage', 'activites_recouvrement': 'recouvrement',
          'activites_hors_ouvrage': 'horsouvrage'}


def _reprise():
    """Cibles et composants repris de plannings pour les 3 tables qui n'en avaient pas (phase 6 :
    ils avaient été notés dans la remarque). Missions et phases : aucune dans les données migrées."""
    sql = []
    for t, col in TABLES.items():
        sql.append(f"UPDATE {t} a SET cible_equipement_id = p.cible_equipement_id, cible_point_eau_id = p.cible_point_eau_id "
                   f"FROM plannings p WHERE p.id = a.id AND a.cible_equipement_id IS NULL AND a.cible_point_eau_id IS NULL "
                   f"AND (p.cible_equipement_id IS NOT NULL OR p.cible_point_eau_id IS NOT NULL);")
        sql.append(f"INSERT INTO {t}_composants_equipement ({col}_id, composanttypeequipement_id) "
                   f"SELECT c.planning_id, c.composanttypeequipement_id FROM plannings_composants_equipement c "
                   f"JOIN {t} a ON a.id = c.planning_id ON CONFLICT DO NOTHING;")
        sql.append(f"INSERT INTO {t}_composants_point_eau ({col}_id, composanttypepointeau_id) "
                   f"SELECT c.planning_id, c.composanttypepointeau_id FROM plannings_composants_point_eau c "
                   f"JOIN {t} a ON a.id = c.planning_id ON CONFLICT DO NOTHING;")
    return '\n'.join(sql)


class Migration(migrations.Migration):
    """Refonte du planning, phase 7a : miroir avec mission parente et phase ; reprise des cibles
    et composants des tables suivi d'ouvrage, recouvrement et hors ouvrage. Additive."""

    dependencies = [
        ('planning', '0082_activites_cibles_missions'),
    ]

    operations = [
        migrations.RunSQL(FONCTION_0083 + _reprise(), FONCTION_0078),
    ]
