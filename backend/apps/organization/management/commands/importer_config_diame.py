"""Rattache chaque Compte (Cat) à son code DIAME d'après le classeur de config.

Usage : python manage.py importer_config_diame "<classeur.xlsx>" [--ecrire]
Simulation par défaut. Seuls les comptes Hydria existants sont traités, et seuls
les codes DIAME qu'ils utilisent sont importés depuis « Config DIAME ».
"""
import openpyxl
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.organization.models import Compte, ConfigDiame


def _txt(v):
    return '' if v is None else str(v).strip()


class Command(BaseCommand):
    help = "Importe Config DIAME et rattache les comptes via l'onglet Config PCG 2005"

    def add_arguments(self, parser):
        parser.add_argument('fichier')
        parser.add_argument('--ecrire', action='store_true')

    def handle(self, *args, fichier, ecrire, **opts):
        wb = openpyxl.load_workbook(fichier, data_only=True)
        for nom in ('Config PCG 2005', 'Config DIAME'):
            if nom not in wb.sheetnames:
                raise CommandError(f"Onglet manquant : {nom}")

        # compte (col E) -> code DIAME (col M)
        pcg = {}
        for r in wb['Config PCG 2005'].iter_rows(min_row=2, values_only=True):
            compte, code = _txt(r[4]), _txt(r[12])
            if compte and code and code != '#N/A':
                pcg[compte] = code

        diame = {}
        for r in wb['Config DIAME'].iter_rows(min_row=2, values_only=True):
            if r[1]:
                diame[_txt(r[1])] = r

        comptes = list(Compte.objects.all())
        rattaches = [(c, pcg[_txt(c.compte)]) for c in comptes if _txt(c.compte) in pcg]
        inconnus = sorted({code for _, code in rattaches if code not in diame})
        codes = sorted({code for _, code in rattaches if code in diame})
        ignores = [c for c in comptes if _txt(c.compte) not in pcg]

        self.stdout.write(f"Comptes Hydria : {len(comptes)}, rattachables : {len(rattaches)}, "
                          f"laissés de côté : {len(ignores)}")
        self.stdout.write(f"Codes DIAME utilisés : {len(codes)}; absents de Config DIAME : {inconnus or 'aucun'}")
        if not ecrire:
            self.stdout.write("Simulation (ajouter --ecrire pour enregistrer).")
            return

        with transaction.atomic():
            objets = {}
            for code in codes:
                r = diame[code]
                objets[code], _ = ConfigDiame.objects.update_or_create(code_diame=code, defaults={
                    'libelle_diame': _txt(r[2]), 'plan_synthese': _txt(r[3]), 'type_diame': _txt(r[4]),
                    'codes_generate': _txt(r[5]), 'code_siege': _txt(r[6]),
                    'rubrique_edf': '' if r[7] in (0, None) else _txt(r[7]),
                })
            for c, code in rattaches:
                if code in objets and c.config_diame_id != objets[code].id:
                    Compte.objects.filter(pk=c.pk).update(config_diame=objets[code])
        self.stdout.write(self.style.SUCCESS(f"{len(codes)} codes DIAME, {len(rattaches)} comptes rattachés."))
