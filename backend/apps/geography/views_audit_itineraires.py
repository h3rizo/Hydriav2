"""Audit interactif des routes entre villages et propositions vérifiables."""

import json
import math
import logging
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.db import transaction
from shapely.geometry import LineString

from .models import LiaisonVillage
from .services.audit_itineraires import analyser_liaisons_suspectes, distance_directe_km
from .services.reseau_routier import haversine_m
from .services import itineraire as service_itineraire

logger = logging.getLogger(__name__)


def _staff(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({'success': False, 'error': 'Authentification requise.'}, status=401)
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'success': False, 'error': 'Accès réservé aux administrateurs.'}, status=403)
        return view(request, *args, **kwargs)
    return wrapped


@login_required
@_staff
def page_audit_itineraires(request):
    return render(request, 'geography/audit_itineraires.html')


@require_GET
@_staff
def api_audit_itineraires(request):
    try:
        limite = int(request.GET.get('limite', 500))
    except (TypeError, ValueError):
        limite = 500
    try:
        items = analyser_liaisons_suspectes(limite=limite)
    except Exception:
        logger.exception('Échec de l’audit automatique des itinéraires')
        return JsonResponse({'success': False, 'error': 'Erreur serveur pendant l’analyse. Vérifiez les migrations et les journaux Django.'}, status=500)
    return JsonResponse({'success': True, 'total': len(items), 'seuil_detour': 8, 'liaisons': items})


def _proposition(liaison, critere='distance'):
    if critere not in service_itineraire.CRITERES:
        raise ValueError('Critère de trajet invalide.')
    route = service_itineraire.itineraire_villages(
        liaison.village_source_id, liaison.village_cible_id,
        critere=critere,
    )
    return route


def _evaluer_proposition_lot(liaison):
    if liaison.route_manuel:
        return {
            'liaison_id': str(liaison.pk), 'source': liaison.village_source.nom_village,
            'cible': liaison.village_cible.nom_village,
            'actuelle_km': float(liaison.distance_route_km) if liaison.distance_route_km is not None else None,
            'proposition_km': None, 'distance_directe_km': distance_directe_km(liaison.village_source, liaison.village_cible),
            'duree_min': None, 'gain_pct': None, 'detour': None, 'eligible': False,
            'raison': 'Tracé manuel protégé : non remplaçable en lot.', 'geometrie': [],
        }
    route = _proposition(liaison, 'distance')
    distance = route['distance_m'] / 1000
    direct = distance_directe_km(liaison.village_source, liaison.village_cible)
    current = float(liaison.distance_route_km) if liaison.distance_route_km is not None else None
    improvement = ((current - distance) / current) if current and current > 0 else None
    detour = (distance / direct) if direct and direct > 0 else None
    geometry_simple = True
    try:
        geometry_simple = LineString(route['geometrie']).is_simple
    except Exception:
        geometry_simple = False
    eligible = bool(
        current is not None
        and improvement is not None and improvement >= 0.10
        and detour is not None and detour <= 8
        and geometry_simple
    )
    if liaison.route_manuel:
        reason = 'Tracé manuel protégé : non remplaçable en lot.'
    elif current is None:
        reason = 'Aucune distance actuelle de référence.'
    elif improvement is None or improvement < 0.10:
        reason = 'Gain inférieur à 10 %.'
    elif detour is None or detour > 8:
        reason = 'La proposition reste un détour supérieur à 8× le GPS.'
    elif not geometry_simple:
        reason = 'La proposition contient une auto-intersection.'
    else:
        reason = 'Proposition admissible : gain ≥ 10 %, détour ≤ 8× et géométrie simple.'
    return {
        'liaison_id': str(liaison.pk),
        'source': liaison.village_source.nom_village,
        'cible': liaison.village_cible.nom_village,
        'actuelle_km': round(current, 2) if current is not None else None,
        'proposition_km': round(distance, 2),
        'distance_directe_km': round(direct, 2) if direct is not None else None,
        'duree_min': max(1, round(route['duree_s'] / 60)),
        'gain_pct': round(improvement * 100, 1) if improvement is not None else None,
        'detour': round(detour, 2) if detour is not None else None,
        'eligible': eligible,
        'raison': reason,
        'geometrie': route['geometrie'],
    }


