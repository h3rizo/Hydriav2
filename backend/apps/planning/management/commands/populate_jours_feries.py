"""
Commande Django pour peupler automatiquement les jours feries
pour les employes salaries (non journaliers).

Refonte du planning (phase 7a) : une absence « ferie » par employe et par jour dans
`activites_conge`, reliee a `jours_feries` (source unique). Le ferie remplace un repos, un conge
ou une permission du meme jour, sans recuperation (D11, D15) ; un jour travaille est laisse tel quel.

Usage:
    python manage.py populate_jours_feries --year 2025
    python manage.py populate_jours_feries --year 2024 2025
"""
from datetime import date

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.employees.models import Employe
from apps.employees.utils_conges import get_jours_feries
from apps.employees.utils_contrat import est_salarie
from apps.planning.services_absences import cibles, inscrire_absences


class Command(BaseCommand):
    help = 'Cree automatiquement les absences "Jour ferie" pour les employes salaries'

    def add_arguments(self, parser):
        parser.add_argument(
            '--year',
            type=int,
            nargs='+',
            default=[timezone.now().year],
            help='Annee(s) a peupler (ex: 2024 2025)',
        )

    def handle(self, *args, **options):
        years = options['year']
        self.stdout.write(f"Annee(s): {', '.join(map(str, years))}")

        fiche, type_act = cibles('ferie')
        employes_salaries = [employe for employe in Employe.objects.all() if est_salarie(employe)]
        self.stdout.write(f"{len(employes_salaries)} employe(s) salarie(s) trouve(s)")

        total_crees = total_remplaces = total_occupes = 0
        for year in years:
            jours = sorted(get_jours_feries(year))
            if not jours:
                self.stdout.write(self.style.WARNING(f"Annee {year} sans jours feries configures"))
                continue
            self.stdout.write(f"\nAnnee {year}: {len(jours)} jours feries")
            for jour in jours:
                if not isinstance(jour, date):
                    jour = date.fromisoformat(str(jour))
                for employe in employes_salaries:
                    res = inscrire_absences(employe, jour, jour, 'ferie', est_validee=True,
                                            remarque='Jour ferie genere automatiquement',
                                            fiche_poste=fiche, type_activite=type_act)
                    total_crees += res.nb_crees
                    total_remplaces += len(res.remplacees)
                    total_occupes += len(res.deja_occupes)

        self.stdout.write(self.style.SUCCESS(
            f"\nTermine: {total_crees} jour(s) ferie(s) inscrit(s), {total_remplaces} repos/conge(s) remplace(s), "
            f"{total_occupes} jour(s) deja occupe(s) (travail ou ferie)"
        ))
