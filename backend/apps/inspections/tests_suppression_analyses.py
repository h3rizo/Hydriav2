"""Suppression des analyses d'eau : administrateurs seulement, jeton CSRF exigé."""
import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from django.middleware.csrf import CsrfViewMiddleware
from django.test import RequestFactory, SimpleTestCase

from apps.inspections import views_analyse_eau as vues


def compte(**droits):
    return SimpleNamespace(**{'is_authenticated': True, 'is_superuser': False, 'is_staff': False, **droits})


class SuppressionAnalysesTests(SimpleTestCase):
    def setUp(self):
        self.modele = patch.object(vues, 'AnalyseEau').start()
        self.addCleanup(patch.stopall)
        self.modele.objects.count.return_value = 3

    def appeler(self, user):
        requete = RequestFactory().post('/')
        requete.user = user
        return (vues.api_analyses_eau_delete_all(requete),
                vues.api_analyse_eau_delete(requete, uuid.uuid4()))

    def test_refus_employe_et_anonyme(self):
        for user in (compte(), compte(is_authenticated=False)):
            for reponse in self.appeler(user):
                self.assertEqual(reponse.status_code, 403)
                self.assertFalse(json.loads(reponse.content)['success'])
        self.modele.objects.all.return_value.delete.assert_not_called()
        self.modele.objects.get.assert_not_called()

    def test_administrateurs(self):
        for user in (compte(is_superuser=True), compte(is_staff=True)):
            for reponse in self.appeler(user):
                self.assertEqual(reponse.status_code, 200)
        self.assertEqual(self.modele.objects.all.return_value.delete.call_count, 2)
        self.assertEqual(self.modele.objects.get.return_value.delete.call_count, 2)

    def test_jeton_csrf_exige(self):
        for vue in (vues.api_analyses_eau_delete_all, vues.api_analyse_eau_delete):
            requete = RequestFactory(enforce_csrf_checks=True).post('/')
            requete._dont_enforce_csrf_checks = False
            refus = CsrfViewMiddleware(lambda r: None).process_view(requete, vue, (), {})
            self.assertEqual(refus.status_code, 403)