def _charger_liaisons_lot(request):
    try:
        body = json.loads(request.body or '{}')
        ids = list(dict.fromkeys(str(value) for value in body.get('liaison_ids', [])))
    except (json.JSONDecodeError, AttributeError, TypeError):
        return None, JsonResponse({'success': False, 'error': 'Liste de liaisons invalide.'}, status=400)
    if not ids or len(ids) > 50:
        return None, JsonResponse({'success': False, 'error': 'Sélectionnez entre 1 et 50 itinéraires par lot.'}, status=400)
    liaisons = list(LiaisonVillage.objects.filter(pk__in=ids, actif=True).select_related('village_source', 'village_cible'))
    by_id = {str(liaison.pk): liaison for liaison in liaisons}
    return [by_id[liaison_id] for liaison_id in ids if liaison_id in by_id], None


@require_POST
@_staff
def api_propositions_lot(request):
    liaisons, error = _charger_liaisons_lot(request)
    if error:
        return error
    resultats = []
    for liaison in liaisons:
        try:
            resultats.append(_evaluer_proposition_lot(liaison))
        except Exception as exc:
            logger.exception('Échec de la proposition en lot pour la liaison %s', liaison.pk)
            resultats.append({'liaison_id': str(liaison.pk), 'source': liaison.village_source.nom_village,
                              'cible': liaison.village_cible.nom_village, 'eligible': False,
                              'raison': str(exc), 'geometrie': []})
    return JsonResponse({'success': True, 'resultats': resultats})


@require_POST
@_staff
@transaction.atomic
def api_appliquer_lot(request):
    try:
        body = json.loads(request.body or '{}')
        confirmer = body.get('confirmer') is True
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'success': False, 'error': 'Requête invalide.'}, status=400)
    if not confirmer:
        return JsonResponse({'success': False, 'error': 'La validation explicite est requise.'}, status=400)
    liaisons, error = _charger_liaisons_lot(request)
    if error:
        return error
    appliques, ignores = [], []
    for liaison in liaisons:
        try:
            result = _evaluer_proposition_lot(liaison)
        except Exception as exc:
            ignores.append({'liaison_id': str(liaison.pk), 'raison': str(exc)})
            continue
        if not result['eligible']:
            ignores.append({'liaison_id': str(liaison.pk), 'raison': result['raison']})
            continue
        liaison.trace_route = result['geometrie']
        liaison.trace_route_segments = []
        liaison.distance_route_km = result['proposition_km']
        liaison.duree_route_min = result['duree_min']
        liaison.route_statut = 'ok'
        liaison.route_manuel = False
        liaison.route_calculee_le = timezone.now()
        liaison.save(update_fields=['trace_route', 'trace_route_segments', 'distance_route_km', 'duree_route_min', 'route_statut', 'route_manuel', 'route_calculee_le', 'updated_at'])
        appliques.append({'liaison_id': str(liaison.pk), 'source': result['source'], 'cible': result['cible'], 'distance_km': liaison.distance_route_km})
    return JsonResponse({'success': True, 'appliques': appliques, 'ignores': ignores})


@require_GET
@_staff
def api_proposer_itineraire(request, liaison_id):
    liaison = get_object_or_404(
        LiaisonVillage.objects.select_related('village_source', 'village_cible'),
        pk=liaison_id, actif=True,
    )
    try:
        critere = request.GET.get('critere', 'distance')
        route = _proposition(liaison, critere)
    except (ValueError, service_itineraire.ItineraireIntrouvable) as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=422)
    except Exception:
        logger.exception('Échec du calcul de la proposition de trajet pour la liaison %s', liaison_id)
        return JsonResponse({'success': False, 'error': 'Le calcul de la proposition a échoué. Vérifiez les journaux Django.'}, status=500)
    distance = route['distance_m'] / 1000
    direct = distance_directe_km(liaison.village_source, liaison.village_cible)
    return JsonResponse({
        'success': True,
        'liaison_id': str(liaison.pk),
        'critere': critere,
        'distance_km': round(distance, 2),
        'duree_min': round(route['duree_s'] / 60),
        'distance_directe_km': round(direct, 2) if direct is not None else None,
        'detour': round(distance / direct, 2) if direct else None,
        'geometrie': route['geometrie'],
    })


