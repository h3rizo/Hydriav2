"""Comparaison des recettes par point d'eau entre deux annees (page Analyse des modalites de gestion).

Un point d'eau « a des recettes » une annee donnee si :
- au volume : au moins un releve de montant > 0 dont la facturation tombe dans l'annee
  (facturation = mois suivant le releve, donc releves de decembre N-1 a novembre N) ;
  releves dont la remarque contient « coupé » exclus ;
- au forfait : au moins un PaiementForfaitaire dont la date de facture tombe dans l'annee.
En mode « encaissees » (par defaut), seuls les releves payes (numeroDiameX renseigne ou pointe
sur une ecriture via PointageReleveLigne) et les forfaits marques payes comptent.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

import pytz

from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.utils import timezone

from apps.billing.models import PaiementForfaitaire, PointEau, Releve
from apps.billing.models_pointage_ligne import PointageReleveLigne
from apps.billing.types_abonne import libelle_abonne

MODE_ENCAISSEES = 'encaissees'
MODE_FACTUREES = 'facturees'
MODES_RECETTES = (MODE_ENCAISSEES, MODE_FACTUREES)
TZ_MADAGASCAR = pytz.timezone('Indian/Antananarivo')


def _date_madagascar(valeur):
    """Date locale (Madagascar) d'un DateTimeField stocke en UTC."""
    if not valeur:
        return None
    if timezone.is_naive(valeur):
        return valeur.date()
    return valeur.astimezone(TZ_MADAGASCAR).date()


def _recettes_par_point(ouvrage_ids, annee, mode):
    """{point_id: {'montant': Decimal, 'nb': int}} des recettes de l'annee (agregats SQL)."""
    resultat = defaultdict(lambda: {'montant': Decimal('0'), 'nb': 0})

    releves = Releve.objects.filter(
        point_eau__ouvrage_id__in=ouvrage_ids,
        montant__gt=0,
        datereleve__gte=date(annee - 1, 12, 1),
        datereleve__lt=date(annee, 12, 1),
    ).exclude(remarque__icontains='coupé')
    if mode == MODE_ENCAISSEES:
        releves = releves.annotate(
            _pointe=Exists(PointageReleveLigne.objects.filter(releve_id=OuterRef('pk')))
        ).filter(
            (Q(numeroDiameX__isnull=False) & ~Q(numeroDiameX='')) | Q(_pointe=True)
        )
    for row in releves.order_by().values('point_eau_id').annotate(total=Sum('montant'), nb=Count('id')):
        bucket = resultat[str(row['point_eau_id'])]
        bucket['montant'] += Decimal(str(row['total'] or 0))
        bucket['nb'] += row['nb']

    forfaits = PaiementForfaitaire.objects.filter(
        point_eau__ouvrage_id__in=ouvrage_ids,
        date_facture__gte=date(annee, 1, 1),
        date_facture__lt=date(annee + 1, 1, 1),
        date_facture__lte=timezone.localdate(),
    )
    if mode == MODE_ENCAISSEES:
        forfaits = forfaits.filter(paye=True)
    for row in forfaits.order_by().values('point_eau_id').annotate(total=Sum('montant'), nb=Count('id')):
        bucket = resultat[str(row['point_eau_id'])]
        bucket['montant'] += Decimal(str(row['total'] or 0))
        bucket['nb'] += row['nb']

    return {cle: valeur for cle, valeur in resultat.items() if valeur['montant'] > 0}


