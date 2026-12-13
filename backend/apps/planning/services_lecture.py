"""Lecture des activités dans les tables métier (refonte du planning, lot 0 de PLAN_suppression_plannings.md).

Remplace les lectures de l'ancienne table unique du planning (décision D18 : pas de vue de compatibilité). Chaque page de module lit directement son modèle (`Reparation`, `Conge`...) ;
les pages qui mélangent les catégories (calendrier, agenda, matriciel, paie, fiche ouvrage, widgets)
passent par ce service.

- `requete(table, ...)` : QuerySet filtré d'une table, pour les agrégats SQL (`values()`, `annotate()`).
- `activites(...)` : activités de toutes les tables, sous une forme commune (`LigneActivite`), triées par date.
- `employes_des_activites(ids)` : titulaire et participants (`ActiviteEmploye`).
- `activite(id)` : l'objet métier d'un identifiant (registre).

Les réparations gardent leurs propres noms de colonnes ; `champ(table, nom)` donne le nom réel
(ex. `champ('reparations', 'date_debut') == 'date_debut_travaux'`). Le statut d'une réparation est
ramené au vocabulaire commun (`planifie`, `en_cours`, `termine`, `annule`, `reporte`) dans
`LigneActivite.statut` ; le statut d'origine reste dans `LigneActivite.objet`.
"""
from dataclasses import dataclass, field
from datetime import date as date_cls, datetime

from django.db.models import Q

from apps.planning.models_activites import (
    ActiviteEmploye, ActiviteRegistre, ChantierActivite, Conge, EntretienOuvrage, HorsOuvrage, Recouvrement,
    Rehabilitation, SuiviOuvrage, TABLE_PAR_CATEGORIE,
)
from apps.planning.models_reparations import Reparation
from apps.planning.services_absences import TZ, bornes_jour

MODELES = {
    'reparations': Reparation,
    'activites_suivi_ouvrage': SuiviOuvrage,
    'activites_chantier': ChantierActivite,
    'activites_conge': Conge,
    'activites_recouvrement': Recouvrement,
    'activites_entretien': EntretienOuvrage,
    'activites_rehabilitation': Rehabilitation,
    'activites_hors_ouvrage': HorsOuvrage,
}
CATEGORIE_PAR_TABLE = {t: c for c, t in TABLE_PAR_CATEGORIE.items()}
TABLES_ABSENCE = {'activites_conge'}
TABLES_TRAVAIL = set(MODELES) - TABLES_ABSENCE

CHAMPS_REPARATION = {
    'date_debut': 'date_debut_travaux',
    'date_fin': 'date_fin_travaux',
    'employe': 'assigne_a',
    'cible_equipement': 'equipement',
    'cible_point_eau': 'point_eau',
    'activite_parente': 'reparation_parente',
    'photo': 'photos',
    'priorite_suivi': 'priorite',
}
STATUT_COMMUN_REPARATION = {
    'planifiee': 'planifie', 'en_cours': 'en_cours', 'terminee': 'termine', 'validee': 'termine',
    'annulee': 'annule', 'reportee': 'reporte',
}
STATUTS_ANNULES = ('annule', 'annulee')


def champ(table, nom):
    """Nom réel d'une colonne commune dans une table d'activités."""
    if table == 'reparations':
        return CHAMPS_REPARATION.get(nom, nom)
    return nom


def _debut(valeur):
    """Début d'une période : date (minuit Madagascar) ou datetime."""
    if valeur is None or isinstance(valeur, datetime):
        return valeur
    return bornes_jour(valeur)[0]


def _fin(valeur):
    """Fin exclue d'une période : une date est incluse (lendemain minuit Madagascar), un datetime est exclu."""
    if valeur is None or isinstance(valeur, datetime):
        return valeur
    return bornes_jour(valeur)[1]


def _ids(valeur):
    if valeur is None:
        return None
    if isinstance(valeur, (list, tuple, set, frozenset)):
        return [getattr(v, 'pk', v) for v in valeur]
    if hasattr(valeur, 'values_list'):  # QuerySet
        return valeur
    return [getattr(valeur, 'pk', valeur)]


def requete(table, *, debut=None, fin=None, employe=None, participants=True, presents_seulement=False,
            ouvrage=None, fiche_poste=None, exclure_annulees=False, avec_relations=True):
    """QuerySet des activités d'une table.

    - `debut` / `fin` : date (journées incluses) ou datetime ([debut, fin[) ; une activité est retenue
      si sa période chevauche l'intervalle.
    - `employe` : un employé, un id, une liste ou un QuerySet ; titulaire, et participant si `participants`.
      `presents_seulement` écarte les employés marqués absents de l'activité.
    - `ouvrage`, `fiche_poste` : objet, id, liste ou QuerySet.
    """
    modele = MODELES[table]
    qs = modele.objects.all()
    c_debut, c_fin = champ(table, 'date_debut'), champ(table, 'date_fin')
    d, f = _debut(debut), _fin(fin)
    if d is not None:
        qs = qs.filter(**{f'{c_fin}__gt': d})
    if f is not None:
        qs = qs.filter(**{f'{c_debut}__lt': f})
    ids = _ids(employe)
    if ids is not None:
        c_emp = champ(table, 'employe')
        liaison = ActiviteEmploye.objects.filter(activite_table=table, employe_id__in=ids)
        if presents_seulement:
            liaison = liaison.filter(is_present=True)
        if not participants:
            liaison = liaison.filter(role='titulaire')
        cond = Q(id__in=liaison.values('activite_id'))
        if not presents_seulement:
            # titulaire inscrit sur l'activité même sans ligne de liaison (activité sans date, annulée...)
            cond |= Q(**{f'{c_emp}_id__in': ids})
        qs = qs.filter(cond)
    ids = _ids(ouvrage)
    if ids is not None:
        qs = qs.filter(ouvrage_id__in=ids)
    ids = _ids(fiche_poste)
    if ids is not None:
        qs = qs.filter(fiche_poste_id__in=ids)
    if exclure_annulees:
        qs = qs.exclude(statut__in=STATUTS_ANNULES)
    if avec_relations:
        qs = qs.select_related(champ(table, 'employe'), 'fiche_poste', 'type_activite', 'ouvrage').defer(
            'ouvrage__photo')  # photos en base : jamais chargées par une liste (OOM gunicorn)
    return qs


