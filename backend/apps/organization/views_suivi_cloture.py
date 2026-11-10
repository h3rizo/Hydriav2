"""Suivi des types de clôture à essayer sur les captages.

Liste les équipements de type « captage » avec leur(s) type(s) de clôture à essayer
(Bambous, Haie vive, Takohaka), des compteurs par type, des filtres et une
modification rapide (API JSON).
"""
import json

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from apps.billing.models import PointEau
from apps.employees.permissions import employe_required
from apps.infrastructure.models import EquipementConstitutif

from .views import _get_allowed_ouvrages_for_user


def _equipements_captage(user):
    ouvrages = _get_allowed_ouvrages_for_user(user)
    return (
        EquipementConstitutif.objects
        .filter(type_equipement__nom_type__icontains='captage', ouvrage__in=ouvrages)
        .select_related('type_equipement', 'ouvrage')
        .order_by('ouvrage__nom_ouvrage', 'nom')
    )


SANS_LOCALISATION = 'Sans localisation'


def _geographie_par_ouvrage(ouvrage_ids):
    """(region, district, commune) de chaque ouvrage, via un de ses points d'eau (une seule requete)."""
    lignes = (
        PointEau.objects
        .filter(ouvrage_id__in=ouvrage_ids, parcelle__isnull=False)
        .order_by('ouvrage_id', 'id')
        .distinct('ouvrage_id')
        .values_list(
            'ouvrage_id',
            'parcelle__village__fokontany__commune__district__region__nom_region',
            'parcelle__village__fokontany__commune__district__nom_district',
            'parcelle__village__fokontany__commune__nom_commune',
        )
    )
    return {
        ouvrage_id: (region or SANS_LOCALISATION, district or SANS_LOCALISATION, commune or SANS_LOCALISATION)
        for ouvrage_id, region, district, commune in lignes
    }


def _regrouper(lignes):
    """Arbre region > district > commune, trie par nom ; chaque noeud porte son nombre de captages."""
    arbre = {}
    for ligne in lignes:
        region, district, commune = ligne['geo']
        arbre.setdefault(region, {}).setdefault(district, {}).setdefault(commune, []).append(ligne)

    def cle(nom):
        return (nom == SANS_LOCALISATION, nom.lower())

    regions = []
    for nom_region in sorted(arbre, key=cle):
        districts = []
        for nom_district in sorted(arbre[nom_region], key=cle):
            communes = [
                {'nom': nom_commune, 'lignes': arbre[nom_region][nom_district][nom_commune],
                 'total': len(arbre[nom_region][nom_district][nom_commune])}
                for nom_commune in sorted(arbre[nom_region][nom_district], key=cle)
            ]
            districts.append({'nom': nom_district, 'communes': communes, 'total': sum(c['total'] for c in communes)})
        regions.append({'nom': nom_region, 'districts': districts, 'total': sum(d['total'] for d in districts)})
    return regions


@employe_required
def suivi_cloture_essai(request):
    """Page de suivi : tableau des captages et de la clôture à essayer."""
    choix = EquipementConstitutif.TYPES_CLOTURE_ESSAI_CHOICES
    filtre = request.GET.get('type', '')  # '', code, 'aucun'
    recherche = (request.GET.get('q') or '').strip().lower()

    lignes = []
    compteurs = {code: 0 for code, _ in choix}
    sans_essai = 0
    equipements = list(_equipements_captage(request.user))
    geo = _geographie_par_ouvrage({eq.ouvrage_id for eq in equipements})
    sans_geo = (SANS_LOCALISATION,) * 3
    for eq in equipements:
        types = eq.normaliser_types_cloture_essai(eq.types_cloture_essai)
        for code in types:
            compteurs[code] += 1
        if not types:
            sans_essai += 1
        if filtre == 'aucun' and types:
            continue
        if filtre in compteurs and filtre not in types:
            continue
        if recherche and recherche not in f"{eq.nom} {eq.ouvrage.nom_ouvrage}".lower():
            continue
        lignes.append({'equipement': eq, 'types': types, 'geo': geo.get(eq.ouvrage_id, sans_geo)})

    return render(request, 'organization/suivi_cloture_essai.html', {
        'title': 'Suivi des clôtures à essayer',
        'choix': choix,
        'lignes': lignes,
        'regions': _regrouper(lignes),
        'compteurs': [(code, lib, compteurs[code]) for code, lib in choix],
        'sans_essai': sans_essai,
        'filtre': filtre,
        'recherche': request.GET.get('q', ''),
    })


@employe_required
@require_http_methods(['POST'])
def api_cloture_essai_update(request, equipement_id):
    """Met à jour les types de clôture à essayer d'un captage (corps JSON {types: [...]})."""
    eq = _equipements_captage(request.user).filter(pk=equipement_id).first()
    if eq is None:
        return JsonResponse({'success': False, 'message': 'Équipement introuvable'}, status=404)
    try:
        payload = json.loads(request.body or '{}')
        valeurs = payload.get('types', [])
        if not isinstance(valeurs, list):
            raise ValueError('types doit être une liste')
    except (ValueError, json.JSONDecodeError) as exc:
        return JsonResponse({'success': False, 'message': str(exc)}, status=400)

    eq.types_cloture_essai = EquipementConstitutif.normaliser_types_cloture_essai(valeurs)
    eq.save(update_fields=['types_cloture_essai', 'updated_at'])
    return JsonResponse({'success': True, 'types': eq.types_cloture_essai})
