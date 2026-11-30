"""Redirection du site principal vers logistique.hydria.mg (préfixe /stocks/)."""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from hydria.middleware import _logistics_target_path


class LogisticsTargetPathTests(TestCase):
    def test_prefixe_stocks_retire_quand_la_page_existe_sur_le_sous_domaine(self):
        self.assertEqual(_logistics_target_path('/stocks/achats/'), '/achats/')
        self.assertEqual(_logistics_target_path('/stocks/stocks/'), '/stocks/')
        self.assertEqual(_logistics_target_path('/stocks/vehicules/pieces/analyses/'), '/vehicules/pieces/analyses/')

    def test_chemin_deja_au_format_du_sous_domaine_garde(self):
        self.assertEqual(_logistics_target_path('/stocks/grand-livre-articles/'), '/stocks/grand-livre-articles/')
        self.assertEqual(_logistics_target_path('/achats/'), '/achats/')


@override_settings(LOGISTICS_SUBDOMAIN_URL='https://logistique.hydria.mg')
class LogisticsRedirectTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser('su_logi', 'su@example.mg', 'x')
        self.client.force_login(user)

    def test_redirection_puis_page_trouvee_sur_le_sous_domaine(self):
        r = self.client.get('/stocks/achats/', {'page': '2'}, HTTP_HOST='www.hydria.mg', secure=True)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r['Location'], 'https://logistique.hydria.mg/achats/?page=2')
        r2 = self.client.get('/achats/', HTTP_HOST='logistique.hydria.mg', secure=True)
        self.assertEqual(r2.status_code, 200)
