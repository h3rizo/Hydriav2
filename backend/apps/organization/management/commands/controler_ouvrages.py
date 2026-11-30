import re
from collections import Counter

from django.core.management.base import BaseCommand

from apps.billing.models import PointEau, TypePointEau
from apps.billing.types_abonne import abonne_par_defaut, nom_normalise
from apps.organization.models import Ouvrage
from apps.organization.regles_ouvrages import TYPE_PAR_DEFAUT, anomalies_par_ouvrage


class Command(BaseCommand):
    help = ("Signale les ouvrages dont les points d'eau / équipements ne respectent pas les règles de leur type. "
            "--corriger donne le type attendu aux points d'eau SANS type des ouvrages PMH/FPMH/PPMH/Puits/Potentiel.")

    def add_arguments(self, parser):
        parser.add_argument('--corriger', action='store_true')
        parser.add_argument('--detail', action='store_true', help='Liste chaque ouvrage en anomalie')

    def handle(self, *args, **options):
        if options['corriger']:
            self.corriger()
        anomalies = anomalies_par_ouvrage(Ouvrage.objects.values_list('pk', flat=True))
        noms = dict(Ouvrage.objects.filter(pk__in=anomalies).values_list('pk', 'nom_ouvrage'))
        types = dict(Ouvrage.objects.filter(pk__in=anomalies).values_list('pk', 'type_ouvrage__nom_type_ouvrage'))
        compteur = Counter(re.sub(r'\d+', 'N', m.split(':')[0]) for ms in anomalies.values() for m in ms)
        self.stdout.write(f"[INFO] {len(anomalies)} ouvrage(s) en anomalie")
        for message, n in compteur.most_common():
            self.stdout.write(f"[DATA] {n:4d}  {message}")
        sans_type = PointEau.objects.filter(type_point_eau__isnull=True)
        self.stdout.write(f"[INFO] {sans_type.count()} point(s) d'eau SANS TYPE à corriger "
                          f"({sans_type.filter(ouvrage__isnull=True).count()} sans ouvrage)")
        if options['detail']:
            for nom, idxls, ouv in sans_type.order_by('ouvrage__nom_ouvrage', 'nomabonne').values_list(
                    'nomabonne', 'idxls', 'ouvrage__nom_ouvrage'):
                self.stdout.write(f"[DATA] sans type | {ouv or 'sans ouvrage'} | {idxls or '-'} | {nom}")
        if options['detail']:
            for pk, messages in sorted(anomalies.items(), key=lambda x: (types.get(x[0]) or '', noms.get(x[0]) or '')):
                self.stdout.write(f"[DATA] {types.get(pk)} | {noms.get(pk)} : {' ; '.join(messages)}")

    def corriger(self):
        total = 0
        for type_ouvrage, nom_cible in TYPE_PAR_DEFAUT.items():
            cible = TypePointEau.objects.filter(nom_type__iexact=nom_cible, actif=True).first()
            if cible is None:
                continue
            ids = [o for o, n in Ouvrage.objects.values_list('pk', 'type_ouvrage__nom_type_ouvrage')
                   if nom_normalise(n) == type_ouvrage]
            # update() ne passe pas par PointEau.save : le type d'abonné par défaut est posé ici
            total += PointEau.objects.filter(ouvrage_id__in=ids, type_point_eau__isnull=True).update(
                type_point_eau=cible, typeabonne=abonne_par_defaut(cible.nom_type))
        self.stdout.write(f"[OK] {total} point(s) d'eau sans type corrigé(s)")
