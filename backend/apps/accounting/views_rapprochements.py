"""Pages de rapprochement : caisse/banque (soldes reels) et pointage des tiers (Match).

Circuit d'ecriture identique a l'export : preparer (controles Hydria, renvoie le
chemin Access) -> agent DIAMEX local (ecrit dans Access) -> finaliser (recopie
dans Hydria). Toutes les API renvoient du JSON.
"""
import json
from decimal import Decimal, InvalidOperation

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .services import rapprochements as svc

ESPACES = (' ', chr(0xA0), chr(0x202F))


def _voir_sensibles(user):
    from apps.employees.acces_paie import has_acces_salaires
    return has_acces_salaires(user)


def _payload(request):
    try:
        data = json.loads(request.body or '{}')
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _base_ou_erreur(request, data):
    base, _ = svc.base_choisie(request.user, data.get('base'))
    if base is None:
        return None, JsonResponse({'success': False, 'error': 'Fichier Access introuvable ou non autorisé.'}, status=403)
    return base, None


# ------------------------------------------------------------------ caisse / banque

@login_required
def rapprochement_caisse(request):
    base, bases = svc.base_choisie(request.user, request.GET.get('base'))
    if base is None and len(bases) == 1:
        base = bases[0]
    journaux, mois_dispo, journal, mois, donnees = [], [], '', None, None
    fermes, voir_fermes = set(), request.GET.get('fermes') == '1'
    if base is not None:
        tous = svc.journaux_du_fichier(base.base_diamex)
        # journal ferme = dernier solde reel enregistre a 0 : cache sauf sur demande
        fermes = svc.journaux_fermes(base.base_diamex) & set(tous)
        journaux = tous if voir_fermes else [j for j in tous if j not in fermes]
        journal = (request.GET.get('journal') or '').strip()
        if journal not in journaux:
            journal = journaux[0] if journaux else ''
    etats, choix_mois, choix_journaux = {}, [], []
    if journaux:
        etats = svc.etats_rapprochement(base.base_diamex, journaux)
        tous_mois = sorted({m for suivi in etats.values() for m in suivi}, reverse=True)
        mois = svc.premier_du_mois(request.GET.get('mois'))
        if mois not in tous_mois:
            # par defaut : le dernier mois du journal choisi qui a des operations
            mois_dispo = svc.mois_du_journal(base.base_diamex, journal) if journal else []
            mois = mois_dispo[0] if mois_dispo else (tous_mois[0] if tous_mois else None)
        for m in tous_mois:
            r = svc.resume_mois(etats, m)
            choix_mois.append({'mois': m, **r, 'probleme': r['ecart'] + r['sans_reel']})
        for j in journaux:
            e = etats.get(j, {}).get(mois)
            choix_journaux.append({'code': j, 'etat': e['etat'] if e else '', 'ecart': e['ecart'] if e else None})
    if journal and mois:
        donnees = svc.donnees_caisse(base.base_diamex, journal, mois, _voir_sensibles(request.user))
    editions = {o['id']: o['edition'] for j in (donnees or {}).get('jours', []) for o in j['operations']}
    return render(request, 'accounting/rapprochement_caisse.html', {
        'bases': bases, 'base': base, 'journaux': journaux, 'journal': journal,
        'fermes': fermes, 'voir_fermes': voir_fermes,
        'choix_mois': choix_mois, 'choix_journaux': choix_journaux,
        'etat_precedent': etats.get(journal, {}).get(donnees['precedent']) if donnees else None,
        'etat_mois': etats.get(journal, {}).get(mois) if donnees else None,
        'mois': mois, 'mois_dispo': mois_dispo, 'd': donnees, 'editions': editions,
    })


def _montant(valeur):
    texte = str(valeur if valeur is not None else '')
    for espace in ESPACES:
        texte = texte.replace(espace, '')
    try:
        montant = Decimal(texte.replace(',', '.'))
    except (InvalidOperation, ValueError):
        return None
    return montant.quantize(Decimal('0.01')) if montant.is_finite() else None


def _controle_solde(request, data):
    base, err = _base_ou_erreur(request, data)
    if err:
        return None, err
    journal = str(data.get('journal') or '').strip()
    mois = svc.premier_du_mois(data.get('mois'))
    montant = _montant(data.get('montant'))
    if journal not in svc.journaux_du_fichier(base.base_diamex):
        return None, JsonResponse({'success': False, 'error': f'Journal {journal or "?"} inconnu dans ce fichier.'}, status=400)
    if mois is None:
        return None, JsonResponse({'success': False, 'error': 'Mois invalide.'}, status=400)
    if montant is None:
        return None, JsonResponse({'success': False, 'error': 'Solde réel invalide (nombre attendu).'}, status=400)
    description = str(data.get('description') or '').strip()[:250]
    return {'base': base, 'journal': journal, 'mois': mois, 'montant': montant, 'description': description}, None


@login_required
@require_POST
def api_solde_reel_preparer(request):
    c, err = _controle_solde(request, _payload(request))
    if err:
        return err
    return JsonResponse({'success': True, 'access_path': c['base'].chemin_complet, 'agent': {
        'journal': c['journal'], 'mois': c['mois'].strftime('%Y-%m'), 'montant': str(c['montant']),
        'description': c['description'] or None,
    }})


