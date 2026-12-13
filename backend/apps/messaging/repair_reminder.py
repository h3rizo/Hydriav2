"""
Selection et regroupement des "reparations" (activites classifiees
reparation/rehabilitation/panne, non valides et en retard) pour le moteur
de relance combine (voir apps.messaging.relance_engine).

Fonctions pures : lecture seule, aucun envoi ni ecriture en base.

Source de donnees (refonte du planning, lot 3) : le registre des activites
(ActiviteRegistre, toutes tables metier : reparations, entretien,
rehabilitation, hors ouvrage...), selectionne par fiche de poste
(get_repair_fiche_ids()), meme UUID que l'ancienne ligne plannings. Les
objets metier sont ramenes a une forme commune (ReparationRelance) :
date -> jour Madagascar du debut, employe -> titulaire, priorite_suivi au
vocabulaire planning (reparations : services_reparations.priorite_suivi).

Champ "termine" = est_validee (bool nullable), pas statut
(historiquement peu fiable sur le workflow reel, cf. apps.core.views_ouvrage_
interventions.unfinished_overdue_contributions_count - a ne pas
reproduire ici).
"""
from datetime import date

from django.conf import settings
from django.db.models import Q

from apps.employees.models import Employe
from apps.employees.permissions import est_agent_recouvrement
from apps.planning.models_activites import ActiviteRegistre
from apps.planning.repair_classification import get_repair_fiche_ids
from apps.planning.repair_workflow_grading import get_repair_workflow_grading_from_plannings
from apps.planning.services_absences import TZ, bornes_jour
from apps.planning.services_lecture import MODELES, champ
from apps.planning.services_reparations import priorite_suivi

from .monthly_billing_reminder import date_actuelle_madagascar

NIVEAUX_PRIORITE_CRITIQUE = ['haute', 'critique']

# Grades ouvrage (apps.planning.repair_workflow_grading) qui signalent une
# panne presente sur l'ouvrage : pousse la criticite au niveau ouvrage,
# independamment du niveau individuel de chaque reparation.
GRADES_PANNE = {'B_panne', 'D_panne'}

# Postes exclus des relances reparations - DELIBEREMENT DIFFERENT de
# POSTES_EXCLUS_RAPPEL (paiements) : le Superviseur technique gere le
# terrain/travaux et doit etre notifie des reparations echues, meme s'il
# reste exclu des relances paiements (qui concernent le suivi comptable,
# hors de son role). Mpikojakoja ifotony (poste d'execution) reste exclu
# pour les deux types.
POSTES_EXCLUS_RAPPEL_REPARATIONS = ['Mpikojakoja ifotony']


def _retard_attention_jours() -> int:
    return getattr(settings, 'REPARATION_RETARD_ATTENTION_JOURS', 15)


def _retard_critique_jours() -> int:
    return getattr(settings, 'REPARATION_RETARD_CRITIQUE_JOURS', 45)


def _nb_relances_critique() -> int:
    return getattr(settings, 'REPARATION_NB_RELANCES_CRITIQUE', 3)


def _non_validee():
    return Q(est_validee=False) | Q(est_validee__isnull=True)


def _echue_avant(date_reference: date):
    """Activite (registre) dont le jour (Madagascar) est anterieur a
    date_reference : debut avant minuit Madagascar de date_reference."""
    return Q(date_debut__lt=bornes_jour(date_reference)[0])


def _registre_reparations():
    """Activites de TOUTES les tables (registre ActiviteRegistre) dont la
    fiche est classee reparation (get_repair_fiche_ids()), non validees."""
    return ActiviteRegistre.objects.filter(fiche_poste_id__in=get_repair_fiche_ids()).filter(_non_validee())


LIBELLES_PRIORITE_SUIVI = {
    'basse': 'Basse', 'normale': 'Normale', 'moyenne': 'Normale', 'haute': 'Haute', 'critique': 'Critique',
}


