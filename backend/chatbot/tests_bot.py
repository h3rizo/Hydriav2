"""
Tests de l'assistant IA (sans base de donnees ni appel reseau).

Lancer :
    python manage.py test chatbot.tests_bot --testrunner django.test.runner.DiscoverRunner
"""
import json
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings

from chatbot.services import page_catalog
from chatbot.services.bot_tools import BotToolbox, construire_graphique, verifier_sql
from chatbot.services.hydria_bot import HydriaBot, utilisateur_autorise
from chatbot.services.llm_client import GeminiClient, LLMError, LLMResult

UUID_A = '11111111-1111-1111-1111-111111111111'
UUID_B = '22222222-2222-2222-2222-222222222222'


class CatalogueTests(SimpleTestCase):
    def test_lien_dashboard_filtre_dans_l_ordre(self):
        lien = page_catalog.construire_lien('dashboard_principal', {
            'commune_id': UUID_B, 'region_id': UUID_A, 'annee': '2026'})
        self.assertIn('/dashboard-principal/?', lien['url'])
        self.assertLess(lien['url'].index('region_id'), lien['url'].index('commune_id'))
        self.assertIn('annee=2026', lien['url'])

    def test_filtres_invalides_ignores(self):
        lien = page_catalog.construire_lien('recettes_globales', {
            'region': 'pas-un-uuid', 'annee': '20x6', 'inconnu': 'x', 'commune': UUID_A})
        self.assertEqual(sorted(lien['filtres_ignores']), ['annee', 'inconnu', 'region'])
        self.assertIn(f'commune={UUID_A}', lien['url'])

    def test_page_inconnue(self):
        self.assertIn('erreur', page_catalog.construire_lien('page_qui_n_existe_pas'))

    def test_fiche_avec_identifiant(self):
        lien = page_catalog.construire_lien('fiche_ouvrage', objet_id=UUID_A)
        self.assertTrue(lien['url'].endswith(f'{UUID_A}/'))
        self.assertIn('erreur', page_catalog.construire_lien('fiche_ouvrage', objet_id='abc'))

    def test_recherche_par_sujet(self):
        ids = [p['page_id'] for p in page_catalog.chercher_pages('évolution des recettes')]
        self.assertEqual(ids[0], 'recettes_globales')
        ids = [p['page_id'] for p in page_catalog.chercher_pages('population desservie')]
        self.assertEqual(ids[0], 'dashboard_principal')

    def test_chaine_geo_vers_filtres(self):
        f = page_catalog.filtres_geo_pour_page('recettes_globales', {'region': UUID_A, 'commune': UUID_B, 'village': 'x'})
        self.assertEqual(f, {'region': UUID_A, 'commune': UUID_B})


class GardeFouSQLTests(SimpleTestCase):
    TABLES = ['geography_commune', 'billing_pointeau']

    def test_select_simple_avec_limit_ajoute(self):
        sql, err = verifier_sql('SELECT count(*) FROM geography_commune', self.TABLES)
        self.assertIsNone(err)
        self.assertTrue(sql.endswith('LIMIT 200'))

    def test_ecriture_refusee(self):
        for requete in ('DELETE FROM geography_commune', 'UPDATE billing_pointeau SET x=1',
                        'SELECT 1 FROM geography_commune; DROP TABLE x',
                        'WITH t AS (DELETE FROM geography_commune RETURNING *) SELECT * FROM t'):
            sql, err = verifier_sql(requete, self.TABLES)
            self.assertIsNone(sql, requete)
            self.assertTrue(err)

    def test_table_non_autorisee(self):
        _, err = verifier_sql('SELECT * FROM auth_user', self.TABLES)
        self.assertIn('auth_user', err)
        _, err = verifier_sql('SELECT * FROM geography_commune c JOIN employees_employe e ON true', self.TABLES)
        self.assertIn('employees_employe', err)

    def test_tables_systeme_refusees(self):
        _, err = verifier_sql('SELECT * FROM pg_user', self.TABLES)
        self.assertTrue(err)

    def test_cte_autorisee(self):
        sql, err = verifier_sql(
            'WITH c AS (SELECT id FROM geography_commune) SELECT count(*) FROM c LIMIT 5', self.TABLES)
        self.assertIsNone(err)
        self.assertTrue(sql.endswith('LIMIT 5'))


class GraphiqueTests(SimpleTestCase):
    def test_configuration_chartjs(self):
        cfg = construire_graphique('line', 'Titre', ['2025', '2026'], [{'nom': 'Paye', 'valeurs': [10.4, 20.6]}])
        self.assertEqual(cfg['type'], 'line')
        self.assertEqual(cfg['data']['datasets'][0]['data'], [10, 21])
        self.assertEqual(cfg['options']['plugins']['title']['text'], 'Titre')


