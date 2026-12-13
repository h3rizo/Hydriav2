import importlib

from django.db import migrations

# Version d'origine (0073) du contrôle, pour le retour arrière.
_M0073 = importlib.import_module('apps.planning.migrations.0073_occupation')
CONTROLE_0073_SQL = _M0073.TRIGGER_SQL.split('CREATE TRIGGER')[0]

# Correctif du contrôle de chevauchement : avec INSERT ... ON CONFLICT, PostgreSQL exécute le
# trigger BEFORE INSERT avant de détecter le doublon ; la ligne existante de la même activité
# et du même employé ne doit pas compter comme un conflit.
CONTROLE_CORRIGE_SQL = r"""
CREATE OR REPLACE FUNCTION occupation_controle_chevauchement() RETURNS trigger AS $$
DECLARE
    conflit RECORD;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('occupation:' || NEW.employe_id::text, 0));
    SELECT o.id, o.type_activite, o.nature, o.periode INTO conflit
      FROM occupation o
     WHERE o.employe_id = NEW.employe_id
       AND o.id <> NEW.id
       AND NOT (o.source_table = NEW.source_table AND o.source_id = NEW.source_id)
       AND o.periode && NEW.periode
       AND (o.nature = 'absence' OR NEW.nature = 'absence')
     LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION USING
            ERRCODE = '23P01',
            MESSAGE = format('Chevauchement interdit : %s (%s) déjà prévu sur %s pour cet employé',
                             conflit.type_activite, conflit.nature, conflit.periode),
            DETAIL = format('occupation_id=%s', conflit.id),
            CONSTRAINT = 'occupation_absence_travail';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

TABLES = [
    'reparations', 'activites_suivi_ouvrage', 'activites_chantier', 'activites_conge',
    'activites_recouvrement', 'activites_entretien', 'activites_rehabilitation', 'activites_hors_ouvrage',
]

FONCTIONS_SQL = r"""
-- Recalcule la ligne d'occupation d'un employé pour une activité.
-- Pas d'occupation si l'activité n'existe pas, n'a pas de date, est annulée ou reportée,
-- ou si l'employé est marqué absent (is_present = false).
CREATE OR REPLACE FUNCTION occupation_rafraichir(p_table text, p_activite uuid, p_employe uuid)
RETURNS void AS $$
DECLARE
    v_debut timestamptz;
    v_fin timestamptz;
    v_statut text;
    v_type text;
    v_present boolean;
BEGIN
    IF p_table = 'reparations' THEN
        SELECT date_debut_travaux, date_fin_travaux, statut, 'reparation'
          INTO v_debut, v_fin, v_statut, v_type FROM reparations WHERE id = p_activite;
    ELSIF p_table = 'activites_conge' THEN
        SELECT date_debut, date_fin, statut, type_absence
          INTO v_debut, v_fin, v_statut, v_type FROM activites_conge WHERE id = p_activite;
    ELSIF p_table IN ('activites_suivi_ouvrage', 'activites_chantier', 'activites_recouvrement',
                      'activites_entretien', 'activites_rehabilitation', 'activites_hors_ouvrage') THEN
        EXECUTE format('SELECT date_debut, date_fin, statut FROM %I WHERE id = $1', p_table)
           INTO v_debut, v_fin, v_statut USING p_activite;
        v_type := CASE p_table
            WHEN 'activites_suivi_ouvrage' THEN 'suivi_ouvrage'
            WHEN 'activites_chantier' THEN 'chantier'
            WHEN 'activites_recouvrement' THEN 'recouvrement'
            WHEN 'activites_entretien' THEN 'entretien'
            WHEN 'activites_rehabilitation' THEN 'rehabilitation'
            ELSE 'hors_ouvrage' END;
    ELSE
        RAISE EXCEPTION 'occupation_rafraichir : table inconnue %', p_table;
    END IF;

    SELECT is_present INTO v_present FROM activite_employe
     WHERE activite_table = p_table AND activite_id = p_activite AND employe_id = p_employe;

    IF v_debut IS NULL OR v_present IS NOT TRUE
       OR coalesce(v_statut, '') IN ('annule', 'annulee', 'reporte', 'reportee') THEN
        DELETE FROM occupation
         WHERE source_table = p_table AND source_id = p_activite AND employe_id = p_employe;
        RETURN;
    END IF;

    -- Réparation encore ouverte (pas de date de fin) : une journée.
    v_fin := coalesce(v_fin, v_debut + interval '1 day');

    INSERT INTO occupation (id, employe_id, periode, nature, type_activite, source_table, source_id,
                            created_at, updated_at)
    VALUES (gen_random_uuid(), p_employe, tstzrange(v_debut, v_fin, '[)'),
            CASE WHEN p_table = 'activites_conge' THEN 'absence' ELSE 'travail' END,
            v_type, p_table, p_activite, now(), now())
    ON CONFLICT (source_table, source_id, employe_id) DO UPDATE
       SET periode = EXCLUDED.periode, nature = EXCLUDED.nature,
           type_activite = EXCLUDED.type_activite, updated_at = now()
     WHERE occupation.periode IS DISTINCT FROM EXCLUDED.periode
        OR occupation.nature IS DISTINCT FROM EXCLUDED.nature
        OR occupation.type_activite IS DISTINCT FROM EXCLUDED.type_activite;
