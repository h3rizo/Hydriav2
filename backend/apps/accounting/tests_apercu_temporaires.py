import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, TestCase

from apps.accounting import views_saisie_workflow as workflow
from apps.accounting.models import DiameXTemporaire
from apps.employees.models import Employe
from apps.organization.models import Base, Organisation


class ApercuTemporairesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        org = Organisation.objects.create(nom_organisation='ZzApercuTemp')
        base = Base.objects.create(nom_base='ZzApercuBase', organisation=org)
        cls.moi = Employe.objects.create(nom_employe='Moi', nom='Moi', surnom='MOI', base=base)
        cls.autre = Employe.objects.create(nom_employe='Autre', nom='Autre', surnom='AUTRE', base=base)
        for emp, statut, out in ((cls.moi, 'valide', 1000), (cls.moi, 'exporte', 500),
                                 (cls.autre, 'valide', 7000)):
            DiameXTemporaire.objects.create(
                type_transaction='depense', journal_code='CVAV', date_m=date(2025, 1, 1),
                description='Ligne ' + emp.surnom, montant_in=0, montant_out=out,
                compte_code='606100', statut=statut, created_by=emp,
            )

    def _appel(self, employe, directeur=False, superuser=False):
        request = RequestFactory().get('/x/')
        request.user = SimpleNamespace(is_authenticated=True, is_superuser=superuser, employe=employe)
        with patch('apps.employees.permissions.is_directeur_poste', return_value=directeur):
            response = workflow.api_saisie_temporaires_apercu.__wrapped__.__wrapped__(request)
        return json.loads(response.content)

    def test_employe_ne_voit_que_ses_lignes(self):
        d = self._appel(self.moi)
        self.assertFalse(d['tous'])
        self.assertEqual({l['description'] for l in d['lignes']}, {'Ligne MOI'})
        self.assertEqual(len(d['lignes']), 2)
        self.assertEqual(d['a_exporter'], 1)        # la ligne exportee n'est plus a exporter
        self.assertEqual(d['total_out'], 1000)

    def test_directeur_voit_tout(self):
        d = self._appel(self.moi, directeur=True)
        self.assertTrue(d['tous'])
        self.assertEqual(len(d['lignes']), 3)
        self.assertEqual(d['a_exporter'], 2)
        self.assertIn('AUTRE', {l['auteur'] for l in d['lignes']})

    def test_sans_employe_rien(self):
        d = self._appel(None)
        self.assertEqual(d['lignes'], [])
