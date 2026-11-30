"""Performance de la page des releves de compteurs de tete (504 en production).

Avant correction, chaque releve relancait le calcul aval de toute la serie (requetes + rechargement
des releves de tous les points d'eau) : O(R^2) par compteur. Ces tests verrouillent :
  * l'equivalence des resultats avec et sans cache de calculs ;
  * un nombre de requetes qui ne depend plus du nombre de releves.

Lancer : python manage.py test apps.organization.tests_perf_compteurs_releves
         --testrunner django.test.runner.DiscoverRunner
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext

from apps.billing import services_seuils_compteurs as svc
from apps.billing.models import CompteurTete, PointEau, Releve, ReleveCompteurTete, TypePointEau
from apps.infrastructure.models import EquipementConstitutif, LiaisonHydraulique, TypeEquipement
from apps.organization import views_compteurs_releves as vues
from apps.organization.models import Ouvrage, TypeOuvrage

NB_COMPTEURS = 3
NB_POINTS = 8
NB_PERIODES = 10


def _creer_reseau(numero, nb_points=NB_POINTS, nb_periodes=NB_PERIODES, seuil_valide=True):
    type_ouvrage, _ = TypeOuvrage.objects.get_or_create(nom_type_ouvrage='Perf')
    type_equipement, _ = TypeEquipement.objects.get_or_create(nom_type='Compteur perf')
    type_point, _ = TypePointEau.objects.get_or_create(nom_type='BF')
    ouvrage = Ouvrage.objects.create(nom_ouvrage=f'Ouvrage {numero}', type_ouvrage=type_ouvrage)
    compteur = CompteurTete.objects.create(
        ouvrage=ouvrage, numerocompteur=numero, statut='operationnel', index_initial=Decimal('0.00'),
    )
    equipement = EquipementConstitutif.objects.create(
        ouvrage=ouvrage, nom=f'Collecteur {numero}', code_equipement=f'COL-{numero}',
        type_equipement=type_equipement,
    )
    liaison = LiaisonHydraulique(ouvrage=ouvrage, amont_compteur_tete=compteur, aval_equipement=equipement, actif=True)
    liaison.full_clean()
    liaison.save()
    points = []
    for i in range(nb_points):
        point = PointEau.objects.create(
            nomabonne=f'{numero} point {i}', code_point_eau=f'{numero}-PE-{i}', ouvrage=ouvrage, type_point_eau=type_point,
        )
        liaison = LiaisonHydraulique(ouvrage=ouvrage, amont_equipement=equipement, aval_point_eau=point, actif=True)
        liaison.full_clean()
        liaison.save()
        points.append(point)

    fin = date(2026, 9, 29)
    index = Decimal('0.00')
    for k in range(nb_periodes + 1):
        jour = fin - timedelta(days=30 * (nb_periodes - k))
        tete = Decimal(100 + (k % 3))
        index += tete
        ReleveCompteurTete.objects.create(
            compteur_tete=compteur, date_releve=jour, ancien_index=index - tete, nouvel_index=index,
            volume_tete=tete, volume_aval=Decimal('0'), ecart_volume=Decimal('0'), nb_points_eau_aval=nb_points,
        )
        part = float((tete * Decimal('0.95') / nb_points).quantize(Decimal('0.01')))
        for point in points:
            Releve.objects.create(
                point_eau=point, abonne=point.nomabonne, datereleve=jour, ancienindex=0, nouvelindex=part,
                consommation=part, remarque='', statut='en_attente',
            )
    vues._resequence_releves(compteur)
    if seuil_valide:
        svc.valider_seuil(
            svc.obtenir_seuil(compteur), None, categorie='stable',
            ecart_reference=Decimal('5.0'), tolerance=Decimal('10.0'),
        )
    return compteur


class PerformancePageCompteursTests(TestCase):
    def setUp(self):
        # Un compteur au seuil valide (calage), deux au seuil propose (categorie recalculee)
        self.compteurs = [
            _creer_reseau(f'PERF_{i}', seuil_valide=(i == 0)) for i in range(NB_COMPTEURS)
        ]
        self.staff = get_user_model().objects.create_user('perf', password='x', is_staff=True)

    def _patches(self):
        return (
            mock.patch.object(
                vues, '_allowed_compteurs_queryset',
                return_value=CompteurTete.objects.filter(pk__in=[c.pk for c in self.compteurs]),
            ),
            mock.patch.object(
                vues, '_selected_ouvrage_from_request', return_value=(Ouvrage.objects.all(), None),
            ),
        )

    def _charger_page(self, url):
        client = Client()
        client.force_login(self.staff)
        p1, p2 = self._patches()
        with p1, p2, CaptureQueriesContext(connection) as requetes:
            reponse = client.get(url, HTTP_HOST='www.hydria.mg')
        return reponse, len(requetes)

    def test_page_liste_nombre_de_requetes_borne(self):
        reponse, nb = self._charger_page('/organisations/compteurs/releves/?classement=tous')
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'PERF_0')
        # Mesure de reference apres correction : quelques dizaines de requetes par compteur.
        # Avant correction ce chiffre depassait largement le millier pour ce meme jeu de donnees.
        self.assertLess(nb, 40 * NB_COMPTEURS + 60, f'{nb} requetes : le calcul aval est de nouveau relance par releve')

    def test_nombre_de_requetes_independant_du_nombre_de_releves(self):
        _, nb_avant = self._charger_page('/organisations/compteurs/releves/?classement=tous')
        # On triple l'historique d'un compteur : le nombre de requetes ne doit presque pas bouger.
        _creer_reseau('PERF_LONG', nb_periodes=NB_PERIODES * 3, seuil_valide=False)
        self.compteurs.append(CompteurTete.objects.get(numerocompteur='PERF_LONG'))
        _, nb_apres = self._charger_page('/organisations/compteurs/releves/?classement=tous')
        # Un compteur de plus = un peu plus de requetes, mais pas 30 periodes de plus * N
        self.assertLess(nb_apres - nb_avant, 80, f'avant={nb_avant} apres={nb_apres}')

    def test_resultats_identiques_avec_et_sans_cache(self):
        """Le cache ne doit changer AUCUN chiffre : on compare toutes les lignes serialisees."""
        def lignes():
            resultat = {}
            for compteur in self.compteurs:
                for releve in compteur.releves_compteur_tete.select_related('compteur_tete__ouvrage').order_by('date_releve'):
                    resultat[str(releve.pk)] = vues._serialize_releve(releve)
            return resultat

        sans_cache = lignes()                       # chemin d'origine : aucun cache actif
        jeton = vues._cache_calculs.set(vues._CacheCalculs())
        try:
            avec_cache = lignes()
        finally:
            vues._cache_calculs.reset(jeton)

        self.assertEqual(sans_cache.keys(), avec_cache.keys())
        for cle, ligne in sans_cache.items():
            self.assertEqual(ligne, avec_cache[cle], f'ligne {cle} differente avec le cache')

    def test_breakdown_avec_contexte_identique_a_l_original(self):
        compteur = self.compteurs[0]
        releves = list(compteur.releves_compteur_tete.order_by('date_releve'))
        contexte = vues._ContexteAval(compteur)
        for precedent, courant in zip(releves, releves[1:]):
            attendu = vues._get_downstream_breakdown(compteur, precedent.date_releve, courant.date_releve)
            obtenu = vues._get_downstream_breakdown(
                compteur, precedent.date_releve, courant.date_releve, contexte=contexte,
            )
            self.assertEqual(attendu, obtenu)

    def test_date_debut_en_memoire_identique_a_la_requete(self):
        compteur = self.compteurs[1]
        releves = list(compteur.releves_compteur_tete.order_by('date_releve', 'created_at'))
        dates = sorted({r.date_releve for r in releves})
        for releve in releves:
            precedent = vues._get_previous_releve(compteur, releve.date_releve, exclude_id=releve.id)
            attendu = precedent.date_releve if precedent else vues._first_compteur_calculation_start(
                compteur, releve.date_releve,
            )
            self.assertEqual(vues._date_debut_calcul_en_memoire(compteur, releve, dates), attendu)
