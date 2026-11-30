"""Relevés des compteurs de tête pour l'application Android (consultation en lecture seule).

Reprend l'analyse de la page web « Relevés des compteurs de tête » (volume du compteur de tête comparé au
volume consommé par les points d'eau en aval, écart classé par gravité) à partir des valeurs enregistrées avec
chaque relevé : pas de recalcul aval, la réponse reste rapide même avec beaucoup de compteurs.
"""
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from apps.billing import seuils_compteurs as sc
from apps.billing import services_seuils_compteurs as svc_seuils
from apps.billing.models import CompteurTete, ReleveCompteurTete
from apps.core.views_mobile_auth import mobile_auth_required

from .views_compteurs_releves import (
    CATEGORIE_LABELS,
    CLASSEMENT_LABELS,
    NIVEAU_LABELS,
    _allowed_compteurs_queryset,
    _classify_volume_gap,
    _decimal_or_zero,
    _en_litres,
    _gap_explanation_required,
    _get_initial_releve_ids,
    _seuil_modele_du_compteur,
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
ORDRE_CLASSEMENT = {sc.RUPTURE_TETE: 0, sc.RUPTURE_AVAL: 1, sc.NON_EVALUABLE: 2, sc.NORME: 3}


def _periodes_du_compteur(releves):
    """Périodes entre relevés consécutifs (``releves`` du plus ancien au plus récent), indexées par relevé."""
    periodes = {}
    for precedent, courant in zip(releves, releves[1:]):
        periodes[courant.id] = sc.Periode(
            date_fin=courant.date_releve,
            jours=max((courant.date_releve - precedent.date_releve).days, 1),
            volume_tete=float(courant.volume_tete or 0),
            volume_aval=float(courant.volume_aval or 0),
            a_verifier=courant.a_verifier,
            nb_points=courant.nb_points_eau_aval,
        )
    return periodes


def _jugement_compteur(compteur, periodes, parametres):
    """Catégorie du compteur jugée sur tout son historique, et seuil servant à classer ses périodes.

    Seuil validé si la page web en a un ; sinon la proposition automatique, marquée « provisoire »."""
    proposition = sc.proposer_seuil(list(periodes.values()), statut_compteur=compteur.statut, seuils=parametres)
    modele = _seuil_modele_du_compteur(compteur)
    if modele is not None and modele.mode == 'valide':
        return modele.categorie, svc_seuils.seuil_pour_classement(modele), True, proposition
    seuil = None
    if proposition.categorie in sc.CATEGORIES_AVEC_SEUIL and proposition.ecart_reference is not None:
        seuil = sc.Seuil(proposition.categorie, proposition.ecart_reference, proposition.tolerance, valide=True)
    return proposition.categorie, seuil, False, proposition


def _ligne_releve(releve, periode=None, seuil=None, parametres=None):
    """Une ligne de relevé à partir des valeurs enregistrées (volume de tête, volume aval, écart)."""
    volume_tete = _decimal_or_zero(releve.volume_tete)
    ecart = _decimal_or_zero(releve.ecart_volume)
    severity, ecart, volume_tete, pourcentage = _classify_volume_gap(ecart, volume_tete)
    explication = (releve.explication_ecart or '').strip()
    nb_points = int(releve.nb_points_eau_aval or 0)
    jours = periode.jours if periode else None
    niveau, sens, exces_l_jour, exces_l_point_jour = sc.NON_EVALUABLE, '', None, None
    # Analyse de la rupture (nouveau workflow) : dans la norme du compteur, rupture en tête / en aval, non évaluable
    classement = sc.classer_periode(periode, seuil) if periode is not None else sc.NON_EVALUABLE
    if periode is not None and seuil is not None:
        conclusion = sc.conclure_periode(periode, seuil, nb_points, parametres)
        niveau, sens = conclusion.niveau, conclusion.sens
        exces_l_jour = _en_litres(conclusion.exces_m3_jour)
        exces_l_point_jour = _en_litres(conclusion.exces_m3_point_jour)
    ecart_l_jour = _en_litres(sc.m3_par_jour(float(ecart), jours)) if jours else None
    ecart_l_point_jour = _en_litres(sc.m3_par_point_jour(float(ecart), jours, nb_points)) if jours else None
    return {
        'jours': jours,
        'ecart_l_jour': ecart_l_jour,
        'ecart_l_point_jour': ecart_l_point_jour,
        'classement': classement,
        'classement_libelle': CLASSEMENT_LABELS.get(classement, ''),
        'niveau': niveau,
        'niveau_libelle': NIVEAU_LABELS.get(niveau, ''),
        'niveau_sens': {'tete': 'excès en tête', 'aval': 'excès en aval'}.get(sens, '')
        if niveau in (sc.ACCEPTABLE, sc.INVESTIGUER, sc.ANORMAL) else '',
        'exces_l_jour': exces_l_jour,
        'exces_l_point_jour': exces_l_point_jour,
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
        'cause': releve.cause_ecart or '',
        'explication_requise': bool(sc.explication_requise(classement) and not releve.cause_ecart and not explication),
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
    classement = dernier['classement']
    exces = dernier.get('exces_l_point_jour')
    au_dela = f" ({exces:+.1f} L/PT/j au-delà de la norme)" if exces is not None else ""
    if classement == sc.RUPTURE_TETE:
        constats.append(('critical', f"Rupture : le compteur de tête dépasse la somme des abonnés{au_dela}. Perte possible : "
                                     "fuite, compteur défaillant ou branchement non relevé."))
    elif classement == sc.RUPTURE_AVAL:
        constats.append(('investigate', f"Rupture : les abonnés ont consommé plus que le compteur de tête{au_dela}. "
                                        "Vérifier les relevés des abonnés et le compteur de tête."))
    elif classement == sc.NORME:
        constats.append(('good', f"Pas de rupture : l'écart ({ecart_pct:g} %) reste dans la norme du compteur."))
    else:
        constats.append(('acceptable', "Rupture non évaluable : le compteur n'a pas encore de seuil valide "
                                       "(ou la période est invalide)."))
    if dernier['explication_requise']:
        constats.append(('investigate', "Rupture sans cause renseignée : choisir la cause depuis le site web."))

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
    compteurs = list(compteurs.select_related('ouvrage', 'seuil').order_by('ouvrage__nom_ouvrage', 'numerocompteur')[:COMPTEURS_MAX])

    releves = ReleveCompteurTete.objects.filter(compteur_tete__in=compteurs).order_by(
        'compteur_tete_id', '-date_releve', '-created_at')
    initiaux = set(_get_initial_releve_ids(releves) or [])  # relevés d'initialisation : sans analyse
    par_compteur = {}
    for releve in releves:
        par_compteur.setdefault(releve.compteur_tete_id, []).append(releve)   # plus récent d'abord

    parametres = svc_seuils.parametres_m3_jour()
    statuts = dict(CompteurTete.STATUT_CHOICES)
    resultat = []
    for compteur in compteurs:
        historique = par_compteur.get(compteur.id, [])
        periodes = _periodes_du_compteur(list(reversed(historique)))
        categorie, seuil, valide, proposition = _jugement_compteur(compteur, periodes, parametres)
        affiches = [r for r in historique if r.id not in initiaux][:RELEVES_PAR_COMPTEUR]
        lignes = [_ligne_releve(r, periodes.get(r.id), seuil, parametres) for r in affiches]
        resultat.append({
            'id': str(compteur.id),
            'numero': compteur.numerocompteur,
            'ouvrage_id': str(compteur.ouvrage_id or ''),
            'ouvrage': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
            'categorie': categorie,
            'categorie_libelle': CATEGORIE_LABELS.get(categorie, categorie),
            'categorie_description': sc.CATEGORIES_DESCRIPTIONS.get(categorie, ''),
            'categorie_validee': valide,
            'ecart_reference': None if seuil is None else seuil.ecart_reference,
            'tolerance': None if seuil is None else seuil.tolerance,
            'nb_periodes_valides': proposition.nb_periodes_valides,
            'statut': statuts.get(compteur.statut, compteur.statut or ''),
            'nb_points_aval': lignes[0]['nb_points_aval'] if lignes else 0,
            'dernier': lignes[0] if lignes else None,
            'releves': lignes,
            'analyse': analyser_releves_tete(lignes),
        })
    # Les compteurs les plus préoccupants d'abord, à l'intérieur de chaque ouvrage l'ordre alphabétique est conservé
    resultat.sort(key=lambda c: (ORDRE_CLASSEMENT.get((c['dernier'] or {}).get('classement'), 4), c['ouvrage'], c['numero']))
    avec_releves = [c for c in resultat if c['dernier']]
    return JsonResponse({
        'success': True,
        'compteurs': resultat,
        'resume': {
            'compteurs': len(resultat),
            'sans_releve': len(resultat) - len(avec_releves),
            'anormaux': sum(1 for c in avec_releves if c['dernier']['gravite'] == 'critical'),
            'a_investiguer': sum(1 for c in avec_releves if c['dernier']['gravite'] == 'investigate'),
            'ruptures_tete': sum(1 for c in avec_releves if c['dernier']['classement'] == sc.RUPTURE_TETE),
            'ruptures_aval': sum(1 for c in avec_releves if c['dernier']['classement'] == sc.RUPTURE_AVAL),
            'non_evaluables': sum(1 for c in avec_releves if c['dernier']['classement'] == sc.NON_EVALUABLE),
            'a_expliquer': sum(1 for c in avec_releves if c['dernier']['explication_requise']),
        },
        'tronque': len(resultat) >= COMPTEURS_MAX,
    })
