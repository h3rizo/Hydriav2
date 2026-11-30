import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.billing.models import PointEau, TypePointEau
from apps.organization.models import Ouvrage, TypeOuvrage


class ControleCoherenceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('admin_cc', 'a@b.c', 'x')
        self.client.force_login(self.user)
        self.pmh = TypePointEau.objects.create(nom_type='PMH')
        self.t_ppmh = TypeOuvrage.objects.create(nom_type_ouvrage='PPMH')
        self.ouvrage = Ouvrage.objects.create(nom_ouvrage='Pompe A', type_ouvrage=self.t_ppmh)

    def test_page_liste_points_sans_type_et_ouvrages_sans_point(self):
        PointEau.objects.create(nomabonne='Sans type', ouvrage=self.ouvrage)
        r = self.client.get(reverse('organization:controle_coherence'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['nb_points'], 1)
        self.assertEqual(r.context['points_json'][0]['suggere'], str(self.pmh.pk))

    def test_creation_du_point_manquant(self):
        r = self.client.post(reverse('organization:controle_creer_point', args=[self.ouvrage.pk]))
        self.assertEqual(r.status_code, 200)
        point = PointEau.objects.get(ouvrage=self.ouvrage)
        self.assertEqual(point.type_point_eau, self.pmh)
        self.assertEqual(point.typeabonne, 'public')
        # un second appel est refusé : un seul point d'eau par ouvrage
        self.assertEqual(self.client.post(reverse('organization:controle_creer_point', args=[self.ouvrage.pk])).status_code, 409)
