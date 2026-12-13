"""Détermination du statut fonctionnel d'un ouvrage.

Règles (validées produit, 22/09/2026) :

1. Si un ``ChantierWorkflow`` actif (``statut`` hors ``brouillon``/``cloture``) existe
   pour l'ouvrage -> l'ouvrage est considéré NON FONCTIONNEL (source ``chantier``).
   La case manuelle ``Ouvrage.marque_non_fonctionnel`` n'est alors plus modifiable
   pour cet ouvrage : le chantier fait foi.
2. Sinon, si une ``Reparation`` active (``statut`` hors ``terminee``/``validee``/
   ``annulee``) existe pour l'ouvrage -> déjà suivi via le module Réparations : la
   case manuelle est masquée/non modifiable pour cet ouvrage (pour éviter les
   doublons de saisie), mais elle continue de déterminer le statut fonctionnel
   (une réparation en cours ne rend pas, à elle seule, l'ouvrage non fonctionnel).
3. Sinon, le statut est déterminé uniquement par la case manuelle
   ``marque_non_fonctionnel``.

Refonte du planning, lot 7 (D13, règles validées le 2026-12-13) :
- réparation active = statut signalée / planifiée / en cours ET commencée il y a moins de
  ``FENETRE_ACTIVE_JOURS`` jours (ou à venir) ; les plus anciennes sont considérées abandonnées
  (elles restent à clôturer sur la page des incohérences) ;
- panne en cours d'un point d'eau = son dernier événement de coupure est une coupure au motif
  « panne technique » (travaux et maintenance compris), sans remise en eau depuis ;
- l'ouvrage est NON FONCTIONNEL (source ``panne``) si tous ses points d'eau non abandonnés
  sont en panne en cours (après la règle du chantier, avant la case manuelle).
"""
from datetime import datetime, time, timedelta

CHANTIER_STATUTS_ACTIFS = ['besoins_generes', 'devis', 'contrat', 'execution', 'recollement']
REPARATION_STATUTS_ACTIFS = ['signalee', 'planifiee', 'en_cours']
FENETRE_ACTIVE_JOURS = 90


def debut_fenetre_active(aujourdhui=None):
    """Minuit (heure de Madagascar) du jour situé FENETRE_ACTIVE_JOURS jours avant aujourd'hui."""
    import pytz
    from django.utils import timezone

    tz = pytz.timezone('Indian/Antananarivo')
    jour = aujourdhui or timezone.now().astimezone(tz).date()
    return tz.localize(datetime.combine(jour - timedelta(days=FENETRE_ACTIVE_JOURS), time.min))


def get_points_en_panne(ouvrage_ids=None):
    """{ouvrage_id: {point_eau_id, ...}} des points dont la dernière coupure est une panne en cours."""
    from apps.billing.models import CoupureEau

    qs = CoupureEau.objects.all()
    if ouvrage_ids is not None:
        qs = qs.filter(point_eau__ouvrage_id__in=list(ouvrage_ids))
    derniers = (
        qs.order_by('point_eau_id', '-date_evenement', '-created_at')
        .distinct('point_eau_id')
        .values_list('point_eau_id', 'point_eau__ouvrage_id', 'type_evenement', 'raison')
    )
    resultat = {}
    for point_id, ouvrage_id, type_evenement, raison in derniers:
        if type_evenement == 'coupure' and CoupureEau.motif_categorie(raison) == 'panne_technique':
            resultat.setdefault(ouvrage_id, set()).add(point_id)
    return resultat


def get_ouvrages_panne_totale_ids(ouvrage_ids=None):
    """ouvrage_id dont tous les points d'eau non abandonnés sont en panne en cours."""
    from apps.billing.models import PointEau
    from apps.billing.points_eau_statut import q_abandonne

    pannes = get_points_en_panne(ouvrage_ids)
    if not pannes:
        return set()
    points = {}
    for point_id, ouvrage_id in (PointEau.objects.filter(ouvrage_id__in=list(pannes))
                                 .exclude(q_abandonne()).values_list('id', 'ouvrage_id')):
        points.setdefault(ouvrage_id, set()).add(point_id)
    return {oid for oid, en_panne in pannes.items() if points.get(oid) and points[oid] <= en_panne}


