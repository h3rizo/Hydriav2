import uuid
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from apps.billing import views_suivi_compteurs as vues
from apps.billing.models import CompteurAbonne, EtalonnageCompteur, PointEau, RendezVousManque
from apps.employees.models import Employe
from apps.organization.models import Base, Organisation


class _Base(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('agent', password='x')
        base = Base.objects.create(nom_base='Base', organisation=Organisation.objects.create(nom_organisation='Org'))
        self.employe = Employe.objects.create(user=self.user, nom='Agent', nom_employe='Agent', base=base)
        self.client = Client()
        self.client.force_login(self.user)
        self.point = PointEau.objects.create(nomabonne='Abonné A')
        self.autre = PointEau.objects.create(nomabonne='Abonné B')
        patcher = mock.patch.object(vues, '_points_accessibles', return_value=PointEau.objects.filter(pk=self.point.pk))
        patcher.start()
        self.addCleanup(patcher.stop)


class EtalonnageTerrainTests(_Base):
    def post(self, **extra):
        data = {'point_eau_id': str(self.point.pk), 'date_etalonnage': '2026-10-01', 'index_mesure': '12.50',
                'volume_etalon': '10.00', 'commentaire': '', 'local_uuid': str(uuid.uuid4())}
        data.update(extra)
        return self.client.post('/facturation/api/etalonnage-compteur-terrain/', data, HTTP_HOST='www.hydria.mg')

    def test_enregistre_avec_ecart_signe(self):
        reponse = self.post()
        self.assertEqual(reponse.status_code, 200, reponse.content)
        self.assertEqual(EtalonnageCompteur.objects.get().ecart, Decimal('2.50'))

    def test_ecart_negatif(self):
        self.post(index_mesure='8', volume_etalon='10')
        self.assertEqual(EtalonnageCompteur.objects.get().ecart, Decimal('-2.00'))

    def test_rejouer_ne_duplique_pas(self):
        identifiant = str(uuid.uuid4())
        self.post(local_uuid=identifiant)
        self.assertTrue(self.post(local_uuid=identifiant).json().get('duplicate'))
        self.assertEqual(EtalonnageCompteur.objects.count(), 1)

    def test_abonne_non_autorise_refuse(self):
        self.assertEqual(self.post(point_eau_id=str(self.autre.pk)).status_code, 404)

    def test_compteur_d_un_autre_abonne_refuse(self):
        compteur = CompteurAbonne.objects.create(point_eau=self.autre, numero='C-9', date_installation=date(2026, 1, 1))
        self.assertEqual(self.post(compteur_id=str(compteur.pk)).status_code, 404)
        self.assertEqual(EtalonnageCompteur.objects.count(), 0)

    def test_valeurs_negatives_refusees(self):
        self.assertEqual(self.post(index_mesure='-1').status_code, 400)


class PassageManqueTerrainTests(_Base):
    def post(self, **extra):
        data = {'point_eau_id': str(self.point.pk), 'date_passage': '2026-10-02', 'motif': 'absent',
                'explication': '', 'local_uuid': str(uuid.uuid4())}
        data.update(extra)
        return self.client.post('/facturation/api/passage-manque-terrain/', data, HTTP_HOST='www.hydria.mg')

    def test_enregistre_avec_agent_connecte(self):
        reponse = self.post()
        self.assertEqual(reponse.status_code, 200, reponse.content)
        passage = RendezVousManque.objects.get()
        self.assertEqual((passage.agent, passage.motif, passage.date_passage), (self.employe, 'absent', date(2026, 10, 2)))

    def test_rejouer_ne_duplique_pas(self):
        identifiant = str(uuid.uuid4())
        self.post(local_uuid=identifiant)
        self.assertTrue(self.post(local_uuid=identifiant).json().get('duplicate'))
        self.assertEqual(RendezVousManque.objects.count(), 1)

    def test_motif_inconnu_refuse(self):
        self.assertEqual(self.post(motif='vacances').status_code, 400)

    def test_abonne_non_autorise_refuse(self):
        self.assertEqual(self.post(point_eau_id=str(self.autre.pk)).status_code, 404)

    def test_utilisateur_sans_employe_refuse(self):
        self.employe.delete()
        self.assertEqual(self.post().status_code, 404)