class FauxHTTP:
    """Simule l'API Gemini : renvoie les reponses prevues dans l'ordre."""

    def __init__(self, reponses):
        self.reponses = list(reponses)
        self.corps = []

    def post(self, url, headers=None, data=None, timeout=None):
        self.corps.append(json.loads(data))
        status, payload = self.reponses.pop(0)
        return SimpleNamespace(status_code=status, json=lambda: payload, text=json.dumps(payload))


@override_settings(HYDRIA_BOT_MAX_STEPS=4)
class GeminiClientTests(SimpleTestCase):
    def test_boucle_outil_puis_texte(self):
        http = FauxHTTP([
            (200, {'candidates': [{'content': {'role': 'model', 'parts': [
                {'functionCall': {'name': 'chercher_page', 'args': {'sujet': 'recettes'}}, 'thoughtSignature': 'sig'}]}}]}),
            (200, {'candidates': [{'content': {'role': 'model', 'parts': [{'text': 'Voici la reponse.'}]}}]}),
        ])
        client = GeminiClient(api_key='test', model='m', session=http)
        appels = []
        res = client.run('sys', [{'role': 'assistant', 'content': 'bonjour'}], 'question',
                         [{'name': 'chercher_page', 'description': 'd', 'parameters': {'type': 'object', 'properties': {}}}],
                         lambda n, a: appels.append((n, a)) or {'pages': []})
        self.assertEqual(res.text, 'Voici la reponse.')
        self.assertEqual(appels, [('chercher_page', {'sujet': 'recettes'})])
        # Le 2e appel renvoie le contenu du modele (avec sa signature) puis la reponse de l'outil
        contenus = http.corps[1]['contents']
        self.assertEqual(contenus[0]['role'], 'model')  # historique
        self.assertEqual(contenus[-2]['parts'][0]['thoughtSignature'], 'sig')
        self.assertIn('functionResponse', contenus[-1]['parts'][0])

    @override_settings(GEMINI_FALLBACK_MODELS=['secours'])
    def test_quota_sur_tous_les_modeles(self):
        client = GeminiClient(api_key='test', model='m', session=FauxHTTP([(429, {}), (429, {})]))
        with self.assertRaises(LLMError) as ctx:
            client.run('s', [], 'q', [], lambda n, a: {})
        self.assertTrue(ctx.exception.quota)

    @override_settings(GEMINI_FALLBACK_MODELS=['secours'])
    @mock.patch('chatbot.services.llm_client.time.sleep')
    def test_surcharge_puis_modele_de_secours(self, _sleep):
        ok = {'candidates': [{'content': {'parts': [{'text': 'Bonjour'}]}}]}
        http = FauxHTTP([(503, {}), (503, {}), (503, {}), (200, ok)])
        client = GeminiClient(api_key='test', model='principal', session=http)
        res = client.run('s', [], 'q', [], lambda n, a: {})
        self.assertEqual(res.text, 'Bonjour')
        self.assertEqual(client.model, 'secours')

    def test_cle_absente(self):
        with override_settings(GEMINI_API_KEY=''):
            with self.assertRaises(LLMError):
                GeminiClient()


class FauxClient:
    provider = 'faux'

    def __init__(self, appels, texte):
        self.appels, self.texte = appels, texte

    def run(self, system, history, message, tools, executor):
        log = [{'name': n, 'args': a, 'result': executor(n, a)} for n, a in self.appels]
        return LLMResult(text=self.texte, tool_calls=log, steps=len(log))


class HydriaBotTests(SimpleTestCase):
    def _request(self):
        req = RequestFactory().post('/assistant/api/send-message/')
        req.user = SimpleNamespace(is_authenticated=True, is_superuser=True, username='admin')
        return req

    def test_lien_toujours_ajoute(self):
        client = FauxClient([('lien_page', {'page_id': 'recettes_globales', 'filtres': {'annee': '2026'}})],
                            'Le taux est de 80 %.')
        res = HydriaBot(self._request(), client=client).repondre('recettes 2026 ?')
        self.assertIn('annee=2026', res['response'])
        self.assertEqual(len(res['metadata']['liens']), 1)

    def test_outil_inconnu_et_sql_desactive(self):
        box = BotToolbox(self._request())
        self.assertIn('erreur', box.execute('rm_rf', {}))
        self.assertIn('erreur', box.execute('requete_sql', {'sql': 'SELECT 1'}))
        self.assertNotIn('requete_sql', [t['name'] for t in box.declarations()])

    def test_graphique_dans_metadata(self):
        client = FauxClient([('graphique', {'type': 'bar', 'titre': 'T', 'etiquettes': ['a'],
                                            'series': [{'nom': 's', 'valeurs': [1]}]})], 'ok')
        res = HydriaBot(self._request(), client=client).repondre('graphique')
        self.assertEqual(res['metadata']['chart_data']['type'], 'bar')

    def test_clients_exclus(self):
        self.assertFalse(utilisateur_autorise(SimpleNamespace(is_authenticated=True, is_superuser=False)))
        self.assertTrue(utilisateur_autorise(SimpleNamespace(is_authenticated=True, is_superuser=False, employe=object())))