@dataclass
class LigneActivite:
    """Activité sous une forme commune à toutes les tables."""
    objet: object
    table: str
    id: object = None
    categorie: str = ''
    date_debut: datetime = None
    date_fin: datetime = None
    jour: date_cls = None
    statut: str = None
    employe: object = None
    employe_id: object = None
    fiche_poste: object = None
    fiche_poste_id: object = None
    ouvrage: object = None
    ouvrage_id: object = None
    type_activite: object = None
    type_activite_id: object = None
    est_validee: bool = None
    remarque: str = None
    est_absence: bool = False
    employes: list = field(default_factory=list)

    @classmethod
    def depuis(cls, objet, table):
        c = lambda nom: getattr(objet, champ(table, nom))
        debut = c('date_debut')
        statut = objet.statut
        if table == 'reparations':
            statut = STATUT_COMMUN_REPARATION.get(statut, statut)
        emp_attr = champ(table, 'employe')
        return cls(
            objet=objet, table=table, id=objet.id, categorie=CATEGORIE_PAR_TABLE.get(table, ''),
            date_debut=debut, date_fin=c('date_fin'), jour=debut.astimezone(TZ).date() if debut else None,
            statut=statut, employe=getattr(objet, emp_attr), employe_id=getattr(objet, f'{emp_attr}_id'),
            fiche_poste=objet.fiche_poste, fiche_poste_id=objet.fiche_poste_id,
            ouvrage=objet.ouvrage, ouvrage_id=objet.ouvrage_id,
            type_activite=objet.type_activite, type_activite_id=objet.type_activite_id,
            est_validee=objet.est_validee, remarque=objet.remarque, est_absence=table in TABLES_ABSENCE,
        )


def activites(*, tables=None, avec_employes=False, **filtres):
    """Activités de toutes les tables (ou de `tables`), triées par début puis table.

    Mêmes filtres que `requete`. `avec_employes` remplit `LigneActivite.employes` (titulaire et
    participants, une requête de plus). Pour des comptages ou des sommes, utiliser `requete` + agrégats.
    """
    lignes = []
    for table in tables or MODELES:
        lignes += [LigneActivite.depuis(o, table) for o in requete(table, **filtres)]
    lignes.sort(key=lambda l: (l.date_debut is None, l.date_debut or datetime.min.replace(tzinfo=TZ), l.table))
    if avec_employes and lignes:
        par_activite = employes_des_activites([l.id for l in lignes])
        for l in lignes:
            l.employes = par_activite.get(l.id, [])
    return lignes


def employes_des_activites(ids):
    """{id d'activité: [ActiviteEmploye, ...]} (titulaire en premier, employé chargé)."""
    resultat = {}
    for ae in (ActiviteEmploye.objects.filter(activite_id__in=list(ids)).select_related('employe')
               .order_by('activite_id', '-role', 'created_at')):
        resultat.setdefault(ae.activite_id, []).append(ae)
    # '-role' : « titulaire » avant « participant »
    return resultat


def table_de(activite_id):
    return ActiviteRegistre.objects.filter(id=activite_id).values_list('activite_table', flat=True).first()


def activite(activite_id):
    """Objet métier d'une activité (ou None)."""
    table = table_de(activite_id)
    if table is None:
        return None
    return MODELES[table].objects.filter(id=activite_id).first()


def liens_activite(activite_ou_id):
    """Champs de création d'une ligne liée (détail, bon, pièce...) : activite_id (registre commun)."""
    return {'activite_id': getattr(activite_ou_id, 'pk', activite_ou_id)}


def champs_metier(ids, noms):
    """{id: {nom: valeur}} pour des champs absents du registre (remarque, date_signalement, activite_parente,
    cible_point_eau, photo...), lus dans la table de chaque activité. Noms communs (champ()) ; un champ
    absent d'une table vaut None."""
    ids = [i for i in set(ids) if i]
    out = {}
    if not ids:
        return out
    par_table = {}
    for ident, table in ActiviteRegistre.objects.filter(id__in=ids).values_list('id', 'activite_table'):
        par_table.setdefault(table, []).append(ident)
    for table, liste in par_table.items():
        modele = MODELES[table]
        colonnes = {f.name for f in modele._meta.get_fields() if getattr(f, 'concrete', False)}
        reels = {nom: champ(table, nom) for nom in noms}
        presents = {nom: reel for nom, reel in reels.items() if reel in colonnes}
        attnames = {nom: modele._meta.get_field(reel).attname for nom, reel in presents.items()}
        for row in modele.objects.filter(id__in=liste).values('id', *attnames.values()):
            out[row['id']] = {nom: row.get(attnames[nom]) if nom in attnames else None for nom in noms}
    return out
