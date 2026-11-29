"""Reprise automatique d'une ecriture DiameX deja liee quand elle est modifiee dans Hydria.

Si le libelle (ou le montant, la date...) d'une ecriture qui a une liaison par libelle change, la ligne est
reevaluee : l'ancienne facture est liberee puis la ligne est repointee sur la bonne, ou placee en incoherence.
Seules les ecritures ayant deja une liaison sont concernees (une requete indexee par sauvegarde).
"""
import logging

from django.db import DatabaseError, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import BaseDiameX

logger = logging.getLogger(__name__)


@receiver(post_save, sender=BaseDiameX, dispatch_uid='accounting_reprise_liaison_libelle')
def reprendre_liaison_libelle(sender, instance, created, raw=False, **kwargs):
    if created or raw:
        return
    try:
        from . import liaison_libelle as service
        from .models import LiaisonLibelleDiameX

        liaison = LiaisonLibelleDiameX.objects.filter(
            ecriture_id=instance.pk, statut__in=(service.LIEE, service.INCOHERENCE)).first()
        if liaison is None or not liaison.empreinte:
            return
        courante = BaseDiameX.objects.filter(pk=instance.pk).first()
        if courante is None or liaison.empreinte == service.empreinte_ecriture(courante):
            return

        def reprendre():
            try:
                frais = BaseDiameX.objects.get(pk=instance.pk)
                service.traiter([frais], appliquer=True)
            except Exception:
                logger.exception('[ERROR] reprise de la liaison par libelle (ecriture %s)', instance.pk)

        transaction.on_commit(reprendre)
    except DatabaseError:
        # Table des liaisons absente (migration pas encore appliquee) : ne jamais bloquer l'enregistrement.
        logger.warning('[WARNING] liaison par libelle indisponible pour l ecriture %s', instance.pk)
    except Exception:
        logger.exception('[ERROR] detection de modification de la liaison par libelle')
