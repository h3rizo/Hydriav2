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
from django.db import IntegrityError
from django.views.decorators.http import require_http_methods

from apps.employees.permissions import is_directeur_poste
from apps.planning.services_lecture import MODELES, TABLES_TRAVAIL, champ
from apps.planning.services_missions import affecter, enregistrer, jour as jour_activite, objet_metier, valeur, valeur_id
from apps.planning.suivi_activites import est_activite_suivie, filtre_non_terminees, fiches_reparation_ids

TZ = pytz.timezone('Indian/Antananarivo')
PAR_PAGE = 100


def _autorise(user):
    return bool(getattr(user, 'is_superuser', False) or is_directeur_poste(user))


def _debut_aujourdhui():
    maintenant = timezone.now().astimezone(TZ)
    return TZ.localize(datetime.datetime(maintenant.year, maintenant.month, maintenant.day))


def activites_echues():
    """Activités non terminées (en cours, planifié, reporté ou sans statut) datées d'avant aujourd'hui,
    même définition que le widget et l'import du CR mensuel. -> liste triée.

    Refonte du planning (lot 4) : lues dans les tables métier de travail (objets métier)."""
    fiches_ids = fiches_reparation_ids()
    debut = _debut_aujourdhui()
    out = []
    for table in sorted(TABLES_TRAVAIL):
        c = lambda nom: champ(table, nom)  # noqa: E731
        qs = (MODELES[table].objects
              .filter(filtre_non_terminees(table=table), **{f"{c('date_debut')}__lt": debut})
              .select_related('ouvrage', c('employe'), 'fiche_poste__type_activites', 'type_activite',
                              c('cible_equipement'), c('cible_point_eau'))
              .defer(c('photo'), 'ouvrage__photo')
              .prefetch_related('composants_equipement', 'composants_point_eau'))
        out += [a for a in qs if est_activite_suivie(a, fiches_ids)]
    out.sort(key=lambda a: (not a.ouvrage_id, a.ouvrage.nom_ouvrage if a.ouvrage_id else '',
                            valeur(a, 'date_debut')))
    return out


def _employe(p):
    return valeur(p, 'employe') if valeur_id(p, 'employe') else None


def _ligne(p, aujourdhui):
    jour = jour_activite(p)
    cible = ''
    if valeur_id(p, 'cible_equipement'):
        cible = valeur(p, 'cible_equipement').nom
    elif valeur_id(p, 'cible_point_eau'):
        pe = valeur(p, 'cible_point_eau')
        cible = pe.idxls or pe.nomabonne or "Point d'eau"
    employe = _employe(p)
    composants = ([c.nom_composant for c in p.composants_equipement.all()]
                  + [c.nom_composant for c in p.composants_point_eau.all()])
    return {
        'id': str(p.pk), 'date': jour, 'retard': (aujourdhui - jour).days,
        'ouvrage': p.ouvrage.nom_ouvrage if p.ouvrage_id else '—',
        'employe': (employe.surnom or employe.nom) if employe else '—',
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
    employes = sorted({_employe(p).surnom for p in lignes_all if _employe(p) and _employe(p).surnom})
    if employe:
        lignes_all = [p for p in lignes_all if _employe(p) and (_employe(p).surnom or '').lower() == employe.lower()]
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
        planning = objet_metier(data.get('id'))
    except Exception:  # JSON invalide, identifiant mal formé
        planning = None
    if planning is None:
        return JsonResponse({'success': False, 'error': 'Activité introuvable'}, status=404)
    action = data.get('action')
    if action == 'terminer':
        champs = affecter(planning, statut='termine')
    elif action == 'annuler':
        champs = affecter(planning, statut='annule')
    elif action == 'replanifier':
        try:
            a, m, j = (int(x) for x in str(data.get('date', '')).split('-'))
            nouvelle = datetime.date(a, m, j)
        except (ValueError, TypeError):
            return JsonResponse({'success': False, 'error': 'Date invalide (AAAA-MM-JJ)'}, status=400)
        champs = affecter(planning, jour=nouvelle, statut='en_cours')
    else:
        return JsonResponse({'success': False, 'error': 'Action inconnue'}, status=400)
    try:
        enregistrer(planning, champs)
    except IntegrityError:
        # table occupation : un employé de l'activité est absent ou déjà occupé ce jour-là
        return JsonResponse({'success': False, 'error': "Date refusée : l'employé est absent ou déjà occupé ce jour-là"},
                            status=409)
    return JsonResponse({'success': True})
