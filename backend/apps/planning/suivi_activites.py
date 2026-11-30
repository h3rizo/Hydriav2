"""Définition unique des activités « non terminées » suivies (réparation, entretien, installation...).

Partagée par l'import du CR mensuel et la page Incohérences, alignée sur le widget (statuts actifs,
fiches de réparation). Le champ `estvalide` n'est PAS un critère : une activité validée par un
responsable mais jamais terminée reste « non terminée ».
"""
from django.db.models import Q

from apps.planning.reparation_composants import normaliser_nom_composant as norm

# « planifie » est ajouté aux statuts actifs du widget (en_cours, reporte) : planifié à une date
# passée est une incohérence au même titre qu'un « en cours » échu.
STATUTS_NON_TERMINES = ('en_cours', 'reporte', 'planifie')
MOTS_TYPES = ('reparation', 'rehabilitation', 'maconnerie', 'entretien', 'cloture', 'protection',
              'pmh', 'installation')


def filtre_non_terminees(inclure_planifie=True):
    """Sans statut, en cours, reporté (+ planifié si demandé)."""
    statuts = STATUTS_NON_TERMINES if inclure_planifie else ('en_cours', 'reporte')
    return Q(statut__isnull=True) | Q(statut='') | Q(statut__in=statuts)


def fiches_reparation_ids():
    from apps.core.views_ouvrage_interventions import _get_quick_repair_fiches_queryset
    return set(_get_quick_repair_fiches_queryset().values_list('id', flat=True))


def est_activite_widget(planning, fiches_ids):
    """Périmètre strict du widget : fiches de réparation, réparation / réhabilitation / installation."""
    from apps.core.views_ouvrage_interventions import _planning_family
    return planning.fiche_poste_id in fiches_ids or bool(_planning_family(planning))


def est_activite_suivie(planning, fiches_ids):
    """Périmètre de la page Incohérences : widget + entretien, clôture, maçonnerie, PMH...
    (select_related fiche_poste__type_activites, type_activite)."""
    from apps.core.views_ouvrage_interventions import _planning_type_text
    if est_activite_widget(planning, fiches_ids):
        return True
    texte = _planning_type_text(planning) or norm(getattr(planning.type_activite, 'nomtype', ''))
    return any(m in texte for m in MOTS_TYPES)
