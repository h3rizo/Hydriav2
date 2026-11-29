"""Ouvrages concernes par les releves d'index et les analyses de consommation.

Deux informations distinctes sur la ModaliteGestion active :
- `modalitepaiement` : la verite du paiement (au_volume, mixte, forfaitaire...) ;
- `suivi_index` : on releve les index meme sans paiement au volume (ouvrage
  forfaitaire avec suivi des consommations).

Releves et analyses = paiement au volume ou mixte, OU suivi_index coche.
Facturation, recouvrement et statistiques de paiement restent sur
`modalitepaiement` seul.
"""
from django.db.models import Q

MODALITES_PAIEMENT_VOLUME = ('au_volume', 'mixte')


def q_modalite_releves(prefix=''):
    """Q sur ModaliteGestion (prefix='' ) ou via une relation (prefix='modalites_gestion__').

    A placer dans le meme .filter() que la condition date_fin__isnull=True pour
    viser la meme modalite (meme jointure).
    """
    return (
        Q(**{f'{prefix}modalitepaiement__in': MODALITES_PAIEMENT_VOLUME})
        | Q(**{f'{prefix}suivi_index': True})
    )


def est_suivi_index_seul(ouvrage_id):
    """True si l'ouvrage est releve pour le suivi uniquement (aucune modalite active au volume ou mixte)."""
    if not ouvrage_id:
        return False
    from apps.billing.models import ModaliteGestion
    actives = ModaliteGestion.objects.filter(ouvrage_id=ouvrage_id, date_fin__isnull=True)
    if actives.filter(modalitepaiement__in=MODALITES_PAIEMENT_VOLUME).exists():
        return False
    return actives.filter(suivi_index=True).exists()
