"""Page « Incohérences à corriger » : activités marquées « en cours » dont la date est échue.

Calculée à la volée (aucune table) : dès qu'une activité est terminée, annulée ou replanifiée à une
date future, elle disparaît de la page.
"""
import datetime
import json

import pytz
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from apps.employees.permissions import is_directeur_poste
from apps.planning.models import Planning
from apps.planning.suivi_activites import est_activite_suivie, filtre_non_terminees, fiches_reparation_ids

TZ = pytz.timezone('Indian/Antananarivo')
PAR_PAGE = 100


def _autorise(user):
    return bool(getattr(user, 'is_superuser', False) or is_directeur_poste(user))


def _debut_aujourdhui():
    maintenant = timezone.now().astimezone(TZ)
    return TZ.localize(datetime.datetime(maintenant.year, maintenant.month, maintenant.day))


def activites_echues():
    """Plannings non terminés (en cours, planifié, reporté ou sans statut) datés d'avant aujourd'hui,
    même définition que le widget et l'import du CR mensuel. -> liste triée."""
    fiches_ids = fiches_reparation_ids()
    qs = (Planning.objects
          .filter(filtre_non_terminees(), date__lt=_debut_aujourdhui())
          .select_related('ouvrage', 'employe', 'fiche_poste__type_activites', 'type_activite',
                          'cible_equipement', 'cible_point_eau')
          .prefetch_related('composants_equipement', 'composants_point_eau')
          .order_by('ouvrage__nom_ouvrage', 'date'))
    return [p for p in qs if est_activite_suivie(p, fiches_ids)]


def _ligne(p, aujourdhui):
    jour = p.date.astimezone(TZ).date()
    cible = ''
    if p.cible_equipement_id:
        cible = p.cible_equipement.nom
    elif p.cible_point_eau_id:
        cible = p.cible_point_eau.idxls or p.cible_point_eau.nomabonne or "Point d'eau"
    composants = ([c.nom_composant for c in p.composants_equipement.all()]
                  + [c.nom_composant for c in p.composants_point_eau.all()])
    return {
        'id': str(p.pk), 'date': jour, 'retard': (aujourdhui - jour).days,
        'ouvrage': p.ouvrage.nom_ouvrage if p.ouvrage_id else '—',
        'employe': (p.employe.surnom or p.employe.nom) if p.employe_id else '—',
        'activite': p.fiche_poste.tache if p.fiche_poste_id else '—',
        'cible': cible, 'composants': ', '.join(composants), 'remarque': p.remarque or '',
    }


@login_required
@require_http_methods(["GET"])
def page_incoherences(request):
    if not _autorise(request.user):
        return HttpResponseForbidden("Accès réservé aux administrateurs")
    lignes_all = activites_echues()
    q = (request.GET.get('q') or '').strip()
    if q:
        lignes_all = [p for p in lignes_all if p.ouvrage_id and q.lower() in p.ouvrage.nom_ouvrage.lower()]
    employe = (request.GET.get('employe') or '').strip()
    employes = sorted({p.employe.surnom for p in lignes_all if p.employe_id and p.employe.surnom})
    if employe:
        lignes_all = [p for p in lignes_all if p.employe_id and (p.employe.surnom or '').lower() == employe.lower()]
    total = len(lignes_all)
    page = Paginator(lignes_all, PAR_PAGE).get_page(request.GET.get('page'))
    aujourdhui = timezone.now().astimezone(TZ).date()
    return render(request, 'planning/incoherences.html', {
        'lignes': [_ligne(p, aujourdhui) for p in page.object_list],
        'page': page, 'total': total, 'q': q, 'employe': employe,
        'employes': employes,
    })


@login_required
@require_http_methods(["POST"])
def api_incoherence_corriger(request):
    if not _autorise(request.user):
        return JsonResponse({'success': False, 'error': 'Accès réservé aux administrateurs'}, status=403)
    try:
        data = json.loads(request.body or '{}')
        planning = Planning.objects.get(pk=data.get('id'))
    except (ValueError, TypeError, Planning.DoesNotExist):
        return JsonResponse({'success': False, 'error': 'Activité introuvable'}, status=404)
    action = data.get('action')
    if action == 'terminer':
        planning.statut = 'termine'
    elif action == 'annuler':
        planning.statut = 'annule'
    elif action == 'replanifier':
        try:
            a, m, j = (int(x) for x in str(data.get('date', '')).split('-'))
            nouvelle = datetime.date(a, m, j)
        except (ValueError, TypeError):
            return JsonResponse({'success': False, 'error': 'Date invalide (AAAA-MM-JJ)'}, status=400)
        planning.date = TZ.localize(datetime.datetime(nouvelle.year, nouvelle.month, nouvelle.day))
        planning.statut = 'en_cours'
    else:
        return JsonResponse({'success': False, 'error': 'Action inconnue'}, status=400)
    planning.save(update_fields=['statut', 'date', 'updated_at'])
    return JsonResponse({'success': True})
