"""Cohérence entre le type d'un ouvrage, ses points d'eau et ses équipements.

Règles :
- PMH, FPMH, PPMH, SAM, Puits : exactement UN point d'eau et AUCUN équipement ;
- PMH / FPMH / PPMH : point d'eau de type PMH ; Puits : Puits ; SAM : Branchement ;
- AEPG, AEPP, AEPG extension : points d'eau de type Branchement (BF/BP avant fusion) ou Kiosque ;
- Potentiel : points d'eau de type Potentiel ; Terrain : aucun point d'eau.
Un point d'eau sans type est toujours signalé.
"""
from collections import defaultdict

from django.db.models import Count

from apps.billing.models import PointEau
from apps.billing.types_abonne import nom_normalise
from apps.organization.models import Ouvrage

UN_SEUL_POINT = {'pmh', 'fpmh', 'ppmh', 'sam', 'puits'}
SANS_EQUIPEMENT = UN_SEUL_POINT
TYPES_ATTENDUS = {
    'pmh': {'pmh'}, 'fpmh': {'pmh'}, 'ppmh': {'pmh'},
    'puits': {'puits'},
    'sam': {'bf', 'bp', 'branchement'},
    'aepg': {'bf', 'bp', 'branchement', 'kiosque'},
    'aepp': {'bf', 'bp', 'branchement', 'kiosque'},
    'aepg extension': {'bf', 'bp', 'branchement', 'kiosque'},
    'aepg+aepp': {'bf', 'bp', 'branchement', 'kiosque'},
    'potentiel': {'potentiel'},
}
SANS_POINT = {'terrain'}

# Anomalies que l'on peut corriger sans ambiguïté : type de point d'eau manquant, cible unique
TYPE_PAR_DEFAUT = {'pmh': 'PMH', 'fpmh': 'PMH', 'ppmh': 'PMH', 'puits': 'Puits', 'potentiel': 'Potentiel'}


def anomalies_ouvrage(nom_type_ouvrage, nb_points, types_points, nb_equipements):
    """Liste de messages ; ``types_points`` : dict {nom de type (ou '') -> nombre}."""
    type_ouvrage = nom_normalise(nom_type_ouvrage)
    messages = []
    if type_ouvrage in UN_SEUL_POINT and nb_points != 1:
        messages.append("Aucun point d'eau" if nb_points == 0 else f"{nb_points} points d'eau au lieu d'un seul")
    if type_ouvrage in SANS_POINT and nb_points:
        messages.append(f"{nb_points} point(s) d'eau sur un terrain")
    if type_ouvrage in SANS_EQUIPEMENT and nb_equipements:
        messages.append(f"{nb_equipements} équipement(s) sur un ouvrage qui n'en a pas")
    attendus = TYPES_ATTENDUS.get(type_ouvrage)
    if attendus is not None:
        sans_type = types_points.get('', 0)
        if sans_type:
            messages.append(f"{sans_type} point(s) d'eau sans type")
        autres = sorted(
            f"{nom} ({n})" for nom, n in types_points.items()
            if nom and nom_normalise(nom) not in attendus
        )
        if autres:
            messages.append("Type de point d'eau incompatible : " + ", ".join(autres))
    return messages


def anomalies_par_ouvrage(ouvrage_ids):
    """{ouvrage_id: [messages]} pour les ouvrages donnés (3 requêtes quel que soit leur nombre)."""
    ouvrage_ids = list(ouvrage_ids)
    types_points = defaultdict(dict)
    for ouvrage_id, nom, n in PointEau.objects.filter(ouvrage_id__in=ouvrage_ids).order_by().values_list(
            'ouvrage_id', 'type_point_eau__nom_type').annotate(n=Count('id')):
        types_points[ouvrage_id][nom or ''] = n
    equipements = dict(
        Ouvrage.objects.filter(pk__in=ouvrage_ids).order_by().annotate(ne=Count('equipements_constitutifs'))
        .values_list('pk', 'ne')
    ) if _relation_equipements() else {}
    resultat = {}
    for ouvrage_id, nom_type in Ouvrage.objects.filter(pk__in=ouvrage_ids).values_list(
            'pk', 'type_ouvrage__nom_type_ouvrage'):
        par_type = types_points.get(ouvrage_id, {})
        messages = anomalies_ouvrage(nom_type, sum(par_type.values()), par_type, equipements.get(ouvrage_id, 0))
        if messages:
            resultat[ouvrage_id] = messages
    return resultat


def _relation_equipements():
    return any(f.name == 'equipements_constitutifs' for f in Ouvrage._meta.get_fields())