def get_ouvrages_chantier_actif_ids(ouvrage_ids=None):
    """Retourne l'ensemble des ouvrage_id ayant un ChantierWorkflow actif."""
    from apps.chantiers.models_workflow import ChantierWorkflow

    qs = ChantierWorkflow.objects.filter(statut__in=CHANTIER_STATUTS_ACTIFS)
    if ouvrage_ids is not None:
        qs = qs.filter(ouvrage_id__in=list(ouvrage_ids))
    return set(qs.values_list('ouvrage_id', flat=True))


def get_ouvrages_reparation_active_ids(ouvrage_ids=None):
    """Retourne l'ensemble des ouvrage_id ayant une Reparation active (statut ouvert, fenêtre de
    FENETRE_ACTIVE_JOURS jours)."""
    from apps.planning.models_reparations import Reparation

    qs = Reparation.objects.filter(statut__in=REPARATION_STATUTS_ACTIFS,
                                   date_debut_travaux__gte=debut_fenetre_active())
    if ouvrage_ids is not None:
        qs = qs.filter(ouvrage_id__in=list(ouvrage_ids))
    return set(qs.values_list('ouvrage_id', flat=True))


def get_statuts_fonctionnel_bulk(ouvrage_ids):
    """Calcule le statut fonctionnel d'une liste d'ouvrages (par id).

    Retourne un dict {ouvrage_id: {...}} avec pour chaque ouvrage:
      - fonctionnel (bool)
      - source ('chantier' | 'panne' | 'manuel' | 'defaut')
      - checkbox_modifiable (bool) : False si masquée (chantier actif ou réparation active)
      - chantier_actif (bool)
      - reparation_active (bool)
      - marque_manuel (bool) : valeur brute de la case à cocher
      - panne_en_cours (bool) : au moins un point d'eau en panne en cours
      - panne_totale (bool) : tous les points d'eau non abandonnés en panne en cours

    Chaque clé du dict retourné est EXACTEMENT l'objet passé dans `ouvrage_ids`
    (UUID ou str, peu importe) : les comparaisons internes avec les résultats
    des requêtes (qui renvoient toujours des UUID) sont normalisées en str
    pour éviter tout bug de correspondance UUID vs str.
    """
    from .models import Ouvrage

    ouvrage_ids = [oid for oid in ouvrage_ids if oid]
    if not ouvrage_ids:
        return {}

    id_strs = [str(oid) for oid in ouvrage_ids]

    marques = {
        str(oid): marque
        for oid, marque in Ouvrage.objects.filter(id__in=id_strs).values_list('id', 'marque_non_fonctionnel')
    }
    chantier_ids = {str(oid) for oid in get_ouvrages_chantier_actif_ids(id_strs)}
    reparation_ids = {str(oid) for oid in get_ouvrages_reparation_active_ids(id_strs)}
    panne_ids = {str(oid) for oid in get_points_en_panne(id_strs)}
    panne_totale_ids = {str(oid) for oid in get_ouvrages_panne_totale_ids(id_strs)}

    resultats = {}
    for ouvrage_id in ouvrage_ids:
        key = str(ouvrage_id)
        marque_manuel = bool(marques.get(key, False))
        chantier_actif = key in chantier_ids
        reparation_active = key in reparation_ids
        panne_totale = key in panne_totale_ids

        if chantier_actif:
            fonctionnel = False
            source = 'chantier'
            checkbox_modifiable = False
        elif panne_totale:
            fonctionnel = False
            source = 'panne'
            checkbox_modifiable = not reparation_active
        else:
            fonctionnel = not marque_manuel
            source = 'manuel' if marque_manuel else 'defaut'
            checkbox_modifiable = not reparation_active

        resultats[ouvrage_id] = {
            'fonctionnel': fonctionnel,
            'source': source,
            'checkbox_modifiable': checkbox_modifiable,
            'chantier_actif': chantier_actif,
            'reparation_active': reparation_active,
            'marque_manuel': marque_manuel,
            'panne_en_cours': key in panne_ids,
            'panne_totale': panne_totale,
        }
    return resultats
