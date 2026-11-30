"""Repérage automatique d'itinéraires village-village à contrôler."""

import math

from shapely.geometry import LineString

from apps.geography.models import LiaisonVillage
from .reseau_routier import haversine_m

SEUIL_DETOUR = 8.0
SEUIL_GEOMETRIE_DISTANCE = 1.8


def distance_directe_km(source, cible):
    if None in (source.latitude, source.longitude, cible.latitude, cible.longitude):
        return None
    return haversine_m(
        float(source.longitude), float(source.latitude),
        float(cible.longitude), float(cible.latitude),
    ) / 1000


def _longueur_trace_km(points):
    if not isinstance(points, list) or len(points) < 2:
        return None
    total = 0.0
    try:
        for a, b in zip(points, points[1:]):
            if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)) or len(a) < 2 or len(b) < 2:
                continue
            total += haversine_m(float(a[0]), float(a[1]), float(b[0]), float(b[1]))
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    return total / 1000


def analyser_liaisons_suspectes(limite=500):
    qs = LiaisonVillage.objects.filter(actif=True, route_statut='ok').select_related(
        'village_source', 'village_cible',
    ).only(
        'id', 'type_liaison', 'type_route', 'moyen_acces', 'distance_km',
        'distance_route_km', 'duree_route_min', 'trace_route', 'trace_route_segments', 'route_manuel',
        'village_source_id', 'village_source__nom_village', 'village_source__latitude', 'village_source__longitude',
        'village_cible_id', 'village_cible__nom_village', 'village_cible__latitude', 'village_cible__longitude',
    )
    suspects = []
    for liaison in qs.iterator(chunk_size=1000):
        direct = distance_directe_km(liaison.village_source, liaison.village_cible)
        route = float(liaison.distance_route_km) if liaison.distance_route_km is not None else None
        if not direct or not route:
            continue
        ratio = route / direct
        trace = liaison.trace_route if isinstance(liaison.trace_route, list) else []
        trace_km = _longueur_trace_km(trace)
        reasons = []
        if ratio >= SEUIL_DETOUR:
            reasons.append(f"Détour {ratio:.1f}× la distance GPS")
        if len(trace) >= 4:
            try:
                if not LineString(trace).is_simple:
                    reasons.append("Tracé auto-intersecté")
            except (TypeError, ValueError):
                pass
        if trace_km and route and max(trace_km, route) / min(trace_km, route) >= SEUIL_GEOMETRIE_DISTANCE:
            reasons.append("Longueur de la géométrie incohérente avec la distance enregistrée")
        if not reasons:
            continue
        suspects.append({
            'id': str(liaison.pk),
            'source_id': str(liaison.village_source_id),
            'cible_id': str(liaison.village_cible_id),
            'source': liaison.village_source.nom_village,
            'cible': liaison.village_cible.nom_village,
            'source_coords': [float(liaison.village_source.latitude), float(liaison.village_source.longitude)],
            'cible_coords': [float(liaison.village_cible.latitude), float(liaison.village_cible.longitude)],
            'distance_directe_km': round(direct, 2),
            'distance_route_km': round(route, 2),
            'distance_trace_km': round(trace_km, 2) if trace_km is not None else None,
            'ratio': round(ratio, 2),
            'duree_min': liaison.duree_route_min,
            'raisons': reasons,
            'trace_route': trace,
            'type_liaison': liaison.get_type_liaison_display(),
            'route_manuel': liaison.route_manuel,
            'trace_route_segments': liaison.trace_route_segments if isinstance(liaison.trace_route_segments, list) else [],
        })
    suspects.sort(key=lambda item: (item['ratio'], item['distance_route_km']), reverse=True)
    return suspects[:max(1, min(int(limite), 1000))]