END;
$$ LANGUAGE plpgsql;

-- Liaison activité-employé -> occupation.
CREATE OR REPLACE FUNCTION activite_employe_vers_occupation() RETURNS trigger AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'UPDATE') THEN
        IF TG_OP = 'DELETE' OR OLD.activite_table <> NEW.activite_table
           OR OLD.activite_id <> NEW.activite_id OR OLD.employe_id <> NEW.employe_id THEN
            DELETE FROM occupation
             WHERE source_table = OLD.activite_table AND source_id = OLD.activite_id
               AND employe_id = OLD.employe_id;
        END IF;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        PERFORM occupation_rafraichir(NEW.activite_table, NEW.activite_id, NEW.employe_id);
        RETURN NEW;
    END IF;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;

-- Activité -> titulaire dans activite_employe, puis recalcul des occupations de l'activité.
CREATE OR REPLACE FUNCTION activite_vers_activite_employe() RETURNS trigger AS $$
DECLARE
    v_col text := CASE WHEN TG_TABLE_NAME = 'reparations' THEN 'assigne_a_id' ELSE 'employe_id' END;
    v_titulaire uuid;
    r RECORD;
BEGIN
    IF TG_OP = 'DELETE' THEN
        DELETE FROM activite_employe WHERE activite_table = TG_TABLE_NAME AND activite_id = OLD.id;
        RETURN OLD;
    END IF;

    v_titulaire := (to_jsonb(NEW) ->> v_col)::uuid;
    DELETE FROM activite_employe
     WHERE activite_table = TG_TABLE_NAME AND activite_id = NEW.id AND role = 'titulaire'
       AND employe_id IS DISTINCT FROM v_titulaire;
    IF v_titulaire IS NOT NULL THEN
        INSERT INTO activite_employe (id, activite_table, activite_id, employe_id, role, is_present,
                                      created_at, updated_at)
        VALUES (gen_random_uuid(), TG_TABLE_NAME, NEW.id, v_titulaire, 'titulaire', true, now(), now())
        ON CONFLICT (activite_table, activite_id, employe_id) DO UPDATE
           SET role = 'titulaire', updated_at = now()
         WHERE activite_employe.role <> 'titulaire';
    END IF;

    -- Dates, statut ou type changés : recalcul pour tous les employés de l'activité.
    FOR r IN SELECT employe_id FROM activite_employe
              WHERE activite_table = TG_TABLE_NAME AND activite_id = NEW.id LOOP
        PERFORM occupation_rafraichir(TG_TABLE_NAME, NEW.id, r.employe_id);
    END LOOP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Reconstruit toute la table occupation (contrôle, ou après un chargement en masse).
-- Renvoie le nombre de lignes d'occupation après reconstruction.
CREATE OR REPLACE FUNCTION occupation_resynchroniser() RETURNS bigint AS $$
DECLARE
    r RECORD;
BEGIN
    DELETE FROM occupation o
     WHERE NOT EXISTS (SELECT 1 FROM activite_employe ae
                        WHERE ae.activite_table = o.source_table AND ae.activite_id = o.source_id
                          AND ae.employe_id = o.employe_id);
    FOR r IN SELECT activite_table, activite_id, employe_id FROM activite_employe LOOP
        PERFORM occupation_rafraichir(r.activite_table, r.activite_id, r.employe_id);
    END LOOP;
    RETURN (SELECT count(*) FROM occupation);
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER activite_employe_vers_occupation
    AFTER INSERT OR UPDATE OR DELETE ON activite_employe
    FOR EACH ROW EXECUTE FUNCTION activite_employe_vers_occupation();
"""


def _triggers_activites():
    return '\n'.join(
        f'CREATE TRIGGER {t}_vers_activite_employe AFTER INSERT OR UPDATE OR DELETE ON {t} '
        f'FOR EACH ROW EXECUTE FUNCTION activite_vers_activite_employe();'
        for t in TABLES)


def _reverse():
    drops = '\n'.join(f'DROP TRIGGER IF EXISTS {t}_vers_activite_employe ON {t};' for t in TABLES)
    return drops + """
DROP TRIGGER IF EXISTS activite_employe_vers_occupation ON activite_employe;
DROP FUNCTION IF EXISTS occupation_resynchroniser();
DROP FUNCTION IF EXISTS activite_vers_activite_employe();
DROP FUNCTION IF EXISTS activite_employe_vers_occupation();
DROP FUNCTION IF EXISTS occupation_rafraichir(text, uuid, uuid);
"""


class Migration(migrations.Migration):
    """Refonte du planning, phase 4 : synchronisation automatique vers la table occupation.

    activité (titulaire) -> activite_employe -> occupation, par triggers PostgreSQL :
    aucun chemin d'écriture (vue Django, SQL brut, API mobile) ne peut l'oublier.
    Purement additive : des fonctions et des triggers, aucune donnée modifiée.
    """

    dependencies = [
        ('planning', '0074_activites_metier'),
    ]

    operations = [
        migrations.RunSQL(CONTROLE_CORRIGE_SQL, CONTROLE_0073_SQL),
        migrations.RunSQL(FONCTIONS_SQL + _triggers_activites(), _reverse()),
    ]
