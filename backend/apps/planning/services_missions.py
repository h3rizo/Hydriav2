"""Réparations en plusieurs missions, et accès commun aux activités du suivi des réparations.

Refonte du planning (lot 3) : une réparation est une activité d'une table métier (Reparation,
EntretienOuvrage, Rehabilitation, HorsOuvrage...), inscrite au registre commun. Les fonctions
ci-dessous acceptent l'objet métier (objet_metier() convertit un identifiant d'activité).

Une réparation = sa PREMIÈRE mission (activité « racine ») + des missions suivantes (même table,
reparation_parente pour les réparations, activite_parente pour les autres tables).

Règle de clôture (activités qui ont des phases, voir models_phases.py) :
  - est_validee d'une mission suivante = « cette mission est faite » ;
  - pour la racine, « mission faite » = statut terminé, et est_validee = « réparation
    terminée », c'est-à-dire qu'une mission sur la phase finale est faite ;
  - une réparation sans phase ni mission suivante garde l'ancien fonctionnement.
Les pages qui COMPTENT des réparations doivent ignorer les missions suivantes.
"""
from datetime import datetime

import pytz
from django.db import transaction

from apps.planning import services_reparations as srep
from apps.planning.models_activites import ActiviteEmploye
from apps.planning.models_phases import PhaseActivite
from apps.planning.services_absences import bornes_jour
from apps.planning.services_activites import TABLES_AVEC_CIBLE
from apps.planning.services_lecture import MODELES, champ

TZ_MG = pytz.timezone('Indian/Antananarivo')


class MissionError(ValueError):
    """Erreur de validation exposable telle quelle à l'utilisateur."""


# --------------------------------------------------------------------------- #
# Accès commun : objet métier sous les noms « communs »
# --------------------------------------------------------------------------- #

PRIORITE_SUIVI_LIBELLES = {'basse': 'Basse', 'normale': 'Normale', 'haute': 'Haute', 'critique': 'Critique'}


def table_objet(obj):
    """Table métier de l'objet, ou None (objet hors tables d'activités)."""
    table = getattr(getattr(obj, '_meta', None), 'db_table', None)
    return table if table in MODELES else None


def a_cible(table):
    """La table porte une cible (équipement / point d'eau), des composants, des missions et une phase."""
    return table == 'reparations' or table in TABLES_AVEC_CIBLE


def nom_reel(obj, nom):
    table = table_objet(obj)
    return champ(table, nom) if table else nom


def valeur(obj, nom, defaut=None):
    return getattr(obj, nom_reel(obj, nom), defaut)


def valeur_id(obj, nom):
    return getattr(obj, f'{nom_reel(obj, nom)}_id', None)


def est_validee(obj):
    return bool(valeur(obj, 'est_validee'))


def statut_commun(obj):
    """Statut au vocabulaire planning (planifie, en_cours, termine, annule, reporte)."""
    if table_objet(obj) == 'reparations':
        return srep.statut_commun(obj.statut)
    return obj.statut


def priorite_suivi(obj):
    """Priorité au vocabulaire planning (basse, normale, haute, critique) ou None."""
    priorite = valeur(obj, 'priorite_suivi')
    if table_objet(obj) == 'reparations':
        return {'urgente': 'critique', 'moyenne': 'normale'}.get(priorite, priorite)
    return priorite


def jour(obj):
    """Date (Madagascar) de l'activité."""
    debut = valeur(obj, 'date_debut')
    if debut:
        if isinstance(debut, datetime):
            return debut.astimezone(TZ_MG).date() if debut.tzinfo else debut.date()
        return debut
    return getattr(obj, 'date_prevue', None)


def objet_metier(obj_ou_id):
    """Objet métier d'une activité (objet métier, objet portant l'identifiant, ou identifiant)."""
    if obj_ou_id is None or table_objet(obj_ou_id):
        return obj_ou_id
    from apps.planning.services_lecture import table_de
    ident = getattr(obj_ou_id, 'pk', obj_ou_id)
    table = table_de(ident)
    if table is None:
        return None
    # photos jamais chargées (jusqu'à 40 Mo par ligne)
    return MODELES[table].objects.defer(champ(table, 'photo')).filter(id=ident).first()