@require_POST
@_staff
def api_appliquer_proposition(request, liaison_id):
    try:
        data = json.loads(request.body or '{}')
        critere = data.get('critere', 'distance')
        confirme = data.get('confirmer') is True
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'success': False, 'error': 'Requête invalide.'}, status=400)
    if not confirme:
        return JsonResponse({'success': False, 'error': 'La validation explicite est requise.'}, status=400)
    liaison = get_object_or_404(
        LiaisonVillage.objects.select_related('village_source', 'village_cible'),
        pk=liaison_id, actif=True,
    )
    try:
        route = _proposition(liaison, critere)
    except (ValueError, service_itineraire.ItineraireIntrouvable) as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=422)
    except Exception:
        logger.exception('Échec de l’application de la proposition pour la liaison %s', liaison_id)
        return JsonResponse({'success': False, 'error': 'L’application de la proposition a échoué. Vérifiez les journaux Django.'}, status=500)
    liaison.trace_route = route['geometrie']
    liaison.trace_route_segments = []
    liaison.distance_route_km = round(route['distance_m'] / 1000, 2)
    liaison.duree_route_min = max(1, round(route['duree_s'] / 60))
    liaison.route_statut = 'ok'
    liaison.route_manuel = False
    liaison.route_calculee_le = timezone.now()
    # La distance/temps potentiellement saisis à la main ne sont pas remplacés.
    liaison.save(update_fields=['trace_route', 'trace_route_segments', 'distance_route_km', 'duree_route_min', 'route_statut', 'route_manuel', 'route_calculee_le', 'updated_at'])
    return JsonResponse({
        'success': True,
        'distance_route_km': liaison.distance_route_km,
        'duree_route_min': liaison.duree_route_min,
        'message': 'La proposition a été appliquée à cette liaison. Le réseau des tronçons n’a pas été modifié.',
    })