@login_required
@require_POST
def api_solde_reel_finaliser(request):
    from apps.accounting.models import SoldesReels

    data = _payload(request)
    c, err = _controle_solde(request, data)
    if err:
        return err
    base, employe = c['base'], getattr(request.user, 'employe', None)
    with transaction.atomic():
        existant = svc.solde_reel(base.base_diamex, c['journal'], c['mois'])
        solde = existant or SoldesReels(fichier_source=base.base_diamex, journal=c['journal'], date_m=c['mois'],
                                        rec=0, date_rec=svc.fin_du_mois(c['mois']))
        solde.ccy = c['montant']
        if c['description'] or existant is None:
            solde.description = c['description'] or None
        solde.date_input = timezone.now()
        solde.chemin_base = base.chemin_base_diamex
        if employe is not None:
            solde.imported_by = employe
        solde.save()
    return JsonResponse({'success': True, 'id': solde.id, 'created': existant is None,
                         'message': f"Solde réel {c['journal']} {c['mois']:%m/%Y} enregistré."})


# ------------------------------------------------------------------ comptes de tiers

@login_required
def pointage_tiers_access(request):
    base, bases = svc.base_choisie(request.user, request.GET.get('base'))
    if base is None and len(bases) == 1:
        base = bases[0]
    tiers, cle, donnees = [], None, None
    if base is not None:
        tiers = svc.tiers_du_fichier(base.base_diamex)
        demande = request.GET.get('pers')
        if demande is not None:
            cle = svc.norm_pers(demande)
            if cle not in {t['cle'] for t in tiers}:
                cle = None
    if cle is not None:
        donnees = svc.donnees_tiers(base.base_diamex, cle, _voir_sensibles(request.user))
    editions = {}
    if donnees:
        for l in donnees['non_pointees'] + [l for g in donnees['pointes'] for l in g['lignes']]:
            editions[l['id']] = l['edition']
    # tiers entierement pointes caches, sauf celui affiche (il vient d'etre solde)
    choix = [t for t in tiers if t['non_pointees'] or t['cle'] == cle]
    return render(request, 'accounting/pointage_tiers_access.html', {
        'bases': bases, 'base': base, 'tiers': choix, 'nb_tiers_soldes': len(tiers) - len(choix),
        'cle': cle, 'editions': editions,
        'tiers_courant': next((t for t in tiers if t['cle'] == cle), None), 'd': donnees,
    })


def _lignes_match(base, match):
    from apps.accounting.models import BaseDiameX
    return list(BaseDiameX.objects.filter(svc.Q_TIERS, fichier_source=base.base_diamex, match=match))


def _match(data):
    try:
        return int(data.get('match'))
    except (TypeError, ValueError):
        return None


@login_required
@require_POST
def api_pointage_tiers_preparer(request):
    data = _payload(request)
    base, err = _base_ou_erreur(request, data)
    if err:
        return err
    if data.get('action') == 'depointer':
        match = _match(data)
        if match is None:
            return JsonResponse({'success': False, 'error': 'Numéro de pointage invalide.'}, status=400)
        if not _lignes_match(base, match):
            return JsonResponse({'success': False, 'error': f'Pointage {match} introuvable dans ce fichier.'}, status=404)
        return JsonResponse({'success': True, 'access_path': base.chemin_complet, 'agent': {'match': match}})
    try:
        lignes, match = svc.verifier_pointage(base.base_diamex, data.get('ids') or [])
    except ValueError as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=400)
    return JsonResponse({'success': True, 'access_path': base.chemin_complet, 'agent': {
        'ids': [int(l.id_access) for l in lignes], 'match': match}})


@login_required
@require_POST
def api_pointage_tiers_finaliser(request):
    from apps.accounting.models import BaseDiameX

    data = _payload(request)
    base, err = _base_ou_erreur(request, data)
    if err:
        return err
    if data.get('action') == 'depointer':
        match = _match(data)
        if match is None:
            return JsonResponse({'success': False, 'error': 'Numéro de pointage invalide.'}, status=400)
        n = BaseDiameX.objects.filter(svc.Q_TIERS, fichier_source=base.base_diamex, match=match).update(match=None)
        return JsonResponse({'success': True, 'updated': n, 'message': f'Pointage {match} annulé ({n} ligne(s)).'})
    with transaction.atomic():
        try:
            lignes, match = svc.verifier_pointage(base.base_diamex, data.get('ids') or [])
        except ValueError as exc:
            return JsonResponse({'success': False, 'error': 'Écrit dans Access mais pas dans Hydria : ' + str(exc)},
                                status=400)
        n = BaseDiameX.objects.filter(id__in=[l.id for l in lignes], match__isnull=True).update(match=match)
    return JsonResponse({'success': True, 'updated': n, 'match': match,
                         'message': f'{n} ligne(s) pointée(s), Match = {match}.'})


# ------------------------------------------------------------------ modification d'une ligne

@login_required
@require_POST
def api_ligne_preparer(request):
    data = _payload(request)
    base, err = _base_ou_erreur(request, data)
    if err:
        return err
    try:
        ligne, _, access = svc.preparer_modification(base.base_diamex, data.get('id'), data.get('champs') or {},
                                                     _voir_sensibles(request.user))
    except ValueError as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=400)
    return JsonResponse({'success': True, 'access_path': base.chemin_complet,
                         'agent': {'id_access': ligne.id_access, 'updates': access}})


@login_required
@require_POST
def api_ligne_finaliser(request):
    data = _payload(request)
    base, err = _base_ou_erreur(request, data)
    if err:
        return err
    with transaction.atomic():
        try:
            ligne, changements, _ = svc.preparer_modification(
                base.base_diamex, data.get('id'), data.get('champs') or {}, _voir_sensibles(request.user))
        except ValueError as exc:
            return JsonResponse({'success': False, 'error': 'Écrit dans Access mais pas dans Hydria : ' + str(exc)},
                                status=400)
        svc.appliquer_modification(ligne, changements)
    return JsonResponse({'success': True, 'message': f'Ligne {ligne.id_access} modifiée.'})
