"""
Orchestrateur de l'assistant Hydria (LLM + outils).

Ordre de reponse impose au modele :
  1. une page existante repond -> chiffre (via l'outil de calcul de la page) + lien filtre ;
  2. sinon -> calcul (outils, puis SQL de secours s'il est active) ;
  3. graphique quand la question porte sur une evolution ou une comparaison.

En cas d'erreur du fournisseur (cle absente, quota gratuit atteint...), on
revient a l'ancien assistant a mots-cles pour ne jamais laisser l'utilisateur
sans reponse.
"""
import logging
from datetime import datetime

from django.conf import settings

from .bot_tools import BotToolbox
from .llm_client import LLMError, get_llm_client

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """Tu es l'assistant de Hydria, l'application de gestion de l'eau de l'ONG Soakoja (Madagascar).
Tu reponds aux employes, en francais (ou en malgache si la question est en malgache), de facon breve et exacte.
Date du jour : {date}. Utilisateur : {utilisateur}.

METHODE (a suivre dans cet ordre) :
1. Si la question cite un lieu, appelle d'abord chercher_lieu (ou chercher_ouvrage pour un ouvrage).
   S'il y a plusieurs lieux possibles (homonymes, niveaux differents), demande lequel avant de calculer.
2. Cherche si une page Hydria repond (chercher_page). Si oui, utilise l'outil de calcul de cette page
   (stats_reseau ou recettes) : il donne le chiffre ET le lien vers la page filtree.
3. Sinon, calcule avec les autres outils. N'utilise requete_sql qu'en dernier recours, s'il existe.
4. Pour une evolution ou une comparaison, produis un graphique (evolution_recettes le fait seul ;
   sinon outil graphique avec des chiffres deja obtenus).

REGLES :
- N'invente JAMAIS un chiffre, un nom ou un lien : uniquement ce que renvoient les outils.
  Si les outils ne permettent pas de repondre, dis-le simplement et propose la page la plus proche.
- N'ecris jamais d'URL toi-meme : reprends les liens renvoyes par les outils, en Markdown
  [Voir la page](url), a la fin de la reponse.
- Nombres : separateur de milliers par espace (12 450), montants en ariary (Ar),
  pourcentages entiers sans virgule (65 %).
- Precise le perimetre (lieu, annee) de chaque chiffre.
- Vocabulaire : PMH = pompe a motricite humaine ; AEPG = adduction d'eau potable gravitaire ;
  BF = borne fontaine ; BP = branchement prive ; fokontany = subdivision de commune.
- Reponse courte : 2 a 6 lignes, plus une liste ou un petit tableau si utile.
"""


def utilisateur_autorise(user):
    """Le bot donne des chiffres globaux : reserve aux employes et administrateurs (pas aux clients)."""
    return bool(user and user.is_authenticated and (user.is_superuser or hasattr(user, 'employe')))


class HydriaBot:
    def __init__(self, request, client=None):
        self.request = request
        self.client = client if client is not None else get_llm_client()
        self.toolbox = BotToolbox(request)

    def _historique(self, session):
        """Derniers echanges de la session (hors message en cours), du plus ancien au plus recent."""
        if session is None:
            return []
        nb = int(getattr(settings, 'HYDRIA_BOT_HISTORY', 8))
        messages = list(session.messages.order_by('-created_at').values('role', 'content')[1:nb + 1])
        return list(reversed(messages))

    def repondre(self, message, session=None):
        user = self.request.user
        nom = getattr(getattr(user, 'employe', None), 'surnom', None) or getattr(getattr(user, 'employe', None), 'nom', None) or user.username
        system = SYSTEM_PROMPT.format(date=datetime.now().strftime('%d/%m/%Y'), utilisateur=nom)

        result = self.client.run(
            system, self._historique(session), message,
            self.toolbox.declarations(), self.toolbox.execute,
        )
        texte = result.text or "Je n'ai pas trouve de reponse fiable a cette question. Pouvez-vous la preciser ?"

        # Filet de securite : les liens proposes par les outils apparaissent toujours
        manquants = [l for l in self.toolbox.liens if l['url'] not in texte]
        if manquants:
            texte += '\n\n' + '\n'.join(f"[{l['titre'] or 'Voir la page'}]({l['url']})" for l in manquants[:3])

        metadata = {
            'type': 'assistant_llm',
            'fournisseur': getattr(self.client, 'provider', ''),
            'liens': self.toolbox.liens,
            'outils': [{'nom': c['name'], 'args': c['args']} for c in result.tool_calls],
        }
        if self.toolbox.graphique:
            metadata['chart_data'] = self.toolbox.graphique
        return {'success': True, 'response': texte, 'metadata': metadata}


def repondre_avec_llm(request, message, session=None):
    """
    Point d'entree utilise par chatbot.views.send_message.
    Renvoie None si le LLM est desactive (HYDRIA_BOT_PROVIDER=none) ou indisponible :
    la vue utilise alors l'ancien assistant.
    """
    if not utilisateur_autorise(request.user):
        print(f"[INFO] Assistant IA : utilisateur {request.user} ni employe ni superuser -> ancien assistant")
        return None
    try:
        client = get_llm_client()
        if client is None:
            print("[INFO] Assistant IA : HYDRIA_BOT_PROVIDER=none (ou absent du .env) -> ancien assistant")
            return None
        return HydriaBot(request, client=client).repondre(message, session)
    except LLMError as exc:
        print(f"[WARNING] Assistant IA indisponible : {exc} -> ancien assistant")
        logger.warning("[WARNING] Assistant LLM indisponible (%s), repli sur l'assistant a mots-cles", exc)
        if exc.quota:
            return {
                'success': False,
                'response': ("Le quota gratuit de l'assistant IA est atteint pour le moment. "
                             "Reessayez dans quelques minutes, ou consultez directement le tableau de bord."),
                'metadata': {'type': 'quota_llm'},
            }
        return None
