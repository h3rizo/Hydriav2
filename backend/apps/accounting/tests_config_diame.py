import json

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.organization.models import Compte, ConfigDiame, Organisation


class ConfigDiameCrudTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('adm', 'a@a.mg', 'x')
        cls.simple = User.objects.create_user('simple', password='x')
        cls.org = Organisation.objects.create(nom_organisation='Org test')
        cls.c1 = Compte.objects.create(nom_compte='Mobilier', compte='218001', organisation=cls.org)
        cls.c2 = Compte.objects.create(nom_compte='Outillage', compte='218010', organisation=cls.org)

    def _post(self, url, data=None):
        return self.client.post(url, json.dumps(data or {}), content_type='application/json')

    def test_acces_refuse_sans_droit(self):
        self.client.force_login(self.simple)
        self.assertEqual(self.client.get('/comptabilite/config-diame/api/').status_code, 403)
        self.assertEqual(self.client.get('/comptabilite/config-diame/').status_code, 403)

    def test_cascade_creer_rattacher_detacher_supprimer(self):
        self.client.force_login(self.admin)
        r = self._post('/comptabilite/config-diame/api/save/', {'code_diame': 'A22MOB', 'libelle_diame': 'Mobilier'})
        self.assertTrue(r.json()['success'])
        code_id = r.json()['code']['id']
        # doublon refusé
        self.assertEqual(self._post('/comptabilite/config-diame/api/save/', {'code_diame': 'A22MOB'}).status_code, 400)
        # rattacher
        r = self._post(f'/comptabilite/config-diame/api/{code_id}/comptes/', {'ajouter': [str(self.c1.id), str(self.c2.id)]})
        self.assertEqual(r.json()['ajoutes'], 2)
        data = self.client.get('/comptabilite/config-diame/api/').json()
        self.assertEqual(len(data['codes'][0]['comptes']), 2)
        self.assertEqual(data['sans_code'], [])
        # détacher un compte
        self._post(f'/comptabilite/config-diame/api/{code_id}/comptes/', {'retirer': [str(self.c1.id)]})
        self.c1.refresh_from_db()
        self.assertIsNone(self.c1.config_diame)
        # modifier
        r = self._post(f'/comptabilite/config-diame/api/{code_id}/save/', {'code_diame': 'A22MOB', 'libelle_diame': 'Nouveau'})
        self.assertEqual(r.json()['code']['libelle_diame'], 'Nouveau')
        # supprimer : le compte restant est détaché, pas supprimé
        r = self._post(f'/comptabilite/config-diame/api/{code_id}/delete/')
        self.assertEqual(r.json()['comptes_detaches'], 1)
        self.assertTrue(Compte.objects.filter(pk=self.c2.pk, config_diame__isnull=True).exists())

    def test_page_et_bouton_navbar(self):
        self.client.force_login(self.admin)
        r = self.client.get('/comptabilite/config-diame/')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Codes DIAME')
