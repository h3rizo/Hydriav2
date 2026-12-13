from django.db import migrations

MIROIR_SQL = r"""
-- Miroir reparations -> plannings (même UUID), avec les correspondances inverses de la migration
-- des données (phase 6) : statut, priorité, dates, titulaire (assigne_a), cibles.
CREATE OR REPLACE FUNCTION reparation_vers_planning() RETURNS trigger AS $$
DECLARE
    v_statut text;
    v_prio text;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM activite_tables_miroir WHERE activite_table = 'reparations') THEN
        RETURN coalesce(NEW, OLD);
    END IF;
    IF TG_OP = 'DELETE' THEN
        DELETE FROM planning_employees WHERE planning_id = OLD.id;
        DELETE FROM plannings WHERE id = OLD.id;
        RETURN OLD;
    END IF;
    v_statut := CASE NEW.statut WHEN 'en_cours' THEN 'en_cours' WHEN 'terminee' THEN 'termine'
                     WHEN 'validee' THEN 'termine' WHEN 'annulee' THEN 'annule' WHEN 'reportee' THEN 'reporte'
                     ELSE 'planifie' END;
    v_prio := CASE NEW.priorite WHEN 'basse' THEN 'basse' WHEN 'haute' THEN 'haute'
                   WHEN 'urgente' THEN 'critique' ELSE NULL END;
    INSERT INTO plannings (id, date, remarque, datesignalementactivite, estvalide, debitmesure, bilan, suiteadonner,
                           created_at, updated_at, statut, employe_uuid_id, type_activite_uuid_id, ouvrage_uuid_id,
                           verification, commentaire_verification, photo, fiche_poste_id, priorite_suivi,
                           cible_equipement_id, cible_point_eau_id, prevu_matinee, prevu_apres_midi, prevu_nuitee,
                           reparation_parente_id, phase_id)
    VALUES (NEW.id,
            coalesce(NEW.date_debut_travaux,
                     (NEW.date_prevue::timestamp AT TIME ZONE 'Indian/Antananarivo'), NEW.date_signalement),
            NEW.remarque, NEW.date_signalement, NEW.est_validee, NEW.debit_mesure, NEW.bilan, NEW.suite_a_donner,
            NEW.created_at, NEW.updated_at, v_statut, NEW.assigne_a_id, NEW.type_activite_id, NEW.ouvrage_id,
            NEW.verification, NEW.commentaire_verification, NEW.photos, NEW.fiche_poste_id, v_prio,
            NEW.equipement_id, NEW.point_eau_id, NEW.prevu_matinee, NEW.prevu_apres_midi, NEW.prevu_nuitee,
            NEW.reparation_parente_id, NEW.phase_id)
    ON CONFLICT (id) DO UPDATE SET
        date = EXCLUDED.date, remarque = EXCLUDED.remarque,
        datesignalementactivite = EXCLUDED.datesignalementactivite, estvalide = EXCLUDED.estvalide,
        debitmesure = EXCLUDED.debitmesure, bilan = EXCLUDED.bilan, suiteadonner = EXCLUDED.suiteadonner,
        updated_at = EXCLUDED.updated_at,
        -- « planifiee » regroupait planifie et vide : garder la valeur d'origine dans ces deux cas
        statut = CASE WHEN EXCLUDED.statut = 'planifie' AND (plannings.statut IS NULL OR plannings.statut = 'planifie')
                      THEN plannings.statut ELSE EXCLUDED.statut END,
        employe_uuid_id = EXCLUDED.employe_uuid_id, type_activite_uuid_id = EXCLUDED.type_activite_uuid_id,
        ouvrage_uuid_id = EXCLUDED.ouvrage_uuid_id, verification = EXCLUDED.verification,
        commentaire_verification = EXCLUDED.commentaire_verification, photo = EXCLUDED.photo,
        fiche_poste_id = EXCLUDED.fiche_poste_id,
        -- « moyenne » regroupait normale et vide : garder la valeur d'origine dans ces deux cas
        priorite_suivi = CASE WHEN EXCLUDED.priorite_suivi IS NOT NULL THEN EXCLUDED.priorite_suivi
                              WHEN plannings.priorite_suivi IN ('basse', 'haute', 'critique') THEN 'normale'
                              ELSE plannings.priorite_suivi END,
        cible_equipement_id = EXCLUDED.cible_equipement_id, cible_point_eau_id = EXCLUDED.cible_point_eau_id,
        prevu_matinee = EXCLUDED.prevu_matinee, prevu_apres_midi = EXCLUDED.prevu_apres_midi,
        prevu_nuitee = EXCLUDED.prevu_nuitee, reparation_parente_id = EXCLUDED.reparation_parente_id,
        phase_id = EXCLUDED.phase_id;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER reparations_vers_planning AFTER INSERT OR UPDATE OR DELETE ON reparations
    FOR EACH ROW EXECUTE FUNCTION reparation_vers_planning();
"""

REVERSE_SQL = """
DROP TRIGGER IF EXISTS reparations_vers_planning ON reparations;
DROP FUNCTION IF EXISTS reparation_vers_planning();
"""


class Migration(migrations.Migration):
    """Refonte du planning, phase 7a : miroir de la table reparations vers plannings (additive)."""

    dependencies = [
        ('planning', '0079_liens_activite_automatiques'),
    ]

    operations = [
        migrations.RunSQL(MIROIR_SQL, REVERSE_SQL),
    ]
