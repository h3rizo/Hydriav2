"""Page « Contrôle de cohérence » : corriger à la main les points d'eau sans type et les ouvrages en anomalie."""
import json

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from apps.billing.models import PointEau, TypePointEau
from apps.billing.types_abonne import abonne_par_defaut, abonnes_autorises, nom_normalise
from apps.employees.permissions import filter_queryset_by_permissions
from apps.organization.models import Ouvrage
from apps.organization.regles_ouvrages import (
    TYPES_ATTENDUS, TYPE_PAR_DEFAUT, UN_SEUL_POINT, anomalies_par_ouvrage,
)

LIBELLES_ABONNE = dict(PointEau.TYPE_ABONNE_CHOICES)


def _autorise(user):
    return user.is_superuser or getattr(user, 'employe', None) is not None


def _lieu(point):
    village = getattr(getattr(point, 'parcelle', None), 'village', None)
    if village is None:
        return ''
    fokontany = getattr(village, 'fokontany', None)
    commune = getattr(fokontany, 'commune', None)
    return ' › '.join(x for x in (
        getattr(commune, 'nom_commune', ''), getattr(village, 'nom_village', '')) if x)


def _type_suggere(nom_type_ouvrage, types_par_nom):
    """Le type de point d'eau attendu s'il est unique pour ce type d'ouvrage, sinon None."""
    nom = nom_normalise(nom_type_ouvrage)
    cible = TYPE_PAR_DEFAUT.get(nom)
    if cible:
        return types_par_nom.get(nom_normalise(cible))
    return None


@login_required
def controle_coherence(request):
    if not _autorise(request.user):
        return JsonResponse({'error': 'Réservé aux employés'}, status=403)

    types = list(TypePointEau.objects.filter(actif=True).order_by('nom_type'))
    types_par_nom = {nom_normalise(t.nom_type): t for t in types}
    types_data = [{
        'id': str(t.pk), 'nom': t.nom_type,
        'abonnes': [{'code': c, 'libelle': LIBELLES_ABONNE[c]} for c in abonnes_autorises(t.nom_type)],
        'defaut': abonne_par_defaut(t.nom_type) or '',
    } for t in types]

    points = (filter_queryset_by_permissions(PointEau.objects.all(), request.user)
              .filter(type_point_eau__isnull=True)
              .select_related('ouvrage__type_ouvrage', 'parcelle__village__fokontany__commune')
              .order_by('ouvrage__nom_ouvrage', 'idxls', 'nomabonne'))
    points_data = []
    for p in points:
        nom_type_ouvrage = p.ouvrage.type_ouvrage.nom_type_ouvrage if p.ouvrage and p.ouvrage.type_ouvrage else ''
        attendus = TYPES_ATTENDUS.get(nom_normalise(nom_type_ouvrage))
        suggere = _type_suggere(nom_type_ouvrage, types_par_nom)
        points_data.append({
            'id': str(p.pk), 'nom': p.nomabonne or '-', 'idxls': p.idxls or '', 'code': p.code_point_eau or '',
            'ouvrage': p.ouvrage.nom_ouvrage if p.ouvrage else '-',
            'ouvrage_id': str(p.ouvrage_id) if p.ouvrage_id else '',
            'type_ouvrage': nom_type_ouvrage or '-', 'lieu': _lieu(p),
            'suggere': str(suggere.pk) if suggere else '',
            'permis': [str(t.pk) for n, t in types_par_nom.items() if attendus is None or n in attendus],
            'tarif': p.tarifforfaitaire,
        })

    ouvrages_ids = filter_queryset_by_permissions(Ouvrage.objects.all(), request.user).values_list('pk', flat=True)
    anomalies = anomalies_par_ouvrage(ouvrages_ids)
    ouvrages = (Ouvrage.objects.filter(pk__in=anomalies).select_related('type_ouvrage')
                .order_by('type_ouvrage__nom_type_ouvrage', 'nom_ouvrage'))
    ouvrages_data = []
    for o in ouvrages:
        nom_type = o.type_ouvrage.nom_type_ouvrage if o.type_ouvrage else ''
        sans_point = any(m.startswith("Aucun point") for m in anomalies[o.pk])
        ouvrages_data.append({
            'id': str(o.pk), 'nom': o.nom_ouvrage, 'type': nom_type or '-',
            'anomalies': anomalies[o.pk],
            'creer_point': sans_point and nom_normalise(nom_type) in UN_SEUL_POINT
                           and nom_normalise(nom_type) in TYPE_PAR_DEFAUT,
        })

    return render(request, 'organization/controle_coherence.html', {
        'title': 'Contrôle de cohérence',
        'types_json': types_data,
        'points_json': points_data,
        'ouvrages_json': ouvrages_data,
        'nb_points': len(points_data),
        'nb_ouvrages': len(ouvrages_data),
    })


@login_required
@require_POST
def creer_point_ouvrage(request, ouvrage_id):
    """Crée le point d'eau manquant d'un ouvrage PMH / FPMH / PPMH / Puits (type et type d'abonné déduits)."""
    if not _autorise(request.user):
        return JsonResponse({'success': False, 'error': 'Réservé aux employés'}, status=403)
    try:
        ouvrage = filter_queryset_by_permissions(Ouvrage.objects.all(), request.user).select_related(
            'type_ouvrage').get(pk=ouvrage_id)
    except (Ouvrage.DoesNotExist, ValueError):
        return JsonResponse({'success': False, 'error': 'Ouvrage introuvable'}, status=404)
    nom_type_ouvrage = nom_normalise(ouvrage.type_ouvrage.nom_type_ouvrage if ouvrage.type_ouvrage else '')
    cible = TYPE_PAR_DEFAUT.get(nom_type_ouvrage)
    if nom_type_ouvrage not in UN_SEUL_POINT or not cible:
        return JsonResponse({'success': False, 'error': "Ce type d'ouvrage n'admet pas de création automatique"},
                            status=400)
    type_pe = TypePointEau.objects.filter(nom_type__iexact=cible, actif=True).first()
    if type_pe is None:
        return JsonResponse({'success': False, 'error': f"Type de point d'eau « {cible} » introuvable"}, status=400)
    with transaction.atomic():
        if PointEau.objects.select_for_update().filter(ouvrage=ouvrage).exists():
            return JsonResponse({'success': False, 'error': "Cet ouvrage a déjà un point d'eau"}, status=409)
        point = PointEau.objects.create(
            nomabonne=ouvrage.nom_ouvrage, ouvrage=ouvrage, type_point_eau=type_pe,
            updated_by=getattr(request.user, 'employe', None),
        )
    return JsonResponse({'success': True, 'point_id': str(point.pk), 'type': type_pe.nom_type,
                         'typeabonne': point.typeabonne or ''})
