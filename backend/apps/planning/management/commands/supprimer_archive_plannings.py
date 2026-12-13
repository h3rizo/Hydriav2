"""Refonte du planning (lot 8) : suppression finale de l'ancienne table plannings et de ses annexes.

À lancer seulement après la migration planning/0088, une sauvegarde vérifiée de ces tables, et sur
accord explicite. Sans --confirmer : contrôles seulement (aucune écriture).

    python manage.py supprimer_archive_plannings              # contrôles
    python manage.py supprimer_archive_plannings --confirmer  # DROP
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder

TABLES = ['planning_employees', 'plannings_composants_equipement', 'plannings_composants_point_eau',
          'plannings', 'activite_tables_miroir']


class Command(BaseCommand):
    help = "Supprime les tables de l'ancien planning (plannings, planning_employees, composants, miroir)."

    def add_arguments(self, parser):
        parser.add_argument('--confirmer', action='store_true', help="Exécuter le DROP (sinon contrôles seulement).")

    def handle(self, *args, **options):
        if not MigrationRecorder.Migration.objects.filter(app='planning', name='0088_retrait_modele_planning').exists():
            raise CommandError("La migration planning/0088 n'est pas appliquée : suppression refusée.")
        with connection.cursor() as c:
            presentes = []
            for t in TABLES:
                c.execute("SELECT to_regclass(%s)", ['public.' + t])
                if c.fetchone()[0]:
                    presentes.append(t)
            if not presentes:
                self.stdout.write('[OK] Tables déjà supprimées.')
                return
            c.execute("""SELECT conrelid::regclass::text, conname FROM pg_constraint
                         WHERE contype = 'f' AND confrelid = ANY(%s::regclass[]) AND NOT conrelid = ANY(%s::regclass[])""",
                      [['public.' + t for t in presentes], ['public.' + t for t in presentes]])
            fk = c.fetchall()
            c.execute("""SELECT DISTINCT v.relname FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
                         JOIN pg_class v ON v.oid = r.ev_class
                         WHERE d.refobjid = ANY(%s::regclass[]) AND v.relname <> ALL(%s)""",
                      [['public.' + t for t in presentes], presentes])
            vues = [r[0] for r in c.fetchall()]
            c.execute("""SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid WHERE NOT t.tgisinternal
                         AND (pg_get_functiondef(p.oid) ~ 'plannings' OR pg_get_functiondef(p.oid) ~ 'planning_employees'
                              OR pg_get_functiondef(p.oid) ~ 'activite_tables_miroir')""")
            declencheurs = c.fetchone()[0]
            for t in presentes:
                c.execute(f'SELECT count(*) FROM public.{t}')
                self.stdout.write(f'[INFO] {t} : {c.fetchone()[0]} lignes')
        if fk or vues or declencheurs:
            raise CommandError(f"Dépendances restantes : FK {fk}, vues {vues}, déclencheurs {declencheurs}.")
        if not options['confirmer']:
            self.stdout.write('[INFO] Contrôles OK. Relancer avec --confirmer pour supprimer.')
            return
        with transaction.atomic(), connection.cursor() as c:
            for t in presentes:
                c.execute(f'DROP TABLE public.{t}')
                self.stdout.write(f'[OK] DROP TABLE {t}')
