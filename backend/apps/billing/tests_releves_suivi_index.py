"""Ouvrages forfaitaires avec suivi des index : presents dans les releves et analyses, jamais factures au volume."""
from datetime import date
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.billing.models import ModaliteGestion, PointEau, Releve
from apps.billing.releves_scope import est_suivi_index_seul
from apps.billing.views_facturation import _get_allowed_ouvrage_ids as ouvrages_facturation
from apps.billing.views_facturation import calculer_montant_releve
from apps.billing.views_releves import RELEVES_MODALITES_AUTORISEES, _get_allowed_ouvrage_ids
from apps.organization.models import Organisation, Ouvrage, TypeOuvrage
from apps.planning.views_analyse_consommation import _get_modalite_ouvrages_ids


class SuiviIndexTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('admin_suivi', 'a@example.org', 'x')
        self.org = Organisation.objects.create(nom_organisation='Gestionnaire suivi')
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='AEPG suivi')

        def ouvrage(nom, modalite, suivi=False):
            o = Ouvrage.objects.create(nom_ouvrage=nom, type_ouvrage=type_ouvrage)
            ModaliteGestion.objects.create(ouvrage=o, gestionnaire=self.org, type_gestion='privee',
                                           modalitepaiement=modalite, suivi_index=suivi, date_debut=date(2025, 1, 1))
            return o

        self.volume = ouvrage('Volume', 'au_volume')
        self.mixte = ouvrage('Mixte', 'mixte')
        self.forfait_suivi = ouvrage('Forfait suivi', 'forfaitaire', suivi=True)
        self.forfait = ouvrage('Forfait simple', 'forfaitaire')

    def test_releves_incluent_le_forfait_avec_suivi(self):
        ids = set(_get_allowed_ouvrage_ids(self.admin, modalites_paiement=RELEVES_MODALITES_AUTORISEES))
        self.assertEqual(ids, {self.volume.id, self.mixte.id, self.forfait_suivi.id})

    def test_facturation_volume_ignore_le_suivi(self):
        ids = set(ouvrages_facturation(self.admin))
        self.assertNotIn(self.forfait_suivi.id, ids)
        self.assertIn(self.volume.id, ids)

    def test_analyse_consommation_par_defaut(self):
        ids = set(_get_modalite_ouvrages_ids(None, '', ''))
        self.assertEqual(ids, {self.volume.id, self.mixte.id, self.forfait_suivi.id})

    def test_est_suivi_index_seul(self):
        self.assertTrue(est_suivi_index_seul(self.forfait_suivi.id))
        self.assertFalse(est_suivi_index_seul(self.forfait.id))
        self.assertFalse(est_suivi_index_seul(self.volume.id))
        ModaliteGestion.objects.filter(ouvrage=self.mixte).update(suivi_index=True)
        self.assertFalse(est_suivi_index_seul(self.mixte.id), "mixte reste facture au volume")

    def test_releve_de_suivi_sans_montant(self):
        point = PointEau.objects.create(code_point_eau='PE-SUIVI', nomabonne='Abonne suivi', ouvrage=self.forfait_suivi)
        releve = SimpleNamespace(point_eau=point, point_eau_id=point.id, datereleve=date(2026, 11, 5),
                                 consommation=12.0, volume_non_facture=0, volume_carte_sociale=0, volume_facture=None)
        resultat = calculer_montant_releve(releve)
        self.assertTrue(resultat['success'])
        self.assertEqual(resultat['montant_total'], 0.0)
        self.assertTrue(resultat.get('suivi_index'))
