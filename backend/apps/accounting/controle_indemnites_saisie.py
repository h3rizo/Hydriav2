"""
Contrôle d'une saisie comptable au compte 621102 (indemnités RBF) avant validation.

Deux règles, déjà appliquées à la liste des écritures (`indemnites_points` / `pointage_ecritures`) :

* plafond de 40 000 Ar d'indemnités par point d'eau et par an ;
* le point d'eau doit avoir assez de paiements forfaitaires pointés (10 000 Ar d'indemnité au plus par unité de
  forfait pointée).

Le cumul tient compte de ce qui est déjà dans DiameX (`BaseDiameX`) ET des saisies du workflow déjà validées, pas
encore importées, pour qu'on ne puisse pas contourner le plafond en saisissant deux fois le même jour.

Ces contrôles ne sont pas des erreurs de format : un Directeur ou un Responsable opérationnel peut valider malgré eux
(voir `apps.employees.permissions.can_override_saisie_controls`).
"""
from decimal import Decimal

from .indemnites_points import build_counters, counter_key
from .pointage_ecritures import COMPTE_INDEMNITES, _forfait_summary, classer_recoupement


def _ar(value):
    return f"{Decimal(value):,.0f}".replace(",", " ") + " Ar"


def _resolve_point(description, compte_code, sole_point_cache):
    """(ouvrage_id, id point, IDXLS) lus dans le libellé ; ouvrage_id vide si le libellé ne désigne pas un ouvrage."""
    from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
    from apps.core.views_ouvrage_interventions import _indemnity_point_id

    extraction = extraire_ouvrage_et_mois_generique(description or "", compte_code)
    if not extraction or isinstance(extraction, list):
        return "", "", ""
    ouvrage = extraction.get("ouvrage_obj")
    if not ouvrage:
        return "", "", ""
    point_id, idxls = _indemnity_point_id(extraction, ouvrage, sole_point_cache)
    return str(ouvrage.id), point_id, idxls


def controler_indemnite_saisie(description, date_m, montant_out, compte_code=COMPTE_INDEMNITES, include_zero=False):
    """
    Renvoie {"derogeables": [messages], "warnings": [messages]}.

    `derogeables` : la saisie n'est pas valide en l'état mais un directeur peut la valider ;
    `warnings`    : contrôle impossible (ouvrage / point d'eau non reconnu dans le libellé).
    `include_zero` permet au précontrôle d'obtenir les chiffres avec un montant nul ;
    la validation normale continue d'ignorer les montants nuls.
    """
    from apps.accounting.models import SaisieComptable
    from apps.core.views_ouvrage_interventions import (
        PLAFOND_INDEMNITE_PAR_POINT_EAU_PUBLIC, _rbf_indemnity_lines_by_ouvrage,
    )

    result = {"derogeables": [], "warnings": [], "details": {}}
    montant_out = Decimal(montant_out or 0)
    if (montant_out <= 0 and not include_zero) or not date_m:
        return result

    sole_point_cache = {}
    ouvrage_id, point_id, idxls = _resolve_point(description, compte_code, sole_point_cache)
    if not ouvrage_id:
        result["warnings"].append(
            "Indemnité : ouvrage non reconnu dans la description, plafond annuel et forfaitaire non contrôlés.")
        return result
    if not point_id and not idxls:
        result["warnings"].append(
            "Indemnité : point d'eau non identifié dans la description (IDXLS manquant), "
            "plafond annuel et forfaitaire non contrôlés.")
        return result

    year = date_m.year
    key = counter_key(ouvrage_id, point_id, idxls)

    counters, _ = build_counters(_rbf_indemnity_lines_by_ouvrage())
    already_in_diamex = counters.get((key, year), {}).get("total", Decimal("0.00"))

    already_entered = Decimal("0.00")
    for saisie in SaisieComptable.objects.filter(
        compte_code=compte_code, statut="valide", date_m__year=year, montant_out__gt=0,
    ).only("description", "montant_out"):
        other = _resolve_point(saisie.description, compte_code, sole_point_cache)
        if counter_key(other[0], other[1], other[2]) == key:
            already_entered += Decimal(saisie.montant_out)

    paid_before = already_in_diamex + already_entered
    total = paid_before + montant_out

    if total > PLAFOND_INDEMNITE_PAR_POINT_EAU_PUBLIC:
        result["derogeables"].append(
            f"Plafond annuel dépassé : {_ar(paid_before)} déjà payés en {year} sur ce point d'eau + {_ar(montant_out)} "
            f"= {_ar(total)}, pour un plafond de {_ar(PLAFOND_INDEMNITE_PAR_POINT_EAU_PUBLIC)} par point d'eau et par an."
        )

    if point_id:
        forfait = _forfait_summary([point_id], [year])[(point_id, year)]
        status, allowed = classer_recoupement(
            total, forfait["units"], True, unites_non_pointees=forfait["unpointed_units"])
        if status == "sans_forfait":
            extra = (f" ({forfait['unpointed_units']} unité(s) facturée(s) mais pas encore pointée(s))"
                     if forfait["unpointed_units"] else "")
            result["derogeables"].append(
                f"Aucun paiement forfaitaire pointé en {year} pour ce point d'eau{extra} : "
                f"les indemnités cumulées ({_ar(total)}) ne sont pas couvertes.")
        elif status == "depasse":
            result["derogeables"].append(
                f"Paiements forfaitaires insuffisants : {forfait['units']} unité(s) pointée(s) en {year} autorisent "
                f"{_ar(allowed)} d'indemnités, cumul après cette saisie {_ar(total)}.")
    else:
        result["warnings"].append(
            f"Indemnité : point d'eau IDXLS {idxls} non retrouvé, contrôle des paiements forfaitaires impossible.")

    # Chiffres partagés avec le précontrôle affiché pendant la saisie. Ils
    # permettent de réutiliser le cumul exact de la validation sans dupliquer
    # les règles de rattachement des libellés.
    result["details"] = {
        "ouvrage_id": ouvrage_id,
        "point_id": point_id,
        "idxls": idxls,
        "year": year,
        "montant_saisi": montant_out,
        "indemnites_deja_enregistrees": paid_before,
        "total_apres_saisie": total,
    }
    return result


