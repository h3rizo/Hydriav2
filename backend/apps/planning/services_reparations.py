"""Réparations lues et écrites dans leur table métier `reparations` (refonte du planning, lot 3).

Les pages et API gardent leur contrat JSON d'avant la refonte (vocabulaire « planning » : statut
planifie/en_cours/termine/annule/reporte, priorite_suivi basse/moyenne/haute/critique). Ce module fait
la correspondance entre les noms de l'ancien vocabulaire et les colonnes du modèle `Reparation` :

    date                          -> date_debut_travaux (jour : jour(rep))
    employe                       -> assigne_a (titulaire)
    cible_equipement              -> equipement
    cible_point_eau               -> point_eau
    estvalide                     -> est_validee
    statut                        -> statut (planifiee/en_cours/terminee/validee/annulee/reportee)
    priorite_suivi                -> priorite (basse/moyenne/haute/urgente)
    datesignalementactivite       -> date_signalement
    debitmesure                   -> debit_mesure
    suiteadonner                  -> suite_a_donner
    photo                         -> photos
    participants                  -> activite_employe (participants(...))
    fiche_poste, type_activite, ouvrage, remarque, bilan, verification, commentaire_verification,
    prevu_*, reparation_parente, phase, composants_* : mêmes noms.
"""
from apps.planning.services_absences import TZ, bornes_jour

TABLE = 'reparations'

STATUT_VERS_COMMUN = {
    'planifiee': 'planifie', 'en_cours': 'en_cours', 'terminee': 'termine', 'validee': 'termine',
    'annulee': 'annule', 'reportee': 'reporte', 'signalee': 'planifie',
}
STATUT_DEPUIS_COMMUN = {
    'planifie': 'planifiee', 'en_cours': 'en_cours', 'termine': 'terminee', 'annule': 'annulee',
    'reporte': 'reportee',
}
PRIORITE_VERS_SUIVI = {'basse': 'basse', 'moyenne': 'moyenne', 'haute': 'haute', 'urgente': 'critique'}
PRIORITE_DEPUIS_SUIVI = {'basse': 'basse', 'moyenne': 'moyenne', 'normale': 'moyenne', 'haute': 'haute',
                         'critique': 'urgente', 'urgente': 'urgente'}

# Noms « planning » -> noms Reparation, pour les filtres ORM (champ ou préfixe de lookup).
CHAMPS = {
    'date': 'date_debut_travaux', 'employe': 'assigne_a', 'cible_equipement': 'equipement',
    'cible_point_eau': 'point_eau', 'estvalide': 'est_validee', 'datesignalementactivite': 'date_signalement',
    'debitmesure': 'debit_mesure', 'suiteadonner': 'suite_a_donner', 'photo': 'photos',
    'priorite_suivi': 'priorite',
}


def statut_commun(rep_ou_statut):
    """Statut au vocabulaire planning (contrat des API)."""
    statut = getattr(rep_ou_statut, 'statut', rep_ou_statut)
    return STATUT_VERS_COMMUN.get(statut, statut)


def statut_reparation(statut_planning, est_validee=None):
    """Statut de la table reparations depuis un statut planning ('termine' + validée -> 'validee')."""
    if statut_planning in STATUT_VERS_COMMUN:  # déjà au vocabulaire reparations
        return statut_planning
    statut = STATUT_DEPUIS_COMMUN.get(statut_planning or 'planifie', 'planifiee')
    if statut == 'terminee' and est_validee:
        return 'validee'
    return statut


def statuts_reparation(statuts_planning):
    """Liste de statuts reparations pour un filtre statut__in exprimé en vocabulaire planning."""
    out = set()
    for s in statuts_planning:
        out.add(STATUT_DEPUIS_COMMUN.get(s, s))
        if s == 'termine':
            out.add('validee')
        if s == 'planifie':
            out.add('signalee')
    return sorted(out)


def priorite_suivi(rep_ou_priorite):
    priorite = getattr(rep_ou_priorite, 'priorite', rep_ou_priorite)
    return PRIORITE_VERS_SUIVI.get(priorite, priorite)


def priorite_reparation(priorite_suivi_valeur):
    return PRIORITE_DEPUIS_SUIVI.get(priorite_suivi_valeur or 'moyenne', 'moyenne')


def jour(rep):
    """Date (Madagascar) de la réparation : début des travaux, sinon date prévue."""
    debut = getattr(rep, 'date_debut_travaux', None)
    if debut:
        return debut.astimezone(TZ).date()
    return getattr(rep, 'date_prevue', None)


def dates_du_jour(jour_):
    """Champs de date d'une réparation planifiée sur un jour (Madagascar)."""
    debut, fin = bornes_jour(jour_)
    return {'date_prevue': jour_, 'date_debut_travaux': debut, 'date_fin_travaux': fin}


def participants(ids):
    """{id réparation: [Employe, ...]} des participants (hors titulaire)."""
    from apps.planning.models import ActiviteEmploye

    out = {}
    for ae in (ActiviteEmploye.objects.filter(activite_table=TABLE, activite_id__in=list(ids), role='participant')
               .select_related('employe').order_by('created_at')):
        out.setdefault(ae.activite_id, []).append(ae.employe)
    return out


def definir_participants(rep, employes, presences=None):
    """Remplace les participants de la réparation (titulaire exclu)."""
    from apps.planning.models import ActiviteEmploye

    voulus = {getattr(e, 'pk', e) for e in employes if e is not None} - {rep.assigne_a_id}
    existants = ActiviteEmploye.objects.filter(activite_table=TABLE, activite_id=rep.id, role='participant')
    existants.exclude(employe_id__in=voulus).delete()
    deja = set(existants.values_list('employe_id', flat=True))
    for emp_id in voulus - deja:
        ActiviteEmploye.objects.create(activite_table=TABLE, activite_id=rep.id, employe_id=emp_id, role='participant',
                                       is_present=(presences or {}).get(emp_id, True))
