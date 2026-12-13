"""Activités (tables métier) vues depuis les inspections (refonte du planning, lot 4).

Les API d'inspection reçoivent encore un « planning_id » : c'est l'identifiant de l'activité
(même UUID que l'ancienne ligne plannings). Plus aucune lecture ni écriture de `Planning`.
"""
from apps.planning.models import ActivitePoste
from apps.planning.services_activites import table_pour_fiche
from apps.planning.services_lecture import liens_activite
from apps.planning.services_missions import (
    MissionError, creer_activite, jour, objet_metier, statut_commun, valeur,
)

__all__ = [
    'MissionError', 'activite_inspection', 'creer_depuis_activite', 'employe_de', 'jour', 'liens_activite',
    'nom_employe', 'parse_jour', 'statut_de',
]


def activite_inspection(activite_id):
    """Objet métier d'une activité (photos non chargées), ou None (identifiant inconnu ou invalide)."""
    try:
        return objet_metier(activite_id)
    except (ValueError, TypeError):
        return None
    except Exception as exc:  # identifiant mal formé refusé par la base (UUID)
        if exc.__class__.__name__ == 'ValidationError':
            return None
        raise


def parse_jour(valeur_):
    """'AAAA-MM-JJ' (éventuellement suivi d'une heure) -> date, ou None."""
    from datetime import datetime
    try:
        return datetime.strptime(str(valeur_ or '').strip()[:10], '%Y-%m-%d').date()
    except ValueError:
        return None


def employe_de(obj):
    return valeur(obj, 'employe')


def nom_employe(employe, defaut='Non assigné'):
    """Surnom, puis nom (jamais le prénom)."""
    if employe is None:
        return defaut
    return employe.surnom or employe.nom or defaut


def statut_de(obj, defaut='planifie'):
    return statut_commun(obj) or defaut


def creer_depuis_activite(activite, *, jour_, employe=None, ouvrage_id=None, remarque='', statut='en_cours'):
    """Crée l'activité métier d'une ancienne `Activite` (catalogue) : la fiche de poste liée à
    l'activité donne la table. Lève MissionError si aucune fiche n'est liée."""
    lien = (ActivitePoste.objects.filter(activite=activite, fiche_poste__isnull=False)
            .select_related('fiche_poste').order_by('fiche_poste__tache').first())
    if lien is None:
        raise MissionError(
            f"L'activité « {activite} » n'est liée à aucune fiche de poste : impossible de la planifier.")
    fiche = lien.fiche_poste
    table = table_pour_fiche(fiche)
    return creer_activite(
        table, jour_=jour_, fiche=fiche, employe=employe, ouvrage_id=ouvrage_id, statut=statut,
        remarque=remarque, type_activite_id=activite.type_activite_id or getattr(fiche, 'type_activites_id', None),
    )
