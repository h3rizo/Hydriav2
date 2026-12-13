import django.db.models.deletion
from django.db import migrations, models

LIEN_SQL = r"""
UPDATE paiements_forfaitaires p SET recouvrement_id = p.activite_id
 WHERE p.activite_id IN (SELECT id FROM activites_recouvrement);

DO $fk$
DECLARE c text;
BEGIN
    SELECT conname INTO c FROM pg_constraint
     WHERE conrelid = 'paiements_forfaitaires'::regclass AND contype = 'f'
       AND conkey = ARRAY[(SELECT attnum FROM pg_attribute WHERE attrelid = 'paiements_forfaitaires'::regclass
                            AND attname = 'recouvrement_id')]::smallint[];
    IF c IS NOT NULL THEN
        EXECUTE format('ALTER TABLE paiements_forfaitaires DROP CONSTRAINT %I', c);
    END IF;
    ALTER TABLE paiements_forfaitaires ADD CONSTRAINT paiements_forfaitaires_recouvrement_fk_refonte
        FOREIGN KEY (recouvrement_id) REFERENCES activites_recouvrement(id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;
END
$fk$;

-- Pendant la bascule, les pages écrivent encore planning_id : quand c'est un recouvrement
-- (même UUID, D4), le lien recouvrement est rempli par la base.
DROP TRIGGER IF EXISTS paiements_forfaitaires_activite_id_auto ON paiements_forfaitaires;
CREATE OR REPLACE FUNCTION paiement_recouvrement_depuis_planning() RETURNS trigger AS $$
BEGIN
    IF NEW.planning_id IS NOT NULL
       AND (TG_OP = 'INSERT' OR NEW.planning_id IS DISTINCT FROM OLD.planning_id)
       AND EXISTS (SELECT 1 FROM activites_recouvrement WHERE id = NEW.planning_id) THEN
        NEW.recouvrement_id := NEW.planning_id;
    ELSIF NEW.planning_id IS NULL AND TG_OP = 'UPDATE' AND OLD.planning_id IS NOT NULL
          AND NEW.recouvrement_id = OLD.planning_id THEN
        NEW.recouvrement_id := NULL;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER paiements_forfaitaires_recouvrement_auto BEFORE INSERT OR UPDATE OF planning_id ON paiements_forfaitaires
    FOR EACH ROW EXECUTE FUNCTION paiement_recouvrement_depuis_planning();
"""

LIEN_REVERSE_SQL = r"""
DROP TRIGGER IF EXISTS paiements_forfaitaires_recouvrement_auto ON paiements_forfaitaires;
DROP FUNCTION IF EXISTS paiement_recouvrement_depuis_planning();
"""

ACTIVITE_REVERSE_SQL = r"""
UPDATE paiements_forfaitaires SET activite_id = recouvrement_id WHERE recouvrement_id IS NOT NULL;
CREATE TRIGGER paiements_forfaitaires_activite_id_auto BEFORE INSERT OR UPDATE OF planning_id ON paiements_forfaitaires
    FOR EACH ROW EXECUTE FUNCTION lien_activite_depuis_planning('planning_id', 'activite_id');
"""


class Migration(migrations.Migration):
    """Refonte du planning, lot 2 : le paiement forfaitaire est relié à l'activité de recouvrement
    (table activites_recouvrement), et non plus au registre de toutes les activités.

    Les paiements rattachés à une autre activité sont reclassés par la commande
    reclasser_recouvrements (à lancer après migrer_planning_activites, qui l'appelle).
    """

    dependencies = [
        ('billing', '0109_paiementforfaitaire_activite'),
        ('planning', '0084_deplacement_activite'),
    ]

    operations = [
        migrations.AddField(
            model_name='paiementforfaitaire', name='recouvrement',
            field=models.ForeignKey(blank=True, db_column='recouvrement_id', null=True,
                                    on_delete=django.db.models.deletion.PROTECT, related_name='paiements_forfaitaires',
                                    to='planning.recouvrement', verbose_name='Activité de recouvrement')),
        migrations.RunSQL(LIEN_SQL, LIEN_REVERSE_SQL),
        migrations.RunSQL(migrations.RunSQL.noop, ACTIVITE_REVERSE_SQL),
        migrations.RemoveField(model_name='paiementforfaitaire', name='activite'),
    ]
