"""Relevés des compteurs de tête pour l'application Android (consultation en lecture seule).

Reprend l'analyse de la page web « Relevés des compteurs de tête » (volume du compteur de tête comparé au
volume consommé par les points d'eau en aval, écart classé par gravité) à partir des valeurs enregistrées avec
chaque relevé : pas de recalcul aval, la réponse reste rapide même avec beaucoup de compteurs.
"""
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from apps.billing.models import CompteurTete, ReleveCompteurTete
from apps.core.views_mobile_auth import mobile_auth_required

from .views_compteurs_releves import (
    _allowed_compteurs_queryset,
    _classify_volume_gap,
    _decimal_or_zero,
    _gap_explanation_required,
    _get_initial_releve_ids,
)

RELEVES_PAR_COMPTEUR = 6
COMPTEURS_MAX = 150
SEUIL_VARIATION_VOLUME = 30.0  # % d'écart du volume de tête à la moyenne précédente qui mérite d'être signalé
SEUIL_HAUSSE_ECART = 10.0  # points de % d'écart au-dessus de l'habitude

GRAVITES = {
    'good': 'Cohérent',
    'acceptable': 'Acceptable',
    'investigate': 'À investiguer',
    'critical': 'Anormal',
}
ORDRE_GRAVITE = {'critical': 0, 'investigate': 1, 'acceptable': 2, 'good': 3}


def _ligne_releve(releve):
    """Une ligne de relevé à partir des valeurs enregistrées (volume de tête, volume aval, écart)."""
    volume_tete = _decimal_or_zero(releve.volume_tete)
    ecart = _decimal_or_zero(releve.ecart_volume)
    severity, ecart, volume_tete, pourcentage = _classify_volume_gap(ecart, volume_tete)
    explication = (releve.explication_ecart or '').strip()
    return {
        'id': str(releve.id),
        'date': releve.date_releve.strftime('%Y-%m-%d'),
        'date_affichee': releve.date_releve.strftime('%d/%m/%Y'),
        'ancien_index': float(_decimal_or_zero(releve.ancien_index)),
        'nouvel_index': float(_decimal_or_zero(releve.nouvel_index)),
        'volume_tete': float(volume_tete),
        'volume_aval': float(_decimal_or_zero(releve.volume_aval)),
        'ecart': float(ecart),
        'ecart_pourcentage': round(float(pourcentage), 1),
        'gravite': severity,
        'gravite_libelle': GRAVITES[severity],
        'nb_points_aval': int(releve.nb_points_eau_aval or 0),
        'explication': explication,
        'explication_requise': bool(_gap_explanation_required(ecart, volume_tete=volume_tete) and not explication),
    }


def _pourcentage(valeur, reference):
    return None if not reference else round((valeur - reference) / reference * 100, 1)


def analyser_releves_tete(lignes):
    """Comparaison et analyse du dernier relevé (``lignes`` : plus récent d'abord).

    Compare le dernier relevé au précédent et à la moyenne des relevés précédents, et formule des constats
    en langage simple pour l'agent."""
    if not lignes:
        return {'constats': [], 'variation_precedent': None, 'variation_moyenne': None, 'moyenne_volume_tete': None}
    dernier, avant = lignes[0], lignes[1:]
    constats = []

    ecart_pct = dernier['ecart_pourcentage']
    gravite = dernier['gravite']
    if gravite == 'critical':
        constats.append(('critical', f"Écart de {ecart_pct:g} % entre le compteur de tête et la somme des abonnés : "
                                     "anormal, à investiguer (fuite, compteur défaillant ou branchement non relevé)."))
    elif gravite == 'investigate':
        constats.append(('investigate', f"Écart de {ecart_pct:g} % entre le compteur de tête et la somme des abonnés : à investiguer."))
    elif gravite == 'acceptable':
        constats.append(('acceptable', f"Écart de {ecart_pct:g} % entre le compteur de tête et la somme des abonnés : acceptable."))
    else:
        constats.append(('good', "Le volume du compteur de tête correspond à celui consommé par les abonnés."))
    if dernier['explication_requise']:
        constats.append(('investigate', "Aucune explication n'est saisie pour cet écart."))

    variation_precedent = variation_moyenne = moyenne = None
    if avant:
        variation_precedent = _pourcentage(dernier['volume_tete'], avant[0]['volume_tete'])
        moyenne = round(sum(ligne['volume_tete'] for ligne in avant) / len(avant), 2)
        variation_moyenne = _pourcentage(dernier['volume_tete'], moyenne)
        if variation_moyenne is not None and variation_moyenne <= -SEUIL_VARIATION_VOLUME:
            constats.append(('investigate', f"Le volume de tête baisse de {abs(variation_moyenne):g} % par rapport à la moyenne "
                                            "des relevés précédents : vérifier le compteur de tête."))
        elif variation_moyenne is not None and variation_moyenne >= SEUIL_VARIATION_VOLUME:
            constats.append(('investigate', f"Le volume de tête augmente de {variation_moyenne:g} % par rapport à la moyenne "
                                            "des relevés précédents : fuite ou consommation inhabituelle possible."))
        habitude = sum(ligne['ecart_pourcentage'] for ligne in avant) / len(avant)
        if ecart_pct - habitude >= SEUIL_HAUSSE_ECART:
            constats.append(('investigate', f"L'écart augmente nettement : {ecart_pct:g} % contre {habitude:.0f} % en moyenne d'habitude."))
    else:
        constats.append(('good', "Premier relevé analysé : pas encore de comparaison avec un relevé précédent."))
    return {
        'constats': [{'gravite': g, 'texte': t} for g, t in constats],
        'variation_precedent': variation_precedent,
        'variation_moyenne': variation_moyenne,
        'moyenne_volume_tete': moyenne,
    }


