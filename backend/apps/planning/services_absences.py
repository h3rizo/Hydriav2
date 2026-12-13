"""Écriture des absences (congé, repos, férié, récupération, repos médical) dans la table métier
`activites_conge` (refonte du planning, phase 7a, module Absences).

Une ligne par employé et par jour, [00 h, 24 h) heure de Madagascar (D4), comme l'ancien planning.
Les chevauchements sont arbitrés par la table `occupation` (D1) :
- un jour déjà occupé (absence ou travail) est laissé tel quel (comportement de l'ancien code) ;
- exception : un jour férié remplace un repos, un congé ou une permission (D11, D15) ; l'absence
  remplacée est annulée, sans récupération.
"""
from dataclasses import dataclass, field
from datetime import date as date_cls, datetime, timedelta

import pytz
from django.db import IntegrityError, transaction
from django.db.backends.postgresql.psycopg_any import DateTimeTZRange

from apps.planning.models_activites import ActiviteEmploye, Conge
from apps.planning.models_occupation import Occupation

TZ = pytz.timezone('Indian/Antananarivo')
TABLE = 'activites_conge'

# Recherche de la fiche de poste / du type d'activité par type d'absence (libellés existants).
LIBELLES = {
    'conge': 'Cong',
    'permission': 'Permission',
    'repos': 'Repos',
    'ferie': 'Jour f',
    'recuperation': 'Récupération',
    'repos_medical': None,
    'autre': None,
}
REMPLACABLES_PAR_FERIE = ('repos', 'conge', 'permission')


@dataclass
class Resultat:
    crees: list = field(default_factory=list)          # Conge créés
    deja_occupes: list = field(default_factory=list)   # dates laissées telles quelles
    remplacees: list = field(default_factory=list)     # Conge annulés au profit d'un férié

    @property
    def nb_crees(self):
        return len(self.crees)


def bornes_jour(jour):
    debut = TZ.localize(datetime.combine(jour, datetime.min.time()))
    fin = TZ.localize(datetime.combine(jour + timedelta(days=1), datetime.min.time()))
    return debut, fin


def cibles(type_absence):
    """(fiche_poste, type_activite) de l'ancien planning pour ce type d'absence."""
    libelle = LIBELLES.get(type_absence)
    if not libelle:
        return None, None
    from apps.employees.views_gardiens import _resolve_planning_targets_for_activity
    activite, fiche, type_act = _resolve_planning_targets_for_activity(libelle)
    if not type_act and activite is not None and activite.type_activite_id:
        type_act = activite.type_activite
    return fiche, type_act


def _occupations_du_jour(employe, debut, fin):
    return list(Occupation.objects.filter(employe=employe, periode__overlap=DateTimeTZRange(debut, fin)))


def _remplacer_par_ferie(employe, occupations, jour):
    """Annule les repos/congés du jour si toutes les occupations en sont. Renvoie la liste ou None."""
    if not occupations or any(o.source_table != TABLE for o in occupations):
        return None
    absences = list(Conge.objects.filter(id__in=[o.source_id for o in occupations]))
    if len(absences) != len(occupations) or any(a.type_absence not in REMPLACABLES_PAR_FERIE for a in absences):
        return None
    note = 'Remplacé par le jour férié du %s, sans récupération (D11/D15).' % jour.strftime('%d/%m/%Y')
    for a in absences:
        if a.employe_id == employe.id:
            a.statut = 'annule'
            a.remarque = (a.remarque + '\n' if a.remarque else '') + note
            a.save(update_fields=['statut', 'remarque', 'updated_at'])
        else:
            ActiviteEmploye.objects.filter(activite_table=TABLE, activite_id=a.id, employe=employe).update(
                is_present=False, notes=note)
    return absences


