"""compta.hydria.mg/accueil/ : tous les liens des menus existent dans hydria.urls_saisie (sinon erreur 500)."""
import re

from django.template.loader import get_template
from django.test import SimpleTestCase
from django.urls import NoReverseMatch, reverse

# Pages rendues avec l'URLconf hydria.urls_saisie (middleware des sous-domaines).
PAGES = ('accounting/compta_home.html', 'accounting/pointage_mensuel.html', 'accounting/restes_a_livrer.html')
RE_INCLUS = re.compile(r"""{%\s*(?:include|extends)\s+['"]([^'"]+)['"]""")
RE_URL = re.compile(r"""{%\s*url\s+['"]([\w:-]+)['"]\s*%}""")


def liens_des_gabarits(nom, vus=None):
    """{nom de route: gabarit} pour un gabarit, ses parents et ses inclusions."""
    vus = set() if vus is None else vus
    if nom in vus:
        return {}
    vus.add(nom)
    source = get_template(nom).template.source
    liens = {route: nom for route in RE_URL.findall(source)}
    for inclus in RE_INCLUS.findall(source):
        liens.update(liens_des_gabarits(inclus, vus))
    return liens


class MenuComptaTests(SimpleTestCase):
    def test_liens_des_menus_resolus(self):
        for page in PAGES:
            liens = liens_des_gabarits(page)
            self.assertIn('accounting:rapprochement_caisse', liens)
            for route, gabarit in liens.items():
                with self.subTest(page=page, route=route, gabarit=gabarit):
                    try:
                        reverse(route, urlconf='hydria.urls_saisie')
                    except NoReverseMatch:
                        self.fail(f'{route} ({gabarit}) absent de hydria.urls_saisie')

    def test_memes_adresses_que_le_site_principal(self):
        for route in ('accounting:rapprochement_caisse', 'accounting:pointage_tiers_access'):
            self.assertEqual(reverse(route, urlconf='hydria.urls_saisie'), reverse(route, urlconf='hydria.urls'))