def affecter(obj, **valeurs):
    """Affecte des valeurs exprimées sous les noms communs (vocabulaire planning) ; renvoie les champs réels.

    Noms spéciaux : jour (date Madagascar : début et fin de la journée, date_prevue d'une réparation),
    statut et priorite_suivi (traduits pour la table reparations)."""
    table = table_objet(obj)
    champs = []
    for nom, val in valeurs.items():
        if nom == 'jour':
            if table is None:
                raise MissionError("Activité inconnue : date non modifiable")
            debut, fin = bornes_jour(val)
            setattr(obj, champ(table, 'date_debut'), debut)
            setattr(obj, champ(table, 'date_fin'), fin)
            champs += [champ(table, 'date_debut'), champ(table, 'date_fin')]
            if table == 'reparations':
                obj.date_prevue = val
                champs.append('date_prevue')
            continue
        if table == 'reparations' and nom == 'statut':
            val = srep.statut_reparation(val, valeurs.get('est_validee', obj.est_validee))
        elif table == 'reparations' and nom == 'priorite_suivi':
            val = srep.priorite_reparation(val)
        reel = nom_reel(obj, nom)
        setattr(obj, reel, val)
        champs.append(reel)
    return champs


def enregistrer(obj, champs):
    """save(update_fields=...) avec updated_at."""
    obj.save(update_fields=list(dict.fromkeys(list(champs) + ['updated_at'])))


def suivantes(obj):
    """QuerySet des missions suivantes d'une racine."""
    obj = objet_metier(obj)
    table = table_objet(obj)
    if table is None:
        return MODELES['reparations'].objects.none()
    if not a_cible(table):
        return MODELES[table].objects.none()
    return MODELES[table].objects.filter(**{f"{champ(table, 'activite_parente')}_id": obj.id})


def participants(ids):
    """{id d'activité: [Employe, ...]} des participants (hors titulaire), toutes tables."""
    out = {}
    for ae in (ActiviteEmploye.objects.filter(activite_id__in=list(ids), role='participant')
               .select_related('employe').order_by('created_at')):
        out.setdefault(ae.activite_id, []).append(ae.employe)
    return out


def definir_participants(obj, employe_ids):
    """Remplace les participants de l'activité (titulaire exclu), dans activite_employe."""
    table = table_objet(obj)
    titulaire = str(valeur_id(obj, 'employe') or '')
    voulus = {str(e) for e in employe_ids if e} - {titulaire}
    existants = ActiviteEmploye.objects.filter(activite_table=table, activite_id=obj.id, role='participant')
    existants.exclude(employe_id__in=list(voulus)).delete()
    deja = {str(e) for e in existants.values_list('employe_id', flat=True)}
    for emp_id in sorted(voulus - deja):
        ActiviteEmploye.objects.create(activite_table=table, activite_id=obj.id, employe_id=emp_id,
                                       role='participant', is_present=True)


def creer_activite(table, *, jour_, fiche=None, employe=None, ouvrage_id=None, statut=None, est_validee_=False,
                   remarque='', suite_a_donner=None, priorite_suivi_=None, date_signalement=None,
                   cible_equipement_id=None, cible_point_eau_id=None, parente_id=None, phase=None,
                   type_activite_id=None):
    """Crée une activité (journée entière, heure de Madagascar) dans sa table métier."""
    if table not in MODELES or not a_cible(table):
        raise MissionError("Cette activité ne peut pas être créée depuis le suivi des réparations")
    debut, fin = bornes_jour(jour_)
    c = lambda nom: champ(table, nom)  # noqa: E731
    champs = {
        'fiche_poste': fiche,
        'type_activite_id': type_activite_id if type_activite_id is not None else getattr(fiche, 'type_activites_id', None),
        'ouvrage_id': ouvrage_id,
        'est_validee': est_validee_,
        'remarque': remarque,
        'suite_a_donner': suite_a_donner,
        'date_signalement': date_signalement,
        c('date_debut'): debut,
        c('date_fin'): fin,
        c('employe'): employe,
        f"{c('cible_equipement')}_id": cible_equipement_id,
        f"{c('cible_point_eau')}_id": cible_point_eau_id,
        f"{c('activite_parente')}_id": parente_id,
        'phase': phase,
    }
    if table == 'reparations':
        champs.update(
            statut=srep.statut_reparation(statut, est_validee_), priorite=srep.priorite_reparation(priorite_suivi_),
            date_prevue=jour_, titre=(getattr(fiche, 'tache', '') or '')[:200], description='',
            type_reparation='reparation')
    else:
        champs.update(statut=statut, priorite_suivi=priorite_suivi_)
    return MODELES[table].objects.create(**champs)