class ReparationRelance:
    """Forme commune d'une activite "reparation" quelle que soit sa table
    (reparations, activites_entretien, activites_rehabilitation...), lue par
    le moteur de relance, le grading et les gabarits (memes noms que
    l'ancien Planning : date, employe, priorite_suivi, activite_display,
    get_priorite_suivi_display, remarque, fiche_poste, type_activite)."""

    estvalide = False  # deja filtrees non validees ; lu par le grading

    def __init__(self, objet, table, registre=None):
        self.objet = objet
        self.table = table
        self.id = objet.id
        self.fiche_poste = objet.fiche_poste
        self.fiche_poste_id = objet.fiche_poste_id
        self.type_activite = objet.type_activite
        self.type_activite_id = objet.type_activite_id
        self.ouvrage = registre.ouvrage if registre is not None else objet.ouvrage
        self.ouvrage_id = objet.ouvrage_id
        employe_attr = champ(table, 'employe')
        self.employe = registre.employe if registre is not None else getattr(objet, employe_attr)
        self.employe_id = getattr(objet, f'{employe_attr}_id')
        self.remarque = objet.remarque
        self.est_validee = objet.est_validee
        debut = getattr(objet, champ(table, 'date_debut'))
        if debut is not None:
            self.jour = debut.astimezone(TZ).date()
        else:
            self.jour = getattr(objet, 'date_prevue', None)
        self.date = self.jour
        if table == 'reparations':
            self.priorite_suivi = priorite_suivi(objet)
        else:
            self.priorite_suivi = objet.priorite_suivi

    @property
    def activite_display(self):
        if self.fiche_poste:
            return self.fiche_poste.tache
        if self.type_activite:
            return self.type_activite.nomtype
        return "Activite non definie"

    def get_priorite_suivi_display(self):
        return LIBELLES_PRIORITE_SUIVI.get(self.priorite_suivi, self.priorite_suivi or '')


def _charger(registres):
    """Liste de ReparationRelance (ordre du registre) : objets metier charges
    par table, sans les colonnes de photos."""
    registres = list(registres)
    par_table = {}
    for reg in registres:
        par_table.setdefault(reg.activite_table, []).append(reg.id)
    objets = {}
    for table, ids in par_table.items():
        modele = MODELES.get(table)
        if modele is None:
            continue
        noms = {f.name for f in modele._meta.get_fields()}
        a_differer = ['ouvrage__photo'] + [nom for nom in ('photo', 'photos') if nom in noms]
        qs = (modele.objects.filter(id__in=ids)
              .select_related('fiche_poste__type_activites', 'type_activite', 'ouvrage')
              .defer(*a_differer))
        for objet in qs:
            objets[objet.id] = (objet, table)
    resultat = []
    for reg in registres:
        trouve = objets.get(reg.id)
        if trouve is not None:
            resultat.append(ReparationRelance(trouve[0], trouve[1], registre=reg))
    return resultat


def reparations_echues(date_reference: date):
    """Activites (registre, toutes tables) classifiees reparation/
    rehabilitation/panne (fiche_poste_id dans get_repair_fiche_ids()), dont le
    jour (Madagascar) est depasse a date_reference, et non validees
    (est_validee falsy - False ou None). Le statut est ignore volontairement
    (cf. entete de module). QuerySet d'ActiviteRegistre (ouvrage, employe,
    fiche_poste, type_activite) ; charger_reparations() donne la forme
    commune avec priorite et remarque."""
    return (
        _registre_reparations()
        .filter(_echue_avant(date_reference))
        .select_related('ouvrage', 'employe', 'employe__poste', 'fiche_poste', 'fiche_poste__type_activites', 'type_activite')
        .defer('ouvrage__photo')
    )


def charger_reparations(registres):
    """Forme commune (ReparationRelance) d'activites du registre."""
    return _charger(registres)


def plannings_reparation_non_valides_ouvrage(ouvrage_id):
    """
    Toutes les activites (toutes tables) classifiees reparation de cet
    ouvrage, non validees, PASSEES OU FUTURES (pas de filtre de date) -
    perimetre necessaire pour calculer fidelement le grading d'ouvrage
    (get_repair_workflow_grading_from_plannings), qui se base sur "non
    valide" et non sur "en retard" (get_open_repair_flags n'exclut que
    estvalide=True, jamais sur la date). Se limiter aux seules reparations
    echues sous-estimerait un ouvrage ayant une reparation/panne ouverte
    planifiee dans le futur.
    """
    return _charger(_registre_reparations().filter(ouvrage_id=ouvrage_id).select_related('ouvrage', 'employe'))


