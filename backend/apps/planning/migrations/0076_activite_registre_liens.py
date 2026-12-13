import django.db.models.deletion
from django.db import migrations, models

TABLES = ['reparations','activites_suivi_ouvrage','activites_chantier','activites_conge','activites_recouvrement','activites_entretien','activites_rehabilitation','activites_hors_ouvrage']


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


REGISTRE_SQL = """
CREATE OR REPLACE FUNCTION activite_registre_sync() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- Pas de ON CONFLICT : un même UUID dans deux tables d'activités est une erreur.
        INSERT INTO activite_registre (id, activite_table, created_at) VALUES (NEW.id, TG_TABLE_NAME, now());
        RETURN NEW;
    END IF;
    DELETE FROM activite_registre WHERE id = OLD.id;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;
""" + '\n'.join(
    f"INSERT INTO activite_registre (id, activite_table, created_at) SELECT id, '{t}', now() FROM {t} "
    f"ON CONFLICT (id) DO NOTHING;\n"
    f"CREATE TRIGGER {t}_registre AFTER INSERT OR DELETE ON {t} "
    f"FOR EACH ROW EXECUTE FUNCTION activite_registre_sync();"
    for t in TABLES)

REGISTRE_REVERSE_SQL = '\n'.join(f'DROP TRIGGER IF EXISTS {t}_registre ON {t};' for t in TABLES) + \
    '\nDROP FUNCTION IF EXISTS activite_registre_sync();'


class Migration(migrations.Migration):
    """Refonte du planning, phase 5 : registre des activités + liens activite_id (tables du module planning).

    Additive : une table (activite_registre), des triggers, des colonnes facultatives.
    Règles en base : détails et bons de livraison protégés (RESTRICT), pièces supprimées
    avec l'activité (CASCADE), indemnités et pointages GPS détachés (SET NULL).
    """

    dependencies = [
        ('planning', '0075_occupation_synchronisation'),
    ]

    operations = [
        migrations.CreateModel(
            name='ActiviteRegistre',
            fields=[
                ('id', models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ('activite_table', models.CharField(choices=[('reparations', 'Réparation'), ('activites_suivi_ouvrage', 'Suivi ouvrage'), ('activites_chantier', 'Chantier'), ('activites_conge', 'Absence'), ('activites_recouvrement', 'Recouvrement'), ('activites_entretien', 'Entretien'), ('activites_rehabilitation', 'Réhabilitation'), ('activites_hors_ouvrage', 'Hors ouvrage')], max_length=40)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'verbose_name': 'Activité (registre)',
                'verbose_name_plural': 'Activités (registre)',
                'db_table': 'activite_registre',
            },
        ),
        migrations.RunSQL(REGISTRE_SQL, REGISTRE_REVERSE_SQL),
        migrations.AddField(model_name='planningdetail', name='activite',
                            field=models.ForeignKey(blank=True, db_column='activite_id', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='planningdetails', to='planning.activiteregistre', verbose_name="Activité")),
        migrations.AddField(model_name='planningpiece', name='activite',
                            field=models.ForeignKey(blank=True, db_column='activite_id', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='pieces', to='planning.activiteregistre', verbose_name="Activité")),
        migrations.AddField(model_name='bonlivraison', name='activite',
                            field=models.ForeignKey(blank=True, db_column='activite_id', null=True, on_delete=django.db.models.deletion.PROTECT, related_name='bons_livraison', to='planning.activiteregistre', verbose_name="Activité")),
        migrations.AddField(model_name='indemnite', name='activite',
                            field=models.ForeignKey(blank=True, db_column='activite_id', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='indemnites', to='planning.activiteregistre', verbose_name="Activité")),
        migrations.AddField(model_name='pointagegps', name='activite',
                            field=models.ForeignKey(blank=True, db_column='activite_id', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='pointages_gps', to='planning.activiteregistre', verbose_name="Activité")),
        migrations.RunSQL(
            _fk_sql('planningdetails', 'activite_id', 'RESTRICT')
            + _fk_sql('bons_livraison', 'activite_id', 'RESTRICT')
            + _fk_sql('planning_pieces', 'activite_id', 'CASCADE')
            + _fk_sql('indemnites', 'activite_id', 'SET NULL')
            + _fk_sql('pointages_gps', 'activite_id', 'SET NULL'),
            migrations.RunSQL.noop),
    ]
