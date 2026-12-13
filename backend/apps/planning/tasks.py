"""Rappels de pointage GPS : uniquement pour les employés qui ont déclaré le créneau (prevu_*)."""
import logging

from celery import shared_task

from . import services_pointage as svc
from .models_pointage import PointageGPS

logger = logging.getLogger(__name__)


def envoyer_rappels_creneau(type_creneau: str) -> dict:
    """Envoie le rappel du créneau `type_creneau` (matin/aprem/nuit) : délégué au service de pointage
    (lit les tables métier, refonte du planning)."""
    return svc.envoyer_rappels_creneau(type_creneau)


@shared_task(name='apps.planning.tasks.rappel_pointage_matin')
def rappel_pointage_matin():
    return envoyer_rappels_creneau(PointageGPS.TYPE_MATIN)


@shared_task(name='apps.planning.tasks.rappel_pointage_aprem')
def rappel_pointage_aprem():
    return envoyer_rappels_creneau(PointageGPS.TYPE_APREM)


@shared_task(name='apps.planning.tasks.rappel_pointage_nuit')
def rappel_pointage_nuit():
    return envoyer_rappels_creneau(PointageGPS.TYPE_NUIT)
