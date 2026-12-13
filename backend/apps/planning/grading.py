"""
Logique de calcul du grading des ouvrages.
Base sur les interventions de reparation / rehabilitation planifiees.
"""

from datetime import datetime

import pytz
from django.db.models import Q

from apps.planning.repair_classification import get_planning_repair_classification


STATUTS_OUVERTS = {
    "reparations": ["signalee", "planifiee", "en_cours"],
    "autres": ["planifie", "en_cours"],
}


def _indicateurs_par_ouvrage(ouvrage_ids):
    """{ouvrage_id: (has_repair, has_rehab, has_panne)}.

    Règles D13 (lot 7, validées le 2026-12-13) :
    - activités prises en compte = statut ouvert (ou vide) et début il y a moins de
      FENETRE_ACTIVE_JOURS jours ou à venir ; les plus anciennes sont abandonnées ;
    - réparation : réparation active (services_fonctionnalite) ou activité de la famille
      réparation / panne ; réhabilitation : activité active de la table réhabilitation ou de la
      famille réhabilitation ;
    - panne : point d'eau en panne en cours (historique des coupures) ou mot-clé « panne »."""
    from apps.organization.services_fonctionnalite import (
        debut_fenetre_active, get_ouvrages_reparation_active_ids, get_points_en_panne,
    )
    from .services_lecture import TABLES_TRAVAIL, champ, requete

    resultat = {oid: [False, False, False] for oid in ouvrage_ids}
    if not ouvrage_ids:
        return resultat
    borne = debut_fenetre_active()
    for table in sorted(TABLES_TRAVAIL):
        ouverts = STATUTS_OUVERTS["reparations" if table == "reparations" else "autres"]
        activites = (
            requete(table, ouvrage=list(ouvrage_ids), avec_relations=False)
            .filter(Q(statut__in=ouverts) | Q(statut__isnull=True) | Q(statut=""))
            .filter(**{f"{champ(table, 'date_debut')}__gte": borne})
            .select_related("fiche_poste", "fiche_poste__type_activites", "type_activite")
            .only("id", "ouvrage", "remarque", "fiche_poste__tache", "fiche_poste__type_activites__nomtype",
                  "type_activite__nomtype")
        )
        for activite in activites.iterator():
            ind = resultat.setdefault(activite.ouvrage_id, [False, False, False])
            if table == "activites_rehabilitation":
                ind[1] = True
            classification = get_planning_repair_classification(activite)
            family = classification.get("family")
            if not family:
                continue
            ind[2] = ind[2] or classification.get("is_panne", False)
            if family == "rehabilitation":
                ind[1] = True
            elif family in ("reparation", "panne"):
                ind[0] = True
    for oid in get_ouvrages_reparation_active_ids(list(ouvrage_ids)):
        resultat.setdefault(oid, [False, False, False])[0] = True
    for oid in get_points_en_panne(list(ouvrage_ids)):
        resultat.setdefault(oid, [False, False, False])[2] = True
    return resultat


def _grade(has_repair, has_rehab, has_panne):
    if has_rehab and has_panne:
        return "D_PANNE"
    if has_rehab:
        return "D"
    if has_repair and has_panne:
        return "B_PANNE"
    if has_repair:
        return "B"
    return "A"


def get_ouvrage_grading(ouvrage_id, date_reference=None):
    """
    Calcule le grading d'un ouvrage a une date donnee.
    """
    from django.utils import timezone

    tz_madagascar = pytz.timezone("Indian/Antananarivo")
    if date_reference is None:
        date_ref = timezone.now().astimezone(tz_madagascar)
    else:
        if isinstance(date_reference, str):
            date_naive = datetime.strptime(date_reference, "%Y-%m-%d")
            date_ref = tz_madagascar.localize(date_naive)
        else:
            date_ref = (
                date_reference.astimezone(tz_madagascar)
                if date_reference.tzinfo
                else tz_madagascar.localize(date_reference)
            )

    del date_ref

    has_repair, has_rehab, has_panne = _indicateurs_par_ouvrage([ouvrage_id])[ouvrage_id]

    if has_rehab and has_panne:
        return {
            "grade": "D_PANNE",
            "label": "Grading D (panne)",
            "color": "error",
            "badge_class": "badge-error",
            "description": "Rehabilitation prevue avec panne",
        }
    if has_rehab:
        return {
            "grade": "D",
            "label": "Grading D",
            "color": "error",
            "badge_class": "badge-error",
            "description": "Rehabilitation prevue",
        }
    if has_repair and has_panne:
        return {
            "grade": "B_PANNE",
            "label": "Grading B (panne)",
            "color": "warning",
            "badge_class": "badge-warning",
            "description": "Reparation prevue avec panne",
        }
    if has_repair:
        return {
            "grade": "B",
            "label": "Grading B",
            "color": "warning",
            "badge_class": "badge-warning",
            "description": "Reparation prevue",
        }

    return {
        "grade": "A",
        "label": "Grading A",
        "color": "success",
        "badge_class": "badge-success",
        "description": "Aucune intervention prevue",
    }


def get_gradings_statistics(ouvrage_ids, date_reference=None):
    """
    Calcule les statistiques de grading pour une liste d'ouvrages.
    """
    stats = {
        "A": 0,
        "B": 0,
        "B_PANNE": 0,
        "D": 0,
        "D_PANNE": 0,
        "total": len(ouvrage_ids),
    }

    for indicateurs in _indicateurs_par_ouvrage(list(ouvrage_ids)).values():
        grade = _grade(*indicateurs)
        stats[grade] = stats.get(grade, 0) + 1

    return stats