@require_POST
@_staff
@transaction.atomic
def api_enregistrer_trace_manuelle(request, liaison_id):
    liaison = get_object_or_404(
        LiaisonVillage.objects.select_for_update().select_related('village_source', 'village_cible'),
        pk=liaison_id, actif=True,
    )
    try:
        data = json.loads(request.body or '{}')
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'success': False, 'error': 'Requête invalide.'}, status=400)
    segments_input = data.get('segments')
    if not segments_input and isinstance(data.get('points'), list):
        segments_input = [{'type_route': data.get('type_route', 'piste'), 'points': data['points']}]
    if not isinstance(segments_input, list) or not 1 <= len(segments_input) <= 20:
        return JsonResponse({'success': False, 'error': 'Le tracé doit contenir de 1 à 20 segments.'}, status=400)
    source, cible = liaison.village_source, liaison.village_cible
    if None in (source.longitude, source.latitude, cible.longitude, cible.latitude):
        return JsonResponse({'success': False, 'error': 'Les deux villages doivent avoir des coordonnées GPS.'}, status=422)
    coords = [[float(source.longitude), float(source.latitude)]]
    segments_saved = []
    total_points = 0
    type_choices = {choice[0] for choice in LiaisonVillage.TYPE_ROUTE_CHOICES}
    for index, segment_input in enumerate(segments_input):
        if not isinstance(segment_input, dict):
            return JsonResponse({'success': False, 'error': 'Un segment est invalide.'}, status=400)
        type_route = str(segment_input.get('type_route') or '').strip().lower()
        points = segment_input.get('points')
        if type_route not in type_choices:
            return JsonResponse({'success': False, 'error': 'Type de segment invalide (route, piste, sentier ou riviere).'}, status=400)
        dernier_segment = index == len(segments_input) - 1
        if not isinstance(points, list) or (not points and not dernier_segment):
            return JsonResponse({'success': False, 'error': 'Chaque segment terminé doit avoir un point/nœud. Le dernier segment peut rejoindre directement le village d’arrivée.'}, status=400)
        total_points += len(points)
        if total_points > 500:
            return JsonResponse({'success': False, 'error': 'Le tracé ne peut pas dépasser 500 points.'}, status=400)
        segment_coords = [coords[-1]]
        for point in points:
            try:
                lon, lat = float(point[0]), float(point[1])
            except (TypeError, ValueError, IndexError):
                return JsonResponse({'success': False, 'error': 'Un point du tracé est invalide.'}, status=400)
            if not math.isfinite(lon) or not math.isfinite(lat) or not (43 <= lon <= 51 and -27 <= lat <= -11):
                return JsonResponse({'success': False, 'error': 'Chaque point doit être situé à Madagascar.'}, status=400)
            candidate = [round(lon, 7), round(lat, 7)]
            if candidate != segment_coords[-1]:
                segment_coords.append(candidate)
        if index == len(segments_input) - 1:
            end = [float(cible.longitude), float(cible.latitude)]
            if end != segment_coords[-1]:
                segment_coords.append(end)
        if len(segment_coords) < 2:
            return JsonResponse({'success': False, 'error': 'Un segment doit avoir une longueur positive.'}, status=400)
        segments_saved.append({'type_route': type_route, 'points': segment_coords})
        coords.extend(segment_coords[1:])
    length_m = sum(
        haversine_m(a[0], a[1], b[0], b[1])
        for a, b in zip(coords, coords[1:])
    )
    if length_m <= 0:
        return JsonResponse({'success': False, 'error': 'Le tracé a une longueur nulle.'}, status=400)
    liaison.trace_route = coords
    liaison.trace_route_segments = segments_saved
    segment_types = {segment['type_route'] for segment in segments_saved}
    liaison.type_route = next(iter(segment_types)) if len(segment_types) == 1 else None
    liaison.distance_route_km = round(length_m / 1000, 2)
    liaison.duree_route_min = None
    liaison.route_statut = 'ok'
    liaison.route_manuel = True
    liaison.route_calculee_le = timezone.now()
    liaison.save(update_fields=[
        'trace_route', 'trace_route_segments', 'distance_route_km', 'duree_route_min', 'route_statut',
        'route_manuel', 'route_calculee_le', 'type_route', 'updated_at',
    ])
    return JsonResponse({
        'success': True,
        'distance_route_km': liaison.distance_route_km,
        'nb_points': len(coords),
        'message': 'Tracé manuel enregistré et protégé des recalculs automatiques.',
    })


@require_POST
@_staff
@transaction.atomic
def api_retablir_calcul_auto(request, liaison_id):
    liaison = get_object_or_404(LiaisonVillage.objects.select_for_update(), pk=liaison_id, actif=True)
    liaison.route_manuel = False
    liaison.trace_route = None
    liaison.trace_route_segments = []
    liaison.distance_route_km = None
    liaison.duree_route_min = None
    liaison.route_statut = ''
    liaison.route_calculee_le = None
    liaison.save(update_fields=[
        'route_manuel', 'trace_route', 'trace_route_segments', 'distance_route_km', 'duree_route_min',
        'route_statut', 'route_calculee_le', 'updated_at',
    ])
    from .services.liaisons_routes import calculer_une
    resultat = calculer_une(liaison)
    liaison.refresh_from_db()
    return JsonResponse({
        'success': True,
        'route_statut': liaison.route_statut,
        'distance_route_km': liaison.distance_route_km,
        'message': 'Calcul automatique rétabli.' if resultat and liaison.route_statut == 'ok' else 'Le calcul automatique ne trouve pas de chemin sur le réseau actuel.',
    })
