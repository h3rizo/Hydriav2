"""Tests du champ « type de clôture à essayer » (captages) et de sa page de suivi.

Lancer : python manage.py test apps.organization.tests_suivi_cloture_essai --testrunner django.test.runner.DiscoverRunner
"""
import json

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from apps.employees.models import Employe
from apps.infrastructure.models import EquipementConstitutif, TypeEquipement
from apps.billing.models import PointEau
from apps.geography.models import Commune, District, Fokontany, Parcelle, Region, Village
from apps.organization.views_suivi_cloture import SANS_LOCALISATION, _regrouper
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage


class NormalisationTests(SimpleTestCase):
    def test_garde_codes_valides_sans_doublon_dans_l_ordre(self):
        res = EquipementConstitutif.normaliser_types_cloture_essai(
            ['takohaka', 'inconnu', 'bambous', 'takohaka'])
        self.assertEqual(res, ['bambous', 'takohaka'])

    def test_vide_ou_none(self):
        self.assertEqual(EquipementConstitutif.normaliser_types_cloture_essai(None), [])
        self.assertEqual(EquipementConstitutif.normaliser_types_cloture_essai([]), [])

    def test_libelles(self):
        eq = EquipementConstitutif(nom='C1', types_cloture_essai=['haie_vive', 'bambous'])
        self.assertEqual(eq.types_cloture_essai_libelles(), ['Haie vive', 'Bambous'])


class SuiviClotureEssaiVueTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_superuser('suivi_cloture', 'x@example.com', 'pw-test-123')
        organisation = Organisation.objects.create(nom_organisation='Org Test')
        base = Base.objects.create(nom_base='Base Test', organisation=organisation)
        Employe.objects.create(user=self.user, nom_employe='Agent Test', nom='Test', surnom='AG', base=base)
        self.client = Client()
        self.client.force_login(self.user)
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='Adduction test')
        self.ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage test cloture', type_ouvrage=type_ouvrage)
        type_captage = TypeEquipement.objects.create(nom_type='Captage')
        type_autre = TypeEquipement.objects.create(nom_type='Reservoir')
        self.captage = EquipementConstitutif.objects.create(
            nom='Captage A', type_equipement=type_captage, ouvrage=self.ouvrage)
        self.reservoir = EquipementConstitutif.objects.create(
            nom='Reservoir A', type_equipement=type_autre, ouvrage=self.ouvrage)

    def test_page_liste_uniquement_les_captages(self):
        rep = self.client.get(reverse('organization:suivi_cloture_essai'))
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, 'Captage A')
        self.assertNotContains(rep, 'Reservoir A')

    def test_api_met_a_jour_et_filtre(self):
        url = reverse('organization:api_cloture_essai_update', args=[self.captage.pk])
        rep = self.client.post(url, data=json.dumps({'types': ['takohaka', 'bambous', 'zzz']}),
                               content_type='application/json')
        self.assertEqual(rep.status_code, 200)
        self.captage.refresh_from_db()
        self.assertEqual(self.captage.types_cloture_essai, ['bambous', 'takohaka'])

        rep = self.client.get(reverse('organization:suivi_cloture_essai') + '?type=takohaka')
        self.assertContains(rep, 'Captage A')
        rep = self.client.get(reverse('organization:suivi_cloture_essai') + '?type=haie_vive')
        self.assertNotContains(rep, 'Captage A')

    def test_api_refuse_un_equipement_non_captage(self):
        url = reverse('organization:api_cloture_essai_update', args=[self.reservoir.pk])
        rep = self.client.post(url, data=json.dumps({'types': ['bambous']}),
                               content_type='application/json')
        self.assertEqual(rep.status_code, 404)

    def test_api_json_invalide(self):
        url = reverse('organization:api_cloture_essai_update', args=[self.captage.pk])
        rep = self.client.post(url, data='{pas du json', content_type='application/json')
        self.assertEqual(rep.status_code, 400)
        self.assertFalse(rep.json()['success'])


class RegroupementGeographiqueTests(SimpleTestCase):
    def test_arbre_region_district_commune_trie_et_compte(self):
        def l(geo, nom):
            return {'equipement': nom, 'types': [], 'geo': geo}

        lignes = [
            l(('DIANA', 'Ambanja', 'Ambanja'), 'c1'),
            l(('ANALANJIROFO', 'Maroantsetra', 'Rantabe'), 'c2'),
            l(('DIANA', 'Ambanja', 'Ambanja'), 'c3'),
            l(('DIANA', 'Ambilobe', 'Ambilobe'), 'c4'),
            l((SANS_LOCALISATION,) * 3, 'c5'),
        ]
        arbre = _regrouper(lignes)
        self.assertEqual([r['nom'] for r in arbre], ['ANALANJIROFO', 'DIANA', SANS_LOCALISATION])
        diana = arbre[1]
        self.assertEqual(diana['total'], 3)
        self.assertEqual([d['nom'] for d in diana['districts']], ['Ambanja', 'Ambilobe'])
        self.assertEqual(diana['districts'][0]['communes'][0]['total'], 2)

    def test_aucune_ligne(self):
        self.assertEqual(_regrouper([]), [])


class SuiviClotureEssaiGeographieTests(SuiviClotureEssaiVueTests):
    def test_page_regroupee_par_region_district_commune(self):
        region = Region.objects.create(nom_region='DIANA')
        district = District.objects.create(nom_district='Ambanja', region=region)
        commune = Commune.objects.create(nom_commune='Ambanja', district=district)
        fokontany = Fokontany.objects.create(nom_fokontany='Centre', commune=commune)
        village = Village.objects.create(nom_village='Antsakoamanondro', fokontany=fokontany)
        parcelle = Parcelle.objects.create(village=village)
        PointEau.objects.create(nomabonne='Rakoto', ouvrage=self.ouvrage, idxls='1', parcelle=parcelle)
        rep = self.client.get(reverse('organization:suivi_cloture_essai'))
        self.assertEqual(rep.status_code, 200)
        self.assertContains(rep, 'DIANA')
        self.assertContains(rep, 'District : Ambanja')
        self.assertContains(rep, 'Commune : Ambanja')
        self.assertNotContains(rep, SANS_LOCALISATION)

    def test_captage_sans_point_d_eau_va_dans_sans_localisation(self):
        rep = self.client.get(reverse('organization:suivi_cloture_essai'))
        self.assertContains(rep, SANS_LOCALISATION)
