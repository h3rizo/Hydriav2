import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Commune, District, Fokontany, Parcelle, Region, Village

PHOTO_A = 'data:image/jpeg;base64,AAAA'
PHOTO_B = 'data:image/jpeg;base64,BBBB'
PHOTO_C = 'data:image/jpeg;base64,CCCC'


class PhotosMultiplesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.region = Region.objects.create(nom_region='R')
        cls.district = District.objects.create(nom_district='D', region=cls.region)
        cls.commune = Commune.objects.create(nom_commune='C', district=cls.district)
        cls.fokontany = Fokontany.objects.create(nom_fokontany='F', commune=cls.commune)
        cls.village = Village.objects.create(nom_village='V', fokontany=cls.fokontany)
        cls.user = get_user_model().objects.create_user('u', password='p')

    def setUp(self):
        self.client.force_login(self.user)

    def post(self, name, payload):
        return self.client.post(reverse(f'geography:{name}'), json.dumps(payload), content_type='application/json')

    def test_create_with_several_photos_keeps_first_as_cover(self):
        response = self.post('api_create', {
            'type': 'commune', 'name': 'C2', 'parent_id': str(self.district.id), 'photos': [PHOTO_A, PHOTO_B],
        })
        self.assertTrue(response.json()['success'], response.content)
        commune = Commune.objects.get(nom_commune='C2')
        self.assertEqual(commune.photos, [PHOTO_A, PHOTO_B])
        self.assertEqual(commune.photo, PHOTO_A)

    def test_update_replaces_and_removes_photos(self):
        parcelle = Parcelle.objects.create(reference_parcelle='P1', village=self.village, photo=PHOTO_A, photos=[PHOTO_A])
        response = self.post('api_update', {
            'type': 'parcelle', 'id': str(parcelle.id), 'name': 'P1', 'photos': [PHOTO_B, PHOTO_C, PHOTO_B],
        })
        self.assertTrue(response.json()['success'], response.content)
        parcelle.refresh_from_db()
        self.assertEqual(parcelle.photos, [PHOTO_B, PHOTO_C], 'doublons ignores')
        self.assertEqual(parcelle.photo, PHOTO_B)

        self.post('api_update', {'type': 'parcelle', 'id': str(parcelle.id), 'name': 'P1', 'photos': []})
        parcelle.refresh_from_db()
        self.assertEqual((parcelle.photos, parcelle.photo), ([], None))

    def test_legacy_single_photo_payload_still_works(self):
        response = self.post('api_create', {
            'type': 'region', 'name': 'R2', 'photo': PHOTO_A,
        })
        self.assertTrue(response.json()['success'], response.content)
        region = Region.objects.get(nom_region='R2')
        self.assertEqual((region.photos, region.photo), ([PHOTO_A], PHOTO_A))

    def test_invalid_and_too_many_photos_are_rejected(self):
        bad = self.post('api_create', {'type': 'region', 'name': 'X', 'photos': ['http://exemple.mg/a.jpg']}).json()
        self.assertFalse(bad['success'])
        trop = self.post('api_create', {
            'type': 'region', 'name': 'Y', 'photos': [f'data:image/jpeg;base64,{i}AAA' for i in range(13)],
        }).json()
        self.assertFalse(trop['success'])
        self.assertFalse(Region.objects.filter(nom_region__in=['X', 'Y']).exists())

    def test_lists_expose_photos_and_fall_back_on_legacy_photo(self):
        Fokontany.objects.filter(pk=self.fokontany.pk).update(photo=PHOTO_A, photos=[])
        Commune.objects.filter(pk=self.commune.pk).update(photo=PHOTO_A, photos=[PHOTO_A, PHOTO_B])
        fokontanys = self.client.get(reverse('geography:api_fokontanys', args=[self.commune.id])).json()
        self.assertEqual(fokontanys[0]['photos'], [PHOTO_A])
        communes = self.client.get(reverse('geography:api_communes', args=[self.district.id])).json()
        self.assertEqual(communes[0]['photos'], [PHOTO_A, PHOTO_B])
