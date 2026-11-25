"""Réparations en plusieurs missions.

Une réparation = sa PREMIÈRE mission (ligne Planning « racine ») + des missions suivantes
(lignes Planning avec reparation_parente = racine). Chaque mission est une vraie ligne de
planning : employé, date, pièces, pointage et indemnités fonctionnent sans changement.

Règle de clôture (activités qui ont des phases, voir models_phases.py) :
  - estvalide d'une mission suivante = « cette mission est faite » ;
  - pour la racine, « mission faite » = statut 'termine', et estvalide = « réparation
    terminée », c'est-à-dire qu'une mission sur la phase finale est faite ;
  - une réparation sans phase ni mission suivante garde l'ancien fonctionnement.
Les pages qui COMPTENT des réparations doivent ignorer les missions suivantes
(Planning.objects.filter(reparation_parente__isnull=True)).
"""
from datetime import datetime

import pytz
from django.db import transaction

from apps.planning.models import Planning, PlanningEmploye
from apps.planning.models_phases import PhaseActivite

TZ_MG = pytz.timezone('Indian/Antananarivo')


class MissionError(ValueError):
    """Erreur de validation exposable telle quelle à l'utilisateur."""


def racine_de(planning):
    return planning.reparation_parente if planning.reparation_parente_id else planning


def mission_faite(planning):
    if planning.reparation_parente_id:
        return bool(planning.estvalide)
    return planning.statut == 'termine' or bool(planning.estvalide and not planning.phase_id)


def est_reparation_a_phases(racine):
    return bool(racine.phase_id) or racine.missions_suivantes.exists()


def missions_de(racine):
    """Racine puis missions suivantes, dans l'ordre chronologique."""
    suivantes = list(racine.missions_suivantes.select_related('phase', 'employe').order_by('date', 'created_at'))
    return [racine] + suivantes


def reparation_terminee(racine):
    """Vrai si une mission sur la phase finale est faite (ou, sans phases, si la racine est validée)."""
    if not est_reparation_a_phases(racine):
        return bool(racine.estvalide)
    for mission in missions_de(racine):
        if mission.phase_id and mission.phase.est_finale and mission_faite(mission):
            return True
    return False


def synchroniser_cloture(planning, actor=None):
    """Recalcule estvalide de la racine après un changement d'une de ses missions.

    Retourne True si la réparation est terminée. Sans effet sur une réparation sans phases.
    """
    racine = Planning.objects.select_related('phase').get(id=racine_de(planning).id)
    if not est_reparation_a_phases(racine):
        return bool(racine.estvalide)
    terminee = reparation_terminee(racine)
    if bool(racine.estvalide) != terminee:
        racine.estvalide = terminee
        racine.suiteadonner = 'Termine' if terminee else 'Phase suivante'
        racine.save(update_fields=['estvalide', 'suiteadonner', 'updated_at'])
        try:
            from apps.messaging.repair_sync import close_repair_conversation, ensure_repair_conversation
            if terminee:
                close_repair_conversation(racine, actor=actor, reason="Phase finale terminee.")
            else:
                ensure_repair_conversation(racine, actor=actor, notify=False)
        except Exception:  # noqa: BLE001 - la messagerie ne doit jamais bloquer la clôture
            pass
    return terminee


def marquer_mission(planning, faite, actor=None):
    """Marque une mission faite / non faite puis applique la règle de clôture."""
    planning.statut = 'termine' if faite else 'en_cours'
    planning.estvalide = faite  # pour une racine à phases, corrigé par synchroniser_cloture
    planning.suiteadonner = 'Termine' if faite else 'A suivre'
    planning.save(update_fields=['estvalide', 'statut', 'suiteadonner', 'updated_at'])
    return synchroniser_cloture(planning, actor=actor)


def parse_date_mg(valeur):
    """'YYYY-MM-DD' -> datetime aware à minuit Madagascar."""
    try:
        return TZ_MG.localize(datetime.strptime(str(valeur or '').strip(), '%Y-%m-%d'))
    except ValueError:
        raise MissionError('Date invalide (AAAA-MM-JJ attendu)')


def verifier_phase(fiche_poste_id, phase_id):
    if not phase_id:
        return None
    phase = PhaseActivite.objects.filter(id=phase_id).first()
    if not phase or phase.fiche_poste_id != fiche_poste_id:
        raise MissionError("Cette phase n'appartient pas à l'activité de la réparation")
    return phase


@transaction.atomic
def creer_mission_suivante(planning, date, employe=None, phase_id=None, remarque='', participant_ids=()):
    """Crée une mission suivante rattachée à la racine de `planning`.

    Reprend l'ouvrage, l'activité, la cible, les composants et la priorité de la racine.
    """
    racine = Planning.objects.select_for_update().get(id=racine_de(planning).id)
    if not racine.fiche_poste_id:
        raise MissionError("La réparation n'a pas d'activité : impossible d'ajouter une mission")
    if racine.estvalide and est_reparation_a_phases(racine):
        raise MissionError('Cette réparation est terminée : rouvrez-la avant d\'ajouter une mission')
    if not PhaseActivite.objects.filter(fiche_poste_id=racine.fiche_poste_id).exists():
        raise MissionError("L'activité n'a pas de phases : définissez-les sur la page Types d'activité")
    if not phase_id:
        raise MissionError('Choisissez la phase de cette mission')
    phase = verifier_phase(racine.fiche_poste_id, phase_id)

    mission = Planning.objects.create(
        date=date,
        employe=employe or racine.employe,
        fiche_poste_id=racine.fiche_poste_id,
        type_activite_id=racine.type_activite_id,
        ouvrage_id=racine.ouvrage_id,
        cible_equipement_id=racine.cible_equipement_id,
        cible_point_eau_id=racine.cible_point_eau_id,
        datesignalementactivite=racine.datesignalementactivite,
        priorite_suivi=racine.priorite_suivi,
        remarque=remarque or '',
        statut='en_cours',
        estvalide=False,
        suiteadonner='A suivre',
        reparation_parente=racine,
        phase=phase,
    )
    mission.composants_equipement.set(racine.composants_equipement.all())
    mission.composants_point_eau.set(racine.composants_point_eau.all())
    for pid in dict.fromkeys(str(p) for p in participant_ids if p):
        if mission.employe_id and pid == str(mission.employe_id):
            continue
        PlanningEmploye.objects.get_or_create(planning=mission, employee_id=pid)

    # Une réparation devient « à phases » dès sa 1re mission suivante : la racine reste ouverte.
    if racine.estvalide and not reparation_terminee(racine):
        racine.estvalide = False
        racine.suiteadonner = 'Phase suivante'
        racine.save(update_fields=['estvalide', 'suiteadonner', 'updated_at'])
    return mission


def mission_dict(mission, racine_id=None):
    date_locale = mission.date.astimezone(TZ_MG).date().isoformat() if mission.date else None
    return {
        'id': str(mission.id),
        'est_racine': not mission.reparation_parente_id,
        'reparation_parente_id': str(mission.reparation_parente_id) if mission.reparation_parente_id else None,
        'date': date_locale,
        'phase_id': str(mission.phase_id) if mission.phase_id else None,
        'phase_nom': mission.phase.nom if mission.phase_id else None,
        'phase_finale': bool(mission.phase_id and mission.phase.est_finale),
        'employe': (mission.employe.surnom or mission.employe.nom) if mission.employe_id else None,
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
