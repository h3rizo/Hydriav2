"""Gestion des codes DIAME et de leur rattachement en cascade aux comptes (Cat).

Un code DIAME (ConfigDiame) regroupe plusieurs comptes ; supprimer un code
détache ses comptes (SET_NULL) sans les supprimer.
"""
import json

from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from apps.employees.permissions import has_admin_compta_access
from apps.organization.models import Compte, ConfigDiame

CHAMPS = ('code_diame', 'libelle_diame', 'plan_synthese', 'type_diame',
          'codes_generate', 'code_siege', 'rubrique_edf')


def _autorise(user):
    return user.is_superuser or has_admin_compta_access(user)


def _comptes_visibles(user):
    qs = Compte.objects.select_related('organisation')
    if user.is_superuser:
        return qs
    org_id = getattr(getattr(getattr(user, 'employe', None), 'base', None), 'organisation_id', None)
    return qs.filter(organisation_id=org_id) if org_id else qs.none()


def _refuser():
    return JsonResponse({'success': False, 'error': "Accès refusé"}, status=403)


def _corps(request):
    try:
        return json.loads(request.body or '{}')
    except ValueError:
        return {}


def _compte_json(c):
    return {'id': str(c.id), 'compte': c.compte or '', 'nom': c.nom_compte,
            'organisation': c.organisation.nom_organisation,
            'config_diame_id': str(c.config_diame_id) if c.config_diame_id else None}


def _code_json(code, comptes):
    d = {'id': str(code.id)}
    d.update({k: getattr(code, k) for k in CHAMPS})
    d['mode_prevision'] = code.mode_prevision
    d['comptes'] = [_compte_json(c) for c in comptes]
    return d


@login_required
def config_diame_page(request):
    if not _autorise(request.user):
        return render(request, 'accounting/config_diame.html', {'refuse': True}, status=403)
    return render(request, 'accounting/config_diame.html', {'refuse': False})


@login_required
@require_GET
def api_config_diame_list(request):
    if not _autorise(request.user):
        return _refuser()
    comptes = list(_comptes_visibles(request.user).order_by('compte', 'nom_compte'))
    par_code = {}
    for c in comptes:
        par_code.setdefault(c.config_diame_id, []).append(c)
    codes = [_code_json(code, par_code.get(code.id, [])) for code in ConfigDiame.objects.all()]
    return JsonResponse({
        'success': True, 'codes': codes,
        'sans_code': [_compte_json(c) for c in par_code.get(None, [])],
        'tous_comptes': [_compte_json(c) for c in comptes],
    })


def _valeurs(data):
    v = {k: str(data.get(k, '') or '').strip() for k in CHAMPS}
    modes = dict(ConfigDiame.MODE_PREVISION_CHOICES)
    v['mode_prevision'] = data.get('mode_prevision') if data.get('mode_prevision') in modes else 'manuel'
    return v


@login_required
@require_POST
def api_config_diame_save(request, code_id=None):
    if not _autorise(request.user):
        return _refuser()
    v = _valeurs(_corps(request))
    if not v['code_diame']:
        return JsonResponse({'success': False, 'error': "Le code DIAME est obligatoire"}, status=400)
    try:
        with transaction.atomic():
            if code_id:
                code = ConfigDiame.objects.get(pk=code_id)
                for k, val in v.items():
                    setattr(code, k, val)
                code.save()
            else:
                code = ConfigDiame.objects.create(**v)
    except ConfigDiame.DoesNotExist:
        return JsonResponse({'success': False, 'error': "Code introuvable"}, status=404)
    except IntegrityError:
        return JsonResponse({'success': False, 'error': "Ce code DIAME existe déjà"}, status=400)
    comptes = _comptes_visibles(request.user).filter(config_diame=code)
    return JsonResponse({'success': True, 'code': _code_json(code, comptes)})


@login_required
@require_POST
def api_config_diame_delete(request, code_id):
    if not _autorise(request.user):
        return _refuser()
    try:
        code = ConfigDiame.objects.get(pk=code_id)
    except ConfigDiame.DoesNotExist:
        return JsonResponse({'success': False, 'error': "Code introuvable"}, status=404)
    nb = code.comptes.count()
    code.delete()
    return JsonResponse({'success': True, 'comptes_detaches': nb})


@login_required
@require_POST
def api_config_diame_comptes(request, code_id):
    """Rattache (ajouter) ou détache (retirer) des comptes d'un code DIAME."""
    if not _autorise(request.user):
        return _refuser()
    try:
        code = ConfigDiame.objects.get(pk=code_id)
    except ConfigDiame.DoesNotExist:
        return JsonResponse({'success': False, 'error': "Code introuvable"}, status=404)
    data = _corps(request)
    visibles = _comptes_visibles(request.user)
    with transaction.atomic():
        ajoutes = visibles.filter(id__in=data.get('ajouter') or []).update(config_diame=code)
        retires = visibles.filter(id__in=data.get('retirer') or [], config_diame=code).update(config_diame=None)
    return JsonResponse({'success': True, 'ajoutes': ajoutes, 'retires': retires})
