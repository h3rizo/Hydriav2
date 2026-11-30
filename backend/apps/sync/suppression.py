"""Suppression logique d'un fichier synchronisé, partagée par l'API (``DELETE /api/fichiers/<id>/``) et les pages Hydria.

Rien n'est détruit : toutes les versions partent dans ``_corbeille`` et le fichier reçoit ``deleted_at`` ; le journal des
changements (trigger PostgreSQL) prévient les PC, qui rangent leur copie dans leur corbeille locale.
"""
from django.db import transaction
from django.utils import timezone

from . import stockage
from .models import PORTEE_ENTITE, Fichier


def supprimer_fichier(fichier):
    """Suppression logique. L'appelant tient le verrou de ligne (``select_for_update``) dans une transaction."""
    courante = None
    for version in fichier.versions.order_by('-numero'):
        en_corbeille = stockage.mettre_a_la_corbeille(version.storage_path)
        if en_corbeille:
            version.storage_path = en_corbeille
            version.save(update_fields=['storage_path'])
        courante = courante or version.storage_path
    if courante:
        fichier.storage_path = courante
    fichier.deleted_at = timezone.now()
    fichier.version += 1
    fichier.save()
    return fichier


def supprimer_jumeaux_dossier_technique(ouvrage_id, nom, sha256, utilisateur):
    """Quand un fichier de l'ancienne liste du dossier technique est supprimé, supprime aussi son jumeau synchronisé.

    Les dossiers techniques migrés existent des deux côtés (``migrer_dossiers_techniques``) : sans cela, le fichier
    « supprimé » réapparaîtrait dans la liste synchronisée et resterait sur les PC. Le jumeau est reconnu par l'ouvrage,
    le nom ET l'empreinte SHA-256 ; seuls ceux que l'utilisateur a le droit de modifier sont supprimés.
    Renvoie le nombre de fichiers synchronisés supprimés.
    """
    from . import acces

    supprimes = 0
    with transaction.atomic():
        jumeaux = Fichier.objects.select_for_update().filter(
            portee=PORTEE_ENTITE, entity_type='ouvrage', entity_id=ouvrage_id, categorie_id='dossier_technique',
            nom=nom, sha256=sha256, deleted_at__isnull=True,
        )
        for fichier in jumeaux:
            if acces.peut_ecrire_fichier(utilisateur, fichier):
                supprimer_fichier(fichier)
                supprimes += 1
    return supprimes
