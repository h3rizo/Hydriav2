"""Salaires (paie, contrats, comptabilite) : postes ayant acces aux salaires (aucune base necessaire)."""
import json
import uuid
from types import SimpleNamespace

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from apps.employees import acces_paie, urls


def compte(poste=None, **droits):
    employe = SimpleNamespace(poste=SimpleNamespace(nom_poste=poste)) if poste else None
    return SimpleNamespace(**{'is_authenticated': True, 'is_superuser': False, 'employe': employe, **droits})


def temoin(request, *args, **kwargs):
    return HttpResponse('ok')


class AccesPaieTests(SimpleTestCase):
    def appeler(self, user, chemin='/grilles-salaire/', concerne=None, data=None, kwargs=None, **extra):
        requete = (RequestFactory().post(chemin, data, **extra) if data is not None else RequestFactory().get(chemin))
        requete.user = user
        vue = acces_paie.paie_required(temoin, *([concerne] if concerne else []))
        return vue(requete, **(kwargs or {}))

    def test_postes(self):
        for poste in ('Directeur', 'Directeur adjoint', 'Chef secteur', 'Assistant(e) admin',
                      'Responsable administratif et financier', "Chargé d'appui"):
            self.assertEqual(self.appeler(compte(poste)).status_code, 200, poste)
        self.assertEqual(self.appeler(compte(is_superuser=True)).status_code, 200)
        self.assertEqual(self.appeler(compte('Responsable opérationnel')).status_code, 200)
        for poste in ('Caissière', 'Superviseur technique', 'Agent de recouvrement', 'Visiteur', None):
            self.assertEqual(self.appeler(compte(poste)).status_code, 403, poste)

    def test_refus_json_et_anonyme(self):
        reponse = self.appeler(compte('Caissière'), '/grilles-salaire/api/create/', data={})
        self.assertEqual(reponse.status_code, 403)
        self.assertFalse(json.loads(reponse.content)['success'])
        anonyme = SimpleNamespace(is_authenticated=False)
        self.assertEqual(self.appeler(anonyme).status_code, 302)
        self.assertEqual(self.appeler(anonyme, '/api/salaires-mensuels/').status_code, 401)

    def test_vues_generiques(self):
        agent = compte('Caissière')
        for type_, code in (('grille', 403), ('salaire', 403), ('employe', 200), ('contrat', 200)):
            for extra in ({'data': {'type': type_}},
                          {'data': json.dumps({'type': type_}), 'content_type': 'application/json'}):
                r = self.appeler(agent, '/api/delete/', acces_paie._concerne_type, **extra)
                self.assertEqual(r.status_code, code, (type_, extra))
        for modele, code in (('salaires', 403), ('grilles_salaire', 403), ('employes', 200)):
            r = self.appeler(agent, '/export-excel/x/', acces_paie._concerne_modele, kwargs={'model_name': modele})
            self.assertEqual(r.status_code, code, modele)

    def test_routes(self):
        proteges = {r.callback.__name__ for r in urls.urlpatterns if getattr(r.callback, 'acces_paie', False)}
        attendus = acces_paie.VUES_PAIE | acces_paie.VUES_GENERIQUES | acces_paie.VUES_EXCEL
        self.assertEqual(attendus - proteges, set())
        for route in urls.urlpatterns:
            module = route.callback.__module__.rsplit('.', 1)[-1]
            if module in acces_paie.MODULES_PAIE and route.callback.__name__ not in acces_paie.VUES_LIBRES:
                self.assertIn(route.callback.__name__, proteges)
        self.assertFalse({'employe_list', 'api_contrats', 'frais_medicaux_workflow',
                          'api_simuler_salaire_depuis_net'} & proteges)

    def test_contrat_salaire_retire(self):
        from apps.employees.forms import ContratForm
        self.assertNotIn('salaire_brut_base', acces_paie.retirer_salaire_contrat(ContratForm(), compte('Caissière')).fields)
        self.assertIn('salaire_brut_base', acces_paie.retirer_salaire_contrat(ContratForm(), compte('Responsable opérationnel')).fields)

    def test_compta(self):
        from apps.accounting import urls as urls_compta
        from apps.accounting.views import _can_view_sensitive_diamex_lines as voit
        proteges = {r.callback.__name__ for r in urls_compta.urlpatterns if getattr(r.callback, 'acces_paie', False)}
        self.assertEqual(acces_paie.VUES_COMPTA_SALAIRES - proteges, set())
        self.assertEqual(proteges - acces_paie.VUES_COMPTA_SALAIRES, set())
        for poste, attendu in (('Directeur', True), ('Chef secteur', True), ('Responsable opérationnel', True),
                               ('Caissière', False), ('Agent de recouvrement', False)):
            self.assertEqual(voit(compte(poste)), attendu, poste)

    def test_bout_en_bout(self):
        from django.urls import resolve
        for chemin in ('/grilles-salaire/', f'/fiche-paie/{uuid.uuid4()}/', '/export-excel/salaires/'):
            m = resolve(chemin, 'hydria.urls')
            requete = RequestFactory().get(chemin)
            requete.user = compte('Caissière')
            self.assertEqual(m.func(requete, *m.args, **m.kwargs).status_code, 403, chemin)
