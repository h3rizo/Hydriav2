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
    """Refonte du planning, phase 5 : liens des récupérations vers les activités (colonnes facultatives, SET NULL)."""

    dependencies = [
        ('employees', '0089_ficheposte_categorie_activite'),
        ('planning', '0076_activite_registre_liens'),
    ]

    operations = [
        migrations.AddField(model_name='recuperation', name='activite_travail',
                            field=models.ForeignKey(blank=True, db_column='activite_travail_id', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='recuperations_acquises', to='planning.activiteregistre', verbose_name="Activité du travail exceptionnel")),
        migrations.AddField(model_name='recuperation', name='activite_recup',
                            field=models.ForeignKey(blank=True, db_column='activite_recup_id', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='recuperations_effectuees', to='planning.activiteregistre', verbose_name="Activité de la récupération")),
        migrations.RunSQL(
            _fk_sql('recuperations', 'activite_travail_id', 'SET NULL')
            + _fk_sql('recuperations', 'activite_recup_id', 'SET NULL'),
            migrations.RunSQL.noop),
    ]
