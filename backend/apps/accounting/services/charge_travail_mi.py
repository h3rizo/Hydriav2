"""Première estimation des déplacements annuels des Mpikojakoja Ifotony."""

from __future__ import annotations

import heapq
import math
import re
import unicodedata
from collections import defaultdict
from datetime import date
from difflib import SequenceMatcher
from django.utils import timezone

from django.db.models import Q


# Au-delà de ce ratio, une route village-village est assez aberrante pour ne
# pas l'utiliser silencieusement dans l'estimation avant contrôle humain.
MAX_ROUTE_TO_DIRECT_RATIO = 8


def _normaliser_nom(value):
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _distance_gps_km(a_lat, a_lon, b_lat, b_lon):
    if None in (a_lat, a_lon, b_lat, b_lon):
        return None
    lat1, lon1, lat2, lon2 = map(math.radians, map(float, (a_lat, a_lon, b_lat, b_lon)))
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0088 * 2 * math.asin(math.sqrt(min(1, h)))


def _construire_graphe_villages():
    from apps.geography.models import LiaisonVillage

    graphe = defaultdict(list)
    liens = LiaisonVillage.objects.filter(actif=True).exclude(
        Q(distance_route_km__isnull=True) & Q(distance_km__isnull=True)
    ).select_related("village_source", "village_cible").only(
        "village_source_id", "village_cible_id", "distance_route_km", "distance_km",
        "trace_route", "route_statut", "type_route", "village_source__nom_village",
        "village_cible__nom_village", "village_source__latitude", "village_source__longitude",
        "village_cible__latitude", "village_cible__longitude",
    )
    for lien in liens.iterator(chunk_size=2000):
        source, cible = lien.village_source_id, lien.village_cible_id
        poids = lien.distance_route_km if lien.distance_route_km is not None else lien.distance_km
        try:
            poids = float(poids)
        except (TypeError, ValueError):
            continue
        if poids < 0:
            continue
        edge = {
            "liaison_id": str(lien.pk),
            "distance_km": poids,
            "trace_route": lien.trace_route if isinstance(lien.trace_route, list) else [],
            "route_statut": lien.route_statut,
            "type_route": lien.type_route or "",
            "source_name": lien.village_source.nom_village,
            "target_name": lien.village_cible.nom_village,
            "source_coords": [lien.village_source.latitude, lien.village_source.longitude],
            "target_coords": [lien.village_cible.latitude, lien.village_cible.longitude],
        }
        graphe[str(source)].append((str(cible), edge))
        graphe[str(cible)].append((str(source), {**edge, "reversed": True}))
    return graphe


def _distance_route_villages(graphe, source_id, cible_id):
    source, cible = str(source_id), str(cible_id)
    if source == cible:
        return {"distance_km": 0.0, "coordinates": [], "segments": []}
    if source not in graphe or cible not in graphe:
        return None
    distances = {source: 0.0}
    predecessors = {}
    queue = [(0.0, source)]
    while queue:
        distance, village_id = heapq.heappop(queue)
        if village_id == cible:
            segments = []
            cursor = cible
            while cursor != source:
                previous, edge = predecessors[cursor]
                coords = edge["trace_route"]
                if edge.get("reversed"):
                    coords = list(reversed(coords))
                # trace_route is GeoJSON [longitude, latitude]; Leaflet expects [latitude, longitude].
                points = [[float(p[1]), float(p[0])] for p in coords if isinstance(p, (list, tuple)) and len(p) >= 2]
                if not points:
                    a, b = edge["source_coords"], edge["target_coords"]
                    if edge.get("reversed"):
                        a, b = b, a
                    points = [[float(p[0]), float(p[1])] for p in (a, b) if p[0] is not None and p[1] is not None]
                segments.append({
                    "liaison_id": edge["liaison_id"],
                    "from": edge["target_name"] if edge.get("reversed") else edge["source_name"],
                    "to": edge["source_name"] if edge.get("reversed") else edge["target_name"],
                    "distance_km": round(edge["distance_km"], 2),
                    "type_route": edge["type_route"],
                    "has_trace": bool(edge["trace_route"]),
                    "route_status": edge["route_statut"],
                    "coordinates": points,
                })
                cursor = previous
            segments.reverse()
            coordinates = []
            for segment in segments:
                for point in segment["coordinates"]:
                    if not coordinates or coordinates[-1] != point:
                        coordinates.append(point)
            return {"distance_km": round(distance, 2), "coordinates": coordinates, "segments": segments}
        if distance > distances.get(village_id, float("inf")):
            continue
        for voisin, edge in graphe.get(village_id, []):
            poids = edge["distance_km"]
            candidat = distance + poids
            if candidat < distances.get(voisin, float("inf")):
                distances[voisin] = candidat
                predecessors[voisin] = (village_id, edge)
                heapq.heappush(queue, (candidat, voisin))
    return None


