from django.db import migrations

# Le modèle EtalonnageCompteur.compteur est facultatif (un abonné peut ne pas avoir de compteur enregistré,
# et l'application envoie alors un compteur_id vide), mais sur le serveur la colonne a été créée obligatoire :
# l'enregistrement d'un tel étalonnage échouait en erreur 500. Idempotent (sans effet si la colonne est déjà
# facultative) ; la table ne contient aucune ligne au moment de la correction.
SQL = "ALTER TABLE etalonnages_compteurs ALTER COLUMN compteur_id DROP NOT NULL"


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0092_local_uuid_suivi_compteurs'),
    ]

    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=migrations.RunSQL.noop),
    ]