@mobile_auth_required
@require_GET
def api_compteurs_tete_mobile(request):
    """Compteurs de tête accessibles à l'utilisateur, avec leurs derniers relevés, la comparaison et l'analyse.

    Paramètre facultatif ``ouvrage_id`` : limite à un ouvrage (recommandé, la liste complète peut être longue)."""
    compteurs = _allowed_compteurs_queryset(request.user)
    ouvrage_id = (request.GET.get('ouvrage_id') or '').strip()
    if ouvrage_id:
        compteurs = compteurs.filter(ouvrage_id=ouvrage_id)
    compteurs = list(compteurs.order_by('ouvrage__nom_ouvrage', 'numerocompteur')[:COMPTEURS_MAX])

    releves = ReleveCompteurTete.objects.filter(compteur_tete__in=compteurs).order_by(
        'compteur_tete_id', '-date_releve', '-created_at')
    initiaux = set(_get_initial_releve_ids(releves) or [])  # relevés d'initialisation : sans analyse
    par_compteur = {}
    for releve in releves:
        if releve.id in initiaux:
            continue
        liste = par_compteur.setdefault(releve.compteur_tete_id, [])
        if len(liste) < RELEVES_PAR_COMPTEUR:
            liste.append(releve)

    statuts = dict(CompteurTete.STATUT_CHOICES)
    resultat = []
    for compteur in compteurs:
        lignes = [_ligne_releve(r) for r in par_compteur.get(compteur.id, [])]
        resultat.append({
            'id': str(compteur.id),
            'numero': compteur.numerocompteur,
            'ouvrage_id': str(compteur.ouvrage_id or ''),
            'ouvrage': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
            'statut': statuts.get(compteur.statut, compteur.statut or ''),
            'nb_points_aval': lignes[0]['nb_points_aval'] if lignes else 0,
            'dernier': lignes[0] if lignes else None,
            'releves': lignes,
            'analyse': analyser_releves_tete(lignes),
        })
    # Les compteurs les plus préoccupants d'abord, à l'intérieur de chaque ouvrage l'ordre alphabétique est conservé
    resultat.sort(key=lambda c: (ORDRE_GRAVITE.get((c['dernier'] or {}).get('gravite'), 4), c['ouvrage'], c['numero']))
    avec_releves = [c for c in resultat if c['dernier']]
    return JsonResponse({
        'success': True,
        'compteurs': resultat,
        'resume': {
            'compteurs': len(resultat),
            'sans_releve': len(resultat) - len(avec_releves),
            'anormaux': sum(1 for c in avec_releves if c['dernier']['gravite'] == 'critical'),
            'a_investiguer': sum(1 for c in avec_releves if c['dernier']['gravite'] == 'investigate'),
            'a_expliquer': sum(1 for c in avec_releves if c['dernier']['explication_requise']),
        },
        'tronque': len(resultat) >= COMPTEURS_MAX,
    })
