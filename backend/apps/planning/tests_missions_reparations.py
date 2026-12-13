"""Tests des réparations en plusieurs missions (lot 2)."""
import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.employees.models_evaluation import FichePoste
from apps.organization.models import Ouvrage, TypeOuvrage
from datetime import date

from apps.planning.models_phases import PhaseActivite
from apps.planning.models_reparations import Reparation
from apps.planning.services_missions import (
    MissionError, creer_activite, creer_mission_suivante, marquer_mission, parse_date_mg, priorite_suivi,
    reparation_terminee, resume_reparation, statut_commun,
)

SCOPE = 'apps.planning.views_reparations_apis._get_scoped_ouvrage_ids_for_request'


class MissionsTests(TestCase):
    def setUp(self):
        self.fiche = FichePoste.objects.create(tache='Extension réseau', description='-')
        self.fouille = PhaseActivite.objects.create(fiche_poste=self.fiche, nom='Fouille', ordre=1)
        self.pose = PhaseActivite.objects.create(fiche_poste=self.fiche, nom='Pose', ordre=2)
        self.essai = PhaseActivite.objects.create(fiche_poste=self.fiche, nom='Essai', ordre=3, est_finale=True)
        self.racine = creer_activite('reparations', jour_=date(2025, 1, 1), fiche=self.fiche, phase=self.fouille,
                                     statut='en_cours', est_validee_=False, priorite_suivi_='haute')

    def test_date_minuit_madagascar(self):
        self.assertEqual(parse_date_mg('2025-01-01').isoformat(), '2025-01-01T00:00:00+03:00')
        with self.assertRaises(MissionError):
            parse_date_mg('01/01/2025')

    def test_mission_suivante_reprend_la_racine(self):
        m = creer_mission_suivante(self.racine, parse_date_mg('2025-01-08'), phase_id=self.pose.id)
        self.assertEqual(m.reparation_parente_id, self.racine.id)
        self.assertEqual(m.fiche_poste_id, self.fiche.id)
        self.assertEqual(priorite_suivi(m), 'haute')
        self.assertFalse(m.est_validee)
        # depuis une mission suivante, la nouvelle mission pointe toujours vers la racine
        m2 = creer_mission_suivante(m, parse_date_mg('2025-01-15'), phase_id=self.essai.id)
        self.assertEqual(m2.reparation_parente_id, self.racine.id)

    def test_phase_obligatoire_et_de_la_meme_activite(self):
        autre = FichePoste.objects.create(tache='Autre', description='-')
        phase_autre = PhaseActivite.objects.create(fiche_poste=autre, nom='X')
        with self.assertRaises(MissionError):
            creer_mission_suivante(self.racine, parse_date_mg('2025-01-08'), phase_id=None)
        with self.assertRaises(MissionError):
            creer_mission_suivante(self.racine, parse_date_mg('2025-01-08'), phase_id=phase_autre.id)

    def test_seule_la_phase_finale_clot_la_reparation(self):
        marquer_mission(self.racine, True)          # Fouille faite
        self.racine.refresh_from_db()
        self.assertFalse(self.racine.est_validee)
        self.assertEqual(statut_commun(self.racine), 'termine')

        pose = creer_mission_suivante(self.racine, parse_date_mg('2025-01-08'), phase_id=self.pose.id)
        self.assertFalse(marquer_mission(pose, True))
        self.racine.refresh_from_db()
        self.assertFalse(self.racine.est_validee)

        essai = creer_mission_suivante(self.racine, parse_date_mg('2025-01-15'), phase_id=self.essai.id)
        self.assertTrue(marquer_mission(essai, True))
        self.racine.refresh_from_db()
        self.assertTrue(self.racine.est_validee)

        # rouvrir la phase finale rouvre la réparation
        self.assertFalse(marquer_mission(essai, False))
        self.racine.refresh_from_db()
        self.assertFalse(self.racine.est_validee)

    def test_pas_de_mission_sur_une_reparation_terminee(self):
        essai = creer_mission_suivante(self.racine, parse_date_mg('2025-01-15'), phase_id=self.essai.id)
        marquer_mission(essai, True)
        with self.assertRaises(MissionError):
            creer_mission_suivante(self.racine, parse_date_mg('2025-01-20'), phase_id=self.pose.id)

    def test_reparation_sans_phase_inchangee(self):
        fiche = FichePoste.objects.create(tache='Robinet', description='-')
        simple = creer_activite('reparations', jour_=date(2025, 1, 1), fiche=fiche)
        self.assertTrue(marquer_mission(simple, True))
        simple.refresh_from_db()
        self.assertTrue(simple.est_validee)
        with self.assertRaises(MissionError):  # activité sans phases
            creer_mission_suivante(simple, parse_date_mg('2025-01-02'), phase_id=None)

    def test_resume(self):
        creer_mission_suivante(self.racine, parse_date_mg('2025-01-08'), phase_id=self.pose.id)
        r = resume_reparation(self.racine)
        self.assertEqual(r['nb_missions'], 2)
        self.assertEqual([m['phase_nom'] for m in r['missions']], ['Fouille', 'Pose'])
        self.assertFalse(r['terminee'])
        self.assertFalse(reparation_terminee(self.racine))


class MissionsApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('chef_missions', password='x', is_superuser=True)
        self.client.force_login(self.user)
        self.fiche = FichePoste.objects.create(tache='Extension réseau', description='-')
        self.pose = PhaseActivite.objects.create(fiche_poste=self.fiche, nom='Pose', ordre=1)
        self.essai = PhaseActivite.objects.create(fiche_poste=self.fiche, nom='Essai', ordre=2, est_finale=True)
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='AEPG test missions')
        self.ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage missions', type_ouvrage=type_ouvrage)
        self.racine = creer_activite('reparations', jour_=date(2025, 1, 1), fiche=self.fiche,
                                     ouvrage_id=self.ouvrage.id, statut='en_cours', est_validee_=False)

    def _scope(self):
        return mock.patch(SCOPE, return_value=(None, [self.ouvrage.id]))

    def test_api_mission_suivante(self):
        url = reverse('planning:api_mission_suivante', args=[self.racine.id])
        with self._scope():
            r = self.client.post(url, json.dumps({'date': '2025-01-08', 'phase_id': str(self.pose.id)}),
                                 content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['reparation']['nb_missions'], 2)
        self.assertEqual(Reparation.objects.filter(reparation_parente=self.racine).count(), 1)

    def test_api_mission_suivante_erreurs_en_json(self):
        url = reverse('planning:api_mission_suivante', args=[self.racine.id])
        with self._scope():
            r = self.client.post(url, json.dumps({'date': 'demain', 'phase_id': str(self.pose.id)}),
                                 content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()['success'])

    def test_api_marquer_terminee_phase_non_finale(self):
        m = creer_mission_suivante(self.racine, parse_date_mg('2025-01-08'), phase_id=self.pose.id)
        with self._scope():
            r = self.client.post(reverse('planning:api_marquer_reparation_terminee', args=[m.id]))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.json()['reparation_terminee'])
        self.racine.refresh_from_db()
        self.assertFalse(self.racine.est_validee)
