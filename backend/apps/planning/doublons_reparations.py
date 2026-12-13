"""
Compteur de doublons pour les réparations / réhabilitations / maçonnerie.

Pour une activité donnée, on compte les interventions DÉJÀ RÉALISÉES qui portent sur la même cible
(équipement ou point d'eau) avec la même activité, et on signale si la plus récente date de moins
de SEUIL_MOIS mois (par rapport à la date de l'activité affichée).

Règles (à ajuster ici uniquement) :
  - périmètre  : types d'activité dont le nom contient un des TYPES_MOTS_CLES ;
  - réalisée   : validée ou statut terminé (et pas annulé) — statut normalisé du registre ;
  - même cible : cible_equipement / cible_point_eau, sinon l'unique cible des lignes de matériel ;
  - même activité : même fiche de poste ; si les deux interventions précisent des composants,
    elles doivent en partager au moins un ;
  - une intervention n'est jamais son propre doublon, et seules celles datées au plus tard de
    l'activité affichée comptent (« déjà réalisées »).

Refonte du planning (lot 3) : les interventions sont lues dans le registre des activités et dans
leurs tables métier (réparations, entretiens, réhabilitations...). Les identifiants reçus sont
ceux des activités (registre commun).
"""
import logging

import pytz
from dateutil.relativedelta import relativedelta
from django.db.models import Q
from django.utils import timezone

from apps.planning.models import PlanningDetail, TypeActivite
from apps.planning.models_activites import ActiviteRegistre
from apps.planning.repair_classification import normalize_repair_text
from apps.planning.services_lecture import MODELES, champ
from apps.planning.services_missions import a_cible

logger = logging.getLogger(__name__)
TZ_MADAGASCAR = pytz.timezone('Indian/Antananarivo')
SEUIL_MOIS = 3
TYPES_MOTS_CLES = ('reparation', 'rehabilitation', 'maconnerie')


def type_eligible(type_name):
    """Vrai pour « Réparation », « Réhabilitation », « Réparation maçonnerie »… (pas « Préparation »)."""
    text = normalize_repair_text(type_name)
    if not text or 'preparation' in text:
        return False
    return any(keyword in text for keyword in TYPES_MOTS_CLES)


def eligible_type_ids():
    return [t.id for t in TypeActivite.objects.all() if type_eligible(t.nomtype)]


def local_date(value):
    if value is None:
        return None
    if timezone.is_aware(value):
        value = value.astimezone(TZ_MADAGASCAR)
    return value.date()


def resolve_target(planning, details=None):
    """('eq'|'pe', id) ou None.

    planning : objet à attributs cible_equipement_id / cible_point_eau_id (_Intervention) ;
    details : [(equipement_constitutif_id, point_eau_id)] des lignes de matériel (à défaut : lues
    dans PlanningDetail par l'identifiant d'activité)."""
    if planning.cible_equipement_id:
        return 'eq', planning.cible_equipement_id
    if planning.cible_point_eau_id:
        return 'pe', planning.cible_point_eau_id
    if details is None:
        details = list(PlanningDetail.objects.filter(activite_id=planning.id)
                       .values_list('equipement_constitutif_id', 'point_eau_id'))
    equipements, points = set(), set()
    for equipement_id, point_eau_id in details:
        if equipement_id:
            equipements.add(equipement_id)
        if point_eau_id:
            points.add(point_eau_id)
    if len(equipements) == 1 and not points:
        return 'eq', next(iter(equipements))
    if len(points) == 1 and not equipements:
        return 'pe', next(iter(points))
    return None


def composant_ids(planning):
    if isinstance(planning, _Intervention):
        return set(planning.composants)
    return (
        {str(c.pk) for c in planning.composants_equipement.all()}
        | {str(c.pk) for c in planning.composants_point_eau.all()}
    )


def is_recent(dernier, reference, mois=SEUIL_MOIS):
    """La dernière intervention date de moins de `mois` mois avant `reference`."""
    return bool(dernier and reference and dernier > reference - relativedelta(months=mois))


def summarize(own_date, matches, own_composants=()):
    """
    matches : [(date, composants:set)] des interventions réalisées sur la même cible et activité,
    déjà exclues celles postérieures à own_date et l'intervention elle-même.
    """
    own = set(own_composants)
    kept = [d for d, comps in matches if not own or not comps or own & comps]
    dernier = max(kept) if kept else None
    return {
        'nb': len(kept),
        'dernier_date': dernier.isoformat() if dernier else None,
        'dernier_display': dernier.strftime('%d/%m/%Y') if dernier else '',
        'recent': is_recent(dernier, own_date),
        'seuil_mois': SEUIL_MOIS,
    }


class _Intervention:
    """Intervention lue dans sa table métier (sans photos) : les colonnes utiles au compteur."""

    def __init__(self, ident, fiche_poste_id, debut, cible_equipement_id, cible_point_eau_id):
        self.id = ident
        self.fiche_poste_id = fiche_poste_id
        self.debut = debut
        self.cible_equipement_id = cible_equipement_id
        self.cible_point_eau_id = cible_point_eau_id
        self.composants = set()
        self.details = []


