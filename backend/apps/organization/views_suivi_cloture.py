"""Suivi des types de clôture à essayer sur les captages.

Liste les équipements de type « captage » avec leur(s) type(s) de clôture à essayer
(Bambous, Haie vive, Takohaka), des compteurs par type, des filtres et une
modification rapide (API JSON).
"""
import json

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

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


@employe_required
def suivi_cloture_essai(request):
    """Page de suivi : tableau des captages et de la clôture à essayer."""
    choix = EquipementConstitutif.TYPES_CLOTURE_ESSAI_CHOICES
    filtre = request.GET.get('type', '')  # '', code, 'aucun'
    recherche = (request.GET.get('q') or '').strip().lower()

    lignes = []
    compteurs = {code: 0 for code, _ in choix}
    sans_essai = 0
    for eq in _equipements_captage(request.user):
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
        lignes.append({'equipement': eq, 'types': types})

    return render(request, 'organization/suivi_cloture_essai.html', {
        'title': 'Suivi des clôtures à essayer',
        'choix': choix,
        'lignes': lignes,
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
