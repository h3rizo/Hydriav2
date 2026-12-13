import django.db.models.deletion
from django.db import migrations, models

TABLES = ['reparations', 'activites_suivi_ouvrage', 'activites_chantier', 'activites_conge', 'activites_recouvrement',
          'activites_entretien', 'activites_rehabilitation', 'activites_hors_ouvrage']

FONCTION_SQL = r"""
CREATE OR REPLACE FUNCTION activite_registre_sync() RETURNS trigger AS $$
DECLARE
    j jsonb;
    v_debut timestamptz; v_fin timestamptz; v_emp uuid; v_ouv uuid; v_fiche uuid; v_type uuid;
    v_statut varchar(20); v_valid boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        -- Ancienne ligne d'une activité déplacée : le registre pointe déjà vers la nouvelle table.
        DELETE FROM activite_registre WHERE id = OLD.id AND activite_table = TG_TABLE_NAME;
        RETURN OLD;
    END IF;
    j := to_jsonb(NEW);
    v_debut := coalesce(j->>'date_debut', j->>'date_debut_travaux')::timestamptz;
    v_fin := coalesce(j->>'date_fin', j->>'date_fin_travaux')::timestamptz;
    v_emp := coalesce(j->>'employe_id', j->>'assigne_a_id')::uuid;
    v_ouv := (j->>'ouvrage_id')::uuid;
    v_fiche := (j->>'fiche_poste_id')::uuid;
    v_type := (j->>'type_activite_id')::uuid;
    v_valid := (j->>'est_validee')::boolean;
    v_statut := j->>'statut';
    IF TG_TABLE_NAME = 'reparations' THEN
        v_statut := CASE v_statut WHEN 'planifiee' THEN 'planifie' WHEN 'en_cours' THEN 'en_cours'
                       WHEN 'terminee' THEN 'termine' WHEN 'validee' THEN 'termine' WHEN 'annulee' THEN 'annule'
                       WHEN 'reportee' THEN 'reporte' ELSE v_statut END;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        UPDATE activite_registre SET date_debut = v_debut, date_fin = v_fin, employe_id = v_emp, ouvrage_id = v_ouv,
               fiche_poste_id = v_fiche, type_activite_id = v_type, statut = v_statut, est_validee = v_valid
         WHERE id = NEW.id AND activite_table = TG_TABLE_NAME;
        RETURN NEW;
    END IF;
    IF coalesce(current_setting('hydria.deplacement_activite', true), '') = 'on' THEN
        INSERT INTO activite_registre (id, activite_table, created_at, date_debut, date_fin, employe_id, ouvrage_id,
                                       fiche_poste_id, type_activite_id, statut, est_validee)
        VALUES (NEW.id, TG_TABLE_NAME, now(), v_debut, v_fin, v_emp, v_ouv, v_fiche, v_type, v_statut, v_valid)
        ON CONFLICT (id) DO UPDATE SET activite_table = EXCLUDED.activite_table, date_debut = EXCLUDED.date_debut,
            date_fin = EXCLUDED.date_fin, employe_id = EXCLUDED.employe_id, ouvrage_id = EXCLUDED.ouvrage_id,
            fiche_poste_id = EXCLUDED.fiche_poste_id, type_activite_id = EXCLUDED.type_activite_id,
            statut = EXCLUDED.statut, est_validee = EXCLUDED.est_validee;
    ELSE
        INSERT INTO activite_registre (id, activite_table, created_at, date_debut, date_fin, employe_id, ouvrage_id,
                                       fiche_poste_id, type_activite_id, statut, est_validee)
        VALUES (NEW.id, TG_TABLE_NAME, now(), v_debut, v_fin, v_emp, v_ouv, v_fiche, v_type, v_statut, v_valid);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def _triggers(evenements):
    return '\n'.join(
        f"DROP TRIGGER IF EXISTS {t}_registre ON {t};\n"
        f"CREATE TRIGGER {t}_registre AFTER {evenements} ON {t} FOR EACH ROW EXECUTE FUNCTION activite_registre_sync();"
        for t in TABLES)


def _remplir():
    sql = []
    for t in TABLES:
        rep = t == 'reparations'
        debut, fin, emp = (('date_debut_travaux', 'date_fin_travaux', 'assigne_a_id') if rep
                           else ('date_debut', 'date_fin', 'employe_id'))
        statut = ("CASE x.statut WHEN 'planifiee' THEN 'planifie' WHEN 'terminee' THEN 'termine' WHEN 'validee' THEN 'termine' "
                  "WHEN 'annulee' THEN 'annule' WHEN 'reportee' THEN 'reporte' ELSE x.statut END") if rep else 'x.statut'
        sql.append(f"UPDATE activite_registre r SET date_debut = x.{debut}, date_fin = x.{fin}, employe_id = x.{emp}, "
                   f"ouvrage_id = x.ouvrage_id, fiche_poste_id = x.fiche_poste_id, type_activite_id = x.type_activite_id, "
                   f"statut = {statut}, est_validee = x.est_validee FROM {t} x WHERE r.id = x.id AND r.activite_table = '{t}';")
    return '\n'.join(sql)


INDEX_SQL = """
CREATE INDEX IF NOT EXISTS activite_registre_date_debut_idx ON activite_registre (date_debut);
CREATE INDEX IF NOT EXISTS activite_registre_employe_idx ON activite_registre (employe_id, date_debut);
CREATE INDEX IF NOT EXISTS activite_registre_ouvrage_idx ON activite_registre (ouvrage_id, date_debut);
"""
INDEX_REVERSE_SQL = """
DROP INDEX IF EXISTS activite_registre_date_debut_idx;
DROP INDEX IF EXISTS activite_registre_employe_idx;
DROP INDEX IF EXISTS activite_registre_ouvrage_idx;
"""


class Migration(migrations.Migration):
    """Refonte du planning, lot 2 (décision A) : colonnes communes dans le registre des activités
    (date, titulaire, ouvrage, fiche, type, statut, validation), recopiées par trigger.

    Les détails comptables, bons de livraison, etc. lisent ainsi leur activité par une seule jointure,
    quelle que soit sa table. Remplissage des lignes existantes inclus.
    """

    dependencies = [
        ('planning', '0084_deplacement_activite'),
        ('employees', '__first__'),
        ('organization', '__first__'),
    ]

    operations = [
        migrations.AddField(model_name='activiteregistre', name='date_debut', field=models.DateTimeField(editable=False, null=True)),
        migrations.AddField(model_name='activiteregistre', name='date_fin', field=models.DateTimeField(editable=False, null=True)),
        migrations.AddField(model_name='activiteregistre', name='employe', field=models.ForeignKey(db_constraint=False, editable=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='employees.employe', verbose_name='Titulaire')),
        migrations.AddField(model_name='activiteregistre', name='ouvrage', field=models.ForeignKey(db_constraint=False, editable=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='organization.ouvrage')),
        migrations.AddField(model_name='activiteregistre', name='fiche_poste', field=models.ForeignKey(db_constraint=False, editable=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='employees.ficheposte')),
        migrations.AddField(model_name='activiteregistre', name='type_activite', field=models.ForeignKey(db_constraint=False, editable=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='planning.typeactivite')),
        migrations.AddField(model_name='activiteregistre', name='statut', field=models.CharField(editable=False, max_length=20, null=True)),
        migrations.AddField(model_name='activiteregistre', name='est_validee', field=models.BooleanField(editable=False, null=True)),
        migrations.RunSQL(FONCTION_SQL + _triggers('INSERT OR UPDATE OR DELETE') + _remplir() + INDEX_SQL,
                          _triggers('INSERT OR DELETE') + INDEX_REVERSE_SQL),
    ]
