import django.db.models.deletion
from django.db import migrations, models


def _fk_sql(table, col, action, ref='activite_registre'):
    """Remplace la clé étrangère créée par Django par une clé avec la règle ON DELETE voulue en base.

    Django 4.2 n'applique on_delete qu'en Python ; les suppressions faites par trigger
    (activité supprimée -> registre supprimé) doivent suivre la même règle en base.
    """
    return f"""
DO $fk$
DECLARE c text;
BEGIN
    SELECT conname INTO c FROM pg_constraint
     WHERE conrelid = '{table}'::regclass AND contype = 'f'
       AND conkey = ARRAY[(SELECT attnum FROM pg_attribute
                            WHERE attrelid = '{table}'::regclass AND attname = '{col}')]::smallint[];
    IF c IS NOT NULL THEN
        EXECUTE format('ALTER TABLE {table} DROP CONSTRAINT %I', c);
    END IF;
    ALTER TABLE {table} ADD CONSTRAINT {table}_{col}_fk_refonte FOREIGN KEY ({col})
        REFERENCES {ref}(id) ON DELETE {action} DEFERRABLE INITIALLY DEFERRED;
END
$fk$;
"""


class Migration(migrations.Migration):
    """Refonte du planning, phase 5 : lien des paiements forfaitaires vers l'activité de recouvrement (colonne facultative, RESTRICT)."""

    dependencies = [
        ('billing', '0108_coupure_eau_motifs_debit_panne'),
        ('planning', '0076_activite_registre_liens'),
    ]

    operations = [
        migrations.AddField(model_name='paiementforfaitaire', name='activite',
                            field=models.ForeignKey(blank=True, db_column='activite_id', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='paiements_forfaitaires', to='planning.activiteregistre', verbose_name="Activité (recouvrement)")),
        migrations.RunSQL(
            _fk_sql('paiements_forfaitaires', 'activite_id', 'RESTRICT'),
            migrations.RunSQL.noop),
    ]