def grading_ouvrage_reparations(ouvrage_id) -> dict:
    """Grading A/B/B_panne/C/D/D_panne pour un ouvrage, calcule sur TOUTES
    ses activites reparation non validees (passees et futures). Wrapper fin
    autour de get_repair_workflow_grading_from_plannings (qui lit estvalide,
    fiche_poste_id, fiche_poste.tache/type_activites, type_activite,
    remarque : fournis par ReparationRelance)."""
    plannings = plannings_reparation_non_valides_ouvrage(ouvrage_id)
    return get_repair_workflow_grading_from_plannings(plannings)


def responsables_actifs_pour_ouvrage_reparations(ouvrage_id, date_reference: date):
    """
    Retourne les Employe distincts titulaires (registre .employe) des
    reparations ECHUES de cet ouvrage a date_reference (memes
    criteres que reparations_echues : classification reparation, est_validee
    falsy, date depassee). Le titulaire est l'agent EXECUTANT/assigne
    a la tache - concept different d'EmployeOuvrages (responsable
    administratif utilise pour les paiements).

    Exclut les employes debauches et les titulaires de
    POSTES_EXCLUS_RAPPEL_REPARATIONS (Superviseur technique inclus,
    contrairement aux paiements).
    """
    employe_ids = (
        _registre_reparations()
        .filter(ouvrage_id=ouvrage_id, employe__isnull=False)
        .filter(_echue_avant(date_reference))
        .values_list('employe_id', flat=True)
    )
    return Employe.objects.filter(
        id__in=employe_ids,
        date_debauchage__actif=True,
    ).exclude(
        poste__nom_poste__in=POSTES_EXCLUS_RAPPEL_REPARATIONS
    ).distinct()


def superieurs_hierarchiques_reparations(employe, date_reference: date):
    """
    Equivalent de monthly_billing_reminder.superieurs_hierarchiques() mais
    avec POSTES_EXCLUS_RAPPEL_REPARATIONS. Meme logique anti-boucle et de
    skip-mais-continue pour un superieur exclu."""
    from apps.employees.models import HierarchieEmploye

    superieurs = []
    visites = {employe.id}
    courant = employe

    while True:
        relation = HierarchieEmploye.objects.filter(
            employe=courant, date_debut__lte=date_reference,
        ).filter(
            Q(date_fin__isnull=True) | Q(date_fin__gte=date_reference)
        ).select_related('superieur', 'superieur__poste').first()

        if relation is None or relation.superieur_id in visites:
            break

        superieur = relation.superieur
        visites.add(superieur.id)

        est_exclu = (
            not superieur.est_actif
            or (superieur.poste and superieur.poste.nom_poste in POSTES_EXCLUS_RAPPEL_REPARATIONS)
        )
        if not est_exclu:
            superieurs.append(superieur)

        courant = superieur

    return superieurs


def calculer_jours_retard(reparation, date_reference: date) -> int:
    """Nombre de jours entre le jour (Madagascar) de la reparation et
    date_reference. N'est appelee que sur des reparations deja filtrees comme
    echues (retard toujours positif dans ce contexte)."""
    return (date_reference - reparation.jour).days


def nb_relances_anterieures(reparation) -> int:
    """Nombre de cycles d'envoi distincts (batch_id) ayant deja notifie ce
    reparation, hors envois de test. Compte de cycles, pas de lignes brutes
    (un meme cycle peut generer plusieurs lignes RelanceReparations pour
    des destinataires differents)."""
    from .models import RelanceReparations

    return (
        RelanceReparations.objects
        .filter(activite_id=reparation.id, est_test=False)
        .values('batch_id')
        .distinct()
        .count()
    )


def calculer_niveau_reparation(reparation, jours_retard: int, nb_relances_ant: int) -> str:
    """
    Niveau de criticite INDIVIDUEL d'une reparation = le plus
    eleve parmi :
    - seuil de jours de retard,
    - nombre de relances anterieures (cycles distincts) >= seuil critique,
    - priorite de la reparation (haute/urgente, soit haute/critique en
      vocabulaire planning, pousse vers critique).

    Ne prend PAS en compte le grading ouvrage (panne) - c'est un signal
    global a l'ouvrage, applique separement dans
    construire_regroupement_reparations() sur toutes les entrees d'un
    meme ouvrage.
    """
    if (
        jours_retard >= _retard_critique_jours()
        or nb_relances_ant >= _nb_relances_critique()
        or reparation.priorite_suivi in NIVEAUX_PRIORITE_CRITIQUE
    ):
        return 'critique'
    if jours_retard >= _retard_attention_jours():
        return 'attention'
    return 'normal'


