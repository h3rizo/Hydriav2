"""Données Hydria affichées dans le suivi des réhabilitations (lecture seule).

Tout est calculé par agrégats, une requête par type de donnée pour l'ensemble des ouvrages.
"""
import datetime as dt
from collections import defaultdict

from django.db.models import Q, Sum

from apps.billing.models import ModaliteGestion, PaiementForfaitaire, PointEau, Releve
from apps.infrastructure.models import EquipementConstitutif
from apps.planning.models import DebitSourceMesure

from .services_population import population_par_ouvrage

# Branchements publics et kiosques : points d'eau de type Kiosque / BP / BF, ou abonnés « public »
# (hors pompes, puits, forages et points non réalisés).
TYPES_HORS_BRANCHEMENT = ['PMH', 'PMHI', 'Puits', 'Forage test', 'SAM', 'Potentiel']
Q_BRANCHEMENT_PUBLIC = (
    (
        Q(type_point_eau__nom_type__iexact='Kiosque')
        | Q(type_point_eau__nom_type__iexact='BP')
        | Q(type_point_eau__nom_type__iexact='BF')
        | Q(type_point_eau__nom_type__icontains='borne fontaine')
        | Q(typeabonne='public')
    )
    & ~Q(type_point_eau__nom_type__in=TYPES_HORS_BRANCHEMENT)
)

LIBELLES_MODALITE = dict(ModaliteGestion.MODALITE_PAIEMENT_CHOICES)


def _ajouter_mois(date, mois):
    index = date.year * 12 + (date.month - 1) + mois
    return dt.date(index // 12, index % 12 + 1, 1)


def _etat_forfaitaire(ouvrage_ids, aujourdhui):
    """Forfaitaire : à jour si le dernier paiement pointé couvre la date du jour (3 mois par unité)."""
    couverture = {}
    paiements = (
        PaiementForfaitaire.objects
        .filter(point_eau__ouvrage_id__in=ouvrage_ids)
        .exclude(numeroDiameX__isnull=True).exclude(numeroDiameX='')
        .exclude(baseDiameX__isnull=True).exclude(baseDiameX='')
        .values_list('point_eau__ouvrage_id', 'date_facture', 'quantite')
    )
    for ouvrage_id, date_facture, quantite in paiements:
        fin = _ajouter_mois(date_facture.replace(day=1), 3 * (quantite or 0))
        if fin > couverture.get(ouvrage_id, dt.date.min):
            couverture[ouvrage_id] = fin
    return {
        oid: ('a_jour' if fin > aujourdhui else 'en_retard', f"couvert jusqu'à {fin:%m/%Y}")
        for oid, fin in couverture.items()
    }


def _etat_volume(ouvrage_ids, aujourdhui):
    """Au volume : en retard si un relevé facturé (relevé d'il y a plus d'un mois) n'est pas pointé."""
    limite = _ajouter_mois(aujourdhui.replace(day=1), -1)
    non_payes = defaultdict(int)
    lignes = (
        Releve.objects
        .filter(point_eau__ouvrage_id__in=ouvrage_ids, datereleve__year__gte=2025, datereleve__lt=limite,
                montant__gt=0)
        .exclude(remarque__icontains='coupé')
        .filter(Q(numeroDiameX__isnull=True) | Q(numeroDiameX='') | Q(baseDiameX__isnull=True) | Q(baseDiameX=''))
        .values_list('point_eau__ouvrage_id', flat=True)
    )
    for ouvrage_id in lignes:
        non_payes[ouvrage_id] += 1
    return non_payes


def donnees_hydria(ouvrage_ids, aujourdhui=None):
    """{ouvrage_id: dict} des champs lus dans Hydria pour ces ouvrages."""
    aujourdhui = aujourdhui or dt.date.today()
    ouvrage_ids = [oid for oid in ouvrage_ids if oid]
    resultat = {oid: {} for oid in ouvrage_ids}
    if not ouvrage_ids:
        return resultat

    # Date de réalisation (année de construction)
    from .models import Ouvrage
    annees = dict(Ouvrage.objects.filter(pk__in=ouvrage_ids).values_list('pk', 'annee_realisation'))

    # Modalité de paiement active
    modalites = {}
    for oid, modalite in (
        ModaliteGestion.objects.filter(ouvrage_id__in=ouvrage_ids, date_fin__isnull=True)
        .order_by('date_debut').values_list('ouvrage_id', 'modalitepaiement')
    ):
        modalites[oid] = modalite

    forfaits = _etat_forfaitaire(ouvrage_ids, aujourdhui)
    impayes_volume = _etat_volume(ouvrage_ids, aujourdhui)

    habitants = population_par_ouvrage(ouvrage_ids)

    citernes = dict(
        EquipementConstitutif.objects
        .filter(ouvrage_id__in=ouvrage_ids, type_equipement__nom_type__icontains='citerne', volume_m3__isnull=False)
        .values('ouvrage_id').annotate(total=Sum('volume_m3')).values_list('ouvrage_id', 'total')
    )

    debits = {}
    for oid, debit in (
        DebitSourceMesure.objects.filter(ouvrage_id__in=ouvrage_ids)
        .order_by('ouvrage_id', 'date_visite', 'created_at').values_list('ouvrage_id', 'debit_l_s')
    ):
        debits[oid] = debit  # la dernière mesure l'emporte

    bf_existantes = defaultdict(int)
    bf_actives = defaultdict(int)
    for oid, arret in (
        PointEau.objects.filter(ouvrage_id__in=ouvrage_ids).filter(Q_BRANCHEMENT_PUBLIC)
        .values_list('ouvrage_id', 'datearretbranchement')
    ):
        bf_existantes[oid] += 1
        if arret is None or arret.date() > aujourdhui:
            bf_actives[oid] += 1

    for oid in ouvrage_ids:
        modalite = modalites.get(oid)
        if modalite in ('forfaitaire', 'mixte') and oid in forfaits:
            etat, precision = forfaits[oid]
        elif modalite in ('au_volume', 'mixte'):
            nb = impayes_volume.get(oid, 0)
            etat, precision = ('en_retard', f"{nb} relevé{'s' if nb > 1 else ''} non pointé{'s' if nb > 1 else ''}") if nb else ('a_jour', '')
        elif modalite == 'forfaitaire':
            etat, precision = 'en_retard', 'aucun paiement pointé'
        else:
            etat, precision = '', ''
        resultat[oid] = {
            'annee_realisation': annees.get(oid),
            'modalite': LIBELLES_MODALITE.get(modalite, ''),
            'etat_paiement': etat,
            'etat_paiement_precision': precision,
            'habitants': habitants.get(str(oid)),
            'volume_citerne': citernes.get(oid),
            'debit': debits.get(oid),
            'bf_existantes': bf_existantes.get(oid, 0),
            'bf_actives': bf_actives.get(oid, 0),
        }
    return resultat
