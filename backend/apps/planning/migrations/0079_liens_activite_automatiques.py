from django.db import migrations

# (table, colonne planning, colonne activité)
LIENS = [
    ('planningdetails', 'planning_id', 'activite_id'),
    ('paiements_forfaitaires', 'planning_id', 'activite_id'),
    ('bons_livraison', 'planning_id', 'activite_id'),
    ('planning_pieces', 'planning_id', 'activite_id'),
    ('pointages_gps', 'planning_id', 'activite_id'),
    ('indemnites', 'planning_id', 'activite_id'),
    ('recuperations', 'planning_travail_id', 'activite_travail_id'),
    ('recuperations', 'planning_recup_id', 'activite_recup_id'),
    ('actions_correctives', 'planning_genere_id', 'activite_generee_id'),
]

FONCTION_SQL = r"""
-- Pendant la bascule, les pages écrivent encore planning_id ; l'activité porte le même UUID (D4).
-- Le lien vers l'activité est donc rempli automatiquement quand l'UUID est dans le registre.
CREATE OR REPLACE FUNCTION lien_activite_depuis_planning() RETURNS trigger AS $$
DECLARE
    col_planning text := TG_ARGV[0];
    col_activite text := TG_ARGV[1];
    v_planning uuid;
    v_activite uuid;
    j jsonb := to_jsonb(NEW);
BEGIN
    v_planning := (j ->> col_planning)::uuid;
    v_activite := (j ->> col_activite)::uuid;
    IF v_planning IS NOT NULL AND v_activite IS DISTINCT FROM v_planning
       AND (v_activite IS NULL OR TG_OP = 'UPDATE')
       AND EXISTS (SELECT 1 FROM activite_registre WHERE id = v_planning) THEN
        NEW := jsonb_populate_record(NEW, jsonb_build_object(col_activite, v_planning));
    ELSIF v_planning IS NULL AND TG_OP = 'UPDATE' AND (to_jsonb(OLD) ->> col_planning) IS NOT NULL
          AND v_activite::text = (to_jsonb(OLD) ->> col_planning) THEN
        -- planning retiré : retirer aussi l'activité qui en venait
        NEW := jsonb_populate_record(NEW, jsonb_build_object(col_activite, NULL));
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def _triggers():
    return '\n'.join(
        f"CREATE TRIGGER {t}_{a}_auto BEFORE INSERT OR UPDATE OF {p} ON {t} "
        f"FOR EACH ROW EXECUTE FUNCTION lien_activite_depuis_planning('{p}', '{a}');"
        for t, p, a in LIENS)


def _reverse():
    return '\n'.join(f'DROP TRIGGER IF EXISTS {t}_{a}_auto ON {t};' for t, p, a in LIENS) + \
        '\nDROP FUNCTION IF EXISTS lien_activite_depuis_planning();'


class Migration(migrations.Migration):
    """Refonte du planning, phase 7a : lien vers l'activité rempli automatiquement depuis planning_id.

    Additive (une fonction, des triggers). Ne modifie aucune ligne existante.
    """

    dependencies = [
        ('planning', '0078_miroir_activites_vers_plannings'),
        ('billing', '0109_paiementforfaitaire_activite'),
        ('employees', '0090_recuperation_activites'),
        ('inspections', '0018_actioncorrective_activite_generee'),
    ]

    operations = [
        migrations.RunSQL(FONCTION_SQL + _triggers(), _reverse()),
    ]
