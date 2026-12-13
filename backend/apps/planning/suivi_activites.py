"""Définition unique des activités « non terminées » suivies (réparation, entretien, installation...).

Partagée par l'import du CR mensuel et la page Incohérences, alignée sur le widget (statuts actifs,
fiches de réparation). Le champ `estvalide` n'est PAS un critère : une activité validée par un
responsable mais jamais terminée reste « non terminée ».

Refonte du planning (lot 4) : les fonctions s'appliquent aux activités des tables métier (objet métier
ou ligne du registre, qui ont fiche_poste et type_activite). Le filtre de statut est exprimé au
vocabulaire commun ; pour la table reparations, passer table='reparations' (statuts propres).
"""
from django.db.models import Q

from apps.planning.reparation_composants import normaliser_nom_composant as norm

# « planifie » est ajouté aux statuts actifs du widget (en_cours, reporte) : planifié à une date
# passée est une incohérence au même titre qu'un « en cours » échu.
STATUTS_NON_TERMINES = ('en_cours', 'reporte', 'planifie')
MOTS_TYPES = ('reparation', 'rehabilitation', 'maconnerie', 'entretien', 'cloture', 'protection',
              'pmh', 'installation')


def filtre_non_terminees(inclure_planifie=True, table=None):
    """Sans statut, en cours, reporté (+ planifié si demandé).

    Valable pour le registre (statut commun) et les tables d'activités ; `table='reparations'` traduit
    les statuts (reportee, planifiee, signalee...)."""
    statuts = STATUTS_NON_TERMINES if inclure_planifie else ('en_cours', 'reporte')
    if table == 'reparations':
        from apps.planning.services_reparations import statuts_reparation
        statuts = statuts_reparation(statuts)
    return Q(statut__isnull=True) | Q(statut='') | Q(statut__in=statuts)


def fiches_reparation_ids():
    from apps.core.views_ouvrage_interventions import _get_quick_repair_fiches_queryset
    return set(_get_quick_repair_fiches_queryset().values_list('id', flat=True))


def est_activite_widget(activite, fiches_ids):
    """Périmètre strict du widget : fiches de réparation, réparation / réhabilitation / installation."""
    from apps.core.views_ouvrage_interventions import _planning_family
    return activite.fiche_poste_id in fiches_ids or bool(_planning_family(activite))


def est_activite_suivie(activite, fiches_ids):
    """Périmètre de la page Incohérences : widget + entretien, clôture, maçonnerie, PMH...
    (select_related fiche_poste__type_activites, type_activite)."""
    from apps.core.views_ouvrage_interventions import _planning_type_text
    if est_activite_widget(activite, fiches_ids):
        return True
    texte = _planning_type_text(activite) or norm(getattr(activite.type_activite, 'nomtype', ''))
    return any(m in texte for m in MOTS_TYPES)
