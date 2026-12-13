"""Services communs des activités métier (refonte du planning ; l'aiguillage de l'ancien modèle
Planning et le miroir vers `plannings` ont été retirés au lot 8).

La table d'une activité :
- activité existante : celle du registre (`activite_registre`) ;
- nouvelle activité : catégorie de la fiche de poste (`FichePoste.categorie_activite`),
  à défaut « hors ouvrage ».
"""
from django.db import connection, transaction

from apps.planning.models_activites import (
    ActiviteEmploye, ActiviteRegistre, ChantierActivite, Conge, EntretienOuvrage, HorsOuvrage, Recouvrement,
    Rehabilitation, SuiviOuvrage, TABLE_PAR_CATEGORIE,
)
from apps.planning.models_reparations import Reparation
from apps.planning.services_absences import TZ, type_absence_depuis_libelle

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
# Activités de travail autres que les réparations : cible, composants, mission et phase (planning/0082).
TABLES_AVEC_CIBLE = {'activites_chantier', 'activites_entretien', 'activites_rehabilitation',
                     'activites_suivi_ouvrage', 'activites_recouvrement', 'activites_hors_ouvrage'}
STATUTS = {'planifie', 'en_cours', 'termine', 'annule', 'reporte'}
PRIORITE_REPARATION = {'basse': 'basse', 'haute': 'haute', 'critique': 'urgente'}


class ChangementDeTableImpossible(ValueError):
    pass


def table_existante(activite_id):
    if activite_id is None:
        return None
    return ActiviteRegistre.objects.filter(id=activite_id).values_list('activite_table', flat=True).first()


def table_pour_fiche(fiche, avec_phase=False):
    """Table métier d'une NOUVELLE activité d'après sa fiche de poste (sans objet Planning).

    Catégorie de la fiche ; fiche sans catégorie (créée après la migration) : mêmes règles que la
    page des réparations (activité à phases ou fiche de réparation), sinon « hors ouvrage »."""
    categorie = getattr(fiche, 'categorie_activite', '') or ''
    if categorie in TABLE_PAR_CATEGORIE:
        return TABLE_PAR_CATEGORIE[categorie]
    if avec_phase:
        return 'reparations'
    if fiche is not None:
        from apps.planning.repair_classification import get_reparations_fiches_queryset
        if get_reparations_fiches_queryset().filter(id=fiche.id).exists():
            return 'reparations'
    return 'activites_hors_ouvrage'


def supprimer(activite_id):
    """Supprime l'activité de sa table métier. Renvoie True si supprimée."""
    table = table_existante(activite_id)
    if not table:
        return False
    with transaction.atomic():
        if table == 'reparations':
            from apps.planning.models_reparations import HistoriqueReparation
            HistoriqueReparation.objects.filter(reparation_id=activite_id).delete()
        MODELES[table].objects.filter(id=activite_id).delete()
    return True


def definir_participant(activite_id, employe_id, is_present=True, notes=None):
    """Participant d'une activité (table activite_employe). False si l'activité n'existe pas."""
    table = table_existante(activite_id)
    if not table:
        return False
    ae = ActiviteEmploye.objects.filter(activite_table=table, activite_id=activite_id, employe_id=employe_id).first()
    if ae is None:
        ActiviteEmploye.objects.create(activite_table=table, activite_id=activite_id, employe_id=employe_id,
                                       role='participant', is_present=is_present, notes=notes)
    elif ae.role == 'participant':
        ae.is_present, ae.notes = is_present, notes
        ae.save(update_fields=['is_present', 'notes', 'updated_at'])
    return True


def retirer_participant(activite_id, employe_id):
    table = table_existante(activite_id)
    if not table:
        return False
    ActiviteEmploye.objects.filter(activite_table=table, activite_id=activite_id, employe_id=employe_id,
                                   role='participant').delete()
    return True


# Champs communs recopiés lors d'un changement de table (noms communs, traduits par services_lecture.champ).
_CHAMPS_DEPLACEMENT = (
    'date_debut', 'date_fin', 'employe', 'ouvrage', 'fiche_poste', 'type_activite', 'est_validee', 'remarque',
    'bilan', 'suite_a_donner', 'date_signalement', 'verification', 'commentaire_verification', 'prevu_matinee',
    'prevu_apres_midi', 'prevu_nuitee', 'cible_equipement', 'cible_point_eau', 'activite_parente', 'phase',
    'photo', 'priorite_suivi', 'debit_mesure',
)