def _premier_village_par_ouvrage(ouvrages):
    from apps.billing.models import PointEau

    points = PointEau.objects.filter(
        ouvrage_id__in=ouvrages,
        parcelle__village__isnull=False,
    ).select_related("parcelle__village").order_by("parcelle__village__nom_village", "pk").only(
        "id", "ouvrage_id", "distance", "parcelle__village__id",
        "parcelle__village__nom_village", "parcelle__village__latitude",
        "parcelle__village__longitude",
    )
    villages_by_ouvrage = defaultdict(dict)
    for point in points.iterator(chunk_size=1000):
        village = point.parcelle.village
        if village and village.pk not in villages_by_ouvrage[point.ouvrage_id]:
            villages_by_ouvrage[point.ouvrage_id][village.pk] = village

    result = {}
    for ouvrage_id, villages in villages_by_ouvrage.items():
        ouvrage_name = _normaliser_nom(ouvrages[ouvrage_id])
        if not ouvrage_name:
            continue
        premier_village = max(
            villages.values(),
            key=lambda village: SequenceMatcher(
                None, ouvrage_name, _normaliser_nom(village.nom_village)
            ).ratio(),
        )
        result[ouvrage_id] = {
            "village": premier_village,
            "similarite_pct": round(100 * SequenceMatcher(
                None, ouvrage_name, _normaliser_nom(premier_village.nom_village)
            ).ratio()),
        }
    return result


