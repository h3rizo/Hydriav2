"""Gestion des contrats de facturation périodique (annuelle, semestrielle, trimestrielle) des branchements privés stables."""
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from . import facturation_periodique as fp
from .models import ContratFacturationPeriodique, PointEau
from .views_facturation import _get_allowed_ouvrage_ids, _is_directeur_user


def _peut_gerer(user):
    return bool(getattr(user, 'is_superuser', False) or _is_directeur_user(user))


def _libelle_contrat(c, aujourd_hui=None):
    pe = c.point_eau
    parcelle = pe.parcelle
    village = parcelle.village if parcelle else None
    prochaine = fp.prochaine_facture_periodique(c, aujourd_hui) if c.statut == 'actif' else None
    return {
        'id': str(c.id),
        'point_eau_id': str(c.point_eau_id),
        'nom': pe.nomabonne or pe.code_point_eau or '-',
        'idxls': pe.idxls or '',
        'ouvrage': pe.ouvrage.nom_ouvrage if pe.ouvrage else '-',
        'village': village.nom_village if village else '',
        'periodicite': c.periodicite,
        'periodicite_label': c.get_periodicite_display(),
        'statut': c.statut,
        'statut_label': c.get_statut_display(),
        'volume_prevu_mensuel': float(c.volume_prevu_mensuel or 0),
        'mois_cloture': c.mois_cloture,
        'mois_releve': c.mois_releve_cloture(),
        'date_debut': c.date_debut.isoformat() if c.date_debut else '',
        'date_fin': c.date_fin.isoformat() if c.date_fin else '',
        'prochaine_facture': f'{prochaine[0]:04d}-{prochaine[1]:02d}' if prochaine else '',
        'moyenne_analysee': float(c.moyenne_analysee) if c.moyenne_analysee is not None else None,
        'coefficient_variation': float(c.coefficient_variation) if c.coefficient_variation is not None else None,
    }


@login_required
def contrats_facturation_periodique(request):
    """Page de suivi des branchements proposés / en facturation annuelle ou trimestrielle."""
    ouvrage_ids = _get_allowed_ouvrage_ids(request.user)
    contrats = ContratFacturationPeriodique.objects.filter(
        point_eau__ouvrage_id__in=ouvrage_ids,
    ).select_related('point_eau', 'point_eau__ouvrage', 'point_eau__parcelle__village').order_by(
        'statut', 'point_eau__ouvrage__nom_ouvrage', 'point_eau__idxls')
    statut = request.GET.get('statut', '')
    if statut in ('propose', 'actif', 'termine'):
        contrats = contrats.filter(statut=statut)
    lignes = [_libelle_contrat(c) for c in contrats[:2000]]
    return render(request, 'billing/contrats_facturation_periodique.html', {
        'title': 'Facturation annuelle, semestrielle ou trimestrielle',
        'lignes': lignes,
        'statut_filtre': statut,
        'peut_gerer': _peut_gerer(request.user),
    })


def _parse_decimal(valeur, defaut=None):
    try:
        return Decimal(str(valeur).replace(',', '.'))
    except (InvalidOperation, ValueError, TypeError):
        return defaut


