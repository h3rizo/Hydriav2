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
    """Refonte du planning, phase 5 : vrai lien fiche de stock -> bon de livraison (remplace le repère dans les notes ; SET NULL)."""

    dependencies = [
        ('inventory', '1019_alter_fichestock_operation_type_and_more'),
        ('planning', '0076_activite_registre_liens'),
    ]

    operations = [
        migrations.AddField(model_name='fichestock', name='bon_livraison',
                            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='lignes_fiche_stock', to='planning.bonlivraison', verbose_name="Bon de livraison")),
        migrations.RunSQL(
            _fk_sql('fiches_stock', 'bon_livraison_id', 'SET NULL', ref='bons_livraison'),
            migrations.RunSQL.noop),
    ]
