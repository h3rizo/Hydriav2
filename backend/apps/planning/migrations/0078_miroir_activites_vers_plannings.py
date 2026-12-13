from django.db import migrations

TABLES = [
    'activites_suivi_ouvrage', 'activites_chantier', 'activites_conge', 'activites_recouvrement',
    'activites_entretien', 'activites_rehabilitation', 'activites_hors_ouvrage',
]

MIROIR_SQL = r"""
-- Tables d'activités dont les écritures sont recopiées dans plannings / planning_employees
-- pendant la bascule (les lecteurs lisent encore plannings). Vide à la création : un module
-- est activé après la migration de ses données (commande planning_miroir --activer).
CREATE TABLE IF NOT EXISTS activite_tables_miroir (
    activite_table text PRIMARY KEY,
    active_depuis timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION activite_vers_planning() RETURNS trigger AS $$
DECLARE
    j jsonb;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM activite_tables_miroir WHERE activite_table = TG_TABLE_NAME) THEN
        RETURN coalesce(NEW, OLD);
    END IF;
    IF TG_OP = 'DELETE' THEN
        DELETE FROM planning_employees WHERE planning_id = OLD.id;
        DELETE FROM plannings WHERE id = OLD.id;
        RETURN OLD;
    END IF;
    j := to_jsonb(NEW);
    INSERT INTO plannings (id, date, remarque, datesignalementactivite, estvalide, debitmesure, bilan, suiteadonner,
                           created_at, updated_at, statut, employe_uuid_id, type_activite_uuid_id, ouvrage_uuid_id,
                           verification, commentaire_verification, photo, fiche_poste_id, priorite_suivi,
                           cible_equipement_id, cible_point_eau_id, prevu_matinee, prevu_apres_midi, prevu_nuitee)
    VALUES (NEW.id, NEW.date_debut, NEW.remarque, NEW.date_signalement, NEW.est_validee,
            (j ->> 'debit_mesure')::double precision, NEW.bilan, NEW.suite_a_donner,
            NEW.created_at, NEW.updated_at, NEW.statut, NEW.employe_id, NEW.type_activite_id, NEW.ouvrage_id,
            NEW.verification, NEW.commentaire_verification, NEW.photo, NEW.fiche_poste_id, NEW.priorite_suivi,
            (j ->> 'cible_equipement_id')::uuid, (j ->> 'cible_point_eau_id')::uuid,
            NEW.prevu_matinee, NEW.prevu_apres_midi, NEW.prevu_nuitee)
    ON CONFLICT (id) DO UPDATE SET
        date = EXCLUDED.date, remarque = EXCLUDED.remarque,
        datesignalementactivite = EXCLUDED.datesignalementactivite, estvalide = EXCLUDED.estvalide,
        debitmesure = EXCLUDED.debitmesure, bilan = EXCLUDED.bilan, suiteadonner = EXCLUDED.suiteadonner,
        updated_at = EXCLUDED.updated_at, statut = EXCLUDED.statut, employe_uuid_id = EXCLUDED.employe_uuid_id,
        type_activite_uuid_id = EXCLUDED.type_activite_uuid_id, ouvrage_uuid_id = EXCLUDED.ouvrage_uuid_id,
        verification = EXCLUDED.verification, commentaire_verification = EXCLUDED.commentaire_verification,
        photo = EXCLUDED.photo, fiche_poste_id = EXCLUDED.fiche_poste_id, priorite_suivi = EXCLUDED.priorite_suivi,
        cible_equipement_id = EXCLUDED.cible_equipement_id, cible_point_eau_id = EXCLUDED.cible_point_eau_id,
        prevu_matinee = EXCLUDED.prevu_matinee, prevu_apres_midi = EXCLUDED.prevu_apres_midi,
        prevu_nuitee = EXCLUDED.prevu_nuitee;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Participants (le titulaire est plannings.employe_uuid_id).
CREATE OR REPLACE FUNCTION activite_employe_vers_planning_employees() RETURNS trigger AS $$
DECLARE
    r RECORD;
BEGIN
    r := coalesce(NEW, OLD);
    IF NOT EXISTS (SELECT 1 FROM activite_tables_miroir WHERE activite_table = r.activite_table) THEN
        RETURN r;
    END IF;
    -- planning_employees n'a pas de contrainte unique (planning, employé) : suppression puis insertion.
    IF TG_OP IN ('DELETE', 'UPDATE') THEN
        DELETE FROM planning_employees WHERE planning_id = OLD.activite_id AND employee_id = OLD.employe_id;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') AND NEW.role = 'participant' THEN
        DELETE FROM planning_employees WHERE planning_id = NEW.activite_id AND employee_id = NEW.employe_id;
        INSERT INTO planning_employees (id, planning_id, employee_id, is_present, notes, created_at, updated_at)
        VALUES (NEW.id, NEW.activite_id, NEW.employe_id, NEW.is_present, coalesce(NEW.notes, ''),
                NEW.created_at, NEW.updated_at);
    END IF;
    RETURN r;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER activite_employe_vers_planning_employees
    AFTER INSERT OR UPDATE OR DELETE ON activite_employe
    FOR EACH ROW EXECUTE FUNCTION activite_employe_vers_planning_employees();
"""


def _triggers():
    return '\n'.join(
        f'CREATE TRIGGER {t}_vers_planning AFTER INSERT OR UPDATE OR DELETE ON {t} '
        f'FOR EACH ROW EXECUTE FUNCTION activite_vers_planning();' for t in TABLES)


def _reverse():
    return '\n'.join(f'DROP TRIGGER IF EXISTS {t}_vers_planning ON {t};' for t in TABLES) + """
DROP TRIGGER IF EXISTS activite_employe_vers_planning_employees ON activite_employe;
DROP FUNCTION IF EXISTS activite_employe_vers_planning_employees();
DROP FUNCTION IF EXISTS activite_vers_planning();
DROP TABLE IF EXISTS activite_tables_miroir;
"""


class Migration(migrations.Migration):
    """Refonte du planning, phase 7a : miroir des tables d'activités vers plannings pendant la bascule.

    Un module basculé écrit dans ses tables métier ; ses écritures sont recopiées dans plannings
    (même UUID) et planning_employees, pour que les lecteurs (calendrier, paie, site Rust...)
    fonctionnent sans modification jusqu'à la vue v_planning (phase 7b).
    Additive : une table de configuration (vide), des fonctions et des triggers.
    """

    dependencies = [
        ('planning', '0077_horsouvrage_activite_suivie'),
    ]

    operations = [
        migrations.RunSQL(MIROIR_SQL + _triggers(), _reverse()),
    ]
