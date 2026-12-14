"""API mobile — pointage GPS (app Android Hydria Terrain). Montée sous /api/mobile/v1/pointage/.

Authentification : jeton scope='mobile' émis par /mobile/api/login/.
Codes : 200 = pointage valide ; 422 = refus métier définitif (ne pas rejouer) ;
les erreurs réseau/serveur (5xx) sont à rejouer côté application.
"""
import json
import uuid
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.core.auth_tokens import token_or_session_required
from apps.core.models import WidgetAuthToken

from . import services_pointage as svc
from .services_missions import objet_metier, valeur_id

mobile_required = token_or_session_required(scope=WidgetAuthToken.SCOPE_MOBILE)


def _employe(request):
    return getattr(request.user, 'employe', None)


def _sans_employe():
    return JsonResponse({'success': False, 'error': "Aucun employé lié à ce compte."}, status=403)


def _payload(request):
    if request.content_type and 'json' in request.content_type:
        try:
            return json.loads(request.body or b'{}')
        except ValueError:
            return {}
    return request.POST


def _bool(v):
    return str(v).strip().lower() in ('1', 'true', 'oui', 'yes', 'on')


def _float(v):
    try:
        return float(v) if v not in (None, '') else None
    except (TypeError, ValueError):
        return None


def _parse_capture(data):
    """Horodatage de capture hors ligne : `captured_at` ISO 8601 ou `captured_at_ms` (epoch)."""
    ms = data.get('captured_at_ms')
    if ms not in (None, ''):
        try:
            return datetime.fromtimestamp(int(ms) / 1000, tz=dt_timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            return None
    iso = data.get('captured_at')
    if iso:
        try:
            dt = datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
        except ValueError:
            return None
        return dt if dt.tzinfo else svc.tz_madagascar.localize(dt)
    return None


def _config():
    return {
        'distance_max_m': svc.DISTANCE_MAX_M,
        'precision_max_m': svc.PRECISION_MAX_M,
        'creneaux': [
            {'type': t, 'label': label, 'debut': f"{d:%H:%M}", 'fin': f"{f:%H:%M}"}
            for t, d, f, _c, label in svc.CRENEAUX
        ],
    }


@csrf_exempt
@require_GET
@mobile_required
def aujourdhui(request):
    employe = _employe(request)
    if employe is None:
        return _sans_employe()
    jour = timezone.now().astimezone(svc.tz_madagascar).date()
    return JsonResponse({
        'success': True,
        'surnom': svc._nom(employe),
        'employe_id': str(employe.id),
        'date': jour.isoformat(),
        'plannings': svc.synthese_employe_jour(employe, jour),
        # 8 jours de créneaux prévus : le téléphone y programme ses rappels locaux.
        'calendrier': svc.calendrier_prevus(employe, jour),
        'est_superieur': bool(svc.subordonnes_ids(employe, jour)),
        'config': _config(),
    })


def _pointer(request, automatique):
    employe = _employe(request)
    if employe is None:
        return _sans_employe()
    data = _payload(request)

    local_uuid = None
    if data.get('local_uuid'):
        try:
            local_uuid = uuid.UUID(str(data['local_uuid']))
        except ValueError:
            return JsonResponse({'success': False, 'error': "local_uuid invalide."}, status=400)

    res = svc.enregistrer_pointage(
        employe,
        latitude=data.get('latitude'),
        longitude=data.get('longitude'),
        precision_m=_float(data.get('precision_m')),
        position_simulee=_bool(data.get('position_simulee', False)),
        captured_at=_parse_capture(data),
        local_uuid=local_uuid,
        automatique=automatique,
    )
    if res.code == svc.CODE_IGNORE:
        # Pointage automatique sans objet (hors créneau) : succès, rien d'enregistré, ne pas rejouer.
        return JsonResponse({'success': True, 'ignore': True, 'code': res.code, 'message': res.message,
                             'error': None, 'deja_pointe': False, 'distance_m': None, 'type': None,
                             'pointage_id': None, 'planning_id': None})
    body = {
        'success': res.ok,
        'code': res.code,
        'message': res.message,
        'error': None if res.ok else res.message,
        'deja_pointe': res.deja_pointe,
        'distance_m': round(res.distance_m) if res.distance_m is not None else None,
        'type': res.pointage.type_pointage,
        'pointage_id': str(res.pointage.id),
        # Activité retenue automatiquement par le serveur (mis en évidence dans l'app).
        # clé planning_id conservée (contrat de l'app) : valeur = id de l'activité.
        'planning_id': str(res.pointage.activite_id) if res.pointage.activite_id else None,
    }
    return JsonResponse(body, status=200 if res.ok else 422)


@csrf_exempt
@require_POST
@mobile_required
def pointer(request):
    """Pointage manuel (bouton de l'app)."""
    return _pointer(request, automatique=False)


@csrf_exempt
@require_POST
@mobile_required
def pointer_auto(request):
    """Pointage automatique de fond (tâche horaire du téléphone), idempotent sur `local_uuid`.

    Mêmes champs que `pointer`. Hors créneau : 200 avec `ignore`. Créneau déjà validé : 200 avec
    `deja_pointe`, rien de nouveau n'est enregistré. Position hors site ou imprécise dans un créneau :
    422, tentative conservée pour l'audit (l'heure suivante réessaie dans le même créneau).
    """
    return _pointer(request, automatique=True)


@csrf_exempt
@require_GET
@mobile_required
def automatiques(request):
    """Mes pointages automatiques sur une période (`du`, `au` AAAA-MM-JJ ; défaut : 7 derniers jours)."""
    employe = _employe(request)
    if employe is None:
        return _sans_employe()
    aujourdhui = timezone.now().astimezone(svc.tz_madagascar).date()
    try:
        au = date.fromisoformat(request.GET['au']) if request.GET.get('au') else aujourdhui
        du = date.fromisoformat(request.GET['du']) if request.GET.get('du') else au - timedelta(days=6)
    except ValueError:
        return JsonResponse({'success': False, 'error': "Date invalide (AAAA-MM-JJ)."}, status=400)
    if du > au or (au - du).days > 92:
        return JsonResponse({'success': False, 'error': "Période invalide (92 jours maximum)."}, status=400)
    lignes = svc.pointages_automatiques(employe, du, au)
    return JsonResponse({'success': True, 'du': du.isoformat(), 'au': au.isoformat(),
                         'nb_reussis': sum(1 for l in lignes if l['reussi']), 'pointages': lignes})


@csrf_exempt
@require_POST
@mobile_required
def declarer(request):
    """L'employé déclare à l'avance ses créneaux prévus sur une de SES activités (titulaire)."""
    employe = _employe(request)
    if employe is None:
        return _sans_employe()
    data = _payload(request)
    try:
        activite_id = uuid.UUID(str(data.get('planning_id')))
    except (ValueError, TypeError):
        activite_id = None
    activite = objet_metier(activite_id) if activite_id else None
    if activite is None or valeur_id(activite, 'employe') != employe.id:
        return JsonResponse({'success': False, 'error': "Activité introuvable."}, status=404)
    if not svc.pointage_applicable(activite):
        return JsonResponse({'success': False, 'error': "Pas de pointage pour ce type d'ouvrage."}, status=422)

    champs = []
    for champ in ('prevu_matinee', 'prevu_apres_midi', 'prevu_nuitee'):
        if champ in data:
            setattr(activite, champ, _bool(data[champ]))
            champs.append(champ)
    if champs:
        activite.save(update_fields=champs + ['updated_at'])
    return JsonResponse({'success': True, 'planning_id': str(activite.id),
                         **{c: getattr(activite, c) for c in ('prevu_matinee', 'prevu_apres_midi', 'prevu_nuitee')}})


@csrf_exempt
@require_GET
@mobile_required
def equipe(request):
    """Mon pointage + celui de tous mes subordonnés (directs et indirects) pour un jour."""
    employe = _employe(request)
    if employe is None:
        return _sans_employe()
    try:
        jour = date.fromisoformat(request.GET['date']) if request.GET.get('date') \
            else timezone.now().astimezone(svc.tz_madagascar).date()
    except ValueError:
        return JsonResponse({'success': False, 'error': "Date invalide (AAAA-MM-JJ)."}, status=400)
    lignes = svc.synthese_equipe_jour(employe, jour)
    return JsonResponse({
        'success': True,
        'date': jour.isoformat(),
        'actualise_a': timezone.now().astimezone(svc.tz_madagascar).strftime('%H:%M:%S'),
        'employes': lignes,
        'total_manques': sum(l['nb_manques'] for l in lignes),
    })


@csrf_exempt
@require_GET
@mobile_required
def journal(request):
    """Journal de pointage de mon équipe (moi + subordonnés) sur une période (`du`, `au` AAAA-MM-JJ ; défaut : 7 derniers jours).

    `employe` (UUID) restreint à une personne de mon périmètre ; hors périmètre : 403.
    """
    employe = _employe(request)
    if employe is None:
        return _sans_employe()
    aujourdhui = timezone.now().astimezone(svc.tz_madagascar).date()
    try:
        au = date.fromisoformat(request.GET['au']) if request.GET.get('au') else aujourdhui
        du = date.fromisoformat(request.GET['du']) if request.GET.get('du') else au - timedelta(days=6)
    except ValueError:
        return JsonResponse({'success': False, 'error': "Date invalide (AAAA-MM-JJ)."}, status=400)
    if du > au or (au - du).days > 92:
        return JsonResponse({'success': False, 'error': "Période invalide (92 jours maximum)."}, status=400)
    cible = (request.GET.get('employe') or '').strip() or None
    if cible:
        try:
            uuid.UUID(cible)
        except ValueError:
            return JsonResponse({'success': False, 'error': "Employé invalide."}, status=400)
    resultat = svc.journal_pointages(employe, du, au, cible)
    if resultat is None:
        return JsonResponse({'success': False, 'error': "Cet employé n'est pas dans votre équipe."}, status=403)
    lignes = resultat['pointages']
    return JsonResponse({
        'success': True, 'du': du.isoformat(), 'au': au.isoformat(),
        'nb_valides': sum(1 for l in lignes if l['reussi']),
        'nb_refuses': sum(1 for l in lignes if not l['reussi']),
        **resultat,
    })