@login_required
@require_http_methods(['POST'])
def api_contrats_facturation_periodique(request):
    """Actions groupées. Corps JSON : {action, ...}.

    - proposer : {point_eau_ids, periodicite, prevision: {pe_id: m³/mois}, mesures: {pe_id: {moyenne, cv}}}
    - activer : {contrat_ids, date_debut?}  (date_debut = début du régime, par défaut aujourd'hui)
    - terminer : {contrat_ids}  (retour à la facturation mensuelle)
    - supprimer : {contrat_ids}  (propositions seulement)
    - modifier_periodicite : {contrat_ids, periodicite}  (propositions seulement)
    - modifier_prevision : {contrat_ids, prevision: {contrat_id: m³/mois}}
    """
    if not _peut_gerer(request.user):
        return JsonResponse({'success': False, 'error': 'Accès réservé aux Directeurs'}, status=403)
    try:
        data = json.loads(request.body or '{}')
    except ValueError:
        return JsonResponse({'success': False, 'error': 'JSON invalide'}, status=400)

    action = data.get('action')
    ouvrage_ids = _get_allowed_ouvrage_ids(request.user)
    aujourd_hui = date.today()

    if action == 'proposer':
        periodicite = data.get('periodicite')
        if periodicite not in ContratFacturationPeriodique.NB_MOIS:
            return JsonResponse({'success': False, 'error': 'Périodicité invalide'}, status=400)
        ids = [i for i in (data.get('point_eau_ids') or []) if i]
        points = {str(p.id): p for p in PointEau.objects.filter(id__in=ids, ouvrage_id__in=ouvrage_ids)}
        prevision = data.get('prevision') or {}
        mesures = data.get('mesures') or {}
        crees, ignores = 0, 0
        for pe_id in ids:
            pe = points.get(str(pe_id))
            if pe is None or ContratFacturationPeriodique.objects.filter(
                point_eau=pe, statut__in=('propose', 'actif'),
            ).exists():
                ignores += 1
                continue
            m = mesures.get(str(pe_id)) or {}
            ContratFacturationPeriodique.objects.create(
                point_eau=pe, periodicite=periodicite, statut='propose',
                volume_prevu_mensuel=_parse_decimal(prevision.get(str(pe_id)), Decimal('0')) or Decimal('0'),
                moyenne_analysee=_parse_decimal(m.get('moyenne')),
                coefficient_variation=_parse_decimal(m.get('cv')),
                created_by=request.user,
            )
            crees += 1
        return JsonResponse({'success': True, 'crees': crees, 'ignores': ignores})

    ids = [i for i in (data.get('contrat_ids') or []) if i]
    contrats = ContratFacturationPeriodique.objects.filter(id__in=ids, point_eau__ouvrage_id__in=ouvrage_ids)

    if action == 'activer':
        debut = aujourd_hui
        if data.get('date_debut'):
            try:
                debut = date.fromisoformat(str(data['date_debut']))
            except ValueError:
                return JsonResponse({'success': False, 'error': 'Date de début invalide (AAAA-MM-JJ)'}, status=400)
        n = 0
        for c in contrats.filter(statut='propose'):
            c.statut = 'actif'
            c.date_debut = debut
            c.date_fin = None
            c.save()
            n += 1
        return JsonResponse({'success': True, 'modifies': n})

    if action == 'terminer':
        n = 0
        for c in contrats.filter(statut__in=('propose', 'actif')):
            c.statut = 'termine'
            c.date_fin = aujourd_hui
            c.save()
            n += 1
        return JsonResponse({'success': True, 'modifies': n})

    if action == 'supprimer':
        n, _ = contrats.filter(statut='propose').delete()
        return JsonResponse({'success': True, 'modifies': n})

    if action == 'modifier_periodicite':
        # Le souhait de l'usager (annuel, semestriel, trimestriel) se règle tant que la proposition n'est pas activée ;
        # un contrat actif doit d'abord être terminé (le calendrier des relevés de clôture en dépend).
        periodicite = data.get('periodicite')
        if periodicite not in ContratFacturationPeriodique.NB_MOIS:
            return JsonResponse({'success': False, 'error': 'Périodicité invalide'}, status=400)
        n = contrats.filter(statut='propose').update(periodicite=periodicite)
        return JsonResponse({'success': True, 'modifies': n})

    if action == 'modifier_prevision':
        n = 0
        prevision = data.get('prevision') or {}
        for c in contrats.exclude(statut='termine'):
            valeur = _parse_decimal(prevision.get(str(c.id)))
            if valeur is not None and valeur >= 0:
                c.volume_prevu_mensuel = valeur
                c.save()
                n += 1
        return JsonResponse({'success': True, 'modifies': n})

    return JsonResponse({'success': False, 'error': 'Action inconnue'}, status=400)