def construire_charge_travail_mi(ouvrage_ids=None, reference_date=None):
    """Renvoie les kilomètres annuels de déplacement, hors temps de nettoyage.

    Pour chaque ouvrage : (2 × trajet village de base → premier village desservi
    + distance GPS du premier village au captage le plus éloigné) × fréquence
    annuelle, fréquence = maximum des nombres de nettoyages annuels renseignés
    sur les équipements de l'ouvrage.
    """
    from apps.employees.models import Employe, EmployeOuvrages
    from apps.infrastructure.models import EquipementConstitutif
    from apps.organization.models import Ouvrage

    reference_date = reference_date or timezone.localdate()
    ouvrages_qs = Ouvrage.objects.all()
    if ouvrage_ids is not None:
        ids = [str(value) for value in ouvrage_ids]
        ouvrages_qs = ouvrages_qs.filter(pk__in=ids)
    ouvrages = {ouvrage.pk: ouvrage.nom_ouvrage for ouvrage in ouvrages_qs.only("id", "nom_ouvrage")}
    if not ouvrages:
        return {"employes": [], "totaux": {"nb_employes": 0, "km_annuels": 0.0}}

    today = reference_date
    relations = list(
        EmployeOuvrages.objects.filter(
            ouvrage_id__in=ouvrages,
            employe__poste__nom_poste__icontains="Mpikojakoja Ifotony",
            date_debut__lte=today,
        ).filter(Q(date_fin__isnull=True) | Q(date_fin__gte=today)).select_related(
            "employe__village_base__fokontany__commune",
            "employe__poste",
            "ouvrage",
        ).order_by("employe__nom", "employe__prenom", "ouvrage__nom_ouvrage")
    )
    if not relations:
        return {"employes": [], "totaux": {"nb_employes": 0, "km_annuels": 0.0}}

    villages_by_ouvrage = _premier_village_par_ouvrage(ouvrages)
    ouvrages_relation = {relation.ouvrage_id for relation in relations}
    equipements = EquipementConstitutif.objects.filter(
        ouvrage_id__in=ouvrages_relation
    ).select_related("type_equipement").only(
        "id", "ouvrage_id", "nombre_nettoyages_annuels", "latitude", "longitude",
        "type_equipement__nom_type", "nom",
    )
    equipements_by_ouvrage = defaultdict(list)
    captages_by_ouvrage = defaultdict(list)
    for equipement in equipements.iterator(chunk_size=1000):
        equipements_by_ouvrage[equipement.ouvrage_id].append(equipement)
        if "captage" in _normaliser_nom(getattr(equipement.type_equipement, "nom_type", "")):
            captages_by_ouvrage[equipement.ouvrage_id].append(equipement)

    graphe = _construire_graphe_villages()
    resultats_employes = {}
    deja_traite = set()
    for relation in relations:
        lien_key = (relation.employe_id, relation.ouvrage_id)
        if lien_key in deja_traite:
            continue
        deja_traite.add(lien_key)
        employe = relation.employe
        employe_id = str(employe.pk)
        village_base = employe.village_base if employe.village_base_id else None
        village_base_commune = getattr(getattr(village_base, "fokontany", None), "commune", None)
        village_base_label = village_base.nom_village if village_base else ""
        if village_base_commune:
            village_base_label += f" — {village_base_commune.nom_commune}"
        entry = resultats_employes.setdefault(employe_id, {
            "employe_id": employe_id,
            "employe_nom": employe.surnom or employe.nom_employe,
            "village_base": village_base_label,
            "ouvrages": [],
            "km_annuels": 0.0,
            "nb_ouvrages_calculables": 0,
            "nb_ouvrages_incomplets": 0,
        })
        village_match = villages_by_ouvrage.get(relation.ouvrage_id)
        village_depart = village_match["village"] if village_match else None
        equipements_ouvrage = equipements_by_ouvrage.get(relation.ouvrage_id, [])
        captages = captages_by_ouvrage.get(relation.ouvrage_id, [])
        frequences = [eq.nombre_nettoyages_annuels for eq in equipements_ouvrage if eq.nombre_nettoyages_annuels is not None]
        frequence = max(frequences) if frequences else None

        distance_aller = None
        distance_aller_vol_oiseau = None
        distance_aller_itineraire = None
        itineraire_suspect = False
        distance_aller_methode = "Non calculable"
        if employe.village_base_id and village_depart:
            distance_aller_vol_oiseau = _distance_gps_km(
                village_base.latitude, village_base.longitude,
                village_depart.latitude, village_depart.longitude,
            )
            trajet = _distance_route_villages(graphe, employe.village_base_id, village_depart.pk)
            if trajet is not None:
                distance_aller_itineraire = trajet["distance_km"]
                itineraire_suspect = bool(
                    distance_aller_vol_oiseau and distance_aller_vol_oiseau > 0
                    and distance_aller_itineraire > distance_aller_vol_oiseau * MAX_ROUTE_TO_DIRECT_RATIO
                )
                if itineraire_suspect and distance_aller_vol_oiseau is not None:
                    distance_aller = distance_aller_vol_oiseau
                    distance_aller_methode = "GPS provisoire (itinéraire enregistré suspect)"
                else:
                    distance_aller = distance_aller_itineraire
                    distance_aller_methode = "Plus court itinéraire enregistré"
            elif distance_aller_vol_oiseau is not None:
                distance_aller = distance_aller_vol_oiseau
                distance_aller_methode = "GPS à vol d’oiseau (aucun itinéraire relié)"
                trajet = {"distance_km": round(distance_aller, 2), "coordinates": [], "segments": []}
        else:
            trajet = None

        captage_le_plus_eloigne = None
        distance_reseau = None
        if village_depart:
            distances_captages = [
                (eq, _distance_gps_km(
                    village_depart.latitude, village_depart.longitude,
                    eq.latitude, eq.longitude,
                ))
                for eq in captages
            ]
            distances_captages = [(eq, distance) for eq, distance in distances_captages if distance is not None]
            if distances_captages:
                captage_le_plus_eloigne, distance_reseau = max(distances_captages, key=lambda item: item[1])

        distance_visite = (
            2 * distance_aller + distance_reseau
            if distance_aller is not None and distance_reseau is not None
            else None
        )
        km_annuels = distance_visite * frequence if distance_visite is not None and frequence is not None else None
        entry["ouvrages"].append({
            "ouvrage_id": str(relation.ouvrage_id),
            "ouvrage_nom": relation.ouvrage.nom_ouvrage,
            "premier_village": village_depart.nom_village if village_depart else "",
            "similarite_premier_village_pct": village_match["similarite_pct"] if village_match else None,
            "captage_le_plus_eloigne": captage_le_plus_eloigne.nom if captage_le_plus_eloigne else "",
            "distance_aller_km": round(distance_aller, 2) if distance_aller is not None else None,
            "distance_aller_vol_oiseau_km": round(distance_aller_vol_oiseau, 2) if distance_aller_vol_oiseau is not None else None,
            "distance_aller_itineraire_km": round(distance_aller_itineraire, 2) if distance_aller_itineraire is not None else None,
            "itineraire_suspect": itineraire_suspect,
            "distance_aller_methode": distance_aller_methode,
            "trajet": ({**trajet, "origine_id": str(employe.village_base_id), "destination_id": str(village_depart.pk),
                        "origine_nom": village_base.nom_village, "destination_nom": village_depart.nom_village}
                       if trajet is not None and village_depart and employe.village_base_id else None),
            "distance_captage_km": round(distance_reseau, 2) if distance_reseau is not None else None,
            "frequence_annuelle": frequence,
            "distance_visite_km": round(distance_visite, 2) if distance_visite is not None else None,
            "km_annuels": round(km_annuels, 2) if km_annuels is not None else None,
            "calculable": km_annuels is not None,
        })
        if km_annuels is None:
            entry["nb_ouvrages_incomplets"] += 1
        else:
            entry["km_annuels"] += km_annuels
            entry["nb_ouvrages_calculables"] += 1

    employes = sorted(resultats_employes.values(), key=lambda item: item["employe_nom"].casefold())
    for employee in employes:
        employee["km_annuels"] = round(employee["km_annuels"], 2)
        employee["ouvrages"].sort(key=lambda item: item["ouvrage_nom"].casefold())
    return {
        "employes": employes,
        "totaux": {
            "nb_employes": len(employes),
            "km_annuels": round(sum(item["km_annuels"] for item in employes), 2),
            "nb_ouvrages_incomplets": sum(item["nb_ouvrages_incomplets"] for item in employes),
        },
    }
