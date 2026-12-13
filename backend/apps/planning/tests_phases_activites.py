"""Tests des phases d'activité (réparations en plusieurs missions)."""
import json

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import resolve, reverse

from apps.employees.models_evaluation import FichePoste
from datetime import date

from apps.planning.models_phases import PhaseActivite
from apps.planning.services_missions import creer_activite, suivantes
from apps.planning.views_phases import nettoyer_nom


class NettoyerNomTests(SimpleTestCase):
    def test_espaces_retires(self):
        self.assertEqual(nettoyer_nom('  Pose   tuyau '), 'Pose tuyau')

    def test_vide_refuse(self):
        with self.assertRaises(ValueError):
            nettoyer_nom('   ')

    def test_trop_long_refuse(self):
        with self.assertRaises(ValueError):
            nettoyer_nom('x' * 121)


class RoutesTests(SimpleTestCase):
    def test_routes_resolues(self):
        self.assertEqual(resolve('/plannings/crud/api/fiches-poste/7c1e7c1e-0000-4000-8000-000000000001/phases/')
                         .url_name, 'phases_liste')
        self.assertEqual(resolve('/plannings/crud/api/phases/7c1e7c1e-0000-4000-8000-000000000001/update/')
                         .url_name, 'phase_modifier')


class PhasesApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent_phases', password='x')
        self.client.force_login(self.user)
        self.fiche = FichePoste.objects.create(tache='Extension réseau', description='-')

    def _post(self, url, body):
        return self.client.post(url, json.dumps(body), content_type='application/json')

    def _creer(self, nom, finale=False):
        return self._post(reverse('planning:phase_creer', args=[self.fiche.id]), {'nom': nom, 'est_finale': finale})

    def test_anonyme_recoit_du_json_401(self):
        self.client.logout()
        r = self.client.get(reverse('planning:phases_liste', args=[self.fiche.id]))
        self.assertEqual(r.status_code, 401)
        self.assertFalse(r.json()['success'])

    def test_creation_ordre_et_finale_unique(self):
        self._creer('Fouille')
        self._creer('Pose', finale=True)
        r = self._creer('Essai', finale=True)
        phases = r.json()['phases']
        self.assertEqual([p['nom'] for p in phases], ['Fouille', 'Pose', 'Essai'])
        self.assertEqual([p['ordre'] for p in phases], [1, 2, 3])
        self.assertEqual([p['est_finale'] for p in phases], [False, False, True])

    def test_nom_en_double_refuse_sans_tenir_compte_de_la_casse(self):
        self._creer('Fouille')
        r = self._creer('fouille')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(PhaseActivite.objects.filter(fiche_poste=self.fiche).count(), 1)

    def test_modifier_bascule_la_finale(self):
        a = self._creer('Fouille', finale=True).json()['phase']['id']
        b = self._creer('Pose').json()['phase']['id']
        r = self.client.put(reverse('planning:phase_modifier', args=[b]), json.dumps({'est_finale': True}),
                            content_type='application/json')
        self.assertEqual(r.status_code, 200)
        self.assertFalse(PhaseActivite.objects.get(id=a).est_finale)
        self.assertTrue(PhaseActivite.objects.get(id=b).est_finale)

    def test_reordonner(self):
        ids = [self._creer(n).json()['phase']['id'] for n in ('A', 'B', 'C')]
        r = self._post(reverse('planning:phases_reordonner', args=[self.fiche.id]), {'ids': [ids[2], ids[0], ids[1]]})
        self.assertEqual([p['nom'] for p in r.json()['phases']], ['C', 'A', 'B'])

    def test_reordonner_liste_incomplete_refusee(self):
        ids = [self._creer(n).json()['phase']['id'] for n in ('A', 'B')]
        r = self._post(reverse('planning:phases_reordonner', args=[self.fiche.id]), {'ids': [ids[0]]})
        self.assertEqual(r.status_code, 400)

    def test_suppression_refusee_si_utilisee_par_une_mission(self):
        pid = self._creer('Fouille').json()['phase']['id']
        creer_activite('reparations', jour_=date(2025, 1, 1), fiche=self.fiche, phase=PhaseActivite.objects.get(id=pid))
        r = self.client.delete(reverse('planning:phase_supprimer', args=[pid]))
        self.assertEqual(r.status_code, 400)
        self.assertTrue(PhaseActivite.objects.filter(id=pid).exists())

    def test_suppression_libre(self):
        pid = self._creer('Fouille').json()['phase']['id']
        r = self.client.delete(reverse('planning:phase_supprimer', args=[pid]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['phases'], [])

    def test_mission_suivante_rattachee_a_la_premiere(self):
        premiere = creer_activite('reparations', jour_=date(2025, 1, 1), fiche=self.fiche)
        suite = creer_activite('reparations', jour_=date(2025, 1, 8), fiche=self.fiche, parente_id=premiere.id)
        self.assertEqual(list(suivantes(premiere)), [suite])
