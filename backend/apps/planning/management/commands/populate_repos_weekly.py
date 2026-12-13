"""
Commande Django pour peupler automatiquement les Repos (Samedi + Dimanche)
pour les employés salariés (non journaliers)

Usage:
    python manage.py populate_repos_weekly --start 2025-01-01 --end 2025-12-31
    python manage.py populate_repos_weekly --weeks 4  # 4 semaines à partir d'aujourd'hui
"""
from django.core.management.base import BaseCommand
from django.utils import timezone
from datetime import datetime, timedelta

from apps.employees.models import Employe
from apps.employees.utils_contrat import est_salarie
from apps.planning.services_absences import TZ, cibles, inscrire_absences


class Command(BaseCommand):
    help = 'Crée automatiquement les absences "Repos" (Sam+Dim) des employés salariés (table activites_conge)'

    def add_arguments(self, parser):
        parser.add_argument(
            '--start',
            type=str,
            help='Date de début (YYYY-MM-DD)'
        )
        parser.add_argument(
            '--end',
            type=str,
            help='Date de fin (YYYY-MM-DD)'
        )
        parser.add_argument(
            '--weeks',
            type=int,
            default=4,
            help='Nombre de semaines à partir d\'aujourd\'hui (défaut: 4)'
        )

    def handle(self, *args, **options):
        # Déterminer la période
        if options['start'] and options['end']:
            date_debut = datetime.strptime(options['start'], '%Y-%m-%d').date()
            date_fin = datetime.strptime(options['end'], '%Y-%m-%d').date()
        else:
            # Par défaut: 4 semaines à partir d'aujourd'hui (jour de Madagascar, pas le jour UTC)
            date_debut = timezone.now().astimezone(TZ).date()
            date_fin = date_debut + timedelta(weeks=options['weeks'])

        self.stdout.write(f"[INFO] Periode : {date_debut} -> {date_fin}")

        fiche, type_act = cibles('repos')
        employes_salaries = [e for e in Employe.objects.all() if est_salarie(e)]
        self.stdout.write(f"[INFO] {len(employes_salaries)} employe(s) salarie(s)")

        total_crees = 0
        total_existants = 0
        for employe in employes_salaries:
            res = inscrire_absences(employe, date_debut, date_fin, 'repos', est_validee=True,
                                    fiche_poste=fiche, type_activite=type_act,
                                    jours=lambda j: j.weekday() in (5, 6))
            total_crees += res.nb_crees
            total_existants += len(res.deja_occupes)
            if res.nb_crees:
                self.stdout.write(f"  [OK] {employe.nom_complet}: {res.nb_crees} repos cree(s)")

        self.stdout.write(self.style.SUCCESS(
            f"\n[OK] Termine : {total_crees} repos cree(s), {total_existants} jour(s) deja occupe(s)"
        ))