# --------------------------------------------------------------------------- #
# Missions
# --------------------------------------------------------------------------- #

def racine_de(obj):
    parente_id = valeur_id(obj, 'activite_parente')
    if not parente_id:
        return obj
    return valeur(obj, 'activite_parente') if table_objet(obj) == 'reparations' else objet_metier(parente_id)


def mission_faite(obj):
    if valeur_id(obj, 'activite_parente'):
        return est_validee(obj)
    return statut_commun(obj) == 'termine' or bool(est_validee(obj) and not obj.phase_id)


def est_reparation_a_phases(racine):
    return bool(racine.phase_id) or suivantes(racine).exists()


def missions_de(racine):
    """Racine puis missions suivantes, dans l'ordre chronologique."""
    autres = list(suivantes(racine).select_related('phase', nom_reel(racine, 'employe'))
                  .defer(nom_reel(racine, 'photo')).order_by(nom_reel(racine, 'date_debut'), 'created_at'))
    return [racine] + autres


def reparation_terminee(racine):
    """Vrai si une mission sur la phase finale est faite (ou, sans phases, si la racine est validée)."""
    if not est_reparation_a_phases(racine):
        return est_validee(racine)
    for mission in missions_de(racine):
        if mission.phase_id and mission.phase.est_finale and mission_faite(mission):
            return True
    return False


def synchroniser_cloture(obj, actor=None):
    """Recalcule est_validee de la racine après un changement d'une de ses missions.

    Retourne True si la réparation est terminée. Sans effet sur une réparation sans phases.
    Accepte un objet métier ou un identifiant d'activité (converti en objet métier).
    """
    obj = objet_metier(obj)
    if obj is None:
        return False
    racine_id = valeur_id(obj, 'activite_parente') or obj.id
    table = table_objet(obj)
    racine = MODELES[table].objects.select_related('phase').defer(champ(table, 'photo')).get(id=racine_id)
    if not est_reparation_a_phases(racine):
        return est_validee(racine)
    terminee = reparation_terminee(racine)
    if est_validee(racine) != terminee:
        enregistrer(racine, affecter(racine, est_validee=terminee,
                                     suite_a_donner='Termine' if terminee else 'Phase suivante'))
        try:
            from apps.messaging.repair_sync import close_repair_conversation, ensure_repair_conversation
            if terminee:
                close_repair_conversation(racine, actor=actor, reason="Phase finale terminee.")
            else:
                ensure_repair_conversation(racine, actor=actor, notify=False)
        except Exception:  # noqa: BLE001 - la messagerie ne doit jamais bloquer la clôture
            pass
    return terminee


def marquer_mission(obj, faite, actor=None):
    """Marque une mission faite / non faite puis applique la règle de clôture."""
    obj = objet_metier(obj)
    # pour une racine à phases, est_validee est corrigé par synchroniser_cloture
    enregistrer(obj, affecter(obj, est_validee=faite, statut='termine' if faite else 'en_cours',
                              suite_a_donner='Termine' if faite else 'A suivre'))
    return synchroniser_cloture(obj, actor=actor)


def parse_date_mg(valeur_):
    """'YYYY-MM-DD' -> datetime aware à minuit Madagascar."""
    try:
        return TZ_MG.localize(datetime.strptime(str(valeur_ or '').strip(), '%Y-%m-%d'))
    except ValueError:
        raise MissionError('Date invalide (AAAA-MM-JJ attendu)')


def verifier_phase(fiche_poste_id, phase_id):
    if not phase_id:
        return None
    phase = PhaseActivite.objects.filter(id=phase_id).first()
    if not phase or phase.fiche_poste_id != fiche_poste_id:
        raise MissionError("Cette phase n'appartient pas à l'activité de la réparation")
    return phase


