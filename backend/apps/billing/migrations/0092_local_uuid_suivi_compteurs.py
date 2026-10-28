from django.db import migrations

TABLES = ('etalonnages_compteurs', 'rendez_vous_manques_releves')

# Le code serveur (et l'application Android) identifient un envoi par son local_uuid pour ne jamais
# l'enregistrer deux fois. Sur le serveur, la migration 0091 avait créé ces deux tables sans cette
# colonne : sans elle, tout envoi d'étalonnage ou de passage manqué échoue en erreur 500.
# Idempotent : sur une base où la colonne existe déjà (0091 récente), il ne fait rien.
AJOUTER = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = '{table}' AND column_name = 'local_uuid'
    ) THEN
        ALTER TABLE {table} ADD COLUMN local_uuid uuid NULL UNIQUE;
    END IF;
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0091_etalonnage_rendez_vous_manque'),
    ]

    operations = [
        migrations.RunSQL(sql=AJOUTER.format(table=table), reverse_sql=migrations.RunSQL.noop)
        for table in TABLES
    ]
