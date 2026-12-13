"""Lot 7 (D13) : fonctionnalité et grading depuis les coupures, les réparations et les réhabilitations."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.billing.models import CoupureEau
from apps.organization.services_fonctionnalite import (
    FENETRE_ACTIVE_JOURS, debut_fenetre_active, get_ouvrages_panne_totale_ids, get_points_en_panne,
    get_statuts_fonctionnel_bulk,
)
from apps.planning.grading import _grade, _indicateurs_par_ouvrage
from apps.planning.services_absences import TZ


class FenetreTests(TestCase):
    def test_borne_minuit_madagascar(self):
        auj = timezone.now().astimezone(TZ).date()
        borne = debut_fenetre_active(auj)
        self.assertEqual(borne.astimezone(TZ).date(), auj - timedelta(days=FENETRE_ACTIVE_JOURS))
        self.assertEqual((borne.astimezone(TZ).hour, borne.astimezone(TZ).minute), (0, 0))


class D13IntegrationTests(TestCase):
    def _ouvrage_et_points(self, n=2):
        from apps.organization.models import Ouvrage, TypeOuvrage
        from apps.billing.models import PointEau
        t = TypeOuvrage.objects.create(nom_type_ouvrage='BF test D13')
        o = Ouvrage.objects.create(nom_ouvrage='Ouvrage D13', type_ouvrage=t)
        pts = [PointEau.objects.create(ouvrage=o, nomabonne=f'P{i}', datebranchement=timezone.now() - timedelta(days=400))
               for i in range(n)]
        return o, pts

    def _coupure(self, point, typ, jours, raison='panne_technique'):
        return CoupureEau.objects.create(point_eau=point, type_evenement=typ, raison=raison,
                                         date_evenement=timezone.now().astimezone(TZ).date() - timedelta(days=jours))

    def test_panne_partielle_puis_totale_puis_remise(self):
        o, (p1, p2) = self._ouvrage_et_points()
        self._coupure(p1, 'coupure', 10)
        self.assertEqual(get_points_en_panne([o.id]), {o.id: {p1.id}})
        st = get_statuts_fonctionnel_bulk([o.id])[o.id]
        self.assertTrue(st['fonctionnel'])
        self.assertTrue(st['panne_en_cours'])
        self.assertFalse(st['panne_totale'])
        self._coupure(p2, 'coupure', 5, raison='travaux')  # travaux = panne technique
        st = get_statuts_fonctionnel_bulk([o.id])[o.id]
        self.assertEqual((st['fonctionnel'], st['source']), (False, 'panne'))
        self.assertEqual(get_ouvrages_panne_totale_ids([o.id]), {o.id})
        self._coupure(p2, 'remise', 1, raison=None)
        st = get_statuts_fonctionnel_bulk([o.id])[o.id]
        self.assertTrue(st['fonctionnel'])
        self.assertEqual(get_points_en_panne([o.id]), {o.id: {p1.id}})

    def test_coupure_non_paiement_n_est_pas_une_panne(self):
        o, (p1, p2) = self._ouvrage_et_points()
        self._coupure(p1, 'coupure', 3, raison='non_paiement')
        self._coupure(p2, 'coupure', 3, raison='non_paiement')
        self.assertEqual(get_points_en_panne([o.id]), {})
        self.assertTrue(get_statuts_fonctionnel_bulk([o.id])[o.id]['fonctionnel'])

    def test_grading_panne_seule_reste_a_et_panne_avec_reparation(self):
        self.assertEqual(_grade(False, False, True), 'A')
        self.assertEqual(_grade(True, False, True), 'B_PANNE')
        self.assertEqual(_grade(False, True, True), 'D_PANNE')
        o, (p1, _p2) = self._ouvrage_et_points()
        self._coupure(p1, 'coupure', 2)
        self.assertEqual(_indicateurs_par_ouvrage([o.id])[o.id], [False, False, True])
