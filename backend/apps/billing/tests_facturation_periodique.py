"""Tests de la facturation périodique (annuelle / trimestrielle) : règles pures, sans base de données."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from . import facturation_periodique as fp
from .models import PointEau
from .models_facturation_periodique import ContratFacturationPeriodique as Contrat


def _contrat(periodicite='annuelle', mois_cloture=12, prevu='0', debut=None):
    return Contrat(periodicite=periodicite, mois_cloture=mois_cloture, volume_prevu_mensuel=prevu,
                   date_debut=debut, statut='actif')


def _calcul_mensuel_factice(releve, volume_carte_sociale=None):
    """Tarif factice : abonnement 1000 Ar/mois + 500 Ar/m³ (arrondi 100 Ar supérieur)."""
    volume = float(releve.consommation or 0)
    brut = 1000 + 500 * volume
    total = -(-brut // 100) * 100
    return {'success': True, 'montant_total': total, 'tarif_abonne_label': '',
            'detail': {'abonnement': 1000.0}}


class StabiliteTests(SimpleTestCase):
    def test_stable_et_faible_est_eligible(self):
        r = fp.evaluer_stabilite([4, 4.2, 3.9, 4.1, 4, 4.3, 3.8, 4, 4.1, 4.2, 4, 3.9])
        self.assertTrue(r['eligible'])
        self.assertLess(r['cv'], 0.1)

    def test_forte_consommation_non_eligible(self):
        r = fp.evaluer_stabilite([12] * 12)
        self.assertFalse(r['faible'])
        self.assertFalse(r['eligible'])

    def test_irregulier_non_eligible(self):
        r = fp.evaluer_stabilite([1, 9, 2, 10, 1, 8, 2, 9, 1, 10, 2, 9], seuil_moyenne=20)
        self.assertFalse(r['stable'])
        self.assertFalse(r['eligible'])

    def test_pas_assez_de_mois(self):
        r = fp.evaluer_stabilite([4, 4, 4, 4], min_mois=9)
        self.assertFalse(r['eligible'])

    def test_sans_donnee(self):
        self.assertIsNone(fp.evaluer_stabilite([0, 0, None]))


class CalendrierTests(SimpleTestCase):
    def test_annuel_cloture_decembre(self):
        self.assertEqual(_contrat('annuelle').mois_releve_cloture(), [12])

    def test_trimestriel_cloture_decembre(self):
        self.assertEqual(_contrat('trimestrielle').mois_releve_cloture(), [3, 6, 9, 12])

    def test_trimestriel_decale(self):
        self.assertEqual(_contrat('trimestrielle', mois_cloture=11).mois_releve_cloture(), [2, 5, 8, 11])

    def test_prochaine_facture_annuelle_est_janvier_suivant(self):
        self.assertEqual(fp.prochaine_facture_periodique(_contrat('annuelle'), date(2026, 11, 11)), (2027, 1))

    def test_prochaine_facture_trimestrielle(self):
        self.assertEqual(fp.prochaine_facture_periodique(_contrat('trimestrielle'), date(2026, 11, 11)), (2027, 1))
        self.assertEqual(fp.prochaine_facture_periodique(_contrat('trimestrielle'), date(2026, 2, 3)), (2026, 4))


class CalculTests(SimpleTestCase):
    def _releve(self, volume=48.0):
        return SimpleNamespace(
            pk=None, point_eau=PointEau(), point_eau_id='pe', datereleve=date(2026, 12, 31),
            volume_facture=volume, consommation=volume, volume_carte_sociale=0, volume_non_facture=0,
        )

    def test_premiere_cloture_regularise_le_reel_puis_avance(self):
        # 12 mois à 4 m³ = 48 m³ non facturés, rien d'avancé : ajustement = réel valorisé, avance = prévision
        with patch.object(fp, 'volume_periode_ecoulee', return_value=(48.0, 12, None)):
            r = fp.calculer_montant_periodique(self._releve(), _contrat('annuelle', prevu='4'), _calcul_mensuel_factice)
        p = r['periodique']
        self.assertTrue(p['facturable'])
        # 1 mois à 4 m³ = 1000 + 2000 = 3000 Ar ; x12 = 36000
        self.assertEqual(p['cout_reel_periode'], 36000.0)
        self.assertEqual(p['avance_deja_facturee'], 0.0)
        self.assertEqual(p['ajustement'], 36000.0)
        self.assertEqual(p['avance_periode_suivante'], 36000.0)
        self.assertEqual(r['montant_total'], 72000.0)

    def test_cloture_suivante_deduit_l_avance(self):
        precedent = SimpleNamespace(periodicite_facturation='annuelle', montant_periode_suivante=36000)
        # Réel : 6 m³/mois -> 4000 Ar/mois -> 48000 ; avance 36000 => ajustement +12000
        with patch.object(fp, 'volume_periode_ecoulee', return_value=(72.0, 12, precedent)):
            r = fp.calculer_montant_periodique(self._releve(72.0), _contrat('annuelle', prevu='4'), _calcul_mensuel_factice)
        p = r['periodique']
        self.assertEqual(p['ajustement'], 12000.0)
        self.assertEqual(p['source_prevision'], 'reel')      # période complète : prévision = moyenne réelle
        self.assertEqual(p['avance_periode_suivante'], 48000.0)
        self.assertEqual(r['montant_total'], 60000.0)

    def test_surestimation_donne_un_avoir_reporte(self):
        # Avance 60000 mais réel 24 x 1000 = 24000 -> ajustement -36000 ; nouvelle avance 24000
        precedent = SimpleNamespace(periodicite_facturation='annuelle', montant_periode_suivante=60000)
        with patch.object(fp, 'volume_periode_ecoulee', return_value=(24.0, 12, precedent)):
            r = fp.calculer_montant_periodique(self._releve(24.0), _contrat('annuelle'), _calcul_mensuel_factice)
        p = r['periodique']
        self.assertEqual(p['ajustement'], -36000.0)
        self.assertEqual(p['avance_periode_suivante'], 24000.0)
        self.assertEqual(r['montant_total'], 0.0)              # jamais de facture négative
        self.assertEqual(p['avoir_reporte'], 12000.0)          # le surplus reste acquis à l'abonné
        self.assertEqual(p['avance_acquise_periode_suivante'], 36000.0)

    def test_periode_partielle_utilise_la_prevision_du_contrat(self):
        with patch.object(fp, 'volume_periode_ecoulee', return_value=(9.0, 3, None)):
            r = fp.calculer_montant_periodique(self._releve(9.0), _contrat('annuelle', prevu='5'), _calcul_mensuel_factice)
        self.assertEqual(r['periodique']['source_prevision'], 'contrat')
        self.assertEqual(r['periodique']['volume_prevu_mensuel'], 5.0)

    def test_trimestriel_avance_sur_trois_mois(self):
        with patch.object(fp, 'volume_periode_ecoulee', return_value=(12.0, 3, None)):
            r = fp.calculer_montant_periodique(self._releve(12.0), _contrat('trimestrielle'), _calcul_mensuel_factice)
        p = r['periodique']
        self.assertEqual(p['nb_mois_periode_suivante'], 3)
        self.assertEqual(p['avance_periode_suivante'], 3000.0 * 3)

    def test_releve_intermediaire_non_facture(self):
        r = fp.resultat_non_facturable(self._releve(), _contrat('annuelle'))
        self.assertEqual(r['montant_total'], 0.0)
        self.assertFalse(r['periodique']['facturable'])

    def test_appliquer_resultat_recopie_les_champs(self):
        releve = SimpleNamespace()
        with patch.object(fp, 'volume_periode_ecoulee', return_value=(48.0, 12, None)):
            r = fp.calculer_montant_periodique(self._releve(), _contrat('annuelle', prevu='4'), _calcul_mensuel_factice)
        fp.appliquer_resultat_au_releve(releve, r)
        self.assertEqual(releve.periodicite_facturation, 'annuelle')
        self.assertEqual(float(releve.montant_periode_suivante), 36000.0)
        self.assertEqual(releve.nb_mois_periode_suivante, 12)
        fp.appliquer_resultat_au_releve(releve, {'success': True})
        self.assertEqual(releve.periodicite_facturation, '')
        self.assertIsNone(releve.montant_ajustement)
