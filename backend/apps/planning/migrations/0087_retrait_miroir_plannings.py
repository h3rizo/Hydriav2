"""Refonte du planning (lot 8, 1/2) : retrait du miroir activités -> plannings.

Supprime les déclencheurs qui recopiaient les tables métier dans `plannings` / `planning_employees`
(0078, 0080, 0083) et celui qui remplissait paiements_forfaitaires.recouvrement_id depuis planning_id
(0079). Les tables `plannings`, `planning_employees`, `plannings_composants_*` et
`activite_tables_miroir` sont CONSERVÉES (archive figée) : leur DROP n'a lieu que sur accord explicite.

Production : appliquer seulement APRÈS `migrer_planning_activites --appliquer` et le contrôle des
pertes (`migrate planning 0086` d'abord, migration des données, puis `migrate`).
"""
from django.db import migrations

TABLES_MIROIR = [
    'activites_chantier', 'activites_conge', 'activites_entretien', 'activites_hors_ouvrage',
    'activites_recouvrement', 'activites_rehabilitation', 'activites_suivi_ouvrage',
]

SQL = "\n".join(
    [f"DROP TRIGGER IF EXISTS {t}_vers_planning ON {t};" for t in TABLES_MIROIR]
    + [
        "DROP TRIGGER IF EXISTS reparations_vers_planning ON reparations;",
        "DROP TRIGGER IF EXISTS activite_employe_vers_planning_employees ON activite_employe;",
        "DROP TRIGGER IF EXISTS paiements_forfaitaires_recouvrement_auto ON paiements_forfaitaires;",
        "DROP FUNCTION IF EXISTS activite_vers_planning() CASCADE;",
        "DROP FUNCTION IF EXISTS reparation_vers_planning() CASCADE;",
        "DROP FUNCTION IF EXISTS activite_employe_vers_planning_employees() CASCADE;",
        "DROP FUNCTION IF EXISTS paiement_recouvrement_depuis_planning() CASCADE;",
    ]
)


class Migration(migrations.Migration):

    dependencies = [
        ('planning', '0086_pointage_unique_par_activite'),
    ]

    operations = [
        # Irréversible : le miroir n'est pas recréé (revenir à 0086 ne remet pas la copie vers plannings).
        migrations.RunSQL(SQL, reverse_sql=migrations.RunSQL.noop),
    ]
