from django.test import TestCase

from apps.billing.models import PointEau
from apps.geography.models import Commune, District, Fokontany, Parcelle, Region, Village
from apps.organization.models import Ouvrage, TypeOuvrage
from apps.planning import terrain_points, terrain_zones
from apps.planning.models_terrain_points import TerrainContribution
from apps.usagers.models_reunions import Autorite

PHOTO = 'data:image/jpeg;base64,AAAA'


class TerrainZonesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.region = Region.objects.create(nom_region='Analamanga')
        cls.district = District.objects.create(nom_district='Ambohidratrimo', region=cls.region)
        cls.commune = Commune.objects.create(nom_commune='Anosiala', district=cls.district)
        cls.fokontany = Fokontany.objects.create(nom_fokontany='Ankadivory', commune=cls.commune)
        cls.village = Village.objects.create(nom_village='Mandrosoa', fokontany=cls.fokontany)
        cls.parcelle = Parcelle.objects.create(reference_parcelle='P1', village=cls.village)
        type_ouvrage = TypeOuvrage.objects.create(nom_type_ouvrage='AEPG')
        cls.ouvrage = Ouvrage.objects.create(nom_ouvrage='O1', type_ouvrage=type_ouvrage)
        cls.autre_ouvrage = Ouvrage.objects.create(nom_ouvrage='O2', type_ouvrage=type_ouvrage)
        PointEau.objects.create(nomabonne='A', ouvrage=cls.ouvrage, parcelle=cls.parcelle)
        PointEau.objects.create(nomabonne='B', ouvrage=cls.ouvrage, parcelle=cls.parcelle)

    def test_zones_cover_the_whole_chain_once_each(self):
        zones = terrain_zones.serialiser_zones([self.ouvrage.id])
        self.assertEqual([z['type'] for z in zones], ['region', 'district', 'commune', 'fokontany', 'village', 'parcelle'])
        self.assertTrue(all(not z['has_photo'] for z in zones))
        commune = next(z for z in zones if z['type'] == 'commune')
        self.assertEqual(commune['autorite']['libelle'], 'Maire')
        self.assertFalse(commune['autorite']['has_name'])
        self.assertNotIn('autorite', next(z for z in zones if z['type'] == 'village'))
        self.assertEqual(terrain_zones.serialiser_zones([self.autre_ouvrage.id]), [])

    def test_stats_count_what_is_missing_and_follow_the_perimeter(self):
        zones = terrain_zones.serialiser_zones([self.ouvrage.id])
        self.assertEqual(terrain_zones.stats_zones(zones), {
            'total_zones': 6, 'zones_sans_photo': 6, 'autorites_sans_nom': 2, 'autorites_sans_telephone': 2,
        })
        self.assertEqual(terrain_zones.stats_zones(zones, [self.autre_ouvrage.id])['total_zones'], 0)

    def test_photo_and_authority_are_saved_and_leave_the_missing_list(self):
        zone = terrain_zones.zone_autorisee('fokontany', self.fokontany.id, {self.ouvrage.id})
        self.assertIsNotNone(zone)
        self.assertIsNone(terrain_zones.zone_autorisee('fokontany', self.fokontany.id, {self.autre_ouvrage.id}))
        self.assertIsNone(terrain_zones.zone_autorisee('inconnu', self.fokontany.id, {self.ouvrage.id}))

        self.assertTrue(terrain_zones.ajouter_photo(zone, PHOTO))
        self.assertFalse(terrain_zones.ajouter_photo(zone, 'data:image/jpeg;base64,BBBB'))
        self.fokontany.refresh_from_db()
        self.assertEqual((len(self.fokontany.photos), self.fokontany.photo), (2, PHOTO))

        autorite, nom_vide, tel_vide = terrain_zones.enregistrer_autorite('fokontany', zone, 'Rakoto', None)
        self.assertEqual((nom_vide, tel_vide, autorite.type_autorite, autorite.commune_id), (True, None, 'chef_fokontany', self.commune.id))
        _, nom_vide, tel_vide = terrain_zones.enregistrer_autorite('fokontany', zone, 'Rakoto Jean', '0341234567')
        self.assertEqual((nom_vide, tel_vide), (False, True))
        self.assertEqual(Autorite.objects.filter(fokontany=self.fokontany).count(), 1)

        fokontany = next(z for z in terrain_zones.serialiser_zones([self.ouvrage.id]) if z['type'] == 'fokontany')
        self.assertTrue(fokontany['has_photo'] and fokontany['photo_count'] == 2)
        self.assertEqual(fokontany['autorite']['telephone'], '0341234567')

    def test_zone_contributions_are_paid_by_the_scale_and_once_per_field(self):
        from django.db import IntegrityError, transaction

        self.assertEqual(terrain_points.BAREME['photo'], 10)
        self.assertEqual((terrain_points.BAREME['nom_autorite'], terrain_points.BAREME['tel_autorite']), (5, 5))
        self.assertEqual(terrain_points.attribuer(None, 'commune', self.commune.id, ['photo']), 0, 'sans employe : rien')
        TerrainContribution.objects.create(cible_type='commune', cible_id=str(self.commune.id), champ='photo', points=10)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TerrainContribution.objects.create(cible_type='commune', cible_id=str(self.commune.id), champ='photo', points=10)
        TerrainContribution.objects.create(cible_type='commune', cible_id=str(self.commune.id), champ='nom_autorite', points=5)
        self.assertEqual(TerrainContribution.objects.filter(cible_type='commune').count(), 2)

    def test_negative_points_count_each_zone_once_per_employee(self):
        from apps.core import points_negatifs as module
        from unittest import mock

        ouvrages = {1: {self.ouvrage.id, self.autre_ouvrage.id}}
        with mock.patch.object(module, 'ouvrages_par_employe', return_value=ouvrages), \
                mock.patch.object(module, 'manques_par_ouvrage', return_value={}):
            avant = module.points_negatifs()[1]
            # 6 zones : 6 photos + 2 autorites x 2 champs = 10 champs controles, tous vides
            self.assertEqual((avant['absolu'], avant['total']), (10, 10))

            zone = terrain_zones.zone_autorisee('commune', self.commune.id, {self.ouvrage.id})
            terrain_zones.ajouter_photo(zone, PHOTO)
            terrain_zones.enregistrer_autorite('commune', zone, 'Maire X', '0321111111')
            apres = module.points_negatifs()[1]
            self.assertEqual((apres['absolu'], apres['total']), (7, 10))
