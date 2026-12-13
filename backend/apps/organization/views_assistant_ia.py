"""API de l'assistant IA de création d'ouvrage (conversation, sans écriture en base)."""
import json
import logging

from django.http import JsonResponse
from django.views.decorators.http import require_POST

from apps.employees.permissions import employe_required

logger = logging.getLogger(__name__)

MAX_HISTORIQUE = 30
MAX_MESSAGE = 2000


def _historique_propre(brut):
    historique = []
    for msg in (brut or [])[-MAX_HISTORIQUE:]:
        if not isinstance(msg, dict):
            continue
        role = msg.get('role')
        contenu = str(msg.get('content') or '')[:MAX_MESSAGE]
        if role in ('user', 'assistant') and contenu.strip():
            historique.append({'role': role, 'content': contenu})
    return historique


@employe_required
@require_POST
def api_ouvrage_assistant_ia(request):
    from chatbot.services.llm_client import LLMError
    from apps.organization import assistant_ouvrage_ia
    from apps.organization.views import user_is_director

    try:
        data = json.loads(request.body or b'{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'success': False, 'message': 'Requête illisible'}, status=400)
    message = str(data.get('message') or '').strip()[:MAX_MESSAGE]
    if not message:
        return JsonResponse({'success': False, 'message': 'Message vide'}, status=400)

    etat_brut = data.get('etat') if isinstance(data.get('etat'), dict) else {}
    etat = {
        'etape': etat_brut.get('etape') or 1,
        'ouvrage_id': str(etat_brut.get('ouvrage_id') or ''),
        'ouvrage_nom': str(etat_brut.get('ouvrage_nom') or '')[:255],
        'pe_count': etat_brut.get('pe_count') or 0,
        'modalite_id': str(etat_brut.get('modalite_id') or ''),
        'proposition_en_attente': etat_brut.get('proposition_en_attente') or 0,
        # Le rôle vient du serveur, jamais de la page.
        'est_directeur': user_is_director(request.user),
    }
    try:
        resultat = assistant_ouvrage_ia.repondre(request, message, _historique_propre(data.get('historique')), etat)
    except LLMError as exc:
        print(f"[WARNING] Assistant IA ouvrage indisponible : {exc}")
        texte = ("L'assistant IA est saturé pour le moment : réessayez dans quelques minutes, "
                 "ou continuez avec le formulaire.") if exc.quota else f"Assistant IA indisponible : {exc}"
        return JsonResponse({'success': False, 'message': texte}, status=503)
    except RuntimeError as exc:
        return JsonResponse({'success': False, 'message': str(exc)}, status=503)
    except Exception as exc:
        logger.exception('[ERROR] assistant IA ouvrage')
        return JsonResponse({'success': False, 'message': f'Erreur serveur : {exc}'}, status=500)
    return JsonResponse({'success': True, **resultat})