def _grouper_par_ouvrage(point_ids, recettes, infos_points, annee):
    groupes = {}
    for point_id in point_ids:
        info = infos_points.get(point_id)
        if not info:
            continue
        ouvrage_id = str(info['ouvrage_id'])
        groupe = groupes.setdefault(ouvrage_id, {
            'ouvrage_id': ouvrage_id,
            'nom_ouvrage': info['ouvrage__nom_ouvrage'] or '-',
            'commune': info['parcelle__village__fokontany__commune__nom_commune'] or '-',
            'points': [],
            'montant_total': Decimal('0'),
        })
        montant = recettes[point_id]['montant']
        arret = _date_madagascar(info['datearretbranchement'])
        branchement = _date_madagascar(info['datebranchement'])
        groupe['points'].append({
            'id': point_id,
            'code': info['code_point_eau'] or '-',
            'abonne': info['nomabonne'] or '-',
            'type': info['type_point_eau__nom_type'] or '-',
            'type_abonne': libelle_abonne(info['typeabonne']) if info['typeabonne'] else '-',
            'village': info['parcelle__village__nom_village'] or '-',
            'modalite': 'Forfait' if info['est_forfaitaire'] else 'Volume',
            'montant': montant,
            'nb': recettes[point_id]['nb'],
            'date_arret': arret,
            'date_branchement': branchement,
            'branche_dans_annee': bool(branchement and branchement.year == annee),
        })
        groupe['montant_total'] += montant
    lignes = sorted(groupes.values(), key=lambda g: (g['nom_ouvrage'].lower(), g['commune'].lower()))
    for groupe in lignes:
        groupe['points'].sort(key=lambda p: (p['code'], p['abonne']))
        groupe['nb_points'] = len(groupe['points'])
    return lignes


def comparer_recettes_points(ouvrage_ids, annee_depart, annee_arrivee, mode=MODE_ENCAISSEES):
    """Points d'eau avec recettes une seule des deux annees, regroupes par ouvrage."""
    vide = {
        'disponible': False, 'mode': mode, 'annee_depart': annee_depart, 'annee_arrivee': annee_arrivee,
        'perdus': [], 'nouveaux': [], 'stats': {},
    }
    ouvrage_ids = [oid for oid in ouvrage_ids if oid]
    if not ouvrage_ids or annee_depart is None or annee_arrivee is None or annee_depart == annee_arrivee:
        return vide
    if mode not in MODES_RECETTES:
        mode = MODE_ENCAISSEES

    recettes_depart = _recettes_par_point(ouvrage_ids, annee_depart, mode)
    recettes_arrivee = _recettes_par_point(ouvrage_ids, annee_arrivee, mode)
    ids_perdus = set(recettes_depart) - set(recettes_arrivee)
    ids_nouveaux = set(recettes_arrivee) - set(recettes_depart)
    ids_communs = set(recettes_depart) & set(recettes_arrivee)

    infos_points = {
        str(row['id']): row
        for row in PointEau.objects.filter(id__in=ids_perdus | ids_nouveaux).values(
            'id', 'ouvrage_id', 'ouvrage__nom_ouvrage', 'code_point_eau', 'nomabonne',
            'type_point_eau__nom_type', 'typeabonne', 'est_forfaitaire',
            'datebranchement', 'datearretbranchement',
            'parcelle__village__nom_village', 'parcelle__village__fokontany__commune__nom_commune',
        )
    }
    perdus = _grouper_par_ouvrage(ids_perdus, recettes_depart, infos_points, annee_depart)
    nouveaux = _grouper_par_ouvrage(ids_nouveaux, recettes_arrivee, infos_points, annee_arrivee)
    return {
        'disponible': True,
        'mode': mode,
        'annee_depart': annee_depart,
        'annee_arrivee': annee_arrivee,
        'perdus': perdus,
        'nouveaux': nouveaux,
        'stats': {
            'points_depart': len(recettes_depart),
            'points_arrivee': len(recettes_arrivee),
            'points_communs': len(ids_communs),
            'points_perdus': len(ids_perdus),
            'points_nouveaux': len(ids_nouveaux),
            'ouvrages_perdus': len(perdus),
            'ouvrages_nouveaux': len(nouveaux),
            'montant_perdus': sum((g['montant_total'] for g in perdus), Decimal('0')),
            'montant_nouveaux': sum((g['montant_total'] for g in nouveaux), Decimal('0')),
        },
    }
