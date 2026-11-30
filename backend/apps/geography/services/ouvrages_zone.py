"""
Ouvrages existants et points d'eau par zone géographique (page `/geography/`).

Chaîne : zone -> village -> parcelle -> point d'eau -> ouvrage. Un ouvrage est rattaché
à une zone par ses points d'eau ; il est compté une seule fois par zone (DISTINCT).
Les points d'eau comptés sont les points actifs (branchés, non coupés), répartis en
« Privé » (`typeabonne='prive'`) et « autres » (tous les autres types d'abonné).
"""
from collections import defaultdict

from django.db.models import Count, Q

from apps.billing.models import PointEau
from apps.billing.points_eau_statut import q_actif
from apps.billing.types_abonne import PRIVE

from .habitants import CHEMINS_HABITANTS


def ouvrages_points_eau_par_zone(zones, niveau):
    """
    Pour chaque zone d'un niveau : ouvrages existants (total + par type) et points
    d'eau actifs (privé / autres).

    Retourne {id_zone: {'ouvrages_total', 'ouvrages_types': [{'type', 'count'}],
                         'points_prive', 'points_autres'}}.
    """
    chemin = 'parcelle__' + CHEMINS_HABITANTS[niveau]
    base = PointEau.objects.filter(**{f'{chemin}__in': zones.values('id')})

    resultat = defaultdict(lambda: {
        'ouvrages_total': 0,
        'ouvrages_types': [],
        'points_prive': 0,
        'points_autres': 0,
    })

    # Ouvrages existants distincts, par type d'ouvrage
    lignes_ouvrages = (
        base.filter(ouvrage__type_ouvrage__existe=True)
        .values(chemin, 'ouvrage__type_ouvrage__nom_type_ouvrage')
        .annotate(nb=Count('ouvrage_id', distinct=True))
        .order_by()
    )
    for ligne in lignes_ouvrages:
        zone = resultat[ligne[chemin]]
        nom_type = ligne['ouvrage__type_ouvrage__nom_type_ouvrage'] or 'Non défini'
        zone['ouvrages_types'].append({'type': nom_type, 'count': ligne['nb']})
        zone['ouvrages_total'] += ligne['nb']

    # Points d'eau actifs : Privé vs autres
    lignes_points = (
        base.filter(q_actif())
        .values(chemin)
        .annotate(
            prive=Count('id', filter=Q(typeabonne=PRIVE)),
            autres=Count('id', filter=~Q(typeabonne=PRIVE) | Q(typeabonne__isnull=True)),
        )
        .order_by()
    )
    for ligne in lignes_points:
        zone = resultat[ligne[chemin]]
        zone['points_prive'] = ligne['prive']
        zone['points_autres'] = ligne['autres']

    for zone in resultat.values():
        zone['ouvrages_types'].sort(key=lambda t: (-t['count'], t['type']))
    return resultat


VIDE = {'ouvrages_total': 0, 'ouvrages_types': [], 'points_prive': 0, 'points_autres': 0}


def resume_zone(donnees, zone_id):
    """Valeurs de la zone (ou zéros) prêtes pour le JSON de l'API."""
    return donnees.get(zone_id, VIDE)
