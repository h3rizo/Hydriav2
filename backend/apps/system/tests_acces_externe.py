"""Comptes externes (clients, candidats) limites a leurs pages ; donnees internes reservees aux employes."""
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase

from apps.system.middleware import ExternalAccountAccessMiddleware


def _user(**kw):
    base = dict(is_authenticated=True, is_superuser=False, is_staff=False, client=None)
    base.update(kw)
    return SimpleNamespace(**base)


class ExternalAccountAccessMiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.mw = ExternalAccountAccessMiddleware(lambda request: HttpResponse('ok'))
        self.rf = RequestFactory()

    def _get(self, path, user, user_type, **extra):
        request = self.rf.get(path, **extra)
        request.user = user
        with mock.patch('apps.employees.helpers.get_user_type', return_value=user_type):
            return self.mw(request)

    def test_employe_passe_partout(self):
        self.assertEqual(self._get('/comptabilite/entries/', _user(), 'employe').status_code, 200)

    def test_staff_client_passe(self):
        self.assertEqual(self._get('/comptabilite/entries/', _user(is_staff=True), 'client').status_code, 200)

    def test_client_refuse_grand_livre_redirige_vers_son_point(self):
        client = _user(client=SimpleNamespace(point_eau_id='11111111-1111-1111-1111-111111111111'))
        r = self._get('/comptabilite/entries/', client, 'client')
        self.assertEqual(r.status_code, 302)
        self.assertIn('/recherche/details/point_eau/11111111-1111-1111-1111-111111111111/', r['Location'])

    def test_client_api_refusee_en_json(self):
        r = self._get('/api/search/', _user(), 'client', HTTP_ACCEPT='application/json')
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r['Content-Type'], 'application/json')

    def test_client_pages_autorisees(self):
        for path in ('/client/', '/recherche/details/point_eau/x/', '/recherche/details/ouvrage/x/', '/recherche/point-eau/x/signaler-reparation/', '/static/a.css', '/accounts/logout/'):
            self.assertEqual(self._get(path, _user(), 'client').status_code, 200, path)

    def test_client_fiche_employe_refusee(self):
        self.assertEqual(self._get('/recherche/details/employe/x/', _user(), 'client', HTTP_ACCEPT='application/json').status_code, 403)

    def test_candidat_limite_au_recrutement(self):
        self.assertEqual(self._get('/recrutement/test/abc/', _user(), 'candidat').status_code, 200)
        self.assertEqual(self._get('/recrutement/dashboard/', _user(), 'candidat').status_code, 200)
        r = self._get('/comptabilite/entries/', _user(), 'candidat')
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r['Location'], '/recrutement/dashboard/')
        self.assertEqual(self._get('/recrutement/gestion/candidats/', _user(), 'candidat', HTTP_ACCEPT='application/json').status_code, 403)

    def test_candidat_post_interne_refuse(self):
        request = self.rf.post('/facturation/api/paiement/mvola/initier/')
        request.user = _user()
        with mock.patch('apps.employees.helpers.get_user_type', return_value='candidat'):
            self.assertEqual(self.mw(request).status_code, 403)


class VuesInternesReserveesTests(TestCase):
    def setUp(self):
        self.sans_profil = User.objects.create_user('sans_profil_test', password='x')
        self.staff = User.objects.create_user('staff_test', password='x', is_staff=True)

    def test_grand_livre_refuse_sans_profil_employe(self):
        self.client.force_login(self.sans_profil)
        self.assertEqual(self.client.get('/comptabilite/entries/', {'view_mode': 'grand_livre'}).status_code, 403)

    def test_recherche_globale_refusee_sans_profil_employe(self):
        self.client.force_login(self.sans_profil)
        r = self.client.get('/api/search/', {'q': 'test'})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()['results'], [])

    def test_recherche_globale_staff(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get('/api/search/', {'q': 'zz'}).status_code, 200)