def inscrire_absences(employe, date_debut, date_fin, type_absence, *, est_validee=True, remarque=None,
                      demande_conge=None, recuperation=None, fiche_poste=None, type_activite=None,
                      jours=None):
    """Inscrit une absence par jour de [date_debut, date_fin] (dates incluses).

    `jours` : prédicat facultatif sur la date (ex. jours ouvrés seulement).
    `fiche_poste` / `type_activite` : imposés, sinon déduits du type d'absence.
    """
    if type_absence not in LIBELLES:
        raise ValueError("Type d'absence inconnu : %s" % type_absence)
    if isinstance(date_debut, datetime):
        date_debut = date_debut.date()
    if isinstance(date_fin, datetime):
        date_fin = date_fin.date()
    if fiche_poste is None and type_activite is None:
        fiche_poste, type_activite = cibles(type_absence)

    feries = {}
    if type_absence == 'ferie':
        from apps.employees.models_conges import JourFerie
        feries = {j.date: j for j in JourFerie.objects.filter(actif=True, date__gte=date_debut, date__lte=date_fin)}

    res = Resultat()
    jour = date_debut
    while jour <= date_fin:
        if jours is None or jours(jour):
            debut, fin = bornes_jour(jour)
            with transaction.atomic():
                occupations = _occupations_du_jour(employe, debut, fin)
                if occupations and type_absence == 'ferie':
                    remplacees = _remplacer_par_ferie(employe, occupations, jour)
                    if remplacees is not None:
                        res.remplacees.extend(remplacees)
                        occupations = []
                if occupations:
                    res.deja_occupes.append(jour)
                else:
                    try:
                        with transaction.atomic():
                            res.crees.append(Conge.objects.create(
                                date_debut=debut, date_fin=fin, employe=employe, type_absence=type_absence,
                                est_validee=est_validee, remarque=remarque, demande_conge=demande_conge,
                                recuperation=recuperation, jour_ferie=feries.get(jour),
                                fiche_poste=fiche_poste, type_activite=type_activite))
                    except IntegrityError:
                        # Écriture concurrente : le contrôle d'occupation (23P01) a refusé le jour.
                        res.deja_occupes.append(jour)
        jour += timedelta(days=1)
    return res


def absences(employe, date_debut, date_fin, types=None, demande_conge=None):
    """Absences dont l'employé est titulaire sur [date_debut, date_fin] (dates incluses)."""
    debut, _ = bornes_jour(date_debut)
    _, fin = bornes_jour(date_fin)
    qs = Conge.objects.filter(employe=employe, date_debut__lt=fin, date_fin__gt=debut)
    if types:
        qs = qs.filter(type_absence__in=types)
    if demande_conge is not None:
        qs = qs.filter(demande_conge=demande_conge)
    return qs


def retirer_absences(employe, date_debut, date_fin, types=None, demande_conge=None):
    """Retire l'employé des absences de la période : supprime celles dont il est titulaire, le
    retire comme participant des autres (ex. un férié partagé de l'historique). Renvoie le nombre."""
    with transaction.atomic():
        n = absences(employe, date_debut, date_fin, types, demande_conge).delete()[1].get(Conge._meta.label, 0)
        debut, _ = bornes_jour(date_debut)
        _, fin = bornes_jour(date_fin)
        partagees = Conge.objects.filter(date_debut__lt=fin, date_fin__gt=debut).exclude(employe=employe)
        if types:
            partagees = partagees.filter(type_absence__in=types)
        if demande_conge is not None:
            partagees = partagees.filter(demande_conge=demande_conge)
        n += ActiviteEmploye.objects.filter(
            activite_table=TABLE, role='participant', employe=employe,
            activite_id__in=partagees.values('id')).delete()[0]
    return n


def type_absence_demande(type_demande):
    """Type d'absence d'une DemandeConge (conge, conge_demi, permission, repos, repos_medical...)."""
    return {
        'conge': 'conge', 'conge_demi': 'conge', 'permission': 'permission', 'repos': 'repos',
        'repos_medical': 'repos_medical', 'jour_ferie': 'ferie', 'recuperation': 'recuperation',
    }.get(type_demande, 'conge')


def type_absence_depuis_libelle(libelle):
    """Type d'absence à partir des libellés du calendrier matriciel (« Congé », « Repos »...)."""
    t = (libelle or '').lower()
    if t.startswith('cong'):
        return 'conge'
    if t.startswith('permission'):
        return 'permission'
    if t.startswith('repos m'):
        return 'repos_medical'
    if t.startswith('repos'):
        return 'repos'
    if t.startswith('r') and 'cup' in t:
        return 'recuperation'
    if t.startswith('jour f'):
        return 'ferie'
    return 'autre'
