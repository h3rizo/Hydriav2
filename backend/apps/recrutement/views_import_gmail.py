"""APIs du bouton « Importer depuis Gmail » de la page Workflow Candidats."""
import json
import logging
from datetime import date, datetime, timedelta

from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.files.base import ContentFile
from urllib.parse import quote

from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_http_methods

from apps.employees.models import Poste

from . import extraction_cv, gmail_import
from .gmail_import import GmailErreur
from .views_gestion import _assign_auto_photo_from_cv, is_admin_or_staff

logger = logging.getLogger(__name__)


def _json(request):
    try:
        return json.loads(request.body or '{}')
    except ValueError:
        return {}


def _erreur(exc):
    return JsonResponse({'success': False, 'error': str(exc), 'code': exc.code}, status=400)


@login_required
@user_passes_test(is_admin_or_staff)
@require_http_methods(["GET"])
def api_gmail_config(request):
    utilisateur, _ = gmail_import.identifiants()
    return JsonResponse({
        'success': True,
        'utilisateur': utilisateur,
        'mot_de_passe_configure': gmail_import.mot_de_passe_configure(),
        'mot_de_passe_memorise': bool(gmail_import.mot_de_passe_memorise()),
        'requete_defaut': gmail_import.REQUETE_DEFAUT,
        'exclure_defaut': gmail_import.EXCLURE_DEFAUT,
        'ia_disponible': extraction_cv.cle_disponible(),
    })


@login_required
@user_passes_test(is_admin_or_staff)
@require_http_methods(["POST"])
def api_gmail_mot_de_passe(request):
    """Memorise (apres verification) ou oublie le mot de passe d'application. Jamais renvoye au navigateur."""
    data = _json(request)
    if data.get('action') == 'oublier':
        gmail_import.oublier_mot_de_passe()
        return JsonResponse({'success': True, 'mot_de_passe_configure': gmail_import.mot_de_passe_configure()})
    mot_de_passe = str(data.get('mot_de_passe') or '')
    if not mot_de_passe.strip():
        return JsonResponse({'success': False, 'error': "Mot de passe d'application requis.", 'code': 'mot_de_passe_requis'}, status=400)
    try:
        gmail_import.verifier_connexion(mot_de_passe)  # on ne memorise qu'un mot de passe qui fonctionne
    except GmailErreur as exc:
        return _erreur(exc)
    except Exception:
        logger.exception('Verification Gmail impossible')
        return JsonResponse({'success': False, 'error': 'Connexion à Gmail impossible.'}, status=500)
    gmail_import.memoriser_mot_de_passe(mot_de_passe)
    return JsonResponse({'success': True, 'mot_de_passe_configure': True})


@login_required
@user_passes_test(is_admin_or_staff)
@require_http_methods(["POST"])
def api_gmail_lister(request):
    data = _json(request)
    try:
        depuis = datetime.strptime(data.get('depuis') or '', '%Y-%m-%d').date()
    except ValueError:
        depuis = date.today() - timedelta(days=7)
    requete = data.get('requete')  # absent -> mots-cles par defaut ; '' -> tous les mails
    exclure = [m.strip() for m in str(data.get('exclure') or '').split(',') if m.strip()]
    try:
        mails = gmail_import.lister_mails(depuis, requete, data.get('mot_de_passe'),
                                          exclure=exclure, avec_pj=bool(data.get('avec_pj')))
    except GmailErreur as exc:
        return _erreur(exc)
    except Exception:
        logger.exception('Liste Gmail impossible')
        return JsonResponse({'success': False, 'error': 'Lecture de Gmail impossible.'}, status=500)
    return JsonResponse({
        'success': True,
        'mails': mails,
        'total': len(mails),
        'nouveaux': sum(1 for m in mails if not m['deja']),
    })


@login_required
@user_passes_test(is_admin_or_staff)
@require_http_methods(["POST"])
def api_gmail_piece(request):
    """Renvoie une piece jointe d'un mail pour l'ouvrir avant l'import (POST : le mot de passe
    ne doit jamais figurer dans une URL)."""
    data = _json(request)
    uid = str(data.get('uid') or '').strip()
    nom = str(data.get('nom') or '')
    if not uid.isdigit() or not nom:
        return JsonResponse({'success': False, 'error': 'Mail et fichier obligatoires.'}, status=400)
    try:
        nom, contenu, type_mime = gmail_import.piece_mail(uid, nom, data.get('mot_de_passe'))
    except GmailErreur as exc:
        return _erreur(exc)
    except Exception:
        logger.exception('Piece Gmail %s/%s impossible', uid, nom)
        return JsonResponse({'success': False, 'error': 'Lecture de la pièce jointe impossible.'}, status=500)
    est_pdf = nom.lower().endswith('.pdf')  # type impose par l'extension, pas par l'expediteur
    reponse = HttpResponse(contenu, content_type='application/pdf' if est_pdf else 'application/octet-stream')
    reponse['Content-Disposition'] = f"{'inline' if est_pdf else 'attachment'}; filename*=UTF-8''{quote(nom)}"
    reponse['X-Content-Type-Options'] = 'nosniff'
    return reponse


@login_required
@user_passes_test(is_admin_or_staff)
@require_http_methods(["POST"])
def api_gmail_importer(request):
    """Importe un seul mail (le navigateur enchaine les appels : pas de delai d'attente global)."""
    data = _json(request)
    uid = str(data.get('uid') or '').strip()
    poste = Poste.objects.filter(id=data.get('poste_id')).first() if data.get('poste_id') else None
    if not uid.isdigit() or not poste:
        return JsonResponse({'success': False, 'error': 'Mail et poste obligatoires.'}, status=400)
    try:
        roles = data.get('roles') if isinstance(data.get('roles'), dict) else None
        resultat = gmail_import.importer_mail(uid, poste, data.get('mot_de_passe'), roles,
                                              extraire=bool(data.get('extraire', True)))
    except GmailErreur as exc:
        return _erreur(exc)
    except Exception:
        logger.exception('Import Gmail du mail %s impossible', uid)
        return JsonResponse({'success': False, 'error': "Import impossible pour ce mail."}, status=500)

    preconfig = resultat.pop('preconfig', None)
    cv_octets = resultat.pop('cv_octets', None)
    if preconfig and cv_octets:
        try:  # meme extraction de photo que lors d'un depot manuel du CV
            if _assign_auto_photo_from_cv(preconfig, ContentFile(cv_octets, name=resultat['cv'])):
                preconfig.save(update_fields=['photo_candidat'])
        except Exception:
            logger.warning('Photo automatique non extraite pour %s', resultat.get('email'))
    return JsonResponse({'success': True, **resultat})
