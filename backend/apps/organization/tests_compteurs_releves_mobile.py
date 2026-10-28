from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from apps.billing.models import CompteurTete, ReleveCompteurTete
from apps.organization import views_compteurs_releves_mobile as mobile


def _ligne(volume_tete, ecart, jour=1):
    """Ligne déjà construite telle que la renvoie ``_ligne_releve`` (suffisante pour l'analyse)."""
    pct = abs(ecart) / volume_tete * 100 if volume_tete else 0
    severity = 'critical' if pct > 20 else 'investigate' if pct > 10 else 'good'
    return {'volume_tete': volume_tete, 'ecart_pourcentage': round(pct, 1), 'gravite': severity,
            'explication_requise': pct > 10}


class AnalyseReleveTeteTests(TestCase):
    def test_aucun_releve(self):
        self.assertEqual(mobile.analyser_releves_tete([])['constats'], [])

    def test_premier_releve_sans_comparaison(self):
        analyse = mobile.analyser_releves_tete([_ligne(100, 2)])
        self.assertIsNone(analyse['variation_moyenne'])
        self.assertIn('Premier relevé', analyse['constats'][-1]['texte'])

    def test_baisse_du_volume_de_tete_signalee(self):
        lignes = [_ligne(60, 2), _ligne(100, 2), _ligne(100, 2)]
        analyse = mobile.analyser_releves_tete(lignes)
        self.assertEqual(analyse['variation_moyenne'], -40.0)
        self.assertEqual(analyse['moyenne_volume_tete'], 100.0)
        self.assertTrue(any('baisse' in c['texte'] for c in analyse['constats']))

    def test_hausse_de_l_ecart_signalee(self):
        lignes = [_ligne(100, 18), _ligne(100, 3), _ligne(100, 3)]
        textes = ' '.join(c['texte'] for c in mobile.analyser_releves_tete(lignes)['constats'])
        self.assertIn("L'écart augmente", textes)

    def test_releves_stables_sans_alerte(self):
        lignes = [_ligne(100, 2), _ligne(98, 2), _ligne(102, 2)]
        gravites = {c['gravite'] for c in mobile.analyser_releves_tete(lignes)['constats']}
        self.assertEqual(gravites, {'good'})


class ApiCompteursTeteMobileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='x')
        self.client = Client()
        self.client.force_login(self.user)
        self.compteur = CompteurTete.objects.create(numerocompteur='CT-1')
        index = Decimal('0')
        # Le premier relevé est le relevé d'initialisation, ignoré par l'analyse
        for mois, (volume, ecart) in enumerate([(0, 0), (100, 3), (100, 2), (55, 30)], start=1):
            ReleveCompteurTete.objects.create(
                compteur_tete=self.compteur, date_releve=date(2026, mois, 5), ancien_index=index,
                nouvel_index=index + volume, volume_tete=volume, volume_aval=volume - ecart,
                ecart_volume=ecart, nb_points_eau_aval=4)
            index += volume

    def _get(self):
        with mock.patch.object(mobile, '_allowed_compteurs_queryset', return_value=CompteurTete.objects.all()):
            return self.client.get('/organisations/compteurs/releves/api/mobile/', HTTP_HOST='www.hydria.mg')

    def test_dernier_releve_compare_et_classe(self):
        reponse = self._get()
        self.assertEqual(reponse.status_code, 200)
        data = reponse.json()
        self.assertEqual(data['resume']['compteurs'], 1)
        compteur = data['compteurs'][0]
        self.assertEqual(len(compteur['releves']), 3)  # relevé d'initialisation exclu
        self.assertEqual(compteur['dernier']['date'], '2026-04-05')
        self.assertEqual(compteur['dernier']['gravite'], 'critical')
        self.assertEqual(data['resume']['anormaux'], 1)
        self.assertIsNotNone(compteur['analyse']['variation_moyenne'])

    def test_authentification_obligatoire(self):
        reponse = Client().get('/organisations/compteurs/releves/api/mobile/', HTTP_HOST='www.hydria.mg')
        self.assertIn(reponse.status_code, (401, 403, 302))