def apercu_indemnite_point(point, date_m, montant_out, nom_abonne='', type_indemnite='RBF'):
    """Précontrôle d'une indemnité pour un point d'eau déjà sélectionné.

    Le cumul des indemnités est celui de la validation 621102. La couverture
    des paiements utilise en revanche exactement la règle du widget RBF :
    paiements effectifs (`numeroDiameX` renseigné) et 10 000 Ar par période.
    Cette fonction est informative : elle ne modifie pas les controls bloquants
    de la validation existante.
    """
    from apps.core import widget_rbf
    from apps.core.views_ouvrage_interventions import PLAFOND_INDEMNITE_PAR_POINT_EAU_PUBLIC
    from .saisie_indemnites import composer_libelle_indemnite

    montant_out = Decimal(montant_out or 0)
    if montant_out < 0:
        raise ValueError('Le montant de l’indemnité ne peut pas être négatif.')
    if not date_m:
        raise ValueError('La date de mouvement est obligatoire.')

    nom_abonne = str(nom_abonne or point.nomabonne or point.code_point_eau or '').strip()
    type_indemnite = str(type_indemnite or 'RBF').strip().upper()
    description = composer_libelle_indemnite(
        nom_abonne, type_indemnite, point, point.ouvrage)
    controle = controler_indemnite_saisie(
        description, date_m, montant_out, include_zero=True)
    details = controle.get('details') or {}
    year = details.get('year', date_m.year)
    pid = str(point.id)

    base_details = {
        'year': year,
        'point_id': pid,
        'idxls': str(point.idxls or ''),
        'montant_saisi': montant_out,
        'plafond_annuel': PLAFOND_INDEMNITE_PAR_POINT_EAU_PUBLIC,
    }
    if not details:
        message = (
            "Contrôle des paiements forfaitaires impossible : le libellé de l'indemnité "
            "n'a pas pu être rattaché au point d'eau sélectionné."
        )
        return {
            'status': 'indisponible', 'tone': 'warning', 'correspond': None,
            'message': message, 'messages': [message], 'details': base_details,
        }

    periodes = widget_rbf.effective_payment_counts({pid}, year).get(pid, 0)
    capacite = widget_rbf.INDEMNITE_PAR_PAIEMENT_EFFECTIF * periodes
    deja = details['indemnites_deja_enregistrees']
    total = details['total_apres_saisie']
    cap = PLAFOND_INDEMNITE_PAR_POINT_EAU_PUBLIC
    over_cap, unpaid = widget_rbf.classify({pid: total}, {pid: periodes}, cap)
    is_over_cap = bool(over_cap)
    is_unpaid = bool(unpaid)

    messages = []
    if periodes == 0 and (is_unpaid or montant_out <= 0):
        if total > 0:
            messages.append(
                f"Aucun paiement forfaitaire effectif en {year} pour ce point d'eau : "
                f"l'indemnité cumulée ({_ar(total)}) n'est pas couverte."
            )
        else:
            messages.append(f"Aucun paiement forfaitaire effectif en {year} pour ce point d'eau.")
    elif is_unpaid:
        messages.append(
            f"Paiements forfaitaires insuffisants : {periodes} période(s) effective(s) en {year} "
            f"autorisent {_ar(capacite)} d'indemnités, pour un cumul après cette saisie de {_ar(total)}."
        )
    else:
        messages.append(
            f"Correspondance avec les paiements forfaitaires effectifs : {periodes} période(s) en {year} "
            f"ouvrant droit à {_ar(capacite)} d'indemnités."
        )
    if is_over_cap:
        messages.append(
            f"Plafond annuel dépassé : {_ar(deja)} déjà enregistrés + {_ar(montant_out)} = {_ar(total)}, "
            f"pour un plafond de {_ar(cap)} par point d'eau et par an."
        )

    if montant_out <= 0:
        if is_over_cap:
            status, tone = 'plafond', 'error'
        elif periodes == 0:
            status, tone = 'sans_paiement', 'warning'
        elif is_unpaid:
            status, tone = 'insuffisant', 'warning'
        else:
            status, tone = 'a_verifier', 'info'
        correspond = None
        messages.append('Renseigner le montant de l’indemnité pour vérifier sa couverture.')
    else:
        correspond = not is_unpaid
        if is_over_cap:
            status, tone = 'plafond', 'error'
        elif is_unpaid and periodes == 0:
            status, tone = 'sans_paiement', 'warning'
        elif is_unpaid:
            status, tone = 'insuffisant', 'warning'
        else:
            status, tone = 'ok', 'success'

    base_details.update({
        'periodes_effectives': periodes,
        'capacite_indemnite': capacite,
        'indemnites_deja_enregistrees': deja,
        'total_apres_saisie': total,
    })
    return {
        'status': status,
        'tone': tone,
        'correspond': correspond,
        'message': ' '.join(messages),
        'messages': messages,
        'details': base_details,
    }
