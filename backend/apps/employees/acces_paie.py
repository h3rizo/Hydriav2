"""Acces aux salaires : postes de la paie (has_paie_home_access) et responsable operationnel.

La protection est posee sur les routes (fin de urls.py) : toute nouvelle route d'un module
de MODULES_PAIE est fermee d'office. Volontairement laisses ouverts : frais medicaux et de
scolarite, contrats (montant masque : retirer_salaire_contrat, api_contrats), simulateur de salaire.
Comptabilite : apps/accounting/views._can_view_sensitive_diamex_lines s'appuie sur has_acces_salaires.
"""
import json
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseForbidden, JsonResponse

from .permissions import _normalize_poste_name, get_user_poste_name, has_paie_home_access

MESSAGE = 'Acces reserve aux postes ayant acces aux salaires (direction, RAF, chef secteur, assistant(e) admin, responsable operationnel).'

POSTES_SALAIRES_EN_PLUS = {_normalize_poste_name('Responsable opérationnel')}


def has_acces_salaires(user):
    """Paie (has_paie_home_access, superutilisateurs compris) + responsable operationnel."""
    if has_paie_home_access(user):
        return True
    if not getattr(user, 'is_authenticated', False):
        return False
    return _normalize_poste_name(get_user_poste_name(user) or '') in POSTES_SALAIRES_EN_PLUS


def retirer_salaire_contrat(form, user):
    """Sans acces aux salaires : champ salaire_brut_base retire du formulaire de contrat (valeur conservee)."""
    if not has_acces_salaires(user):
        form.fields.pop('salaire_brut_base', None)
    return form


MODULES_PAIE = {
    'views_config_salaire', 'views_grille_salaire', 'views_fiches_impression', 'views_export_ens',
    'views_irsa', 'views_irsa_impression', 'views_iri', 'views_iri_facture',
    'views_cnaps_fmfp', 'views_cnaps_fmfp_export',
    'views_mutuelle', 'views_mutuelle_export', 'views_mutuelle_facture',
    'views_verification_paiements', 'views_verification_paiements_print', 'views_verification_croisee',
    'views_grilles_salariales', 'views_grilles_salariales_cartographie', 'views_revalorisation',
    'views_contrats_travail', 'views_gardiens',
}

# Simulateur du menu principal : calcul pur, aucune donnee d'employe.
VUES_LIBRES = {'api_simuler_salaire_depuis_net'}

# Vues de paie logees dans views.py
VUES_PAIE = {
    'fiche_paie', 'fiches_paie_mensuelles', 'fiches_paie_impression',
    'fiche_indemnite_herizo', 'fiche_indemnite_herizo_depuis_grille',
    'api_salaires_mensuels', 'api_salaires', 'api_grilles_salaire', 'api_grille_salaire_detail',
    'api_grilles_employe_mois', 'api_creer_salaire_depuis_grille', 'api_remettre_salaire_a_traiter',
    'api_calculer_grille_preview',
}

# Pages de comptabilite dediees aux salaires (apps/accounting/urls.py)
VUES_COMPTA_SALAIRES = {
    'analyse_categorie_salaires', 'recoupement_salaires', 'reconstitution_diamex_salaires',
    'api_rechercher_correspondances', 'api_appliquer_correspondances', 'api_reconstitution_batch',
    'transactions_temporaires_salaires_list', 'api_budget_salary_employees',
}

# Vues generiques : fermees seulement pour les grilles et les salaires
VUES_GENERIQUES = {'api_create', 'api_update', 'api_delete'}
VUES_EXCEL = {'import_excel_view', 'export_excel_data', 'download_excel_template'}
TYPES_PAIE = {'grille', 'salaire', 'grilles_salaire', 'salaires'}


def _types_demandes(request):
    types = {request.POST.get('type')}
    if request.content_type == 'application/json':
        try:
            types.add(json.loads(request.body or '{}').get('type'))
        except (ValueError, AttributeError):
            pass
    return types


def _concerne_toujours(request, kwargs):
    return True


def _concerne_type(request, kwargs):
    return any(t in TYPES_PAIE for t in _types_demandes(request) if isinstance(t, str))


def _concerne_modele(request, kwargs):
    return kwargs.get('model_name') in TYPES_PAIE


def _refus(request):
    api = '/api/' in request.path or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if not getattr(request.user, 'is_authenticated', False):
        if api:
            return JsonResponse({'success': False, 'error': 'Authentification requise'}, status=401)
        return redirect_to_login(request.get_full_path())
    if api or request.method not in ('GET', 'HEAD'):
        return JsonResponse({'success': False, 'error': MESSAGE, 'message': MESSAGE}, status=403)
    return HttpResponseForbidden(
        '<meta charset="utf-8"><h1>Accès interdit</h1>'
        '<p>Cette page est réservée aux postes ayant accès aux salaires.</p><p><a href="/">Retour à l\'accueil</a></p>'
    )


def paie_required(view_func, concerne=_concerne_toujours):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if concerne(request, kwargs) and not has_acces_salaires(request.user):
            return _refus(request)
        return view_func(request, *args, **kwargs)
    wrapper.acces_paie = True
    return wrapper


def proteger_routes_compta(urlpatterns):
    for route in urlpatterns:
        vue = getattr(route, 'callback', None)
        if getattr(vue, '__name__', '') in VUES_COMPTA_SALAIRES:
            route.callback = paie_required(vue)
    return urlpatterns


def proteger_routes_paie(urlpatterns):
    for route in urlpatterns:
        vue = getattr(route, 'callback', None)
        module = getattr(vue, '__module__', '').rsplit('.', 1)[-1]
        nom = getattr(vue, '__name__', '')
        if (module in MODULES_PAIE and nom not in VUES_LIBRES) or (module == 'views' and nom in VUES_PAIE):
            route.callback = paie_required(vue)
        elif module == 'views' and nom in VUES_GENERIQUES:
            route.callback = paie_required(vue, _concerne_type)
        elif module == 'views_import' and nom in VUES_EXCEL:
            route.callback = paie_required(vue, _concerne_modele)
    return urlpatterns
