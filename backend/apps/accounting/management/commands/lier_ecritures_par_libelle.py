"""Lie les ecritures DiameX recentes (707401 / 748411) a leur facture grace a l'IDXls en fin de libelle.

Par defaut : simulation. Ajouter --appliquer pour ecrire les liaisons et enregistrer les incoherences.

    python manage.py lier_ecritures_par_libelle [--depuis AAAA-MM-JJ] [--appliquer]
"""
from datetime import datetime

from django.core.management.base import BaseCommand
from django.db import DatabaseError

from apps.accounting import liaison_libelle as service


class Command(BaseCommand):
    help = "Liaison automatique des ecritures DiameX aux factures par le libelle (IDXls entre parentheses)."

    def add_arguments(self, parser):
        parser.add_argument('--depuis', help="Date minimale des ecritures (AAAA-MM-JJ) ; defaut : date de debut du dispositif")
        parser.add_argument('--appliquer', action='store_true', help="Ecrire les liaisons (sinon simulation)")

    def handle(self, *args, **options):
        depuis = datetime.strptime(options['depuis'], '%Y-%m-%d').date() if options.get('depuis') else None
        appliquer = options['appliquer']
        ecritures = list(service.ecritures_a_traiter(depuis, exclure_liees=appliquer))
        try:
            # Lignes deja liees dont le libelle a ete corrige depuis : a reprendre sur la bonne facture.
            ecritures += service.ecritures_liees_modifiees()
        except DatabaseError:
            self.stdout.write("[WARNING] table des liaisons absente : lignes deja liees non controlees")
        bilan = service.traiter(ecritures, appliquer=appliquer)
        mode = 'APPLIQUE' if options['appliquer'] else 'SIMULATION'
        self.stdout.write(f"[INFO] {mode} : {bilan['liee']} liee(s), {bilan['incoherence']} incoherence(s), "
                          f"{bilan['ignoree']} laissee(s) a l'ancien procede, {bilan['resolue']} resolue(s), "
                          f"{bilan['deliee']} ancienne(s) facture(s) deliee(s)")
        for entry, resultat in bilan['lignes']:
            if resultat['statut'] == service.INCOHERENCE:
                self.stdout.write(f"[WARNING] #{entry.id_access}/{entry.prog} {resultat['motif']} : "
                                  f"{resultat['detail']} | {entry.description}")