def _ajouter_reparation(regroupement, employe, ouvrage, entree_reparation):
    entree_employe = regroupement.setdefault(employe.id, {
        'employe': employe,
        'ouvrages': {},
    })
    entree_ouvrage = entree_employe['ouvrages'].setdefault(ouvrage.id, {
        'ouvrage': ouvrage,
        'reparations': [],
    })
    entree_ouvrage['reparations'].append(entree_reparation)


def construire_regroupement_reparations(date_reference: date = None) -> dict:
    """
    Construit le regroupement employe responsable -> ouvrage -> reparations
    echues, meme forme que construire_regroupement() des paiements.

    Le destinataire direct est le titulaire de l'activite (agent execute/assigne).
    Une reparation sans employe assigne ne peut etre rattachee a personne en
    direct : il est exclu de la selection (voir
    compter_reparations_sans_responsable pour le comptage informatif).

    Le niveau individuel de chaque reparation est corrige par le grading
    ouvrage (panne => critique), calcule une seule fois par ouvrage
    rencontre et mis en cache localement pour la duree de l'appel.
    """
    date_reference = date_reference or date_actuelle_madagascar()

    regroupement = {}
    responsables_par_ouvrage = {}
    grading_par_ouvrage = {}

    def _responsables_pour(ouvrage_id):
        if ouvrage_id not in responsables_par_ouvrage:
            responsables_par_ouvrage[ouvrage_id] = [
                e for e in responsables_actifs_pour_ouvrage_reparations(ouvrage_id, date_reference)
                if not est_agent_recouvrement(e)
            ]
        return responsables_par_ouvrage[ouvrage_id]

    for reparation in charger_reparations(reparations_echues(date_reference)):
        ouvrage = reparation.ouvrage
        if ouvrage is None or reparation.employe_id is None:
            continue

        jours_retard = calculer_jours_retard(reparation, date_reference)
        nb_relances_ant = nb_relances_anterieures(reparation)
        niveau = calculer_niveau_reparation(reparation, jours_retard, nb_relances_ant)

        if ouvrage.id not in grading_par_ouvrage:
            grading_par_ouvrage[ouvrage.id] = grading_ouvrage_reparations(ouvrage.id)
        grade_ouvrage = grading_par_ouvrage[ouvrage.id]
        if grade_ouvrage['code'] in GRADES_PANNE:
            niveau = 'critique'

        entree_reparation = {
            'reparation': reparation,
            'jours_retard': jours_retard,
            'niveau': niveau,
            'grade_ouvrage': grade_ouvrage,
        }
        for employe in _responsables_pour(ouvrage.id):
            _ajouter_reparation(regroupement, employe, ouvrage, entree_reparation)

    return regroupement


def construire_regroupement_hierarchique_reparations(regroupement: dict, date_reference: date) -> dict:
    """
    Meme forme que construire_regroupement_hierarchique() des paiements.
    Utilise superieurs_hierarchiques_reparations() (deja skip
    debauches/POSTES_EXCLUS_RAPPEL_REPARATIONS) PUIS exclut en aval les
    agents de recouvrement croises dans la chaine (on saute, la chaine
    continue au-dela)."""
    regroupement_hierarchique = {}

    for employe_id, entree in regroupement.items():
        employe = entree['employe']
        for superieur in superieurs_hierarchiques_reparations(employe, date_reference):
            if est_agent_recouvrement(superieur):
                continue
            entree_superieur = regroupement_hierarchique.setdefault(superieur.id, {
                'employe': superieur,
                'subordonnes': {},
            })
            entree_superieur['subordonnes'][employe_id] = entree

    return regroupement_hierarchique


def compter_reparations_sans_responsable(date_reference: date = None) -> int:
    """Compte les reparations echues dont l'employe assigne est
    None (titulaire vide dans le registre) - equivalent de
    compter_factures_sans_responsable() cote paiements. Ces reparations sont
    exclus de la selection principale (aucun destinataire direct possible)
    mais comptes ici a des fins de suivi/alerte operationnelle."""
    date_reference = date_reference or date_actuelle_madagascar()
    return (
        _registre_reparations()
        .filter(employe__isnull=True)
        .filter(_echue_avant(date_reference))
        .count()
    )
