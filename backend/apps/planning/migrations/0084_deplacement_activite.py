import importlib

from django.db import migrations

_M0080 = importlib.import_module('apps.planning.migrations.0080_miroir_reparations')
_M0083 = importlib.import_module('apps.planning.migrations.0083_miroir_missions_et_cibles')

# Une activité « déplacée » vit désormais dans une autre table (registre mis à jour) : la suppression
# de l'ancienne ligne ne doit retirer ni l'entrée du registre ni la ligne plannings miroir
# (sinon les détails comptables partiraient en cascade).
GARDE = """    IF TG_OP = 'DELETE' AND EXISTS (SELECT 1 FROM activite_registre
                                     WHERE id = OLD.id AND activite_table <> TG_TABLE_NAME) THEN
        RETURN OLD;
    END IF;
"""
ANCRE = "    IF TG_OP = 'DELETE' THEN\n        DELETE FROM planning_employees WHERE planning_id = OLD.id;"


def _avec_garde(fonction):
    assert fonction.count(ANCRE) == 1, 'ancre du miroir introuvable'
    return fonction.replace(ANCRE, GARDE + ANCRE)


REGISTRE_SQL = r"""
-- Déplacement d'une activité vers une autre table (même UUID) : la session pose
-- SET LOCAL hydria.deplacement_activite = 'on' ; l'insertion dans la nouvelle table met alors
-- le registre à jour au lieu d'échouer. Hors déplacement, un même UUID dans deux tables reste refusé.
CREATE OR REPLACE FUNCTION activite_registre_sync() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF coalesce(current_setting('hydria.deplacement_activite', true), '') = 'on' THEN
            INSERT INTO activite_registre (id, activite_table, created_at) VALUES (NEW.id, TG_TABLE_NAME, now())
            ON CONFLICT (id) DO UPDATE SET activite_table = EXCLUDED.activite_table;
        ELSE
            INSERT INTO activite_registre (id, activite_table, created_at) VALUES (NEW.id, TG_TABLE_NAME, now());
        END IF;
        RETURN NEW;
    END IF;
    -- Ancienne ligne d'une activité déplacée : le registre pointe déjà vers la nouvelle table.
    DELETE FROM activite_registre WHERE id = OLD.id AND activite_table = TG_TABLE_NAME;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;
"""

REGISTRE_REVERSE_SQL = r"""
CREATE OR REPLACE FUNCTION activite_registre_sync() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO activite_registre (id, activite_table, created_at) VALUES (NEW.id, TG_TABLE_NAME, now());
        RETURN NEW;
    END IF;
    DELETE FROM activite_registre WHERE id = OLD.id;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;
"""


def _fonction_reparations():
    src = _M0080.__dict__
    for v in src.values():
        if isinstance(v, str) and 'CREATE OR REPLACE FUNCTION reparation_vers_planning()' in v:
            debut = v.index('CREATE OR REPLACE FUNCTION reparation_vers_planning()')
            fin = v.index('$$ LANGUAGE plpgsql;', debut) + len('$$ LANGUAGE plpgsql;')
            return v[debut:fin]
    raise RuntimeError('fonction reparation_vers_planning introuvable dans 0080')


F_ACTIVITES = _M0083.FONCTION_0083
F_REPARATIONS = _fonction_reparations()


class Migration(migrations.Migration):
    """Refonte du planning, lot 2 : déplacement d'une activité vers une autre table d'activités.

    Sert à reclasser en recouvrement les activités qui portent des paiements forfaitaires
    (commande reclasser_recouvrements). Fonctions seulement, aucune donnée modifiée.
    """

    dependencies = [
        ('planning', '0083_miroir_missions_et_cibles'),
    ]

    operations = [
        migrations.RunSQL(
            REGISTRE_SQL + _avec_garde(F_ACTIVITES) + '\n' + _avec_garde(F_REPARATIONS),
            REGISTRE_REVERSE_SQL + F_ACTIVITES + '\n' + F_REPARATIONS),
    ]