def _charger(registre_qs, ids_details=None):
    """Interventions (premières missions seulement) des activités du registre, avec composants et détails.

    Les missions suivantes d'une réparation en plusieurs missions ne sont jamais comparées."""
    par_table = {}
    for ident, table in registre_qs.values_list('id', 'activite_table'):
        if a_cible(table):
            par_table.setdefault(table, []).append(ident)
    interventions = {}
    for table, ids in par_table.items():
        c = lambda nom: champ(table, nom)  # noqa: E731
        modele = MODELES[table]
        lignes = (modele.objects.filter(id__in=ids, **{f"{c('activite_parente')}__isnull": True})
                  .values_list('id', 'fiche_poste_id', c('date_debut'), f"{c('cible_equipement')}_id",
                               f"{c('cible_point_eau')}_id"))
        for ident, fiche_id, debut, eq_id, pe_id in lignes:
            interventions[ident] = _Intervention(ident, fiche_id, debut, eq_id, pe_id)
        retenus = [i for i in ids if i in interventions]
        for m2m in ('composants_equipement', 'composants_point_eau'):
            for ident, comp_id in (modele.objects.filter(id__in=retenus, **{f'{m2m}__isnull': False})
                                   .values_list('id', f'{m2m}__id')):
                interventions[ident].composants.add(str(comp_id))
    for activite_id, eq_id, pe_id in PlanningDetail.objects.filter(activite_id__in=list(interventions)).values_list(
            'activite_id', 'equipement_constitutif_id', 'point_eau_id'):
        interventions[activite_id].details.append((eq_id, pe_id))
    return interventions


def calculer_doublons(planning_ids):
    """
    {activite_id (str): {'nb', 'dernier_date', 'dernier_display', 'recent', 'seuil_mois'}}
    uniquement pour les activités du périmètre dont on connaît la cible.
    """
    ids = [i for i in dict.fromkeys(planning_ids) if i]
    type_ids = eligible_type_ids() if ids else []
    if not ids or not type_ids:
        return {}

    own = []
    # Une réparation en plusieurs missions n'est pas un doublon d'elle-même : seules les
    # premières missions sont comparées entre elles.
    registre = ActiviteRegistre.objects.filter(id__in=ids).filter(
        Q(fiche_poste__type_activites_id__in=type_ids)
        | Q(fiche_poste__isnull=True, type_activite_id__in=type_ids))
    for intervention in _charger(registre).values():
        target = resolve_target(intervention, intervention.details)
        own_date = local_date(intervention.debut)
        if intervention.fiche_poste_id and target and own_date:
            own.append((intervention, target, own_date))
    if not own:
        return {}

    fiche_ids = {p.fiche_poste_id for p, _, _ in own}
    equipements = {t[1] for _, t, _ in own if t[0] == 'eq'}
    points = {t[1] for _, t, _ in own if t[0] == 'pe'}
    # Réalisées (statut normalisé du registre) ; la cible est vérifiée après lecture des tables métier.
    candidates = (ActiviteRegistre.objects.filter(fiche_poste_id__in=fiche_ids)
                  .filter(Q(est_validee=True) | Q(statut='termine'))
                  .exclude(statut='annule'))
    avec_materiel = PlanningDetail.objects.filter(
        Q(equipement_constitutif_id__in=equipements) | Q(point_eau_id__in=points),
        activite__fiche_poste_id__in=fiche_ids,
    ).values('activite_id')
    cibles_q = Q(id__in=avec_materiel)
    for table, modele in MODELES.items():
        if not a_cible(table):
            continue
        cibles_q |= Q(id__in=modele.objects.filter(
            Q(**{f"{champ(table, 'cible_equipement')}_id__in": equipements})
            | Q(**{f"{champ(table, 'cible_point_eau')}_id__in": points})).values('id'))
    index = {}
    for intervention in _charger(candidates.filter(cibles_q)).values():
        target = resolve_target(intervention, intervention.details)
        date_ = local_date(intervention.debut)
        if target and date_:
            index.setdefault((intervention.fiche_poste_id, target), []).append(
                (intervention.id, date_, composant_ids(intervention)))

    result = {}
    for intervention, target, own_date in own:
        matches = [
            (date_, comps) for pid, date_, comps in index.get((intervention.fiche_poste_id, target), [])
            if pid != intervention.id and date_ <= own_date
        ]
        result[str(intervention.id)] = summarize(own_date, matches, composant_ids(intervention))
    return result


def calculer_doublons_securise(planning_ids):
    """Comme calculer_doublons, mais une panne du compteur ne doit jamais casser la page appelante."""
    try:
        return calculer_doublons(list(planning_ids))
    except Exception:  # noqa: BLE001 - fonctionnalité secondaire, on journalise et on continue
        logger.exception("Calcul du compteur de doublons impossible")
        return {}