def deplacer_objet(objet, nouvelle_table):
    """Déplace une activité métier vers une autre table (sa fiche a changé de catégorie), même UUID.

    Comme la commande reclasser_recouvrements (migration 0084) : la nouvelle ligne est créée avant la
    suppression de l'ancienne, donc le registre, la ligne plannings miroir et tout ce qui est lié
    (détails, bons, pièces, relances) restent en place. Refusé seulement si l'activité quitte le
    recouvrement avec des paiements forfaitaires (ils doivent rester sur un recouvrement).
    Renvoie le nouvel objet. À appeler dans une transaction.
    """
    from apps.planning.services_lecture import champ

    ancienne = objet._meta.db_table
    if ancienne == nouvelle_table:
        return objet
    ident = objet.pk
    with connection.cursor() as c:
        if ancienne == 'activites_recouvrement':
            c.execute("SELECT 1 FROM paiements_forfaitaires WHERE recouvrement_id = %s LIMIT 1", [ident])
            if c.fetchone():
                raise ChangementDeTableImpossible(
                    "Cette activité porte des paiements forfaitaires : elle doit rester un recouvrement.")
    modele_cible = MODELES[nouvelle_table]
    colonnes_cible = {f.name for f in modele_cible._meta.concrete_fields}
    colonnes_source = {f.name for f in type(objet)._meta.concrete_fields}
    valeurs = {}
    for nom in _CHAMPS_DEPLACEMENT:
        src, dst = champ(ancienne, nom), champ(nouvelle_table, nom)
        if src in colonnes_source and dst in colonnes_cible:
            attr = type(objet)._meta.get_field(src).attname
            valeurs[modele_cible._meta.get_field(dst).attname] = getattr(objet, attr)
    # statut : vocabulaire de la table d'arrivée
    statut = getattr(objet, 'statut', None)
    if ancienne == 'reparations':
        statut = {'planifiee': 'planifie', 'signalee': 'planifie', 'terminee': 'termine', 'validee': 'termine',
                  'annulee': 'annule', 'reportee': 'reporte'}.get(statut, statut)
    if nouvelle_table == 'reparations':
        statut = {'planifie': 'planifiee', 'termine': 'validee' if valeurs.get('est_validee') else 'terminee',
                  'annule': 'annulee', 'reporte': 'reportee'}.get(statut or 'planifie', statut)
        debut = valeurs.get('date_debut_travaux')
        valeurs.setdefault('date_prevue', debut.astimezone(TZ).date() if debut else None)
        fiche = getattr(objet, 'fiche_poste', None)
        valeurs.update(titre=(getattr(fiche, 'tache', '') or '')[:200], description='', type_reparation='reparation')
        valeurs['priorite'] = {'basse': 'basse', 'haute': 'haute', 'critique': 'urgente', 'urgente': 'urgente'}.get(
            valeurs.get('priorite'), 'moyenne')
    elif ancienne == 'reparations' and 'priorite_suivi' in valeurs:
        valeurs['priorite_suivi'] = {'urgente': 'critique'}.get(valeurs['priorite_suivi'], valeurs['priorite_suivi'])
    valeurs['statut'] = statut
    if nouvelle_table == 'activites_conge':
        fiche = getattr(objet, 'fiche_poste', None)
        valeurs['type_absence'] = type_absence_depuis_libelle(
            getattr(fiche, 'tache', None) or getattr(getattr(objet, 'type_activite', None), 'nomtype', None))
    participants = list(ActiviteEmploye.objects.filter(activite_table=ancienne, activite_id=ident, role='participant')
                        .values('employe_id', 'is_present', 'notes'))
    composants = {
        nom: list(getattr(objet, nom).values_list('pk', flat=True))
        for nom in ('composants_equipement', 'composants_point_eau') if hasattr(objet, nom)
    }
    with connection.cursor() as c:
        c.execute("SET LOCAL hydria.deplacement_activite = 'on'")
        # une absence reclassée en travail ne doit pas se heurter à sa propre occupation
        c.execute("DELETE FROM occupation WHERE source_table = %s AND source_id = %s", [ancienne, ident])
    nouvel = modele_cible.objects.create(id=ident, **valeurs)
    type(objet).objects.filter(id=ident).delete()
    with connection.cursor() as c:
        c.execute("SET LOCAL hydria.deplacement_activite = 'off'")
    for p in participants:
        ActiviteEmploye.objects.update_or_create(
            activite_table=nouvelle_table, activite_id=ident, employe_id=p['employe_id'],
            defaults={'role': 'participant', 'is_present': p['is_present'], 'notes': p['notes']})
    for nom, ids in composants.items():
        if ids and hasattr(nouvel, nom):
            getattr(nouvel, nom).set(ids)
    return nouvel
