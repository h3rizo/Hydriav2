"""Changement de compteur depuis l'app Terrain : tous les agents, idempotent, conflit de version."""
import uuid
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from apps.billing import views_changement_compteur_mobile as vues
from apps.billing.models import (
    ChangementCompteurAbonne, ChangementCompteurTete, CompteurAbonne, CompteurTete, PointEau, Releve,
)
from apps.organization.models import Ouvrage, TypeOuvrage


class ChangementCompteurMobileBase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='x')  # simple agent, pas Directeur
        self.client = Client()
        self.client.force_login(self.user)
        self.ouvrage = Ouvrage.objects.create(
            nom_ouvrage='Ouvrage', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        patcher = mock.patch.object(vues, '_get_allowed_ouvrage_ids', return_value=[self.ouvrage.id])
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch('apps.organization.views_compteurs_releves._allowed_compteurs_queryset',
                             side_effect=lambda user: CompteurTete.objects.all())
        patcher.start()
        self.addCleanup(patcher.stop)


class ChangementCompteurAbonneMobileTests(ChangementCompteurMobileBase):
    def setUp(self):
        super().setUp()
        self.point = PointEau.objects.create(nomabonne='Abonne A', ouvrage=self.ouvrage)
        self.ancien = CompteurAbonne.objects.create(
            point_eau=self.point, numero='OLD-1', date_installation=date(2025, 1, 1), index_initial=Decimal('0'))
        self.point.compteur_abonne_actuel = self.ancien
        self.point.save(update_fields=['compteur_abonne_actuel'])
        Releve.objects.create(
            point_eau=self.point, abonne='Abonne A', datereleve=date(2026, 9, 5), ancienindex=0, nouvelindex=40,
            consommation=40)

    def post(self, **extra):
        data = {'point_eau_id': str(self.point.id), 'date_changement': '2026-10-02', 'nouveau_numero': 'NEW-1',
                'ancien_numero': 'OLD-1', 'index_initial_nouveau': '0',
                'index_retrait': '52,5', 'motif': 'defectueux', 'explication': 'Compteur bloque',
                'local_uuid': str(uuid.uuid4())}
        data.update(extra)
        return self.client.post('/facturation/api/mobile/changement-compteur/abonne/', data, HTTP_HOST='www.hydria.mg')

    def test_un_agent_non_directeur_change_le_compteur(self):
        reponse = self.post()
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.point.refresh_from_db()
        self.assertEqual(self.point.compteur_abonne_actuel.numero, 'NEW-1')
        changement = ChangementCompteurAbonne.objects.get()
        self.assertEqual((changement.index_retrait, changement.volume_ancien), (Decimal('52.5'), Decimal('12.5')))
        self.assertEqual(reponse.json()['compteur']['numero'], 'NEW-1')

    def test_rejouer_ne_duplique_pas(self):
        self.post()
        reponse = self.post(local_uuid=str(uuid.uuid4()))
        self.assertTrue(reponse.json().get('duplicate'))
        self.assertEqual(ChangementCompteurAbonne.objects.count(), 1)

    def test_conflit_si_le_compteur_actif_a_change(self):
        reponse = self.post(ancien_numero='AUTRE-9')
        self.assertEqual(reponse.status_code, 409)
        self.assertTrue(reponse.json()['conflict'])
        self.assertEqual(reponse.json()['server_value']['compteur']['numero'], 'OLD-1')
        self.assertEqual(ChangementCompteurAbonne.objects.count(), 0)

    def test_regles_metier_reutilisees(self):
        self.assertEqual(self.post(date_changement='2026-08-01').status_code, 400)  # anterieur au dernier releve
        self.assertEqual(self.post(nouveau_numero='old-1').status_code, 400)  # meme numero
        self.assertEqual(self.post(index_retrait='').status_code, 400)  # retrait obligatoire
        self.assertEqual(self.post(motif='inconnu').status_code, 400)
        self.assertEqual(ChangementCompteurAbonne.objects.count(), 0)

    def test_compteur_illisible_avec_estimation(self):
        reponse = self.post(ancien_compteur_illisible='true', index_retrait='', consommation_ancienne_estimee='7')
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.assertEqual(ChangementCompteurAbonne.objects.get().volume_ancien, Decimal('7'))

    def test_point_hors_perimetre_refuse(self):
        with mock.patch.object(vues, '_get_allowed_ouvrage_ids', return_value=[]):
            self.assertEqual(self.post().status_code, 404)

    def test_jeton_ou_session_requis(self):
        reponse = Client().post('/facturation/api/mobile/changement-compteur/abonne/', {}, HTTP_HOST='www.hydria.mg')
        self.assertIn(reponse.status_code, (401, 403))


class ChangementCompteurTeteMobileTests(ChangementCompteurMobileBase):
    def setUp(self):
        super().setUp()
        self.tete = CompteurTete.objects.create(
            ouvrage=self.ouvrage, numerocompteur='CT-1', index_initial=Decimal('0'), date_installation=date(2025, 1, 1))

    def post(self, **extra):
        data = {'compteur_id': str(self.tete.id), 'date_changement': '2026-10-02', 'nouveau_numero': 'CT-2',
                'index_retrait': '100', 'index_initial_nouveau': '0', 'motif': 'defectueux', 'ancien_numero': 'CT-1',
                'explication': 'Compteur bloque', 'local_uuid': str(uuid.uuid4())}
        data.update(extra)
        return self.client.post('/facturation/api/mobile/changement-compteur/tete/', data, HTTP_HOST='www.hydria.mg')

    def test_remplace_le_compteur_de_tete(self):
        reponse = self.post()
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.tete.refresh_from_db()
        self.assertEqual(self.tete.statut, 'hors_service')
        self.assertEqual(ChangementCompteurTete.objects.get().nouveau_compteur.numerocompteur, 'CT-2')
        self.assertEqual(reponse.json()['compteur']['numero'], 'CT-2')

    def test_rejouer_ne_duplique_pas_et_autre_numero_est_un_conflit(self):
        self.post()
        self.assertTrue(self.post().json().get('duplicate'))
        conflit = self.post(nouveau_numero='CT-9')
        self.assertEqual(conflit.status_code, 409)
        self.assertEqual(conflit.json()['server_value']['compteur']['numero'], 'CT-2')
        self.assertEqual(ChangementCompteurTete.objects.count(), 1)

    def test_deux_changements_successifs_hors_ligne(self):
        self.post()
        suite = self.post(nouveau_numero='CT-3', ancien_numero='CT-2', index_retrait='10')
        self.assertEqual(suite.status_code, 200, suite.content)
        self.assertEqual(suite.json()['compteur']['numero'], 'CT-3')
        self.assertTrue(self.post(nouveau_numero='CT-3', ancien_numero='CT-2').json().get('duplicate'))
        self.assertEqual(ChangementCompteurTete.objects.count(), 2)

    def test_regles_metier_reutilisees(self):
        self.assertEqual(self.post(nouveau_numero='ct-1').status_code, 400)
        self.assertEqual(self.post(explication='ok').status_code, 400)
        self.assertEqual(self.post(index_retrait='-1').status_code, 400)
        self.assertEqual(ChangementCompteurTete.objects.count(), 0)
