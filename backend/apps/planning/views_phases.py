"""API de gestion des phases d'une activité (page Types d'activité).

Toutes les réponses sont en JSON, y compris en erreur.
"""
import json

from django.db import IntegrityError, transaction
from django.db.models import Count, Max
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from apps.employees.models_evaluation import FichePoste
from apps.planning.models_phases import PhaseActivite
from apps.planning.services_lecture import MODELES

NOM_MAX = 120


def _erreur(message, status=400):
    return JsonResponse({'success': False, 'message': message}, status=status)


def _auth(view):
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _erreur('Authentification requise', 401)
        return view(request, *args, **kwargs)
    wrapper.__name__ = view.__name__
    wrapper.__doc__ = view.__doc__
    return wrapper


def _corps(request):
    try:
        data = json.loads(request.body or '{}')
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def nettoyer_nom(nom):
    """Espaces superflus retirés ; lève ValueError si vide ou trop long."""
    nom = ' '.join(str(nom or '').split())
    if not nom:
        raise ValueError('Le nom de la phase est obligatoire')
    if len(nom) > NOM_MAX:
        raise ValueError(f'Le nom de la phase ne doit pas dépasser {NOM_MAX} caractères')
    return nom


def phase_dict(phase, plannings_count=0):
    return {
        'id': str(phase.id),
        'fiche_poste_id': str(phase.fiche_poste_id),
        'nom': phase.nom,
        'ordre': phase.ordre,
        'est_finale': phase.est_finale,
        'plannings_count': plannings_count,
    }


def _utilisations(phase_ids):
    """{phase_id: nombre de missions} dans les tables métier qui portent une phase (agrégat par table)."""
    phase_ids = list(phase_ids)
    comptes = {}
    if not phase_ids:
        return comptes
    for modele in MODELES.values():
        if not any(f.name == 'phase' for f in modele._meta.concrete_fields):
            continue
        for ligne in (modele.objects.filter(phase_id__in=phase_ids).values('phase_id')
                      .annotate(nb=Count('id')).order_by()):
            comptes[ligne['phase_id']] = comptes.get(ligne['phase_id'], 0) + ligne['nb']
    return comptes


def _liste(fiche_id):
    phases = list(PhaseActivite.objects.filter(fiche_poste_id=fiche_id).order_by('ordre', 'nom'))
    nb = _utilisations(p.id for p in phases)
    # clé JSON « plannings_count » gardée (nombre de missions utilisant la phase)
    return [phase_dict(p, nb.get(p.id, 0)) for p in phases]


def _nom_existe(fiche_id, nom, exclure_id=None):
    qs = PhaseActivite.objects.filter(fiche_poste_id=fiche_id, nom__iexact=nom)
    if exclure_id:
        qs = qs.exclude(id=exclure_id)
    return qs.exists()


def _definir_finale(phase):
    """Une seule phase finale par activité : les autres perdent le drapeau."""
    PhaseActivite.objects.filter(fiche_poste_id=phase.fiche_poste_id, est_finale=True) \
        .exclude(id=phase.id).update(est_finale=False)


@_auth
@require_http_methods(['GET'])
def phases_liste(request, fiche_id):
    if not FichePoste.objects.filter(id=fiche_id).exists():
        return _erreur('Activité introuvable', 404)
    return JsonResponse({'success': True, 'phases': _liste(fiche_id)})


@_auth
@require_http_methods(['POST'])
def phase_creer(request, fiche_id):
    data = _corps(request)
    if data is None:
        return _erreur('Corps JSON invalide')
    if not FichePoste.objects.filter(id=fiche_id).exists():
        return _erreur('Activité introuvable', 404)
    try:
        nom = nettoyer_nom(data.get('nom'))
    except ValueError as exc:
        return _erreur(str(exc))
    if _nom_existe(fiche_id, nom):
        return _erreur('Cette activité a déjà une phase portant ce nom')
    try:
        with transaction.atomic():
            dernier = PhaseActivite.objects.filter(fiche_poste_id=fiche_id).aggregate(m=Max('ordre'))['m']
            phase = PhaseActivite(fiche_poste_id=fiche_id, nom=nom,
                                  ordre=(dernier or 0) + 1, est_finale=bool(data.get('est_finale')))
            if phase.est_finale:
                _definir_finale(phase)
            phase.save()
    except IntegrityError:
        return _erreur('Phase en conflit avec une phase existante (nom ou phase finale)')
    return JsonResponse({'success': True, 'phase': phase_dict(phase), 'phases': _liste(fiche_id)})


@_auth
@require_http_methods(['PUT'])
def phase_modifier(request, phase_id):
    data = _corps(request)
    if data is None:
        return _erreur('Corps JSON invalide')
    phase = PhaseActivite.objects.filter(id=phase_id).first()
    if not phase:
        return _erreur('Phase introuvable', 404)
    try:
        if 'nom' in data:
            phase.nom = nettoyer_nom(data.get('nom'))
    except ValueError as exc:
        return _erreur(str(exc))
    if _nom_existe(phase.fiche_poste_id, phase.nom, exclure_id=phase.id):
        return _erreur('Cette activité a déjà une phase portant ce nom')
    if 'est_finale' in data:
        phase.est_finale = bool(data.get('est_finale'))
    try:
        with transaction.atomic():
            if phase.est_finale:
                _definir_finale(phase)
            phase.save()
    except IntegrityError:
        return _erreur('Phase en conflit avec une phase existante (nom ou phase finale)')
    return JsonResponse({'success': True, 'phase': phase_dict(phase), 'phases': _liste(phase.fiche_poste_id)})


@_auth
@require_http_methods(['DELETE'])
def phase_supprimer(request, phase_id):
    phase = PhaseActivite.objects.filter(id=phase_id).first()
    if not phase:
        return _erreur('Phase introuvable', 404)
    utilisations = _utilisations([phase.id]).get(phase.id, 0)
    if utilisations:
        return _erreur(f'Impossible de supprimer : {utilisations} mission(s) du planning utilisent cette phase')
    fiche_id = phase.fiche_poste_id
    phase.delete()
    return JsonResponse({'success': True, 'phases': _liste(fiche_id)})


@_auth
@require_http_methods(['POST'])
def phases_reordonner(request, fiche_id):
    """Corps : {"ids": [id1, id2, ...]} = toutes les phases de l'activité, dans le nouvel ordre."""
    data = _corps(request)
    if data is None or not isinstance(data.get('ids'), list):
        return _erreur('Liste des phases attendue')
    ids = [str(i) for i in data['ids']]
    existantes = {str(i) for i in PhaseActivite.objects.filter(fiche_poste_id=fiche_id).values_list('id', flat=True)}
    if set(ids) != existantes or len(ids) != len(existantes):
        return _erreur("La liste doit contenir toutes les phases de l'activité, une seule fois")
    with transaction.atomic():
        for rang, pid in enumerate(ids, start=1):
            PhaseActivite.objects.filter(id=pid).update(ordre=rang)
    return JsonResponse({'success': True, 'phases': _liste(fiche_id)})
