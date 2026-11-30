"""Page « Points de vigilance » : plaintes et particularités des ouvrages (import du CR mensuel).

Chaque point peut être résolu / rouvert, annoté, et rattaché à un ouvrage quand le nom d'origine
n'a pas été reconnu à l'import.
"""
import datetime
import json
import re

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.employees.permissions import is_directeur_poste
from apps.organization.models import Ouvrage, PointVigilance
from apps.planning.reparation_composants import normaliser_nom_composant as norm

PAR_PAGE = 100


def _autorise(user):
    return bool(getattr(user, 'is_superuser', False) or is_directeur_poste(user))


def _cle(texte):
    return re.sub(r'[^0-9a-z]', '', norm(texte))


def _suggestions(libelle, index):
    """Noms d'ouvrages proches du texte d'origine (contient / contenu), 8 au plus."""
    base = _cle(re.split(r'[(/]', libelle or '')[0])
    if len(base) < 4:
        return []
    return [nom for cle, nom in index if base in cle or cle in base][:8]


@login_required
@require_http_methods(["GET"])
def page_points_vigilance(request):
    if not _autorise(request.user):
        return HttpResponseForbidden("Accès réservé aux administrateurs")
    statut = request.GET.get('statut', 'ouvert')
    q = (request.GET.get('q') or '').strip()
    sans_ouvrage = request.GET.get('sans_ouvrage') == '1'

    compteurs = PointVigilance.objects.aggregate(
        ouverts=Count('id', filter=Q(statut='ouvert')),
        resolus=Count('id', filter=Q(statut='resolu')),
        sans_ouvrage=Count('id', filter=Q(ouvrage__isnull=True)),
    )
    qs = PointVigilance.objects.select_related('ouvrage', 'point_eau', 'equipement')
    if statut in ('ouvert', 'resolu'):
        qs = qs.filter(statut=statut)
    if sans_ouvrage:
        qs = qs.filter(ouvrage__isnull=True)
    if q:
        qs = qs.filter(Q(ouvrage__nom_ouvrage__icontains=q) | Q(ouvrage_libelle__icontains=q)
                       | Q(description__icontains=q) | Q(remarque__icontains=q))
    qs = qs.order_by('ouvrage__nom_ouvrage', 'ouvrage_libelle', '-date_signalement')
    page = Paginator(qs, PAR_PAGE).get_page(request.GET.get('page'))

    index = None
    lignes = []
    for p in page.object_list:
        suggestions = []
        if p.ouvrage_id is None:
            if index is None:
                index = [(_cle(nom), nom) for nom in Ouvrage.objects.values_list('nom_ouvrage', flat=True)]
            suggestions = _suggestions(p.ouvrage_libelle, index)
        lignes.append({'p': p, 'suggestions': suggestions})
    return render(request, 'planning/points_vigilance.html', {
        'lignes': lignes, 'page': page, 'statut': statut, 'q': q, 'sans_ouvrage': sans_ouvrage,
        'compteurs': compteurs,
    })


@login_required
@require_http_methods(["POST"])
def api_point_vigilance(request):
    if not _autorise(request.user):
        return JsonResponse({'success': False, 'error': 'Accès réservé aux administrateurs'}, status=403)
    try:
        data = json.loads(request.body or '{}')
        point = PointVigilance.objects.get(pk=data.get('id'))
    except (ValueError, TypeError, PointVigilance.DoesNotExist):
        return JsonResponse({'success': False, 'error': 'Point de vigilance introuvable'}, status=404)
    action = data.get('action')
    if action == 'resoudre':
        point.statut = 'resolu'
        point.date_traitement = point.date_traitement or timezone.localdate()
    elif action == 'rouvrir':
        point.statut = 'ouvert'
        point.date_traitement = None
    elif action == 'remarque':
        point.remarque = str(data.get('remarque') or '').strip()[:5000]
    elif action == 'rattacher':
        nom = str(data.get('ouvrage') or '').strip()
        exacts = list(Ouvrage.objects.filter(nom_ouvrage__iexact=nom)[:2]) if nom else []
        if len(exacts) != 1:
            return JsonResponse({'success': False,
                                 'error': "Ouvrage introuvable ou ambigu : saisissez le nom exact."}, status=400)
        point.ouvrage = exacts[0]
    else:
        return JsonResponse({'success': False, 'error': 'Action inconnue'}, status=400)
    point.save()
    return JsonResponse({'success': True})