def _jour_de(date_):
    if isinstance(date_, datetime):
        return date_.astimezone(TZ_MG).date() if date_.tzinfo else date_.date()
    return date_


@transaction.atomic
def creer_mission_suivante(obj, date, employe=None, phase_id=None, remarque='', participant_ids=()):
    """Crée une mission suivante rattachée à la racine de obj, dans la même table.

    Reprend l'ouvrage, l'activité, la cible, les composants et la priorité de la racine.
    date : datetime (minuit Madagascar) ou date. Renvoie l'objet métier de la mission.
    """
    obj = objet_metier(obj)
    if obj is None:
        raise MissionError('Réparation introuvable')
    table = table_objet(obj)
    if not a_cible(table):
        raise MissionError("Cette activité ne peut pas avoir de mission suivante")
    racine_id = valeur_id(obj, 'activite_parente') or obj.id
    racine = MODELES[table].objects.select_for_update().defer(champ(table, 'photo')).get(id=racine_id)
    if not racine.fiche_poste_id:
        raise MissionError("La réparation n'a pas d'activité : impossible d'ajouter une mission")
    if est_validee(racine) and est_reparation_a_phases(racine):
        raise MissionError('Cette réparation est terminée : rouvrez-la avant d\'ajouter une mission')
    if not PhaseActivite.objects.filter(fiche_poste_id=racine.fiche_poste_id).exists():
        raise MissionError("L'activité n'a pas de phases : définissez-les sur la page Types d'activité")
    if not phase_id:
        raise MissionError('Choisissez la phase de cette mission')
    phase = verifier_phase(racine.fiche_poste_id, phase_id)

    mission = creer_activite(
        table,
        jour_=_jour_de(date),
        fiche=racine.fiche_poste,
        type_activite_id=racine.type_activite_id,
        employe=employe or valeur(racine, 'employe'),
        ouvrage_id=racine.ouvrage_id,
        cible_equipement_id=valeur_id(racine, 'cible_equipement'),
        cible_point_eau_id=valeur_id(racine, 'cible_point_eau'),
        date_signalement=racine.date_signalement,
        priorite_suivi_=priorite_suivi(racine),
        remarque=remarque or '',
        statut='en_cours',
        est_validee_=False,
        suite_a_donner='A suivre',
        parente_id=racine.id,
        phase=phase,
    )
    mission.composants_equipement.set(racine.composants_equipement.all())
    mission.composants_point_eau.set(racine.composants_point_eau.all())
    definir_participants(mission, list(dict.fromkeys(str(p) for p in participant_ids if p)))

    # Une réparation devient « à phases » dès sa 1re mission suivante : la racine reste ouverte.
    if est_validee(racine) and not reparation_terminee(racine):
        enregistrer(racine, affecter(racine, est_validee=False, suite_a_donner='Phase suivante'))
    return mission


def mission_dict(mission, racine_id=None):
    date_locale = jour(mission)
    employe = valeur(mission, 'employe')
    parente_id = valeur_id(mission, 'activite_parente')
    return {
        'id': str(mission.id),
        'est_racine': not parente_id,
        'reparation_parente_id': str(parente_id) if parente_id else None,
        'date': date_locale.isoformat() if date_locale else None,
        'phase_id': str(mission.phase_id) if mission.phase_id else None,
        'phase_nom': mission.phase.nom if mission.phase_id else None,
        'phase_finale': bool(mission.phase_id and mission.phase.est_finale),
        'employe': (employe.surnom or employe.nom) if employe is not None else None,
        'faite': mission_faite(mission),
    }


def resume_reparation(racine):
    """Résumé pour l'affichage : missions, phase en cours, état de la réparation."""
    missions = missions_de(racine)
    faites = [m for m in missions if mission_faite(m) and m.phase_id]
    derniere = faites[-1] if faites else None
    return {
        'a_phases': est_reparation_a_phases(racine),
        'terminee': reparation_terminee(racine),
        'missions': [mission_dict(m) for m in missions],
        'nb_missions': len(missions),
        'derniere_phase_faite': derniere.phase.nom if derniere else None,
    }
