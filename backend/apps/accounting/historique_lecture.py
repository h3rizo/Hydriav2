"""
Lecture SEULE de la compta historique (EcritureHistorique, avant 2025) pour les pages
de suivi des recettes. Aucune écriture, aucun accès à BaseDiameX : les soldes actuels
ne sont donc jamais touchés.
"""
from decimal import Decimal

COMPTA_DEBUT_HISTORIQUE = (2019, 7, 1)  # première écriture de l'archive


def recettes_volume(annee, ouvrage_ids):
    """[(ouvrage_id: str, mois: int, montant: Decimal)] des ventes d'eau (7074xx) de l'année.

    Le mois est celui de la facture ; à défaut (libellé et « Date facture » vides), celui
    de l'écriture. Net = crédit - débit. Les lignes sans ouvrage Hydria sont ignorées.
    """
    from apps.accounting.models import EcritureHistorique

    ids = [o for o in ouvrage_ids if o]
    if not ids:
        return []
    res = []
    qs = EcritureHistorique.objects.filter(
        famille=EcritureHistorique.FAMILLE_VOLUME, ouvrage_id__in=ids,
    ).values_list('ouvrage_id', 'mois_facture', 'date_ecriture', 'credit', 'debit')
    for ouvrage_id, mois_facture, date_ecriture, credit, debit in qs:
        periode = mois_facture or date_ecriture
        if periode.year != int(annee):
            continue
        res.append((str(ouvrage_id), periode.month, Decimal(credit) - Decimal(debit)))
    return res


def ecritures_bp(search=''):
    """Écritures historiques d'installation BP (748201-748203), ordre chronologique."""
    from apps.accounting.models import EcritureHistorique

    qs = EcritureHistorique.objects.filter(famille=EcritureHistorique.FAMILLE_BP)
    if search:
        qs = qs.filter(libelle__icontains=search)
    return qs.select_related('ouvrage').order_by('date_ecriture', 'ligne_source')
