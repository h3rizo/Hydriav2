"""Synchro Terrain : operation `update_equipment_cloture` (type de cloture a essayer d'un captage).

Lancer : python manage.py test apps.planning.tests_cloture_essai_sync --testrunner django.test.runner.DiscoverRunner
"""
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from apps.employees.models import Employe
from apps.infrastructure.models import EquipementConstitutif, TypeEquipement
from apps.organization.models import Base, Organisation, Ouvrage, TypeOuvrage

URL = '/plannings/api/mobile/terrain/sync-item/'


class SyncClotureEssaiTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user('terrain_cloture', password='x', is_superuser=True, is_staff=True)
        organisation = Organisation.objects.create(nom_organisation='Org Test')
        base = Base.objects.create(nom_base='Base Test', organisation=organisation)
        Employe.objects.create(user=user, nom_employe='Agent Test', nom='Test', surnom='AG', base=base)
        self.client = Client()
        self.client.force_login(user)
        ouvrage = Ouvrage.objects.create(nom_ouvrage='Ouvrage cloture', type_ouvrage=TypeOuvrage.objects.create(nom_type_ouvrage='AEPG'))
        self.captage = EquipementConstitutif.objects.create(
            nom='Captage 1', ouvrage=ouvrage, type_equipement=TypeEquipement.objects.create(nom_type='Captage'))
        self.reservoir = EquipementConstitutif.objects.create(
            nom='Reservoir 1', ouvrage=ouvrage, type_equipement=TypeEquipement.objects.create(nom_type='Reservoir'))
        patcher = mock.patch(
            'apps.planning.views_preparation_tournee._get_scoped_ouvrage_ids_for_request',
            return_value=(None, [ouvrage.id]),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def envoyer(self, equipment, **extra):
        payload = {'operation_type': 'update_equipment_cloture', 'equipment_id': str(equipment.pk), **extra}
        return self.client.post(URL, data=json.dumps(payload), content_type='application/json')

    def test_enregistre_normalise_et_confirme(self):
        rep = self.envoyer(self.captage, types_cloture_essai=['takohaka', 'bambous'])
        self.assertEqual(rep.status_code, 200, rep.content)
        self.captage.refresh_from_db()
        self.assertEqual(self.captage.types_cloture_essai, ['bambous', 'takohaka'])
        self.assertEqual(rep.json()['server_value'], {'types_cloture_essai': ['bambous', 'takohaka']})

    def test_renvoi_identique_est_idempotent(self):
        self.envoyer(self.captage, types_cloture_essai=['bambous'])
        rep = self.envoyer(self.captage, types_cloture_essai=['bambous'])
        self.assertEqual(rep.status_code, 200)
        self.assertTrue(rep.json().get('duplicate_prevented'))

    def test_liste_vide_efface(self):
        self.envoyer(self.captage, types_cloture_essai=['bambous'])
        rep = self.envoyer(self.captage, types_cloture_essai=[])
        self.assertEqual(rep.status_code, 200)
        self.captage.refresh_from_db()
        self.assertEqual(self.captage.types_cloture_essai, [])

    def test_refus_non_captage_type_inconnu_et_non_liste(self):
        self.assertEqual(self.envoyer(self.reservoir, types_cloture_essai=['bambous']).status_code, 400)
        self.assertEqual(self.envoyer(self.captage, types_cloture_essai=['beton']).status_code, 400)
        self.assertEqual(self.envoyer(self.captage, types_cloture_essai='bambous').status_code, 400)

    def test_conflit_si_modifie_depuis_la_base(self):
        ancienne = (self.captage.updated_at - timedelta(hours=1)).isoformat()
        rep = self.envoyer(self.captage, types_cloture_essai=['bambous'], base_updated_at=ancienne)
        self.assertEqual(rep.status_code, 409)
        self.assertTrue(rep.json()['conflict'])
        rep = self.envoyer(self.captage, types_cloture_essai=['bambous'], base_updated_at=ancienne, force_sync=True)
        self.assertEqual(rep.status_code, 200)


class FicheMobileClotureEssaiTests(SyncClotureEssaiTests):
    """La fiche Recherche de l'app expose le choix et dit si l'equipement est un captage."""

    def test_bloc_terrain_expose_le_choix(self):
        from apps.core.views_mobile_search import _mobile_terrain_block

        self.captage.types_cloture_essai = ['bambous']
        bloc = _mobile_terrain_block('equipement', self.captage)
        self.assertTrue(bloc['is_captage'])
        self.assertEqual(bloc['types_cloture_essai'], ['bambous'])
        self.assertFalse(_mobile_terrain_block('equipement', self.reservoir)['is_captage'])
