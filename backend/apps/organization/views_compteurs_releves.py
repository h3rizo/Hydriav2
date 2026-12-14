import bisect
import contextvars
import csv
import functools
import statistics
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse, HttpResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.contrib import messages
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from apps.billing.models import (
    ChangementCompteurTete,
    CompteurTete,
    PointEau,
    Releve,
    ReleveCompteurTete,
)
from apps.billing import seuils_compteurs as sc
from apps.billing.releves_scope import q_modalite_releves
from apps.billing import services_seuils_compteurs as svc_seuils
from apps.infrastructure.models import LiaisonHydraulique
from apps.organization.models import Ouvrage
from apps.organization.scoping import (
    get_user_accessible_gestionnaire_ids,
    get_user_organisation,
    get_user_responsable_ouvrage_ids,
)


GAP_SIGNIFICANCE_THRESHOLD = Decimal('0.01')
GAP_PERCENT_TOLERANCE = Decimal('10')

# Ancien classement (seuils communs 5/10/20 %) garde visible pendant la transition.
# Surcharger dans settings.py ; None desactive l'affichage de l'ancien classement.
ANCIEN_CLASSEMENT_JUSQU_AU_DEFAUT = date(2027, 1, 28)

CLASSEMENT_LABELS = dict(sc.CLASSEMENTS)
CATEGORIE_LABELS = dict(sc.CATEGORIES)
# Icone + libelle de stabilite d'un compteur (menus deroulants) ; une rupture en cours prend le pas (voir compteurs_options)
ETATS_STABILITE = {
    'stable': ('🟢', 'Stable'),
    'ecart_structurel': ('🔵', 'Écart structurel'),
    'instable': ('🟡', 'Instable'),
    'donnees_insuffisantes': ('⚪', 'Données insuffisantes'),
    'saisie_a_verifier': ('🟣', 'Saisie à vérifier'),
    'a_remplacer': ('🔴', 'À remplacer'),
    'jamais_releve': ('⚪', 'Jamais relevé'),
}
CAUSE_LABELS = dict(ReleveCompteurTete.CAUSE_ECART_CHOICES)
NIVEAU_LABELS = dict(sc.NIVEAUX)
CATEGORIE_BADGES = {
    sc.STABLE: 'badge-success',
    sc.ECART_STRUCTUREL: 'badge-info',
    sc.INSTABLE: 'badge-warning',
    sc.DONNEES_INSUFFISANTES: 'badge-ghost',
    sc.SAISIE_A_VERIFIER: 'badge-warning badge-outline',
    sc.A_REMPLACER: 'badge-error',
    sc.JAMAIS_RELEVE: 'badge-ghost badge-outline',
}
NIVEAU_STYLES = {
    sc.BON: {'badge': 'badge-info', 'text': 'text-info', 'progress': 'progress-info'},
    sc.ACCEPTABLE: {'badge': 'badge-success', 'text': 'text-success', 'progress': 'progress-success'},
    sc.INVESTIGUER: {'badge': 'badge-warning', 'text': 'text-warning', 'progress': 'progress-warning'},
    sc.ANORMAL: {'badge': 'badge-error', 'text': 'text-error', 'progress': 'progress-error'},
    sc.NON_EVALUABLE: {'badge': 'badge-ghost', 'text': 'text-base-content/60', 'progress': 'progress'},
}


def _en_litres(valeur_m3):
    """m3 -> litres (affichage plus lisible pour les ecarts et les normes par jour)."""
    return None if valeur_m3 is None else valeur_m3 * 1000.0


SEUIL_MICRO_BRANCHE_L_JOUR = 300
SEUIL_GROS_RESEAU_L_JOUR = 2000
SUIVI_FILTRES = ('micro', 'moyen', 'gros', 'inconnu')


def _recommandation_suivi(conso_l_jour):
    """Recommandation de suivi d'un compteur de tete d'apres sa consommation mediane (L/j)."""
    if conso_l_jour is None:
        return {'suivi_niveau': '', 'suivi_label': '', 'suivi_badge': '', 'suivi_texte': ''}
    if conso_l_jour < SEUIL_MICRO_BRANCHE_L_JOUR:
        return {
            'suivi_niveau': 'micro', 'suivi_label': 'Micro-branche', 'suivi_badge': 'badge-neutral',
            'suivi_texte': f"Consomme moins de {SEUIL_MICRO_BRANCHE_L_JOUR} L/j : recommandation de l'enlever et d'arreter de le suivre.",
        }
    if conso_l_jour <= SEUIL_GROS_RESEAU_L_JOUR:
        return {
            'suivi_niveau': 'moyen', 'suivi_label': 'Reseau moyen', 'suivi_badge': 'badge-info',
            'suivi_texte': f"Entre {SEUIL_MICRO_BRANCHE_L_JOUR} et {SEUIL_GROS_RESEAU_L_JOUR} L/j : suivi standard, avec alertes sur les ruptures franches.",
        }
    return {
        'suivi_niveau': 'gros', 'suivi_label': 'Gros reseau', 'suivi_badge': 'badge-primary',
        'suivi_texte': f"Plus de {SEUIL_GROS_RESEAU_L_JOUR} L/j : suivi mensuel.",
    }


def _seuils_m3_jour():
    """Seuils des conclusions : modifiables depuis la page (bouton Seuils), stockes en base."""
    return svc_seuils.parametres_m3_jour()


def _categorie_compteur(compteur, parametres, details_par_releve=None):
    """Categorie d'un compteur (memoisee pendant une requete en lecture seule)."""
    cache = _cache_calculs.get()
    cle = str(compteur.pk)
    if cache is not None and cle in cache.categories:
        return cache.categories[cle]
    resultat = _categorie_compteur_calcul(compteur, parametres, details_par_releve)
    if cache is not None:
        cache.categories[cle] = resultat
    return resultat


def _categorie_compteur_calcul(compteur, parametres, details_par_releve=None):
    """Categorie d'un compteur : celle du seuil valide, sinon proposition automatique."""
    seuil = _seuil_modele_du_compteur(compteur)
    if seuil is not None and seuil.mode == 'valide':
        return seuil.categorie, 'valide'
    releves = sorted(compteur.releves_compteur_tete.all(), key=lambda r: (r.date_releve, r.created_at))
    periodes = []
    for precedent, courant in zip(releves, releves[1:]):
        details_aval = None if details_par_releve is None else details_par_releve.get(str(courant.pk))
        if details_aval is None:
            _, details_aval = _get_downstream_breakdown(
                compteur, precedent.date_releve, courant.date_releve,
            )
        periodes.append(sc.Periode(
            date_fin=courant.date_releve,
            jours=max((courant.date_releve - precedent.date_releve).days, 1),
            volume_tete=float(courant.volume_tete or 0),
            volume_aval=float(courant.volume_aval or 0),
            a_verifier=courant.a_verifier,
            nb_points=len(details_aval),
        ))
    proposition = sc.proposer_seuil(periodes, statut_compteur=compteur.statut, seuils=parametres)
    return proposition.categorie, 'auto'


def _afficher_ancien_classement():
    limite = getattr(settings, 'COMPTEURS_ANCIEN_CLASSEMENT_JUSQU_AU', ANCIEN_CLASSEMENT_JUSQU_AU_DEFAUT)
    return bool(limite) and timezone.localdate() <= limite


def _peut_valider_seuils(user):
    return bool(user.is_authenticated and (user.is_staff or user.is_superuser or _user_is_director(user)))


def _seuil_modele_du_compteur(compteur):
    try:
        return compteur.seuil
    except ObjectDoesNotExist:
        return None


def _get_allowed_ouvrages_for_user(user):
    from .views import _get_allowed_ouvrages_for_user as _source
    return _source(user)


def _user_is_director(user):
    from .views import user_is_director as _source
    return _source(user)


def _get_scoped_ouvrages_for_releves(user):
    ouvrages = _get_allowed_ouvrages_for_user(user).select_related('type_ouvrage')

    gestionnaire_ids = get_user_accessible_gestionnaire_ids(user)
    current_organisation = get_user_organisation(user)

    if gestionnaire_ids == []:
        ouvrages = ouvrages.none()
    elif gestionnaire_ids:
        ouvrages = ouvrages.filter(
            q_modalite_releves('modalites_gestion__'),
            modalites_gestion__date_fin__isnull=True,
            modalites_gestion__gestionnaire_id__in=gestionnaire_ids,
        )
    elif current_organisation:
        ouvrages = ouvrages.filter(
            q_modalite_releves('modalites_gestion__'),
            modalites_gestion__date_fin__isnull=True,
            modalites_gestion__gestionnaire=current_organisation,
        )

    responsable_ids = get_user_responsable_ouvrage_ids(user)
    if responsable_ids is None:
        pass
    elif not responsable_ids:
        ouvrages = ouvrages.none()
    else:
        ouvrages = ouvrages.filter(id__in=responsable_ids)

    return ouvrages.filter(
        compteurs_tete__isnull=False
    ).distinct().order_by('nom_ouvrage')


def _parse_date(value, field_name='date_releve'):
    raw_value = (value or '').strip()
    if not raw_value:
        raise ValidationError({field_name: "La date du releve est obligatoire."})
    for fmt in ('%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(raw_value, fmt).date()
        except ValueError:
            continue
    try:
        return ReleveCompteurTete._meta.get_field('date_releve').to_python(raw_value)
    except Exception as exc:
        raise ValidationError({field_name: "Format de date invalide."}) from exc


def _parse_decimal(value, field_name, label):
    raw_value = (value or '').strip()
    if not raw_value:
        raise ValidationError({field_name: f"{label} est obligatoire."})
    try:
        return Decimal(raw_value.replace(',', '.'))
    except (InvalidOperation, AttributeError) as exc:
        raise ValidationError({field_name: f"{label} invalide."}) from exc


def _decimal_or_zero(value):
    try:
        return Decimal(str(value or 0))
    except Exception:
        return Decimal('0')


def _format_number_with_spaces(value, decimals=0):
    try:
        number = float(value or 0)
    except Exception:
        number = 0.0
    return f"{number:,.{decimals}f}".replace(',', ' ')


def _get_initial_releve_ids(queryset):
    initial_ids = set()
    current_compteur_id = None
    ordered_qs = queryset.order_by('compteur_tete_id', 'date_releve', 'created_at', 'id')
    for releve in ordered_qs.only('id', 'compteur_tete_id'):
        if releve.compteur_tete_id != current_compteur_id:
            initial_ids.add(releve.id)
            current_compteur_id = releve.compteur_tete_id
    return initial_ids


def _get_latest_releve_ids_by_compteur(queryset):
    latest_ids = set()
    seen_compteur_ids = set()
    ordered_qs = queryset.order_by('compteur_tete_id', '-date_releve', '-created_at', '-id')
    for releve in ordered_qs.only('id', 'compteur_tete_id'):
        if releve.compteur_tete_id in seen_compteur_ids:
            continue
        latest_ids.add(releve.id)
        seen_compteur_ids.add(releve.compteur_tete_id)
    return latest_ids


def _allowed_compteurs_queryset(user):
    return CompteurTete.objects.select_related('ouvrage').filter(
        ouvrage__in=_get_scoped_ouvrages_for_releves(user)
    )


def _latest_compteur_index(compteur):
    dernier_releve = compteur.releves_compteur_tete.order_by('-date_releve', '-created_at').first()
    if dernier_releve:
        return _decimal_or_zero(dernier_releve.nouvel_index)
    return _decimal_or_zero(compteur.index_initial)


def _linked_points_queryset(compteur):
    """Retourne tous les points d'eau accessibles en aval dans le graphe hydraulique.

    Les anciens rattachements directs via PointEau.compteur_tete restent pris en
    compte, en plus des liaisons explicites compteur -> équipement/citerne ->
    compteur -> point d'eau.
    """
    ouvrage = compteur.ouvrage
    if not ouvrage:
        return PointEau.objects.none()

    root_ouvrage = getattr(ouvrage, 'ouvrage_source_effectif', None) or ouvrage
    scope_ids = list(
        Ouvrage.objects.filter(
            Q(pk=root_ouvrage.pk) | Q(ouvrage_source_id=root_ouvrage.pk)
        ).values_list('id', flat=True)
    )
    scope_ids = scope_ids or [ouvrage.pk]

    adjacency = {}
    liaisons = LiaisonHydraulique.objects.filter(
        ouvrage_id__in=scope_ids,
        actif=True,
    ).select_related(
        'amont_equipement', 'amont_compteur_tete', 'amont_point_eau',
        'aval_equipement', 'aval_compteur_tete', 'aval_point_eau',
    )
    for liaison in liaisons:
        source_type, source_node = liaison.get_amont_type(), liaison.get_amont_node()
        target_type, target_node = liaison.get_aval_type(), liaison.get_aval_node()
        if source_type and source_node and target_type and target_node:
            source = f'{source_type}:{source_node.pk}'
            target = f'{target_type}:{target_node.pk}'
            adjacency.setdefault(source, set()).add(target)

    # Compatibilité avec les liens historiques qui ne sont pas encore
    # matérialisés dans LiaisonHydraulique.
    legacy_links = PointEau.objects.filter(
        ouvrage_id__in=scope_ids,
        compteur_tete_id__isnull=False,
    ).values_list('compteur_tete_id', 'id')
    for compteur_id, point_id in legacy_links:
        adjacency.setdefault(f'compteur:{compteur_id}', set()).add(f'point_eau:{point_id}')

    visited = set()
    point_ids = set()
    stack = [f'compteur:{compteur.pk}']
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        for target in adjacency.get(current, ()):
            if target.startswith('point_eau:'):
                point_ids.add(target.split(':', 1)[1])
            if target not in visited:
                stack.append(target)

    if not point_ids:
        return []

    return list(PointEau.objects.filter(
        id__in=point_ids,
    ).select_related(
        'parcelle__village'
    ).order_by('nomabonne', 'code_point_eau'))


def _get_downstream_measured_elements(compteur):
    """Premiers éléments mesurés après le compteur, à travers les équipements.

    Un compteur secondaire arrête la recherche sur sa branche : ses points
    d'eau terminaux ne sont donc pas comptés une seconde fois pour le compteur
    principal. Les branches sans compteur secondaire peuvent se terminer sur
    un point d'eau.
    """
    ouvrage = compteur.ouvrage
    if not ouvrage:
        return [], []

    root_ouvrage = getattr(ouvrage, 'ouvrage_source_effectif', None) or ouvrage
    scope_ids = list(
        Ouvrage.objects.filter(
            Q(pk=root_ouvrage.pk) | Q(ouvrage_source_id=root_ouvrage.pk)
        ).values_list('id', flat=True)
    ) or [ouvrage.pk]

    adjacency = {}
    liaisons = LiaisonHydraulique.objects.filter(
        ouvrage_id__in=scope_ids,
        actif=True,
    ).select_related(
        'amont_equipement', 'amont_compteur_tete', 'amont_point_eau',
        'aval_equipement', 'aval_compteur_tete', 'aval_point_eau',
    )
    for liaison in liaisons:
        source_type, source_node = liaison.get_amont_type(), liaison.get_amont_node()
        target_type, target_node = liaison.get_aval_type(), liaison.get_aval_node()
        if source_type and source_node and target_type and target_node:
            adjacency.setdefault(f'{source_type}:{source_node.pk}', set()).add(
                f'{target_type}:{target_node.pk}'
            )

    legacy_links = PointEau.objects.filter(
        ouvrage_id__in=scope_ids,
        compteur_tete_id__isnull=False,
    ).values_list('compteur_tete_id', 'id')
    for compteur_id, point_id in legacy_links:
        adjacency.setdefault(f'compteur:{compteur_id}', set()).add(f'point_eau:{point_id}')

    visited = set()
    meter_ids = set()
    point_ids = set()
    stack = [f'compteur:{compteur.pk}']
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        for target in adjacency.get(current, ()):
            if target.startswith('compteur:'):
                meter_ids.add(target.split(':', 1)[1])
            elif target.startswith('point_eau:'):
                point_ids.add(target.split(':', 1)[1])
            elif target.startswith('equipement:'):
                stack.append(target)

    meters = list(
        CompteurTete.objects.filter(id__in=meter_ids, ouvrage_id__in=scope_ids)
        .select_related('ouvrage').order_by('numerocompteur')
    )
    points = list(
        PointEau.objects.filter(id__in=point_ids, ouvrage_id__in=scope_ids)
        .select_related('parcelle__village').order_by('nomabonne', 'code_point_eau')
    )
    return meters, points


def _allowed_points_queryset(user):
    return PointEau.objects.filter(
        ouvrage__in=_get_scoped_ouvrages_for_releves(user),
        datebranchement__isnull=False,
    ).select_related(
        'ouvrage',
        'compteur_tete',
        'parcelle__village',
    )


def _serialize_point_for_assignment(point):
    village = ''
    if point.parcelle and point.parcelle.village:
        village = point.parcelle.village.nom_village or ''

    return {
        'id': str(point.id),
        'nom': point.nomabonne or '',
        'code': point.code_point_eau or '',
        'village': village,
        'ouvrage_nom': point.ouvrage.nom_ouvrage if point.ouvrage else '',
        'compteur_id': str(point.compteur_tete_id) if point.compteur_tete_id else '',
        'compteur_numero': point.compteur_tete.numerocompteur if point.compteur_tete else '',
    }


def _get_allowed_point_for_compteur(user, compteur, point_id):
    point_id = (point_id or '').strip()
    if not point_id:
        raise ValidationError({'point_id': ["Le point d'eau est obligatoire."]})

    point = get_object_or_404(_allowed_points_queryset(user), id=point_id)
    if _reseau_source_id(point.ouvrage) != _reseau_source_id(compteur.ouvrage):
        raise ValidationError({
            'point_id': ["Le point d'eau doit appartenir au meme ouvrage (ou a son extension AEPG) que le compteur."]
        })
    return point


def _serialize_compteur_option(compteur):
    return {
        'id': str(compteur.id),
        'numero': compteur.numerocompteur,
        'ouvrage_nom': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
        'groupe_troncon': getattr(compteur, 'groupe_troncon', '') or '',
    }


def _build_compteur_points_payload(user, compteur):
    linked_points = list(_linked_points_queryset(compteur))
    available_points = list(
        _allowed_points_queryset(user).filter(
            _ouvrages_du_reseau(compteur.ouvrage),
        ).exclude(
            compteur_tete=compteur,
        ).order_by('nomabonne', 'code_point_eau')[:300]
    )
    target_compteurs = list(
        _allowed_compteurs_queryset(user).filter(
            _ouvrages_du_reseau(compteur.ouvrage),
        ).exclude(
            id=compteur.id,
        ).select_related('ouvrage').order_by('numerocompteur')
    )

    return {
        'compteur': _serialize_compteur_option(compteur),
        'linked_points': [_serialize_point_for_assignment(point) for point in linked_points],
        'available_points': [_serialize_point_for_assignment(point) for point in available_points],
        'target_compteurs': [_serialize_compteur_option(item) for item in target_compteurs],
    }


def _reseau_source_id(ouvrage):
    """Identifiant du réseau : l'ouvrage source si c'est une extension AEPG, sinon l'ouvrage."""
    if not ouvrage:
        return None
    source = getattr(ouvrage, 'ouvrage_source_effectif', None)
    return getattr(source, 'id', None) or getattr(ouvrage, 'id', None)


def _ouvrages_du_reseau(ouvrage):
    """Filtre sur les ouvrages du même réseau (source et extensions AEPG reliées)."""
    reseau_id = _reseau_source_id(ouvrage)
    return Q(ouvrage_id=reseau_id) | Q(ouvrage__ouvrage_source_id=reseau_id)


def _compteurs_du_troncon(compteur):
    """Compteurs de tête qui desservent le même tronçon (même groupe, même réseau), compteur en premier."""
    groupe = (getattr(compteur, 'groupe_troncon', '') or '').strip()
    if not groupe or not compteur.ouvrage_id:
        return [compteur]
    reseau_id = _reseau_source_id(compteur.ouvrage)
    membres = [
        item for item in CompteurTete.objects.select_related('ouvrage').filter(groupe_troncon__iexact=groupe)
        if _reseau_source_id(item.ouvrage) == reseau_id and item.pk != compteur.pk
    ]
    return [compteur] + membres


def _index_a_date(points, jour):
    """Index d'un compteur à une date, interpolé entre deux relevés (prolongé au dernier rythme au-delà)."""
    if not points:
        return None
    if jour <= points[0][0]:
        return points[0][1]
    for (d0, i0), (d1, i1) in zip(points, points[1:]):
        if d0 <= jour <= d1:
            duree = (d1 - d0).days
            return i0 if duree <= 0 else i0 + (i1 - i0) * Decimal((jour - d0).days) / Decimal(duree)
    if len(points) >= 2:
        (d0, i0), (d1, i1) = points[-2], points[-1]
        duree = (d1 - d0).days
        if duree > 0:
            return i1 + (i1 - i0) * Decimal((jour - d1).days) / Decimal(duree)
    return points[-1][1]


def _volume_tete_pour_periode(compteur, date_debut, date_fin):
    """Volume passé par un compteur de tête sur la période exacte, au prorata journalier de ses relevés."""
    if not date_debut or not date_fin or date_debut >= date_fin:
        return Decimal('0')
    points = [
        (item.date_releve, _decimal_or_zero(item.nouvel_index))
        for item in compteur.releves_compteur_tete.order_by('date_releve', 'created_at', 'id')
    ]
    if points and compteur.date_installation and compteur.date_installation < points[0][0]:
        points.insert(0, (compteur.date_installation, _decimal_or_zero(compteur.index_initial)))
    debut = _index_a_date(points, date_debut)
    fin = _index_a_date(points, date_fin)
    if debut is None or fin is None:
        return Decimal('0')
    return max(fin - debut, Decimal('0')).quantize(Decimal('0.01'))


def _volume_tete_troncon(compteur, volume_propre, date_debut, date_fin):
    """Volume de tête du tronçon : le volume du compteur + celui des autres compteurs du même tronçon."""
    autres = Decimal('0')
    for autre in _compteurs_du_troncon(compteur)[1:]:
        autres += _volume_tete_pour_periode(autre, date_debut, date_fin)
    return volume_propre + autres


def _default_calculation_start(date_fin):
    """Periode de repli pour le tout premier releve du compteur de tete."""
    first_day = date_fin.replace(day=1)
    if first_day < date_fin:
        return first_day
    return (first_day - timedelta(days=1)).replace(day=1)


def _first_compteur_calculation_start(compteur, date_fin):
    """Utilise la mise en service comme origine du premier relevé si elle est connue."""
    date_installation = getattr(compteur, 'date_installation', None)
    if date_installation and date_installation < date_fin:
        return date_installation
    return _default_calculation_start(date_fin)


def _downstream_volume_for_period(
    releves,
    date_debut,
    date_fin,
    date_attr='datereleve',
    volume_attr='consommation',
):
    """Estime un volume aval sur la periode par prorata journalier."""
    get_date = lambda item: getattr(item, date_attr)
    get_volume = lambda item: _decimal_or_zero(getattr(item, volume_attr, 0))
    ordered = sorted(releves, key=lambda item: (get_date(item), str(item.id)))
    if not date_debut or not date_fin or date_debut >= date_fin:
        return {
            'volume': Decimal('0'),
            'volume_reel_index': Decimal('0'),
            'nb_releves': 0,
            'date_debut_source': None,
            'date_fin_source': None,
            'estimation_utilisee': False,
            'prorata_utilise': False,
            'methode': 'Periode indisponible',
            'duree_jours': 0,
        }

    target_days = (date_fin - date_debut).days
    exact_dates = {get_date(item) for item in ordered}
    used_releves = set()
    source_dates = []
    total = Decimal('0')
    intervals = []
    source_volumes = {}

    for previous, current in zip(ordered, ordered[1:]):
        previous_date = get_date(previous)
        current_date = get_date(current)
        interval_days = (current_date - previous_date).days
        if interval_days <= 0:
            continue
        # La comparaison reseau porte sur le volume physique lu au compteur,
        # pas sur le volume facture qui peut exclure des volumes sociaux/non factures.
        actual_volume = get_volume(current)
        daily_volume = actual_volume / Decimal(interval_days)
        intervals.append((previous, current, daily_volume, actual_volume))

        overlap_start = max(date_debut, previous_date)
        overlap_end = min(date_fin, current_date)
        overlap_days = (overlap_end - overlap_start).days
        if overlap_days <= 0:
            continue

        total += daily_volume * Decimal(overlap_days)
        used_releves.update((previous.id, current.id))
        source_volumes[current.id] = actual_volume
        source_dates.extend((previous_date, current_date))

    estimation_utilisee = date_debut not in exact_dates or date_fin not in exact_dates
    methode = 'Dates aval identiques'

    if intervals:
        first_previous, first_current, first_daily_volume, first_actual_volume = intervals[0]
        last_previous, last_current, last_daily_volume, last_actual_volume = intervals[-1]

        uncovered_before_end = min(date_fin, get_date(first_previous))
        uncovered_before_days = (uncovered_before_end - date_debut).days
        if uncovered_before_days > 0:
            total += first_daily_volume * Decimal(uncovered_before_days)
            used_releves.update((first_previous.id, first_current.id))
            source_volumes[first_current.id] = first_actual_volume
            source_dates.extend((get_date(first_previous), get_date(first_current)))
            estimation_utilisee = True

        uncovered_after_start = max(date_debut, get_date(last_current))
        uncovered_after_days = (date_fin - uncovered_after_start).days
        if uncovered_after_days > 0:
            total += last_daily_volume * Decimal(uncovered_after_days)
            used_releves.update((last_previous.id, last_current.id))
            source_volumes[last_current.id] = last_actual_volume
            source_dates.extend((get_date(last_previous), get_date(last_current)))
            estimation_utilisee = True

        if estimation_utilisee:
            methode = 'Prorata journalier'
    elif len(ordered) == 1 and date_debut <= get_date(ordered[0]) <= date_fin:
        # Sans deux dates aval, aucun prorata fiable n'est possible. On conserve
        # le volume du releve unique et on signale explicitement la limite.
        only_releve = ordered[0]
        total = get_volume(only_releve)
        source_volumes[only_releve.id] = total
        used_releves.add(only_releve.id)
        source_dates.append(get_date(only_releve))
        estimation_utilisee = True
        methode = 'Estimation limitee (un seul releve aval)'
    elif not ordered:
        methode = 'Aucun releve aval'
    else:
        methode = 'Donnees aval insuffisantes'

    return {
        'volume': total.quantize(Decimal('0.01')),
        'volume_reel_index': sum(source_volumes.values(), Decimal('0')).quantize(Decimal('0.01')),
        'nb_releves': len(used_releves),
        'date_debut_source': min(source_dates) if source_dates else None,
        'date_fin_source': max(source_dates) if source_dates else None,
        'estimation_utilisee': estimation_utilisee,
        'prorata_utilise': methode == 'Prorata journalier',
        'methode': methode,
        'duree_jours': target_days,
    }


class _ContexteAval:
    """Elements mesures en aval d'un compteur de tete et leurs releves, charges UNE fois.

    Le calcul d'une periode (`_breakdown_depuis_contexte`) se fait ensuite en memoire : sans ce
    contexte, chaque periode relancait les memes requetes et rechargeait tous les releves des
    points d'eau aval (504 sur la page avec ~350 releves de tete et ~35 000 releves de points).
    Les releves ne sont lus qu'a la premiere periode calculee (chargement paresseux).
    """

    def __init__(self, compteur):
        self.compteur = compteur
        membres = _compteurs_du_troncon(compteur)
        if len(membres) == 1:
            self.meters, self.points = _get_downstream_measured_elements(compteur)
        else:
            # Plusieurs compteurs de tête sur le même tronçon : on compare à tout l'aval, sans doublon
            # et sans compter un compteur du groupe comme un compteur aval.
            ids_membres = {membre.pk for membre in membres}
            meters, points = {}, {}
            for membre in membres:
                membre_meters, membre_points = _get_downstream_measured_elements(membre)
                meters.update({item.pk: item for item in membre_meters if item.pk not in ids_membres})
                points.update({item.pk: item for item in membre_points})
            self.meters = sorted(meters.values(), key=lambda item: item.numerocompteur or '')
            self.points = sorted(points.values(), key=lambda item: (item.nomabonne or '', item.code_point_eau or ''))
        self._lectures = None

    def lectures(self):
        if self._lectures is None:
            meter_ids = [meter.pk for meter in self.meters]
            point_ids = [point.pk for point in self.points]
            reads_by_meter = {str(meter_id): [] for meter_id in meter_ids}
            reads_by_point = {str(point_id): [] for point_id in point_ids}
            if meter_ids:
                meter_reads = ReleveCompteurTete.objects.filter(
                    compteur_tete_id__in=meter_ids,
                ).select_related('compteur_tete', 'compteur_tete__ouvrage').order_by(
                    'date_releve', 'created_at'
                )
                for releve in meter_reads:
                    reads_by_meter.setdefault(str(releve.compteur_tete_id), []).append(releve)
            if point_ids:
                point_reads = Releve.objects.filter(
                    point_eau_id__in=point_ids,
                ).select_related('point_eau').prefetch_related('segments_consommation').order_by('datereleve')
                for releve in point_reads:
                    reads_by_point.setdefault(str(releve.point_eau_id), []).append(releve)
            self._lectures = (reads_by_meter, reads_by_point)
        return self._lectures


class _ContextesAval:
    """Cache des `_ContexteAval` par compteur, pour la duree d'une requete."""

    def __init__(self):
        self._par_compteur = {}

    def get(self, compteur):
        cle = str(compteur.pk)
        if cle not in self._par_compteur:
            self._par_compteur[cle] = _ContexteAval(compteur)
        return self._par_compteur[cle]


class _CacheCalculs:
    """Memos valables pour UNE requete en LECTURE SEULE (page liste, exports, historique).

    La categorie et le facteur de bande d'un compteur ne dependent que du compteur, mais
    `_serialize_releve` les recalculait a chaque releve (et chacun relancait le calcul aval de toutes
    les periodes : O(R^2) par compteur). Les ecritures (creation, modification) n'activent pas ce cache.
    """

    def __init__(self):
        self.contextes = _ContextesAval()
        self.categories = {}
        self.facteurs = {}


_cache_calculs = contextvars.ContextVar('cache_calculs_compteurs', default=None)


def _avec_cache_calculs(vue):
    """Decorateur : active le cache de calculs pendant une vue en lecture seule."""
    @functools.wraps(vue)
    def enveloppe(*args, **kwargs):
        jeton = _cache_calculs.set(_CacheCalculs())
        try:
            return vue(*args, **kwargs)
        finally:
            _cache_calculs.reset(jeton)
    return enveloppe


def _contextes_courants():
    """Contextes aval de la requete en cours (partages avec le cache), sinon un cache local."""
    cache = _cache_calculs.get()
    return cache.contextes if cache else _ContextesAval()


def _get_downstream_breakdown(compteur, date_debut, date_fin, contexte=None):
    """Volume aval d'un compteur sur une periode. `contexte` evite de relire les memes donnees."""
    if contexte is None:
        cache = _cache_calculs.get()
        contexte = cache.contextes.get(compteur) if cache else _ContexteAval(compteur)
    return _breakdown_depuis_contexte(contexte, date_debut, date_fin)


def _breakdown_depuis_contexte(contexte, date_debut, date_fin):
    meters, points = contexte.meters, contexte.points
    reads_by_meter, reads_by_point = contexte.lectures()

    details = []
    total = Decimal('0')
    for meter in meters:
        estimation = _downstream_volume_for_period(
            reads_by_meter.get(str(meter.pk), []),
            date_debut,
            date_fin,
            date_attr='date_releve',
            volume_attr='volume_tete',
        )
        total += estimation['volume']
        details.append({
            'id': str(meter.pk),
            'type': 'compteur',
            'type_label': 'Compteur de tête',
            'nom': meter.numerocompteur or 'Compteur sans numéro',
            'code': '',
            'village': meter.ouvrage.nom_ouvrage if meter.ouvrage else '',
            'nb_releves': estimation['nb_releves'],
            'volume_aval': float(estimation['volume']),
            'volume_reel_index': float(estimation['volume_reel_index']),
            'date_debut_source': estimation['date_debut_source'].strftime('%d/%m/%Y') if estimation['date_debut_source'] else '',
            'date_fin_source': estimation['date_fin_source'].strftime('%d/%m/%Y') if estimation['date_fin_source'] else '',
            'estimation_utilisee': estimation['estimation_utilisee'],
            'prorata_utilise': estimation['prorata_utilise'],
            'methode_estimation': estimation['methode'],
        })

    for point in points:
        village = point.parcelle.village.nom_village if point.parcelle and point.parcelle.village else ''
        estimation = _downstream_volume_for_period(
            reads_by_point.get(str(point.pk), []),
            date_debut,
            date_fin,
            volume_attr='volume_physique',
        )
        total += estimation['volume']
        details.append({
            'id': str(point.pk),
            'type': 'point_eau',
            'type_label': "Point d'eau",
            'nom': point.nomabonne or 'Abonné sans nom',
            'code': point.code_point_eau or '',
            'village': village,
            'nb_releves': estimation['nb_releves'],
            'volume_aval': float(estimation['volume']),
            'volume_reel_index': float(estimation['volume_reel_index']),
            'date_debut_source': estimation['date_debut_source'].strftime('%d/%m/%Y') if estimation['date_debut_source'] else '',
            'date_fin_source': estimation['date_fin_source'].strftime('%d/%m/%Y') if estimation['date_fin_source'] else '',
            'estimation_utilisee': estimation['estimation_utilisee'],
            'prorata_utilise': estimation['prorata_utilise'],
            'methode_estimation': estimation['methode'],
        })

    return total.quantize(Decimal('0.01')), details


def _get_previous_releve(compteur, date_releve, exclude_id=None):
    queryset = ReleveCompteurTete.objects.filter(
        compteur_tete=compteur,
        date_releve__lt=date_releve,
    ).order_by('-date_releve', '-created_at')
    if exclude_id:
        queryset = queryset.exclude(id=exclude_id)
    return queryset.first()


def _date_debut_calcul_en_memoire(compteur, releve, dates_triees):
    """Debut de la periode d'un releve, sans requete : meme resultat que `_get_previous_releve`.

    `dates_triees` = dates de releve du compteur, triees. On prend la date strictement anterieure la
    plus recente ; sans elle, la mise en service (ou le premier du mois) comme pour le 1er releve.
    """
    i = bisect.bisect_left(dates_triees, releve.date_releve)
    if i > 0:
        return dates_triees[i - 1]
    return _first_compteur_calculation_start(compteur, releve.date_releve)


def _get_next_releve(compteur, date_releve, exclude_id=None):
    queryset = ReleveCompteurTete.objects.filter(
        compteur_tete=compteur,
        date_releve__gt=date_releve,
    ).order_by('date_releve', 'created_at')
    if exclude_id:
        queryset = queryset.exclude(id=exclude_id)
    return queryset.first()


def _build_snapshot(compteur, date_releve, nouvel_index, exclude_releve_id=None):
    ancien_releve = _get_previous_releve(compteur, date_releve, exclude_id=exclude_releve_id)
    ancien_index = _decimal_or_zero(ancien_releve.nouvel_index if ancien_releve else compteur.index_initial)

    if nouvel_index < ancien_index:
        raise ValidationError({
            'nouvel_index': "Le nouvel index doit etre superieur ou egal a l'index precedent."
        })

    prochain_releve = _get_next_releve(compteur, date_releve, exclude_id=exclude_releve_id)
    if prochain_releve and _decimal_or_zero(prochain_releve.nouvel_index) < nouvel_index:
        raise ValidationError({
            'nouvel_index': (
                "Le nouvel index est incompatible avec le releve suivant du "
                f"{prochain_releve.date_releve.strftime('%d/%m/%Y')}."
            )
        })

    date_debut_calcul = (
        ancien_releve.date_releve
        if ancien_releve else
        _first_compteur_calculation_start(compteur, date_releve)
    )
    volume_propre = nouvel_index - ancien_index
    volume_tete = _volume_tete_troncon(compteur, volume_propre, date_debut_calcul, date_releve)
    volume_aval, points_details = _get_downstream_breakdown(compteur, date_debut_calcul, date_releve)
    ecart_volume = volume_tete - volume_aval

    return {
        'ancien_index': ancien_index,
        'volume_tete_propre': volume_propre,
        'nb_compteurs_troncon': len(_compteurs_du_troncon(compteur)),
        'volume_tete': volume_tete,
        'volume_aval': volume_aval,
        'ecart_volume': ecart_volume,
        'nb_points_eau_aval': len(points_details),
        'points_details': points_details,
        'date_debut_calcul': date_debut_calcul,
        'date_fin_calcul': date_releve,
        'aval_estime': any(detail['estimation_utilisee'] for detail in points_details),
    }


def _classify_volume_gap(ecart, volume_tete):
    """Conserve le classement historique et calcule l'ancien indicateur absolu."""
    ecart = _decimal_or_zero(ecart)
    volume_tete = _decimal_or_zero(volume_tete)
    ecart_percent = Decimal('0')
    if abs(volume_tete) > 0:
        ecart_percent = (abs(ecart) / abs(volume_tete)) * Decimal('100')

    severity = 'good'
    if ecart_percent > Decimal('20'):
        severity = 'critical'
    elif ecart_percent > Decimal('10'):
        severity = 'investigate'
    elif ecart_percent >= Decimal('5'):
        severity = 'acceptable'

    return severity, ecart, volume_tete, ecart_percent


def _get_releve_gap_classification(releve):
    """Return the canonical head-meter gap class used by pages and widgets."""
    return _classify_volume_gap(releve.ecart_volume, releve.volume_tete)


def _serialize_releve(releve, downstream_data=None, bande_calage=None):
    date_debut_calcul = getattr(releve, 'date_debut_calcul', None)
    if not date_debut_calcul:
        previous = _get_previous_releve(releve.compteur_tete, releve.date_releve, exclude_id=releve.id)
        date_debut_calcul = (
            previous.date_releve
            if previous else
            _first_compteur_calculation_start(releve.compteur_tete, releve.date_releve)
        )

    if downstream_data is None:
        downstream_data = _get_downstream_breakdown(
            releve.compteur_tete,
            date_debut_calcul,
            releve.date_releve,
        )
    volume_aval, downstream_details = downstream_data
    volume_tete = _decimal_or_zero(releve.volume_tete)
    ecart = volume_tete - volume_aval
    severity, ecart, volume_tete, ecart_percent = _classify_volume_gap(ecart, volume_tete)
    explication = (releve.explication_ecart or '').strip()
    explication_required_ancien = _gap_explanation_required(ecart, volume_tete=volume_tete) and not explication

    seuil_modele = _seuil_modele_du_compteur(releve.compteur_tete)
    duree_jours = max((releve.date_releve - date_debut_calcul).days, 1)
    periode = sc.Periode(
        date_fin=releve.date_releve,
        jours=duree_jours,
        volume_tete=float(volume_tete),
        volume_aval=float(volume_aval),
        a_verifier=releve.a_verifier,
        nb_points=len(downstream_details),
    )
    classement = sc.classer_periode(periode, svc_seuils.seuil_pour_classement(seuil_modele))
    ecart_signe = sc.ecart_signe(float(volume_tete), float(volume_aval))
    reference = float(seuil_modele.ecart_reference) if seuil_modele and seuil_modele.ecart_reference is not None else None
    tolerance = float(seuil_modele.tolerance) if seuil_modele and seuil_modele.tolerance is not None else None
    seuil_valide = bool(seuil_modele and seuil_modele.mode == 'valide')
    categorie = _categorie_compteur(releve.compteur_tete, _seuils_m3_jour())[0]
    # Explication obligatoire uniquement pour les ruptures, via une cause de la liste
    explication_required = sc.explication_requise(classement) and not releve.cause_ecart
    nb_points = len(downstream_details)
    rendement_brut = sc.rendement_brut(float(volume_tete), float(volume_aval))
    borne_basse_l_point_jour = borne_haute_l_point_jour = None
    if (
        seuil_valide and categorie in (sc.STABLE, sc.ECART_STRUCTUREL)
        and reference is not None and tolerance is not None
    ):
        facteur = _facteur_bande_compteur(
            releve.compteur_tete,
            {str(releve.pk): nb_points},
        )
        if facteur is not None and facteur > 0:
            borne_basse_l_point_jour = (reference - tolerance) * facteur
            borne_haute_l_point_jour = (reference + tolerance) * facteur
    rendement_cale_data = sc.calculer_rendement_cale(
        periode, categorie, borne_basse_l_point_jour, borne_haute_l_point_jour,
    )
    conclusion = sc.conclure_periode(
        periode, svc_seuils.seuil_pour_classement(seuil_modele), nb_points, _seuils_m3_jour(),
    )
    m3_jour = sc.m3_par_jour(float(volume_tete), duree_jours)
    m3_point_jour = sc.m3_par_point_jour(float(volume_tete), duree_jours, nb_points)
    styles = NIVEAU_STYLES[conclusion.niveau]

    return {
        'id': str(releve.id),
        'compteur_id': str(releve.compteur_tete_id),
        'compteur_numero': releve.compteur_tete.numerocompteur,
        'ouvrage_id': str(releve.compteur_tete.ouvrage_id) if releve.compteur_tete.ouvrage_id else '',
        'ouvrage_nom': releve.compteur_tete.ouvrage.nom_ouvrage if releve.compteur_tete.ouvrage else '',
        'date_releve': releve.date_releve.strftime('%Y-%m-%d'),
        'date_releve_display': releve.date_releve.strftime('%d/%m/%Y'),
        'date_debut_calcul': date_debut_calcul.strftime('%Y-%m-%d'),
        'date_debut_calcul_display': date_debut_calcul.strftime('%d/%m/%Y'),
        'date_fin_calcul': releve.date_releve.strftime('%Y-%m-%d'),
        'date_fin_calcul_display': releve.date_releve.strftime('%d/%m/%Y'),
        'duree_calcul_jours': max((releve.date_releve - date_debut_calcul).days, 0),
        'ancien_index': float(_decimal_or_zero(releve.ancien_index)),
        'nouvel_index': float(_decimal_or_zero(releve.nouvel_index)),
        'volume_tete': float(volume_tete),
        'volume_aval': float(volume_aval),
        'ecart_volume': float(ecart),
        'ecart_percent': float(ecart_percent),
        'ecart_percent_rounded': int(round(float(ecart_percent))),
        'ecart_progress_percent': min(int(round(float(ecart_percent))), 100),
        'severity': severity,
        'ecart_percent_display': sc.formater_pourcentage(float(ecart_percent)),
        'ecart_relatif': ecart_signe,
        'ecart_relatif_display': sc.formater_pourcentage(ecart_signe),
        'rendement_brut': rendement_brut,
        'rendement_brut_display': sc.formater_pourcentage(rendement_brut),
        'rendement_cale_data': rendement_cale_data,
        'rendement_calable': rendement_cale_data['calable'],
        'classement': classement,
        'classement_label': CLASSEMENT_LABELS[classement],
        'm3_jour': m3_jour,
        'm3_point_jour': m3_point_jour,
        'ecart_m3_jour': sc.m3_par_jour(float(ecart), duree_jours),
        'ecart_m3_point_jour': sc.m3_par_point_jour(float(ecart), duree_jours, nb_points),
        'ecart_l_jour': _en_litres(sc.m3_par_jour(float(ecart), duree_jours)),
        'ecart_l_point_jour': _en_litres(sc.m3_par_point_jour(float(ecart), duree_jours, nb_points)),
        'exces_l_jour': _en_litres(conclusion.exces_m3_jour),
        'exces_l_point_jour': _en_litres(conclusion.exces_m3_point_jour),
        'exces_m3_jour': conclusion.exces_m3_jour,
        'exces_m3_point_jour': conclusion.exces_m3_point_jour,
        'niveau': conclusion.niveau,
        'niveau_label': NIVEAU_LABELS[conclusion.niveau],
        'niveau_badge': styles['badge'],
        'niveau_text': styles['text'],
        'niveau_progress': styles['progress'],
        'niveau_sens': {'tete': 'exces en tete', 'aval': 'exces en aval'}.get(conclusion.sens, '')
        if conclusion.niveau in (sc.ACCEPTABLE, sc.INVESTIGUER, sc.ANORMAL) else '',
        'ecart_signe': ecart_signe,
        'ecart_signe_display': sc.formater_pourcentage(ecart_signe),
        'categorie': categorie,
        'categorie_label': CATEGORIE_LABELS.get(categorie, categorie),
        'seuil_valide': seuil_valide,
        'ecart_reference': reference,
        'tolerance': tolerance,
        'bande_min': None if reference is None or tolerance is None else reference - tolerance,
        'bande_max': None if reference is None or tolerance is None else reference + tolerance,
        'cause_ecart': releve.cause_ecart or '',
        'cause_ecart_label': CAUSE_LABELS.get(releve.cause_ecart, ''),
        'a_verifier': releve.a_verifier,
        'afficher_ancien': _afficher_ancien_classement(),
        'explication_required_ancien': explication_required_ancien,
        'nb_points_eau_aval': len(downstream_details),
        'nb_compteurs_aval': sum(1 for detail in downstream_details if detail.get('type') == 'compteur'),
        'nb_points_terminaux_aval': sum(1 for detail in downstream_details if detail.get('type') == 'point_eau'),
        'nb_points_eau_aval_enregistre': int(releve.nb_points_eau_aval or 0),
        'nb_elements_mesures_aval': len(downstream_details),
        'borne_basse_l_point_jour': borne_basse_l_point_jour,
        'borne_haute_l_point_jour': borne_haute_l_point_jour,
        'offset_l_point_jour': rendement_cale_data['offset_l_point_jour'],
        'bande_basse_calee': rendement_cale_data['bande_basse_calee'],
        'bande_haute_calee': rendement_cale_data['bande_haute_calee'],
        'ecart_l_point_jour_cale': rendement_cale_data['ecart_l_point_jour_cale'],
        'volume_tete_cale': rendement_cale_data['volume_tete_cale'],
        'rendement_cale': rendement_cale_data['rendement_cale'],
        'rendement_cale_display': (
            sc.formater_pourcentage(rendement_cale_data['rendement_cale'])
            if rendement_cale_data['calable'] else 'non calé'
        ),
        'explication_ecart': releve.explication_ecart or '',
        'has_significant_gap': abs(ecart) > GAP_SIGNIFICANCE_THRESHOLD,
        'explication_required': explication_required,
        'updated_at': releve.updated_at.strftime('%d/%m/%Y %H:%M') if releve.updated_at else '',
    }


def _serialize_changement_compteur(changement):
    ancien = changement.ancien_compteur
    nouveau = changement.nouveau_compteur
    ouvrage = ancien.ouvrage if ancien else None
    auteur = changement.created_by
    return {
        'id': str(changement.id),
        'date_changement': changement.date_changement.strftime('%Y-%m-%d'),
        'date_changement_display': changement.date_changement.strftime('%d/%m/%Y'),
        'ouvrage_nom': ouvrage.nom_ouvrage if ouvrage else '',
        'ancien_compteur_id': str(changement.ancien_compteur_id),
        'ancien_compteur_numero': ancien.numerocompteur,
        'nouveau_compteur_id': str(changement.nouveau_compteur_id),
        'nouveau_compteur_numero': nouveau.numerocompteur,
        'index_retrait': float(changement.index_retrait),
        'index_initial_nouveau': float(changement.index_initial_nouveau),
        'motif': changement.motif,
        'motif_display': changement.get_motif_display(),
        'explication': changement.explication,
        'nb_points_transferes': changement.nb_points_transferes,
        'effectue_par': auteur.get_full_name() or auteur.get_username() if auteur else '',
        'created_at': changement.created_at.strftime('%d/%m/%Y %H:%M') if changement.created_at else '',
    }


def _resequence_releves(compteur):
    releves = list(
        ReleveCompteurTete.objects.filter(compteur_tete=compteur).order_by('date_releve', 'created_at', 'id')
    )

    previous_index = _decimal_or_zero(compteur.index_initial)
    previous_date = None
    changed = []
    now_value = timezone.now()

    for releve in releves:
        nouvel_index = _decimal_or_zero(releve.nouvel_index)
        if nouvel_index < previous_index:
            raise ValidationError(
                f"Le releve du {releve.date_releve.strftime('%d/%m/%Y')} est inferieur a l'index precedent."
            )

        date_debut_calcul = previous_date or _first_compteur_calculation_start(compteur, releve.date_releve)
        volume_aval, points_details = _get_downstream_breakdown(
            compteur,
            date_debut_calcul,
            releve.date_releve,
        )
        releve.ancien_index = previous_index
        releve.volume_tete = _volume_tete_troncon(
            compteur, nouvel_index - previous_index, date_debut_calcul, releve.date_releve
        )
        releve.volume_aval = volume_aval
        releve.ecart_volume = releve.volume_tete - volume_aval
        releve.nb_points_eau_aval = len(points_details)
        releve.updated_at = now_value
        changed.append(releve)
        previous_index = nouvel_index
        previous_date = releve.date_releve

    if changed:
        ReleveCompteurTete.objects.bulk_update(
            changed,
            ['ancien_index', 'volume_tete', 'volume_aval', 'ecart_volume', 'nb_points_eau_aval', 'updated_at'],
        )


def _gap_explanation_required(ecart_volume, volume_tete=None):
    ecart = abs(_decimal_or_zero(ecart_volume))
    if ecart <= GAP_SIGNIFICANCE_THRESHOLD:
        return False

    volume_tete_decimal = abs(_decimal_or_zero(volume_tete))
    if volume_tete_decimal <= 0:
        return True

    gap_percent = (ecart / volume_tete_decimal) * Decimal('100')
    return gap_percent > GAP_PERCENT_TOLERANCE


def _validate_cause_rupture(compteur, date_releve, snapshot, cause, explication):
    """Une cause (liste fermee) n'est exigee que si la periode est une rupture.

    Retourne (cause, explication). Le texte libre n'est requis que pour la cause "autre".
    """
    cause = (cause or '').strip()
    explication = (explication or '').strip() or None
    if cause and cause not in CAUSE_LABELS:
        raise ValidationError({'cause_ecart': "Cause inconnue."})
    if cause == 'autre' and not explication:
        raise ValidationError({'explication_ecart': "Precisez la cause (texte libre) lorsque vous choisissez Autre."})
    periode = sc.Periode(
        date_fin=date_releve,
        jours=max((date_releve - snapshot['date_debut_calcul']).days, 1),
        volume_tete=float(snapshot['volume_tete']),
        volume_aval=float(snapshot['volume_aval']),
    )
    classement = sc.classer_periode(
        periode, svc_seuils.seuil_pour_classement(_seuil_modele_du_compteur(compteur))
    )
    if sc.explication_requise(classement) and not cause:
        raise ValidationError({'cause_ecart': "Rupture detectee : indiquez la cause (fuite, point non rattache, ...)."})
    return cause, explication


def _validate_gap_explanation(ecart_volume, explication, volume_tete=None, require_explanation=True):
    explication = (explication or '').strip()
    if require_explanation and _gap_explanation_required(ecart_volume, volume_tete=volume_tete) and not explication:
        raise ValidationError({
            'explication_ecart': "Une explication est requise lorsque l'ecart depasse 10%."
        })
    return explication or None


def _validation_errors(exc):
    if hasattr(exc, 'message_dict'):
        return exc.message_dict
    return {'__all__': list(getattr(exc, 'messages', [str(exc)]))}


def _selected_ouvrage_from_request(user, ouvrage_id=None):
    ouvrages = _get_scoped_ouvrages_for_releves(user)

    if ouvrage_id:
        selected_ouvrage = get_object_or_404(ouvrages, pk=ouvrage_id)
    else:
        selected_ouvrage = None
    return ouvrages, selected_ouvrage


def _ids_uuid(valeur):
    """Liste d'identifiants UUID valides extraite d'une chaine « a,b,c » (les autres valeurs sont ignorees)."""
    ids = []
    for brut in (valeur or '').split(','):
        try:
            ident = str(uuid.UUID(brut.strip()))
        except ValueError:
            continue
        if ident not in ids:
            ids.append(ident)
    return ids


def _get_compteur_from_request(user, compteur_id):
    compteur_id = (compteur_id or '').strip()
    if not compteur_id:
        raise ValidationError({'compteur_id': ["Le compteur est obligatoire."]})
    return get_object_or_404(_allowed_compteurs_queryset(user), id=compteur_id)


@login_required
@_avec_cache_calculs
def compteurs_releves_export_csv(request, ouvrage_id=None):
    """Export CSV des releves visibles par l'utilisateur, sans modifier la base."""
    ouvrages, selected_ouvrage = _selected_ouvrage_from_request(request.user, ouvrage_id=ouvrage_id)
    if not selected_ouvrage:
        requested_ids = _ids_uuid(request.GET.get('ouvrages'))
        allowed = list(ouvrages.filter(pk__in=requested_ids)) if requested_ids else []
        selected_ouvrage_ids = [str(o.pk) for o in allowed]
    else:
        selected_ouvrage_ids = [str(selected_ouvrage.pk)]

    compteurs = list(_allowed_compteurs_queryset(request.user).select_related('ouvrage', 'seuil').prefetch_related(
        'releves_compteur_tete'
    ))
    if selected_ouvrage:
        compteurs = [c for c in compteurs if c.ouvrage_id == selected_ouvrage.pk]
    elif selected_ouvrage_ids:
        compteurs = [c for c in compteurs if str(c.ouvrage_id) in selected_ouvrage_ids]
    compteur_ids = _ids_uuid(request.GET.get('compteur'))
    if compteur_ids:
        compteurs = [c for c in compteurs if str(c.pk) in compteur_ids]
    elif not selected_ouvrage_ids:
        # Sans sélection explicite d'ouvrage, garder le même comportement que la page :
        # exporter le périmètre des compteurs autorisés.
        selected_ouvrage_ids = [str(o.pk) for o in ouvrages]
        compteurs = [c for c in compteurs if str(c.ouvrage_id) in selected_ouvrage_ids]
    releves = ReleveCompteurTete.objects.select_related(
        'compteur_tete', 'compteur_tete__ouvrage', 'compteur_tete__seuil'
    ).filter(compteur_tete__in=compteurs).order_by('compteur_tete__ouvrage__nom_ouvrage',
                                                   'compteur_tete__numerocompteur', 'date_releve')
    downstream_data_by_releve = {}
    initial_ids = _get_initial_releve_ids(releves)
    writer_response = HttpResponse(content_type='text/csv; charset=utf-8')
    writer_response['Content-Disposition'] = 'attachment; filename="releves_compteurs_tete.csv"'
    writer_response.write('\ufeff')
    writer = csv.writer(writer_response, delimiter=';')
    entetes_csv = [
        'Ouvrage', 'Compteur', 'Catégorie', 'Début période', 'Fin période', 'Durée (jours)',
        'Nombre d’éléments aval sur la période', 'Nombre d’éléments aval actuels',
        'Compteurs aval sur la période', 'Compteurs aval actuels', 'Points terminaux sur la période', 'Points terminaux actuels',
        'Index ancien', 'Index nouveau', 'Volume tête (m³)', 'Volume aval (m³)', 'Écart (m³)',
        'Écart L/j', 'Écart L/pt/j', 'Écart relatif (%)', 'Rendement brut (%)',
        'Rendement calé (relatif) (%)', 'Offset (L/pt/j)', 'Bande calée basse (L/pt/j)',
        'Bande calée haute (L/pt/j)', 'Écart calé (L/pt/j)', 'Volume tête calé (m³)',
        'Classement', 'Conclusion', 'Nombre de relevés valides pour la norme',
        'Premier relevé valide', 'Dernier relevé valide', 'Durée de série (mois)',
        'Rendement brut médian compteur (%)', 'Rendement calé médian compteur (%)',
        'Rendement brut médian ouvrage (%)', 'Rendement calé médian ouvrage (%)',
        'Nombre de compteurs ouvrage', 'Nombre de relevés ouvrage',
        'Sous-comptage tête probable', 'Rattachement ou compteur à vérifier',
        'Cause écart', 'Explication', 'Statut relevé',
    ]
    writer.writerow(entetes_csv)
    downstream_counts = {}
    downstream_counts_by_compteur = {}
    downstream_elements_now = {}
    for compteur in compteurs:
        compteurs_aval, points_aval = _get_downstream_measured_elements(compteur)
        compteur_id = str(compteur.pk)
        downstream_elements_now[compteur_id] = (compteurs_aval, points_aval)
        downstream_counts[compteur_id] = len(compteurs_aval) + len(points_aval)
        downstream_counts_by_compteur[compteur_id] = {
            'compteurs': len(compteurs_aval),
            'points': len(points_aval),
        }
    releves = releves.exclude(id__in=initial_ids) if initial_ids else releves
    all_by_compteur = {}
    for compteur in compteurs:
        all_by_compteur[str(compteur.pk)] = list(
            compteur.releves_compteur_tete.order_by('date_releve', 'created_at')
        )
    parametres_conclusions = _seuils_m3_jour()
    details_par_compteur = {}
    series_stats_par_compteur = {}
    nombre_elements_par_compteur = {}
    for compteur in compteurs:
        compteur_id = str(compteur.pk)
        history = all_by_compteur.get(compteur_id, [])
        detail_map = {}
        nombre_elements_par_releve = {}
        valid_dates = []
        for previous, current in zip(history, history[1:]):
            releve_key = str(current.pk)
            downstream_data = downstream_data_by_releve.get(releve_key)
            if downstream_data is None:
                downstream_data = _get_downstream_breakdown(
                    compteur, previous.date_releve, current.date_releve,
                )
                downstream_data_by_releve[releve_key] = downstream_data
            details = downstream_data[1]
            detail_map[releve_key] = details
            nombre_elements = len(details)
            nombre_elements_par_releve[releve_key] = nombre_elements
            periode = sc.Periode(
                date_fin=current.date_releve,
                jours=max((current.date_releve - previous.date_releve).days, 1),
                volume_tete=float(current.volume_tete or 0),
                volume_aval=float(current.volume_aval or 0),
                a_verifier=current.a_verifier,
                nb_points=nombre_elements,
            )
            if sc.periode_valide(periode):
                valid_dates.append(current.date_releve)
        details_par_compteur[compteur_id] = detail_map
        nombre_elements_par_compteur[compteur_id] = nombre_elements_par_releve
        series_stats_par_compteur[compteur_id] = {
            'nb_releves_valides_norme': len(valid_dates),
            'premier_releve_valide': valid_dates[0].strftime('%d/%m/%Y') if valid_dates else '',
            'dernier_releve_valide': valid_dates[-1].strftime('%d/%m/%Y') if valid_dates else '',
            'duree_serie_mois': (
                max(0, (valid_dates[-1].year - valid_dates[0].year) * 12 +
                    valid_dates[-1].month - valid_dates[0].month)
                if valid_dates else 0
            ),
        }
    categories_par_compteur = {
        str(compteur.pk): _categorie_compteur(
            compteur, parametres_conclusions, details_par_compteur.get(str(compteur.pk), {}),
        )
        for compteur in compteurs
    }
    bandes_calage_par_compteur = {}
    for compteur in compteurs:
        compteur_id = str(compteur.pk)
        categorie = categories_par_compteur.get(compteur_id, (sc.JAMAIS_RELEVE, 'auto'))[0]
        seuil_modele = _seuil_modele_du_compteur(compteur)
        nombre_elements_par_releve = nombre_elements_par_compteur.get(compteur_id, {})
        facteur = _facteur_bande_compteur(compteur, nombre_elements_par_releve)
        borne_basse = borne_haute = None
        if (
            seuil_modele and seuil_modele.mode == 'valide'
            and categorie in (sc.STABLE, sc.ECART_STRUCTUREL)
            and seuil_modele.ecart_reference is not None and seuil_modele.tolerance is not None
            and facteur is not None and facteur > 0
        ):
            reference = float(seuil_modele.ecart_reference)
            tolerance = float(seuil_modele.tolerance)
            borne_basse = (reference - tolerance) * facteur
            borne_haute = (reference + tolerance) * facteur
        bandes_calage_par_compteur[compteur_id] = (borne_basse, borne_haute)
    stats_par_compteur = {}
    stats_par_ouvrage = {}
    for compteur in compteurs:
        compteur_id = str(compteur.pk)
        historique = all_by_compteur.get(compteur_id, [])
        bruts = [
            sc.rendement_brut(float(item.volume_tete or 0), float(item.volume_aval or 0))
            for item in historique[1:]
        ]
        bruts = [value for value in bruts if value is not None]
        categorie = categories_par_compteur.get(compteur_id, (sc.JAMAIS_RELEVE, 'auto'))[0]
        borne_basse, borne_haute = bandes_calage_par_compteur.get(compteur_id, (None, None))
        cales = []
        for previous, current in zip(historique, historique[1:]):
            downstream_data = downstream_data_by_releve.get(str(current.pk))
            if downstream_data is None:
                downstream_data = _get_downstream_breakdown(
                    compteur, previous.date_releve, current.date_releve,
                )
                downstream_data_by_releve[str(current.pk)] = downstream_data
            periode = sc.Periode(
                date_fin=current.date_releve,
                jours=max((current.date_releve - previous.date_releve).days, 1),
                volume_tete=float(current.volume_tete or 0),
                volume_aval=float(current.volume_aval or 0),
                a_verifier=current.a_verifier,
                nb_points=len(downstream_data[1]),
            )
            calage = sc.calculer_rendement_cale(periode, categorie, borne_basse, borne_haute)
            if calage['rendement_cale'] is not None:
                cales.append(calage['rendement_cale'])
        stats_par_compteur[compteur_id] = {
            'rendement_brut_mediane': statistics.median(bruts) if bruts else None,
            'rendement_cale_mediane': statistics.median(cales) if cales else None,
            'nb_releves': max(len(historique) - 1, 0),
        }
        ouvrage_id = str(compteur.ouvrage_id or '')
        ouvrage_stats = stats_par_ouvrage.setdefault(ouvrage_id, {
            'rendements_bruts': [], 'rendements_cales': [], 'nb_compteurs': 0, 'nb_releves': 0,
        })
        ouvrage_stats['nb_compteurs'] += 1
        ouvrage_stats['nb_releves'] += max(len(historique) - 1, 0)
        ouvrage_stats['rendements_bruts'].extend(bruts)
        ouvrage_stats['rendements_cales'].extend(cales)
    for stats in stats_par_ouvrage.values():
        stats['rendement_brut_mediane'] = (
            statistics.median(stats['rendements_bruts']) if stats['rendements_bruts'] else None
        )
        stats['rendement_cale_mediane'] = (
            statistics.median(stats['rendements_cales']) if stats['rendements_cales'] else None
        )
    rows_by_compteur = {}
    details_by_releve = {}
    classement_filter = (request.GET.get('classement') or '').strip()
    categorie_filter = (request.GET.get('categorie') or '').strip()
    niveau_filter = (request.GET.get('niveau') or '').strip()
    if niveau_filter not in NIVEAU_LABELS:
        niveau_filter = ''
    suivi_filter = (request.GET.get('suivi') or '').strip()
    if suivi_filter not in SUIVI_FILTRES:
        suivi_filter = ''
    ecart_filter = (request.GET.get('ecart_releve') or '').strip()
    sans_seuil = request.GET.get('sans_seuil') == '1'
    for releve in releves:
        previous = next((item for item in all_by_compteur.get(str(releve.compteur_tete_id), [])
                         if item.date_releve < releve.date_releve), None)
        date_debut = previous.date_releve if previous else _first_compteur_calculation_start(
            releve.compteur_tete, releve.date_releve,
        )
        releve_key = str(releve.pk)
        downstream_data = downstream_data_by_releve.get(releve_key)
        if downstream_data is None:
            downstream_data = _get_downstream_breakdown(
                releve.compteur_tete, date_debut, releve.date_releve,
            )
            downstream_data_by_releve[releve_key] = downstream_data
        details_by_releve[releve_key] = downstream_data[1]
        serie = series_stats_par_compteur.get(str(releve.compteur_tete_id), {})
        borne_basse, borne_haute = bandes_calage_par_compteur.get(
            str(releve.compteur_tete_id), (None, None),
        )

        row = _serialize_releve(
            releve,
            downstream_data=downstream_data,
            bande_calage=(borne_basse, borne_haute),
        )
        row.update(serie)
        if classement_filter in CLASSEMENT_LABELS and row['classement'] != classement_filter:
            continue
        categorie = categories_par_compteur.get(row['compteur_id'], (sc.JAMAIS_RELEVE, 'auto'))[0]
        if categorie_filter in CATEGORIE_LABELS and categorie != categorie_filter:
            continue
        if niveau_filter in NIVEAU_LABELS and row['niveau'] != niveau_filter:
            continue
        if suivi_filter:
            cible = '' if suivi_filter == 'inconnu' else suivi_filter
            if row.get('suivi_niveau') != cible:
                continue
        if sans_seuil and row.get('seuil_valide'):
            continue
        if ecart_filter == 'a_expliquer' and not row.get('explication_required'):
            continue
        if ecart_filter == 'a_investiguer' and row.get('severity') != 'investigate':
            continue
        if ecart_filter == 'anormal' and row.get('severity') != 'critical':
            continue
        rows_by_compteur.setdefault(row['compteur_id'], []).append(row)
    for compteur_id, rows in rows_by_compteur.items():
        compteur = next(c for c in compteurs if str(c.pk) == compteur_id)
        categorie = categories_par_compteur.get(compteur_id, (sc.JAMAIS_RELEVE, 'auto'))[0]
        borne_basse, borne_haute = bandes_calage_par_compteur.get(compteur_id, (None, None))
        serie = series_stats_par_compteur.get(compteur_id, {})
        history = all_by_compteur.get(compteur_id, [])
        details_by_releve = details_par_compteur.get(compteur_id, {})
        rendements = [
            sc.rendement_brut(float(r.volume_tete or 0), float(r.volume_aval or 0))
            for previous, r in zip(history, history[1:])
        ]
        rendements = [value for value in rendements if value is not None]
        mediane = statistics.median(rendements) if rendements else None
        sous_comptage = bool(rendements and sum(v > 100 for v in rendements) / len(rendements) > .5)
        verifier = bool(mediane is not None and mediane > 150)
        compteur_stats = stats_par_compteur.get(compteur_id, {})
        mediane = compteur_stats.get('rendement_brut_mediane')
        mediane_calee = compteur_stats.get('rendement_cale_mediane')
        ouvrage_stats = stats_par_ouvrage.get(str(compteur.ouvrage_id or ''), {})
        nb_compteurs_ouvrage = ouvrage_stats.get('nb_compteurs', 0)
        nb_releves_ouvrage = ouvrage_stats.get('nb_releves', 0)
        mediane_brute_ouvrage = ouvrage_stats.get('rendement_brut_mediane')
        mediane_calee_ouvrage = ouvrage_stats.get('rendement_cale_mediane')
        for row in rows:
            row.update(serie)
            row['nb_points_eau_aval_actuel'] = downstream_counts.get(compteur_id, 0)
            row['borne_basse_l_point_jour'] = borne_basse
            row['borne_haute_l_point_jour'] = borne_haute
            details_periode = details_by_releve.get(row['id'], [])
            row['nb_compteurs_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'compteur')
            row['nb_points_terminaux_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'point_eau')
            row['nb_elements_mesures_aval'] = len(details_periode)
            row['nb_compteurs_aval_actuel'] = downstream_counts_by_compteur.get(compteur_id, {}).get('compteurs', 0)
            row['nb_points_terminaux_aval_actuel'] = downstream_counts_by_compteur.get(compteur_id, {}).get('points', 0)
            periode = sc.Periode(
                date_fin=date.fromisoformat(row['date_fin_calcul']),
                jours=max(row['duree_calcul_jours'], 1),
                volume_tete=row['volume_tete'], volume_aval=row['volume_aval'],
                nb_points=row['nb_elements_mesures_aval'],
            )
            calage = sc.calculer_rendement_cale(periode, categorie, borne_basse, borne_haute)
            row.update(calage)
            row['rendement_cale'] = calage['rendement_cale']
            row['rendement_cale_display'] = (
                sc.formater_pourcentage(calage['rendement_cale']) if calage['calable'] else 'non calé'
            )
            row['categorie'] = categorie
            row['rendement_calable'] = calage['calable']
            row['sous_comptage_tete_probable'] = sous_comptage
            row['rattachement_ou_compteur_a_verifier'] = verifier
            ligne_csv = [
                row['ouvrage_nom'], row['compteur_numero'], CATEGORIE_LABELS.get(categorie, categorie),
                row['date_debut_calcul_display'], row['date_fin_calcul_display'], row['duree_calcul_jours'],
                row['nb_elements_mesures_aval'], downstream_counts.get(compteur_id, 0),
                row['nb_compteurs_aval'], row['nb_compteurs_aval_actuel'],
                row['nb_points_terminaux_aval'], row['nb_points_terminaux_aval_actuel'],
                row['ancien_index'], row['nouvel_index'], row['volume_tete'], row['volume_aval'], row['ecart_volume'],
                row['ecart_l_jour'], row['ecart_l_point_jour'], row['ecart_relatif'], row['rendement_brut'],
                row.get('rendement_cale'), row.get('offset_l_point_jour'), row.get('bande_basse_calee'),
                row.get('bande_haute_calee'), row.get('ecart_l_point_jour_cale'), row.get('volume_tete_cale'),
                CLASSEMENT_LABELS.get(row['classement'], row['classement']), row['niveau_label'],
                serie.get('nb_releves_valides_norme', 0), serie.get('premier_releve_valide', ''),
                serie.get('dernier_releve_valide', ''), serie.get('duree_serie_mois', 0),
                mediane, mediane_calee, mediane_brute_ouvrage, mediane_calee_ouvrage,
                nb_compteurs_ouvrage, nb_releves_ouvrage,
                sous_comptage, verifier, row['cause_ecart_label'], row['explication_ecart'],
                'relevé comparé',
            ]
            if len(ligne_csv) != len(entetes_csv):
                raise ValueError('Une ligne CSV de relevé ne correspond pas aux en-têtes.')
            writer.writerow(ligne_csv)

    exported_compteur_ids = set(rows_by_compteur)
    for compteur in compteurs:
        compteur_id = str(compteur.pk)
        if compteur_id in exported_compteur_ids or all_by_compteur.get(compteur_id):
            continue
        meters, points = downstream_elements_now.get(compteur_id, ([], []))
        ouvrage_stats = stats_par_ouvrage.get(str(compteur.ouvrage_id or ''), {})
        nb_compteurs_ouvrage = ouvrage_stats.get('nb_compteurs', 0)
        nb_releves_ouvrage = ouvrage_stats.get('nb_releves', 0)
        rendement_brut_mediane_ouvrage = ouvrage_stats.get('rendement_brut_mediane')
        rendement_cale_mediane_ouvrage = ouvrage_stats.get('rendement_cale_mediane')
        ligne_jamais_lue = [
            compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
            compteur.numerocompteur or 'Compteur sans numéro',
            CATEGORIE_LABELS.get(sc.JAMAIS_RELEVE, sc.JAMAIS_RELEVE),
            '', '', '', len(meters) + len(points), len(meters) + len(points),
            len(meters), len(meters), len(points), len(points),
            '', '', '', '', '', '', '', '', '', 'non calé', '', '', '', '', '',
            CLASSEMENT_LABELS.get(sc.NON_EVALUABLE, sc.NON_EVALUABLE),
            NIVEAU_LABELS.get(sc.NON_EVALUABLE, 'Non évaluable'),
            0, '', '', 0, '', '', rendement_brut_mediane_ouvrage, rendement_cale_mediane_ouvrage,
            nb_compteurs_ouvrage, nb_releves_ouvrage, False, False, '', '', 'jamais relevé',
        ]
        if len(ligne_jamais_lue) != len(entetes_csv):
            raise ValueError('La ligne CSV d’un compteur jamais relevé ne correspond pas aux en-têtes.')
        writer.writerow(ligne_jamais_lue)
    return writer_response


@_avec_cache_calculs
def compteurs_releves_list(request, ouvrage_id=None):
    ouvrages, selected_ouvrage = _selected_ouvrage_from_request(request.user, ouvrage_id=ouvrage_id)

    # Multi-selection : ?ouvrages=a,b (un seul ouvrage retombe sur le comportement historique)
    selected_ouvrages_multi = []
    if not selected_ouvrage:
        ouvrages_demandes = _ids_uuid(request.GET.get('ouvrages'))
        if ouvrages_demandes:
            autorises = list(ouvrages.filter(pk__in=ouvrages_demandes))
            if len(autorises) == 1:
                selected_ouvrage = autorises[0]
            else:
                selected_ouvrages_multi = autorises
    if selected_ouvrage:
        selected_ouvrage_ids = [str(selected_ouvrage.pk)]
    else:
        selected_ouvrage_ids = [str(o.pk) for o in selected_ouvrages_multi]

    compteurs = CompteurTete.objects.none()
    selected_compteurs = []
    selected_compteur = None
    releves_queryset = ReleveCompteurTete.objects.none()

    compteurs = list(_allowed_compteurs_queryset(request.user).select_related(
        'ouvrage',
        'changement_sortant',
        'seuil',
    ).prefetch_related('releves_compteur_tete').order_by(
        'ouvrage__nom_ouvrage',
        'numerocompteur',
    ))
    if selected_ouvrage:
        compteurs = [c for c in compteurs if c.ouvrage_id == selected_ouvrage.pk]
    elif selected_ouvrages_multi:
        ids_multi = {o.pk for o in selected_ouvrages_multi}
        compteurs = [c for c in compteurs if c.ouvrage_id in ids_multi]

    compteur_ids_demandes = _ids_uuid(request.GET.get('compteur'))
    if compteur_ids_demandes:
        selected_compteurs = [c for c in compteurs if str(c.pk) in compteur_ids_demandes]
        if len(selected_compteurs) == 1:
            selected_compteur = selected_compteurs[0]
    selected_compteur_ids = [str(c.pk) for c in selected_compteurs]

    releves_queryset = ReleveCompteurTete.objects.select_related(
        'compteur_tete',
        'compteur_tete__ouvrage',
        'compteur_tete__seuil',
    ).filter(compteur_tete__in=compteurs)

    if selected_compteurs:
        releves_queryset = releves_queryset.filter(compteur_tete__in=selected_compteurs)

    releves_queryset = releves_queryset.order_by('-date_releve', '-created_at')
    initial_releve_ids = _get_initial_releve_ids(releves_queryset)
    base_queryset = releves_queryset.exclude(id__in=initial_releve_ids) if initial_releve_ids else releves_queryset
    full_releves_queryset = ReleveCompteurTete.objects.select_related(
        'compteur_tete', 'compteur_tete__ouvrage', 'compteur_tete__seuil',
    ).filter(compteur_tete__in=compteurs).order_by('compteur_tete_id', 'date_releve', 'created_at')
    full_initial_ids = _get_initial_releve_ids(full_releves_queryset)
    full_releves_queryset = (
        full_releves_queryset.exclude(id__in=full_initial_ids) if full_initial_ids else full_releves_queryset
    )

    requested_view = (
        request.GET.get('vue_releves')
        or request.GET.get('portee_releves')
        or 'groupee'
    ).strip()
    view_mode = 'derniers' if requested_view == 'derniers' else 'groupee'
    ecart_filter = (request.GET.get('ecart_releve') or '').strip()
    categorie_filter = (request.GET.get('categorie') or '').strip()
    if categorie_filter not in CATEGORIE_LABELS:
        categorie_filter = ''
    selected_sans_seuil_valide = request.GET.get('sans_seuil') == '1'
    requested_classement = request.GET.get('classement')
    if selected_sans_seuil_valide:
        classement_filter = ''
    elif requested_classement is None:
        classement_filter = sc.RUPTURE_TETE
    else:
        classement_filter = requested_classement.strip()
        if classement_filter in ('tous', 'all') or classement_filter not in CLASSEMENT_LABELS:
            classement_filter = ''
    niveau_filter = (request.GET.get('niveau') or '').strip()
    if niveau_filter not in NIVEAU_LABELS:
        niveau_filter = ''
    # Filtre par categorie de suivi : micro / moyen / gros / inconnu (consommation inconnue)
    suivi_filter = (request.GET.get('suivi') or '').strip()
    if suivi_filter not in SUIVI_FILTRES:
        suivi_filter = ''

    if view_mode == 'derniers':
        latest_ids = _get_latest_releve_ids_by_compteur(base_queryset)
        working_queryset = base_queryset.filter(id__in=latest_ids) if latest_ids else base_queryset.none()
    else:
        working_queryset = base_queryset

    compteurs_list = list(compteurs)
    # Un contexte aval par compteur, partage par toutes les periodes (voir _ContexteAval)
    contextes_aval = _contextes_courants()
    downstream_elements_now = {
        str(compteur.pk): (contextes_aval.get(compteur).meters, contextes_aval.get(compteur).points)
        for compteur in compteurs_list
    }
    downstream_counts = {
        compteur_id: len(meters) + len(points)
        for compteur_id, (meters, points) in downstream_elements_now.items()
    }
    all_compteur_releves = {
        str(compteur.pk): list(compteur.releves_compteur_tete.order_by('date_releve', 'created_at'))
        for compteur in compteurs_list
    }
    dates_par_compteur = {
        compteur_id: sorted({item.date_releve for item in lst})
        for compteur_id, lst in all_compteur_releves.items()
    }
    downstream_details_by_releve = {}
    downstream_data_by_releve = {}
    overview_rows = []
    for releve in working_queryset:
        compteur_id = str(releve.compteur_tete_id)
        releves_compteur = all_compteur_releves.get(compteur_id, [])
        index = next((i for i, item in enumerate(releves_compteur) if item.pk == releve.pk), None)
        if index is None:
            downstream_data = None
        else:
            date_debut = (
                releves_compteur[index - 1].date_releve
                if index > 0 else _first_compteur_calculation_start(releve.compteur_tete, releve.date_releve)
            )
            releve_key = str(releve.id)
            downstream_data = downstream_data_by_releve.get(releve_key)
            if downstream_data is None:
                downstream_data = _get_downstream_breakdown(
                    releve.compteur_tete, date_debut, releve.date_releve,
                    contexte=contextes_aval.get(releve.compteur_tete),
                )
                downstream_data_by_releve[releve_key] = downstream_data
            downstream_details_by_releve[releve_key] = downstream_data[1]
            # evite la requete `_get_previous_releve` de _serialize_releve (meme resultat, en memoire)
            releve.date_debut_calcul = _date_debut_calcul_en_memoire(
                releve.compteur_tete, releve, dates_par_compteur.get(compteur_id, []),
            )
        overview_rows.append(_serialize_releve(releve, downstream_data=downstream_data))
    series_stats = {}
    for compteur_id, releves_compteur in all_compteur_releves.items():
        dates_valides = []
        compteur = next((item for item in compteurs_list if str(item.pk) == compteur_id), None)
        for precedent, courant in zip(releves_compteur, releves_compteur[1:]):
            details_aval = downstream_details_by_releve.get(str(courant.id))
            if details_aval is None:
                current_key = str(courant.id)
                downstream_data = downstream_data_by_releve.get(current_key)
                if downstream_data is None:
                    downstream_data = _get_downstream_breakdown(
                        compteur, precedent.date_releve, courant.date_releve,
                        contexte=contextes_aval.get(compteur),
                    )
                    downstream_data_by_releve[current_key] = downstream_data
                details_aval = downstream_data[1]
                downstream_details_by_releve[current_key] = details_aval
            periode_test = sc.Periode(
                date_fin=courant.date_releve,
                jours=max((courant.date_releve - precedent.date_releve).days, 1),
                volume_tete=float(courant.volume_tete or 0),
                volume_aval=float(courant.volume_aval or 0),
                a_verifier=courant.a_verifier,
                nb_points=len(details_aval),
            )
            if sc.periode_valide(periode_test):
                dates_valides.append(courant.date_releve)
        premier = dates_valides[0] if dates_valides else None
        dernier = dates_valides[-1] if dates_valides else None
        series_stats[compteur_id] = {
            'nb_releves_valides_norme': len(dates_valides),
            'premier_releve_valide': premier.strftime('%d/%m/%Y') if premier else '',
            'dernier_releve_valide': dernier.strftime('%d/%m/%Y') if dernier else '',
            'duree_serie_mois': (
                max(0, (dernier.year - premier.year) * 12 + dernier.month - premier.month)
                if premier and dernier else 0
            ),
        }
    for row in overview_rows:
        row.update(series_stats.get(row['compteur_id'], {}))
        row['nb_points_eau_aval_actuel'] = downstream_counts.get(row['compteur_id'], 0)
        details_periode = downstream_details_by_releve.get(row['id'], [])
        row['nb_elements_mesures_aval'] = len(details_periode)
        row['nb_points_eau_aval'] = len(details_periode)
        row['nb_compteurs_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'compteur')
        row['nb_points_terminaux_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'point_eau')
        compteurs_aval_actuels, points_aval_actuels = downstream_elements_now.get(row['compteur_id'], ([], []))
        row['nb_compteurs_aval_actuel'] = len(compteurs_aval_actuels)
        row['nb_points_terminaux_aval_actuel'] = len(points_aval_actuels)
    # Les alertes et les statistiques de synthese utilisent l'historique complet.
    all_rows_by_compteur = {}
    for compteur_id, releves_compteur in all_compteur_releves.items():
        compteur = next((item for item in compteurs_list if str(item.pk) == compteur_id), None)
        serialized = []
        for previous, releve in zip(releves_compteur, releves_compteur[1:]):
            date_debut = previous.date_releve
            releve_key = str(releve.pk)
            downstream_data = downstream_data_by_releve.get(releve_key)
            if downstream_data is None:
                downstream_data = _get_downstream_breakdown(
                    compteur, date_debut, releve.date_releve, contexte=contextes_aval.get(compteur),
                )
                downstream_data_by_releve[releve_key] = downstream_data
            downstream_details_by_releve[releve_key] = downstream_data[1]
            releve.date_debut_calcul = _date_debut_calcul_en_memoire(
                compteur, releve, dates_par_compteur.get(compteur_id, []),
            )
            serialized.append(_serialize_releve(releve, downstream_data=downstream_data))
        all_rows_by_compteur[compteur_id] = serialized
    for lignes in all_rows_by_compteur.values():
        for ligne in lignes:
            details_periode = downstream_details_by_releve.get(ligne['id'], [])
            ligne['nb_elements_mesures_aval'] = len(details_periode)
            ligne['nb_points_eau_aval'] = len(details_periode)
            ligne['nb_compteurs_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'compteur')
            ligne['nb_points_terminaux_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'point_eau')
    parametres_conclusions = _seuils_m3_jour()
    details_par_compteur = {
        compteur_id: {
            row['id']: downstream_details_by_releve.get(row['id'], [])
            for row in lignes
        }
        for compteur_id, lignes in all_rows_by_compteur.items()
    }
    categories_compteurs = {
        str(compteur.pk): _categorie_compteur(
            compteur, parametres_conclusions, details_par_compteur.get(str(compteur.pk), {}),
        )
        for compteur in compteurs_list
    }
    seuils_par_compteur = {}
    for compteur_id, lignes in all_rows_by_compteur.items():
        categorie = categories_compteurs.get(compteur_id, (sc.JAMAIS_RELEVE, 'auto'))[0]
        meters_now, points_now = downstream_elements_now.get(compteur_id, ([], []))
        for ligne in lignes:
            ligne.update(series_stats.get(compteur_id, {}))
            details_periode = downstream_details_by_releve.get(ligne['id'], [])
            ligne['nb_elements_mesures_aval'] = len(details_periode)
            ligne['nb_points_eau_aval'] = len(details_periode)
            ligne['nb_compteurs_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'compteur')
            ligne['nb_points_terminaux_aval'] = sum(1 for detail in details_periode if detail.get('type') == 'point_eau')
            ligne['nb_points_eau_aval_actuel'] = downstream_counts.get(compteur_id, 0)
            ligne['nb_compteurs_aval_actuel'] = len(meters_now)
            ligne['nb_points_terminaux_aval_actuel'] = len(points_now)
            ligne['categorie'] = categorie
    # Appliquer le calage a l'historique complet avant de calculer les médianes
    # de synthèse, quelle que soit la page ou les filtres visibles.
    nombre_elements_par_compteur = {
        compteur_id: {
            str(courant.pk): len(downstream_details_by_releve.get(str(courant.pk), []))
            for courant in releves_compteur[1:]
        }
        for compteur_id, releves_compteur in all_compteur_releves.items()
    }
    facteurs_bande_par_compteur = {}
    for compteur_id, lignes in all_rows_by_compteur.items():
        categorie = categories_compteurs.get(compteur_id, (sc.JAMAIS_RELEVE, 'auto'))[0]
        compteur = next((item for item in compteurs_list if str(item.pk) == compteur_id), None)
        seuil_modele = _seuil_modele_du_compteur(compteur) if compteur else None
        facteur = (
            _facteur_bande_compteur(
                compteur, nombre_elements_par_compteur.get(compteur_id, {}),
            )
            if compteur else None
        )
        facteurs_bande_par_compteur[compteur_id] = facteur
        borne_basse = borne_haute = None
        if (
            seuil_modele and seuil_modele.mode == 'valide'
            and categorie in (sc.STABLE, sc.ECART_STRUCTUREL)
            and seuil_modele.ecart_reference is not None
            and seuil_modele.tolerance is not None and facteur is not None and facteur > 0
        ):
            reference = float(seuil_modele.ecart_reference)
            tolerance = float(seuil_modele.tolerance)
            borne_basse = (reference - tolerance) * facteur
            borne_haute = (reference + tolerance) * facteur
        seuils_par_compteur[compteur_id] = (categorie, borne_basse, borne_haute)
        for ligne in lignes:
            ligne['categorie'] = categorie
            ligne['borne_basse_l_point_jour'] = borne_basse
            ligne['borne_haute_l_point_jour'] = borne_haute
            periode = sc.Periode(
                date_fin=date.fromisoformat(ligne['date_fin_calcul']),
                jours=max(ligne['duree_calcul_jours'], 1),
                volume_tete=ligne['volume_tete'],
                volume_aval=ligne['volume_aval'],
                nb_points=ligne['nb_elements_mesures_aval'],
            )
            calage = sc.calculer_rendement_cale(periode, categorie, borne_basse, borne_haute)
            ligne.update(calage)
            ligne['rendement_cale'] = calage['rendement_cale']
            ligne['rendement_calable'] = calage['calable']
            ligne['rendement_cale_display'] = (
                sc.formater_pourcentage(calage['rendement_cale']) if calage['calable'] else 'non calé'
            )
    for compteur_id, lignes in all_rows_by_compteur.items():
        categorie, borne_basse, borne_haute = seuils_par_compteur.get(
            compteur_id, (sc.JAMAIS_RELEVE, None, None),
        )
        for ligne in lignes:
            if 'rendement_cale' in ligne:
                continue
            periode = sc.Periode(
                date_fin=date.fromisoformat(ligne['date_fin_calcul']),
                jours=max(ligne['duree_calcul_jours'], 1),
                volume_tete=ligne['volume_tete'], volume_aval=ligne['volume_aval'],
                nb_points=ligne.get('nb_elements_mesures_aval', 0),
            )
            calage = sc.calculer_rendement_cale(periode, categorie, borne_basse, borne_haute)
            ligne.update(calage)
            ligne['rendement_cale'] = calage['rendement_cale']
            ligne['rendement_calable'] = calage['calable']
            ligne['rendement_cale_display'] = (
                sc.formater_pourcentage(calage['rendement_cale']) if calage['calable'] else 'non calé'
            )
            ligne['rendement_calable'] = calage['calable']
    # Les alertes utilisent l'historique complet du compteur, independamment des
    # filtres d'affichage, afin que le badge ne change pas avec la pagination.
    rendements_par_compteur = {}
    for compteur_id, lignes_completes in all_rows_by_compteur.items():
        for ligne in lignes_completes:
            valeur = ligne.get('rendement_brut')
            if valeur is not None:
                rendements_par_compteur.setdefault(compteur_id, []).append(valeur)
    rendement_stats = {}
    alertes_rendement = {}
    for compteur in compteurs_list:
        if not rendements_par_compteur.get(str(compteur.pk)):
            alertes_rendement[str(compteur.pk)] = {
                'rendement_brut_mediane': None,
                'sous_comptage_tete_probable': False,
                'rattachement_ou_compteur_a_verifier': False,
                'nb_releves_rendement': 0,
            }
    for compteur_id, valeurs in rendements_par_compteur.items():
        mediane = statistics.median(valeurs)
        part_superieure_100 = sum(1 for v in valeurs if v > 100) / len(valeurs)
        alertes_rendement[compteur_id] = {
            'rendement_brut_mediane': mediane,
            'sous_comptage_tete_probable': part_superieure_100 > 0.5,
            'rattachement_ou_compteur_a_verifier': mediane > 150,
            'nb_releves_rendement': len(valeurs),
        }
    for compteur_id, lignes in all_rows_by_compteur.items():
        rendements_bruts = [r['rendement_brut'] for r in lignes if r.get('rendement_brut') is not None]
        rendements_cales = [r['rendement_cale'] for r in lignes if r.get('rendement_cale') is not None]
        rendement_stats[compteur_id] = {
            'rendement_brut_mediane': statistics.median(rendements_bruts) if rendements_bruts else None,
            'rendement_cale_mediane': statistics.median(rendements_cales) if rendements_cales else None,
            'nb_releves': len(lignes),
            'rendements_bruts': rendements_bruts,
            'rendements_cales': rendements_cales,
        }
    for row in overview_rows:
        row.update(alertes_rendement.get(row['compteur_id'], {}))
    for row in overview_rows:
        code, source = categories_compteurs.get(row['compteur_id'], (row['categorie'], 'auto'))
        row['categorie'] = code
        row['categorie_label'] = CATEGORIE_LABELS.get(code, code)
        row['categorie_source'] = source
        row['categorie_badge'] = CATEGORIE_BADGES.get(code, 'badge-ghost')
        row['nb_points_eau_aval_actuel'] = downstream_counts.get(row['compteur_id'], 0)
        lignes_compteur = all_rows_by_compteur.get(row['compteur_id'], [])
        historique_match = next(
            (item for item in lignes_compteur if item['id'] == row['id']), None,
        )
        if historique_match:
            for cle in (
                'borne_basse_l_point_jour', 'borne_haute_l_point_jour', 'calable',
                'offset_l_point_jour', 'bande_basse_calee', 'bande_haute_calee',
                'ecart_l_point_jour_cale', 'volume_tete_cale', 'rendement_cale',
                'rendement_calable', 'rendement_cale_display',
            ):
                row[cle] = historique_match.get(cle)
        else:
            row['rendement_cale'] = None
            row['rendement_cale_display'] = 'non calé'
            row['rendement_calable'] = False
    # Norme du compteur exprimee en m3/jour : ecart habituel et tolerance x volume de tete median par jour
    tete_jour_par_compteur = {}
    for row in overview_rows:
        if row['m3_jour'] is not None and row['volume_tete'] > sc.VOLUME_TETE_MIN:
            tete_jour_par_compteur.setdefault(row['compteur_id'], []).append(row['m3_jour'])
    for row in overview_rows:
        valeurs = tete_jour_par_compteur.get(row['compteur_id'])
        # Recommandation de suivi selon la consommation mediane en tete (L/j)
        conso_l_jour = _en_litres(statistics.median(valeurs)) if valeurs else None
        row['conso_l_jour'] = conso_l_jour
        row.update(_recommandation_suivi(conso_l_jour))
        if valeurs and row['ecart_reference'] is not None and row['tolerance'] is not None:
            mediane = statistics.median(valeurs)
            row['norme_ref_m3_jour'] = row['ecart_reference'] / 100.0 * mediane
            row['norme_tol_m3_jour'] = row['tolerance'] / 100.0 * mediane
        else:
            row['norme_ref_m3_jour'] = row['norme_tol_m3_jour'] = None
        row['norme_ref_l_jour'] = _en_litres(row['norme_ref_m3_jour'])
        row['norme_tol_l_jour'] = _en_litres(row['norme_tol_m3_jour'])
        # Convertir l'ecart relatif en L/pt/j avec le meme facteur historique
        # que le calage; chaque periode garde son effectif aval propre.
        facteur_norme = facteurs_bande_par_compteur.get(row['compteur_id'])
        if facteur_norme is not None:
            row['norme_ref_l_point_jour'] = (
                row['ecart_reference'] * facteur_norme
                if row['ecart_reference'] is not None else None
            )
            row['norme_tol_l_point_jour'] = (
                row['tolerance'] * facteur_norme if row['tolerance'] is not None else None
            )
        else:
            row['norme_ref_l_point_jour'] = row['norme_tol_l_point_jour'] = None
    if categorie_filter:
        overview_rows = [row for row in overview_rows if row['categorie'] == categorie_filter]
    if niveau_filter:
        overview_rows = [row for row in overview_rows if row['niveau'] == niveau_filter]

    if ecart_filter == 'a_expliquer':
        filtered_rows = [row for row in overview_rows if row['explication_required']]
    elif ecart_filter in ['a_investiguer', 'anormal']:
        target_severity = 'investigate' if ecart_filter == 'a_investiguer' else 'critical'
        filtered_rows = [row for row in overview_rows if row['severity'] == target_severity]
    else:
        ecart_filter = ''
        filtered_rows = overview_rows

    classement_candidate_rows = filtered_rows
    classement_compteurs = {key: set() for key in CLASSEMENT_LABELS}
    classement_ouvrages = {key: set() for key in CLASSEMENT_LABELS}
    for row in classement_candidate_rows:
        classement = row['classement']
        classement_compteurs[classement].add(row['compteur_id'])
        if row.get('ouvrage_id'):
            classement_ouvrages[classement].add(row['ouvrage_id'])
        row['classement_selectionne'] = bool(
            classement_filter and classement == classement_filter
        )

    if selected_sans_seuil_valide:
        filtered_rows = [row for row in classement_candidate_rows if not row['seuil_valide']]
    else:
        filtered_rows = classement_candidate_rows

    if suivi_filter:
        niveau_cible = '' if suivi_filter == 'inconnu' else suivi_filter
        filtered_rows = [row for row in filtered_rows if row['suivi_niveau'] == niveau_cible]

    if classement_filter:
        compteurs_du_classement = {
            row['compteur_id']
            for row in filtered_rows
            if row['classement'] == classement_filter
        }
        filtered_rows = [
            row for row in filtered_rows
            if row['compteur_id'] in compteurs_du_classement
        ]

    compteurs_sans_releve = sum(1 for c in compteurs_list if not all_compteur_releves.get(str(c.pk)))
    jamais_releves_flux = []
    for compteur in compteurs_list:
        if all_compteur_releves.get(str(compteur.pk)):
            continue
        categorie = categories_compteurs.get(str(compteur.pk), (sc.JAMAIS_RELEVE, 'auto'))[0]
        jamais_releves_flux.append({
            'compteur_id': str(compteur.pk),
            'numero': compteur.numerocompteur or 'Compteur sans numéro',
            'ouvrage': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
            'categorie': CATEGORIE_LABELS.get(categorie, categorie),
            'nb_points_eau': downstream_counts.get(str(compteur.pk), 0),
            'suivi': 'inconnu',
            'classement': sc.NON_EVALUABLE,
        })

    grouped_rows = []
    grouped_ouvrages = []
    if view_mode == 'groupee':
        groups_by_compteur = {}
        for row in filtered_rows:
            group = groups_by_compteur.get(row['compteur_id'])
            if group is None:
                group = {
                    'compteur_id': row['compteur_id'],
                    'compteur_numero': row['compteur_numero'],
                    'ouvrage_nom': row['ouvrage_nom'],
                    'nb_points_eau_aval': row['nb_points_eau_aval'],
                    'nb_points_eau_aval_actuel': downstream_counts.get(row['compteur_id'], 0),
                    'nb_compteurs_aval_actuel': len(downstream_elements_now.get(row['compteur_id'], ([], []))[0]),
                    'nb_points_terminaux_aval_actuel': len(downstream_elements_now.get(row['compteur_id'], ([], []))[1]),
                    'latest': row,
                    'rows': [],
                }
                groups_by_compteur[row['compteur_id']] = group
                grouped_rows.append(group)
            group['rows'].append(row)
        for group in grouped_rows:
            group['nb_releves'] = rendement_stats.get(group['compteur_id'], {}).get('nb_releves', len(group['rows']))
            group.update(series_stats.get(group['compteur_id'], {}))
            group['latest'] = group['rows'][0] if group['rows'] else None
            alertes = alertes_rendement.get(group['compteur_id'], {})
            group.update(alertes)
            stats_compteur = rendement_stats.get(group['compteur_id'], {})
            group['rendement_brut_mediane'] = stats_compteur.get('rendement_brut_mediane')
            group['rendement_cale_mediane'] = stats_compteur.get('rendement_cale_mediane')

        grouped_rows.sort(key=lambda group: (
            (group['ouvrage_nom'] or '').lower(),
            (group['compteur_numero'] or '').lower(),
        ))
        ouvrages_groups_map = {}
        all_ouvrage_groups = []
        compteur_ids_with_history = {group['compteur_id'] for group in grouped_rows}
        jamais_releves_ids = {item['compteur_id'] for item in jamais_releves_flux}
        for compteur in compteurs_list:
            compteur_id = str(compteur.pk)
            # N'ajouter que les compteurs réellement jamais relevés. Les compteurs
            # masqués par les filtres ne sont pas des « jamais relevés ».
            if compteur_id not in jamais_releves_ids or compteur_id in compteur_ids_with_history:
                continue
            ouvrage_key = compteur.ouvrage.nom_ouvrage if compteur.ouvrage else 'Ouvrage non renseigne'
            never_read = {
                'compteur_id': compteur_id,
                'compteur_numero': compteur.numerocompteur or 'Compteur sans numéro',
                'ouvrage_nom': ouvrage_key,
                'nb_points_eau_aval': downstream_counts.get(compteur_id, 0),
                'nb_points_eau_aval_actuel': downstream_counts.get(compteur_id, 0),
                'nb_compteurs_aval_actuel': len(downstream_elements_now.get(compteur_id, ([], []))[0]),
                'nb_points_terminaux_aval_actuel': len(downstream_elements_now.get(compteur_id, ([], []))[1]),
                'nb_releves': 0,
                'nb_releves_valides_norme': 0,
                'premier_releve_valide': '',
                'dernier_releve_valide': '',
                'duree_serie_mois': 0,
                'sous_comptage_tete_probable': False,
                'rattachement_ou_compteur_a_verifier': False,
                'rendement_brut_mediane': None,
                'rendement_cale_mediane': None,
                'jamais_releve': True,
                'rows': [],
            }
            grouped_rows.append(never_read)

        for compteur_group in grouped_rows:
            ouvrage_key = compteur_group['ouvrage_nom'] or 'Ouvrage non renseigne'
            ouvrage_group = ouvrages_groups_map.get(ouvrage_key)
            if ouvrage_group is None:
                ouvrage_group = {
                    'ouvrage_nom': ouvrage_key,
                    'compteurs': [],
                    'nb_compteurs': 0,
                    'nb_releves': 0,
                    'good_count': 0,
                    'acceptable_count': 0,
                    'investigate_count': 0,
                    'critical_count': 0,
                    'rendements_bruts': [],
                    'rendements_cales': [],
                }
                ouvrages_groups_map[ouvrage_key] = ouvrage_group
                all_ouvrage_groups.append(ouvrage_group)
            ouvrage_group['compteurs'].append(compteur_group)
            ouvrage_group['nb_compteurs'] += 1
            ouvrage_group['nb_releves'] += rendement_stats.get(
                compteur_group['compteur_id'], {}
            ).get('nb_releves', compteur_group['nb_releves'])
            stats_compteur = rendement_stats.get(compteur_group['compteur_id'], {})
            ouvrage_group['rendements_bruts'].extend(stats_compteur.get('rendements_bruts', []))
            ouvrage_group['rendements_cales'].extend(stats_compteur.get('rendements_cales', []))

            severity_count_key = None
            if compteur_group.get('latest'):
                severity_count_key = {
                    'good': 'good_count',
                    'acceptable': 'acceptable_count',
                    'investigate': 'investigate_count',
                    'critical': 'critical_count',
                }.get(compteur_group['latest']['severity'])
            if severity_count_key:
                ouvrage_group[severity_count_key] += 1

        for ouvrage_group in all_ouvrage_groups:
            ouvrage_group['rendement_brut_mediane'] = (
                statistics.median(ouvrage_group['rendements_bruts']) if ouvrage_group['rendements_bruts'] else None
            )
            ouvrage_group['rendement_cale_mediane'] = (
                statistics.median(ouvrage_group['rendements_cales']) if ouvrage_group['rendements_cales'] else None
            )
        paginator = Paginator(all_ouvrage_groups, 5)
        page_obj = paginator.get_page(request.GET.get('page', 1))
        grouped_ouvrages = list(page_obj.object_list)
        grouped_releves = [
            compteur_group
            for ouvrage_group in grouped_ouvrages
            for compteur_group in ouvrage_group['compteurs']
        ]
        releves_rows = [row for group in grouped_releves for row in group['rows']]
    else:
        paginator = Paginator(filtered_rows, 25)
        page_obj = paginator.get_page(request.GET.get('page', 1))
        releves_rows = list(page_obj.object_list)
        grouped_releves = []
    severity_rows = filtered_rows
    total_releves_count = len(filtered_rows)
    total_volume_tete = sum((_decimal_or_zero(row.get('volume_tete')) for row in filtered_rows), Decimal('0'))
    total_volume_aval = sum((_decimal_or_zero(row.get('volume_aval')) for row in filtered_rows), Decimal('0'))

    # Calcul des volumes en L/jour et rendement
    # Pour calculer L/jour, on divise par le nombre total de jours de mesure
    total_jours = sum(row['duree_calcul_jours'] or 0 for row in filtered_rows)

    if total_jours > 0 and total_volume_tete > 0:
        volume_tete_l_jour = (total_volume_tete / Decimal(total_jours)) * Decimal('1000')  # m3/jour → L/jour
        volume_aval_l_jour = (total_volume_aval / Decimal(total_jours)) * Decimal('1000')  # m3/jour → L/jour
        rendement_pourcentage = (total_volume_aval / total_volume_tete) * Decimal('100')
        # Rendement en L/j = volume aval en L/j (quantité effectivement distribuée)
        rendement_l_jour = volume_aval_l_jour
    else:
        volume_tete_l_jour = Decimal('0')
        volume_aval_l_jour = Decimal('0')
        rendement_pourcentage = Decimal('0')
        rendement_l_jour = Decimal('0')

    # Volumes par ouvrage (L/jour) sur l'ensemble des relevés filtrés, pour le graphique
    _par_ouvrage = {}
    for row in filtered_rows:
        nom = row['ouvrage_nom'] or 'Ouvrage non renseigne'
        agg = _par_ouvrage.setdefault(
            nom, {'tete': Decimal('0'), 'aval': Decimal('0'), 'jours': 0}
        )
        agg['tete'] += _decimal_or_zero(row.get('volume_tete'))
        agg['aval'] += _decimal_or_zero(row.get('volume_aval'))
        agg['jours'] += row['duree_calcul_jours'] or 0
    volumes_par_ouvrage = []
    for nom, agg in _par_ouvrage.items():
        if agg['jours'] <= 0 or agg['tete'] <= 0:
            continue
        volumes_par_ouvrage.append({
            'ouvrage': nom,
            'tete_l_jour': float(agg['tete'] / Decimal(agg['jours']) * Decimal('1000')),
            'aval_l_jour': float(agg['aval'] / Decimal(agg['jours']) * Decimal('1000')),
            'rendement': float(agg['aval'] / agg['tete'] * Decimal('100')),
        })
    volumes_par_ouvrage.sort(key=lambda o: o['tete_l_jour'], reverse=True)

    # Idem par compteur de tête (option « Par compteur » du graphique)
    _par_compteur = {}
    for row in filtered_rows:
        agg = _par_compteur.setdefault(row['compteur_id'], {
            'nom': f"{row['compteur_numero'] or 'Compteur'} - {row['ouvrage_nom'] or 'Ouvrage non renseigne'}",
            'tete': Decimal('0'), 'aval': Decimal('0'), 'jours': 0,
        })
        agg['tete'] += _decimal_or_zero(row.get('volume_tete'))
        agg['aval'] += _decimal_or_zero(row.get('volume_aval'))
        agg['jours'] += row['duree_calcul_jours'] or 0
    volumes_par_compteur = []
    for agg in _par_compteur.values():
        if agg['jours'] <= 0 or agg['tete'] <= 0:
            continue
        volumes_par_compteur.append({
            'ouvrage': agg['nom'],
            'tete_l_jour': float(agg['tete'] / Decimal(agg['jours']) * Decimal('1000')),
            'aval_l_jour': float(agg['aval'] / Decimal(agg['jours']) * Decimal('1000')),
            'rendement': float(agg['aval'] / agg['tete'] * Decimal('100')),
        })
    volumes_par_compteur.sort(key=lambda o: o['tete_l_jour'], reverse=True)

    ecarts_sans_explication =sum(1 for releve in severity_rows if releve['explication_required'])
    investigate_count = sum(1 for releve in severity_rows if releve['severity'] == 'investigate')
    critical_count = sum(1 for releve in severity_rows if releve['severity'] == 'critical')
    periodes_m3 = [
        row for row in filtered_rows
        if row['ecart_m3_jour'] is not None and row['volume_tete'] > sc.VOLUME_TETE_MIN
    ]
    jours_total = sum(row['duree_calcul_jours'] or 0 for row in periodes_m3)
    ecart_jour_values = [row['ecart_m3_jour'] for row in periodes_m3]
    ecart_point_values = [row['ecart_m3_point_jour'] for row in periodes_m3 if row['ecart_m3_point_jour'] is not None]
    jours_points_total = sum(
        (row['duree_calcul_jours'] or 0) * row['nb_points_eau_aval']
        for row in periodes_m3 if row['ecart_m3_point_jour'] is not None
    )
    ecart_points_total = sum(row['ecart_volume'] for row in periodes_m3 if row['ecart_m3_point_jour'] is not None)
    ecart_jour_moyenne = (sum(row['ecart_volume'] for row in periodes_m3) / jours_total) if jours_total else None
    ecart_jour_mediane = statistics.median(ecart_jour_values) if ecart_jour_values else None
    ecart_point_moyenne = (ecart_points_total / jours_points_total) if jours_points_total else None
    ecart_point_mediane = statistics.median(ecart_point_values) if ecart_point_values else None
    categories_tuiles = [
        {
            'code': code,
            'label': label,
            'description': sc.CATEGORIES_DESCRIPTIONS[code],
            'nombre': sum(1 for cat, _ in categories_compteurs.values() if cat == code),
            'actif': code == categorie_filter,
            'badge': CATEGORIE_BADGES.get(code, 'badge-ghost'),
        }
        for code, label in sc.CATEGORIES
    ]
    classement_counts = {
        key: sum(1 for row in classement_candidate_rows if row['classement'] == key)
        for key in CLASSEMENT_LABELS
    }
    compteurs_sans_seuil_valide = len({
        row['compteur_id'] for row in classement_candidate_rows if not row['seuil_valide']
    })
    # La consommation mediane est la meme pour toutes les lignes d'un compteur : on compte les compteurs distincts
    suivi_par_compteur = {row['compteur_id']: row['suivi_niveau'] for row in classement_candidate_rows}
    suivi_counts = {
        niveau: sum(1 for valeur in suivi_par_compteur.values() if valeur == niveau)
        for niveau in ('micro', 'moyen', 'gros', '')
    }
    total_suivi = len(suivi_par_compteur)
    # Flux « categorie de suivi -> classement » : un compteur compte une fois (sa premiere ligne = la plus recente)
    classement_par_compteur = {}
    categorie_par_compteur = {}
    for row in classement_candidate_rows:
        classement_par_compteur.setdefault(row['compteur_id'], row['classement'])
        categorie_par_compteur.setdefault(row['compteur_id'], row['categorie'])
    flux_comptes = {}
    for compteur_id, niveau_suivi in suivi_par_compteur.items():
        cle_flux = (
            niveau_suivi or 'inconnu',
            classement_par_compteur.get(compteur_id, ''),
            categorie_par_compteur.get(compteur_id, ''),
        )
        flux_comptes[cle_flux] = flux_comptes.get(cle_flux, 0) + 1
    for jamais in jamais_releves_flux:
        cle_flux = ('inconnu', sc.NON_EVALUABLE, sc.JAMAIS_RELEVE)
        flux_comptes[cle_flux] = flux_comptes.get(cle_flux, 0) + 1
    suivi_flux = [
        {'suivi': suivi, 'classement': classement, 'categorie': categorie, 'n': n}
        for (suivi, classement, categorie), n in flux_comptes.items()
    ]
    # Bandes tolerees par compteur (L/point/j) : une entree par compteur, sur sa ligne la plus recente
    bandes_compteurs = []
    vus_bandes = set()
    for row in classement_candidate_rows:
        if row['compteur_id'] in vus_bandes:
            continue
        vus_bandes.add(row['compteur_id'])
        ref, tol = row.get('norme_ref_l_point_jour'), row.get('norme_tol_l_point_jour')
        if ref is None or tol is None:
            continue
        if row['suivi_niveau'] == 'micro':
            groupe = 'micro'
        elif row['classement'] in (sc.RUPTURE_TETE, sc.RUPTURE_AVAL):
            groupe = 'rupture'
        elif row['categorie'] == 'stable':
            groupe = 'stable'
        else:
            groupe = 'autre'
        mesure = row.get('ecart_l_point_jour')
        bandes_compteurs.append({
            'compteur': row['compteur_numero'],
            'ouvrage': row['ouvrage_nom'] or '',
            'min': round(ref - tol, 1),
            'max': round(ref + tol, 1),
            'ref': round(ref, 1),
            'mesure': round(mesure, 1) if mesure is not None else None,
            'groupe': groupe,
            'categorie': row['categorie_label'],
            'classement': CLASSEMENT_LABELS.get(row['classement'], ''),
            'suivi': row.get('suivi_label') or row['suivi_niveau'] or '',
        })
    bandes_compteurs.sort(key=lambda b: ((b['ouvrage'] or '').lower(), (b['compteur'] or '').lower()))
    classements_flux = [
        {'cle': cle, 'label': label} for cle, label in CLASSEMENT_LABELS.items()
    ]
    categories_flux = [{'cle': code, 'label': label} for code, label in sc.CATEGORIES]
    investigate_percent = (Decimal(investigate_count) / Decimal(total_releves_count) * Decimal('100')) if total_releves_count else Decimal('0')
    critical_percent = (Decimal(critical_count) / Decimal(total_releves_count) * Decimal('100')) if total_releves_count else Decimal('0')

    # Un compteur ne doit apparaitre que dans une seule statistique : son relevé
    # le plus recent dans le perimetre courant definit sa mention.
    latest_status_by_compteur = {}
    for row in overview_rows:
        latest_status_by_compteur.setdefault(row['compteur_id'], row['niveau'])
    niveau_vers_cle = {sc.BON: 'good', sc.ACCEPTABLE: 'acceptable', sc.INVESTIGUER: 'investigate', sc.ANORMAL: 'critical'}
    compteur_status_counts = {
        cle: sum(1 for value in latest_status_by_compteur.values() if value == niveau)
        for niveau, cle in niveau_vers_cle.items()
    }
    total_compteurs_classes = sum(compteur_status_counts.values())
    compteur_status_percents = {
        severity: (
            Decimal(count) / Decimal(total_compteurs_classes) * Decimal('100')
            if total_compteurs_classes else Decimal('0')
        )
        for severity, count in compteur_status_counts.items()
    }

    compteurs_options = []
    for compteur in compteurs_list:
        deja_remplace = hasattr(compteur, 'changement_sortant')
        # Etat affiche dans les listes deroulantes : rupture (dernier classement) sinon stabilite du compteur
        code_cat = categories_compteurs.get(str(compteur.pk), ('jamais_releve', 'auto'))[0]
        if classement_par_compteur.get(str(compteur.pk)) in (sc.RUPTURE_TETE, sc.RUPTURE_AVAL):
            etat_icone, etat_label = '🔴', 'Rupture'
        else:
            etat_icone, etat_label = ETATS_STABILITE.get(code_cat, ('⚪', CATEGORIE_LABELS.get(code_cat, code_cat)))
        compteurs_options.append({
            'etat_icone': etat_icone,
            'etat_label': etat_label,
            'id': str(compteur.id),
            'numero': compteur.numerocompteur,
            'ouvrage_nom': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
            'index_courant': float(_latest_compteur_index(compteur)),
            'nb_releves': compteur.releves_compteur_tete.count(),
            'nb_points_eau': downstream_counts.get(str(compteur.pk), 0),
            'statut': compteur.statut,
            'deja_remplace': deja_remplace,
            'peut_remplacer': compteur.statut != 'hors_service' and not deja_remplace,
        })
    total_compteurs_count = len(compteurs_options)

    changements_queryset = ChangementCompteurTete.objects.select_related(
        'ancien_compteur__ouvrage',
        'nouveau_compteur',
        'created_by',
    ).filter(ancien_compteur__in=compteurs)
    if selected_compteurs:
        changements_queryset = changements_queryset.filter(
            Q(ancien_compteur__in=selected_compteurs) | Q(nouveau_compteur__in=selected_compteurs)
        )
    changements_compteurs = [
        _serialize_changement_compteur(changement)
        for changement in changements_queryset[:50]
    ]

    context = {
        'title': 'Releves compteurs de tete',
        'ouvrages': ouvrages,
        'selected_ouvrage': selected_ouvrage,
        'selected_ouvrage_ids': selected_ouvrage_ids,
        'compteurs_options': compteurs_options,
        'changements_compteurs': changements_compteurs,
        'motifs_changement_compteur': ChangementCompteurTete.MOTIF_CHOICES,
        'selected_compteur_id': str(selected_compteur.id) if selected_compteur else '',
        'selected_compteur_ids': selected_compteur_ids,
        'selected_ouvrage_ids': selected_ouvrage_ids,
        'selected_vue_releves': view_mode,
        'selected_portee_releves': 'derniers' if view_mode == 'derniers' else '',
        'selected_ecart_releve': ecart_filter,
        'selected_categorie': categorie_filter,
        'selected_classement': classement_filter,
        'selected_sans_seuil_valide': selected_sans_seuil_valide,
        'selected_niveau': niveau_filter,
        'categories_tuiles': categories_tuiles,
        'selected_suivi': suivi_filter,
        'suivi_diagramme': [
            {
                'cle': cle, 'label': label, 'classe': classe, 'nb': suivi_counts[niveau],
                'pct': round(suivi_counts[niveau] * 100.0 / total_suivi, 1) if total_suivi else 0,
            }
            for cle, niveau, label, classe in (
                ('micro', 'micro', 'Micro-branches', 'bg-warning'),
                ('moyen', 'moyen', 'Réseaux moyens', 'bg-info'),
                ('gros', 'gros', 'Gros réseaux', 'bg-primary'),
                ('inconnu', '', 'Consommation inconnue', 'bg-base-300'),
            )
        ],
        'suivi_total': total_suivi,
        'suivi_flux': suivi_flux,
        'compteurs_sans_releve': compteurs_sans_releve,
        'jamais_releves_flux': jamais_releves_flux,
        'bandes_compteurs': bandes_compteurs,
        'classements_flux': classements_flux,
        'categories_flux': categories_flux,
        'seuil_micro_l_jour': SEUIL_MICRO_BRANCHE_L_JOUR,
        'seuil_gros_l_jour': SEUIL_GROS_RESEAU_L_JOUR,
        'parametres_conclusions_l': {
            champ: float(getattr(parametres_conclusions, champ)) * 1000.0
            for champ in parametres_conclusions.__dataclass_fields__
        },
        'parametres_conclusions': {
            champ: float(getattr(parametres_conclusions, champ))
            for champ in parametres_conclusions.__dataclass_fields__
        },
        'niveaux_choices': sc.NIVEAUX,
        'categories_choices': sc.CATEGORIES,
        'classements_choices': sc.CLASSEMENTS,
        'causes_choices': ReleveCompteurTete.CAUSE_ECART_CHOICES,
        'afficher_ancien_classement': _afficher_ancien_classement(),
        'peut_valider_seuils': _peut_valider_seuils(request.user),
        'filter_querystring': (
            (f"&ouvrages={','.join(selected_ouvrage_ids)}" if selected_ouvrages_multi else "")
            + (f"&compteur={','.join(selected_compteur_ids)}" if selected_compteur_ids else "")
            + f"&vue_releves={view_mode}"
            + (f"&ecart_releve={ecart_filter}" if ecart_filter else "")
            + (f"&categorie={categorie_filter}" if categorie_filter else "")
            + (
                f"&classement={classement_filter}"
                if classement_filter else
                ("&classement=tous" if not selected_sans_seuil_valide else "")
            )
            + ("&sans_seuil=1" if selected_sans_seuil_valide else "")
            + (f"&niveau={niveau_filter}" if niveau_filter else "")
            + (f"&suivi={suivi_filter}" if suivi_filter else "")
        ),
        'page_obj': page_obj,
        'releves_rows': releves_rows,
        'grouped_releves': grouped_releves,
        'grouped_ouvrages': grouped_ouvrages,
        'stats': {
            'ecart_jour_moyenne_display': _format_number_with_spaces(_en_litres(ecart_jour_moyenne), 0) if ecart_jour_moyenne is not None else '-',
            'ecart_jour_mediane_display': _format_number_with_spaces(_en_litres(ecart_jour_mediane), 0) if ecart_jour_mediane is not None else '-',
            'ecart_point_moyenne_display': _format_number_with_spaces(_en_litres(ecart_point_moyenne), 1) if ecart_point_moyenne is not None else '-',
            'ecart_point_mediane_display': _format_number_with_spaces(_en_litres(ecart_point_mediane), 1) if ecart_point_mediane is not None else '-',
            'nb_periodes_m3': len(periodes_m3),
            'classement_norme': classement_counts[sc.NORME],
            'classement_rupture_tete': classement_counts[sc.RUPTURE_TETE],
            'classement_rupture_aval': classement_counts[sc.RUPTURE_AVAL],
            'classement_non_evaluable': classement_counts[sc.NON_EVALUABLE],
            'classement_norme_compteurs': len(classement_compteurs[sc.NORME]),
            'classement_rupture_tete_compteurs': len(classement_compteurs[sc.RUPTURE_TETE]),
            'classement_rupture_aval_compteurs': len(classement_compteurs[sc.RUPTURE_AVAL]),
            'classement_non_evaluable_compteurs': len(classement_compteurs[sc.NON_EVALUABLE]),
            'classement_norme_ouvrages': len(classement_ouvrages[sc.NORME]),
            'classement_rupture_tete_ouvrages': len(classement_ouvrages[sc.RUPTURE_TETE]),
            'classement_rupture_aval_ouvrages': len(classement_ouvrages[sc.RUPTURE_AVAL]),
            'classement_non_evaluable_ouvrages': len(classement_ouvrages[sc.NON_EVALUABLE]),
            'compteurs_sans_seuil_valide': compteurs_sans_seuil_valide,
            'suivi_micro': suivi_counts['micro'],
            'suivi_moyen': suivi_counts['moyen'],
            'suivi_gros': suivi_counts['gros'],
            'suivi_inconnu': suivi_counts[''],
            'total_releves': total_releves_count,
            'total_volume_tete': float(total_volume_tete),
            'total_volume_aval': float(total_volume_aval),
            'total_ecart': float(total_volume_tete - total_volume_aval),
            'ecarts_sans_explication': ecarts_sans_explication,
            'investigate_count': investigate_count,
            'critical_count': critical_count,
            'investigate_percent': float(investigate_percent),
            'critical_percent': float(critical_percent),
            'total_releves_display': _format_number_with_spaces(total_releves_count, 0),
            'total_volume_tete_display': _format_number_with_spaces(total_volume_tete, 2),
            'total_volume_aval_display': _format_number_with_spaces(total_volume_aval, 2),
            'total_ecart_display': _format_number_with_spaces(total_volume_tete - total_volume_aval, 2),
            # Volumes en L/jour
            'volume_tete_l_jour': float(volume_tete_l_jour),
            'volume_aval_l_jour': float(volume_aval_l_jour),
            'volume_tete_l_jour_display': _format_number_with_spaces(volume_tete_l_jour, 0) if volume_tete_l_jour else '0',
            'volume_aval_l_jour_display': _format_number_with_spaces(volume_aval_l_jour, 0) if volume_aval_l_jour else '0',
            # Rendement
            'rendement_pourcentage': float(rendement_pourcentage),
            'volumes_par_ouvrage': volumes_par_ouvrage,
            'volumes_par_compteur': volumes_par_compteur,
            'rendement_l_jour': float(rendement_l_jour),
            'rendement_pourcentage_display': _format_number_with_spaces(rendement_pourcentage, 1) if rendement_pourcentage else '0',
            'rendement_l_jour_display': _format_number_with_spaces(rendement_l_jour, 0) if rendement_l_jour else '0',
            'ecarts_sans_explication_display': _format_number_with_spaces(ecarts_sans_explication, 0),
            'investigate_count_display': _format_number_with_spaces(investigate_count, 0),
            'critical_count_display': _format_number_with_spaces(critical_count, 0),
            'compteurs_classes': total_compteurs_classes,
            'compteurs_classes_display': _format_number_with_spaces(total_compteurs_classes, 0),
            'total_compteurs': total_compteurs_count,
            'total_compteurs_display': _format_number_with_spaces(total_compteurs_count, 0),
            'good_compteurs_display': _format_number_with_spaces(compteur_status_counts['good'], 0),
            'acceptable_compteurs_display': _format_number_with_spaces(compteur_status_counts['acceptable'], 0),
            'investigate_compteurs_display': _format_number_with_spaces(compteur_status_counts['investigate'], 0),
            'critical_compteurs_display': _format_number_with_spaces(compteur_status_counts['critical'], 0),
            'good_compteurs_percent': float(compteur_status_percents['good']),
            'acceptable_compteurs_percent': float(compteur_status_percents['acceptable']),
            'investigate_compteurs_percent': float(compteur_status_percents['investigate']),
            'critical_compteurs_percent': float(compteur_status_percents['critical']),
        },
        'est_directeur': _user_is_director(request.user),
    }
    return render(request, 'organization/compteurs_releves_list.html', context)


def remplacer_compteur_tete(user, ancien_compteur, date_changement, index_retrait, index_initial_nouveau,
                            nouveau_numero, marque, modele, motif, explication):
    """Remplace un compteur de tete (regle unique : vue web et API Terrain). Renvoie ``(changement, ancien, nouveau)``.

    Leve ``ValidationError`` si une regle metier n'est pas respectee."""
    if not nouveau_numero:
        raise ValidationError({'nouveau_numero': 'Le numero du nouveau compteur est obligatoire.'})
    if motif not in dict(ChangementCompteurTete.MOTIF_CHOICES):
        raise ValidationError({'motif': 'Selectionnez un motif valide.'})
    if len(explication) < 5:
        raise ValidationError({
            'explication': 'Expliquez le remplacement en au moins 5 caracteres.'
        })
    if index_retrait < 0 or index_initial_nouveau < 0:
        raise ValidationError({'__all__': 'Les index ne peuvent pas etre negatifs.'})
    if nouveau_numero.casefold() == (ancien_compteur.numerocompteur or '').strip().casefold():
        raise ValidationError({'nouveau_numero': 'Le nouveau compteur doit avoir un autre numero.'})
    if CompteurTete.objects.filter(numerocompteur__iexact=nouveau_numero).exists():
        raise ValidationError({'nouveau_numero': 'Ce numero de compteur existe deja.'})

    with transaction.atomic():
        ancien_compteur = CompteurTete.objects.select_for_update().get(id=ancien_compteur.id)
        if ChangementCompteurTete.objects.select_for_update().filter(
            ancien_compteur=ancien_compteur
        ).exists():
            raise ValidationError({
                'ancien_compteur_id': 'Ce compteur a deja ete remplace.'
            })
        if ancien_compteur.statut == 'hors_service':
            raise ValidationError({
                'ancien_compteur_id': 'Ce compteur est deja hors service.'
            })
        if CompteurTete.objects.filter(numerocompteur__iexact=nouveau_numero).exists():
            raise ValidationError({'nouveau_numero': 'Ce numero de compteur existe deja.'})
        if ancien_compteur.date_installation and date_changement < ancien_compteur.date_installation:
            raise ValidationError({
                'date_changement': "La date precede l'installation de l'ancien compteur."
            })

        dernier_releve = ancien_compteur.releves_compteur_tete.select_for_update().order_by(
            '-date_releve', '-created_at', '-id'
        ).first()
        if dernier_releve and date_changement < dernier_releve.date_releve:
            raise ValidationError({
                'date_changement': (
                    'La date doit etre posterieure ou egale au dernier releve du '
                    f"{dernier_releve.date_releve.strftime('%d/%m/%Y')}."
                )
            })

        releve_final = ancien_compteur.releves_compteur_tete.select_for_update().filter(
            date_releve=date_changement
        ).first()
        snapshot = _build_snapshot(
            ancien_compteur,
            date_changement,
            index_retrait,
            exclude_releve_id=str(releve_final.id) if releve_final else None,
        )
        motif_display = dict(ChangementCompteurTete.MOTIF_CHOICES)[motif]
        note_remplacement = f"Changement de compteur - {motif_display}. {explication}"

        if releve_final:
            ancienne_explication = (releve_final.explication_ecart or '').strip()
            releve_final.ancien_index = snapshot['ancien_index']
            releve_final.nouvel_index = index_retrait
            releve_final.volume_tete = snapshot['volume_tete']
            releve_final.volume_aval = snapshot['volume_aval']
            releve_final.ecart_volume = snapshot['ecart_volume']
            releve_final.nb_points_eau_aval = snapshot['nb_points_eau_aval']
            releve_final.explication_ecart = (
                f"{ancienne_explication}\n{note_remplacement}" if ancienne_explication else note_remplacement
            )
            releve_final.save()
        else:
            releve_final = ReleveCompteurTete.objects.create(
                compteur_tete=ancien_compteur,
                date_releve=date_changement,
                ancien_index=snapshot['ancien_index'],
                nouvel_index=index_retrait,
                volume_tete=snapshot['volume_tete'],
                volume_aval=snapshot['volume_aval'],
                ecart_volume=snapshot['ecart_volume'],
                nb_points_eau_aval=snapshot['nb_points_eau_aval'],
                explication_ecart=note_remplacement,
            )
        _resequence_releves(ancien_compteur)

        nouveau_compteur = CompteurTete.objects.create(
            ouvrage=ancien_compteur.ouvrage,
            numerocompteur=nouveau_numero,
            marque=marque,
            modele=modele,
            date_installation=date_changement,
            index_initial=index_initial_nouveau,
            statut='operationnel',
        )
        nb_points_transferes = PointEau.objects.filter(
            compteur_tete=ancien_compteur
        ).update(compteur_tete=nouveau_compteur)

        ancien_compteur.statut = 'hors_service'
        ancien_compteur.save(update_fields=['statut', 'updatedat'])

        changement = ChangementCompteurTete.objects.create(
            ancien_compteur=ancien_compteur,
            nouveau_compteur=nouveau_compteur,
            releve_final_ancien=releve_final,
            date_changement=date_changement,
            index_retrait=index_retrait,
            index_initial_nouveau=index_initial_nouveau,
            motif=motif,
            explication=explication,
            nb_points_transferes=nb_points_transferes,
            created_by=user,
        )
    return changement, ancien_compteur, nouveau_compteur


@login_required
@require_http_methods(["POST"])
def api_compteurs_releves_changement_compteur(request):
    """Remplace un compteur et cloture l'ancien sans produire de volume negatif."""
    try:
        ancien_compteur = _get_compteur_from_request(
            request.user,
            request.POST.get('ancien_compteur_id'),
        )
        if not (request.POST.get('date_changement') or '').strip():
            raise ValidationError({'date_changement': 'La date du changement est obligatoire.'})
        date_changement = _parse_date(request.POST.get('date_changement'), 'date_changement')
        index_retrait = _parse_decimal(
            request.POST.get('index_retrait'),
            'index_retrait',
            "L'index de retrait",
        )
        index_initial_nouveau = _parse_decimal(
            request.POST.get('index_initial_nouveau'),
            'index_initial_nouveau',
            "L'index initial du nouveau compteur",
        )
        nouveau_numero = (request.POST.get('nouveau_numero') or '').strip()
        marque = (request.POST.get('nouvelle_marque') or '').strip() or None
        modele = (request.POST.get('nouveau_modele') or '').strip() or None
        motif = (request.POST.get('motif') or '').strip()
        explication = (request.POST.get('explication') or '').strip()

        changement, ancien_compteur, nouveau_compteur = remplacer_compteur_tete(
            request.user, ancien_compteur, date_changement, index_retrait, index_initial_nouveau,
            nouveau_numero, marque, modele, motif, explication,
        )
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)
    except IntegrityError:
        return JsonResponse({
            'success': False,
            'errors': {'__all__': ['Le changement entre en conflit avec des donnees existantes.']},
        }, status=400)

    return JsonResponse({
        'success': True,
        'message': (
            f"Compteur {ancien_compteur.numerocompteur} remplace par "
            f"{nouveau_compteur.numerocompteur}."
        ),
        'changement': _serialize_changement_compteur(
            ChangementCompteurTete.objects.select_related(
                'ancien_compteur__ouvrage', 'nouveau_compteur', 'created_by'
            ).get(id=changement.id)
        ),
    })


@login_required
@require_GET
def api_compteurs_releves_preview(request):
    compteur_id = (request.GET.get('compteur_id') or '').strip()
    if not compteur_id:
        return JsonResponse({'success': False, 'error': 'Compteur requis.'}, status=400)

    compteur = get_object_or_404(_allowed_compteurs_queryset(request.user), id=compteur_id)

    try:
        date_releve = _parse_date(request.GET.get('date_releve'))
        nouvel_index = _parse_decimal(request.GET.get('nouvel_index'), 'nouvel_index', 'Le nouvel index')
        exclude_releve_id = (request.GET.get('releve_id') or '').strip() or None
        snapshot = _build_snapshot(compteur, date_releve, nouvel_index, exclude_releve_id=exclude_releve_id)
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)

    classement_apercu = sc.classer_periode(
        sc.Periode(
            date_fin=date_releve,
            jours=max((date_releve - snapshot['date_debut_calcul']).days, 1),
            volume_tete=float(snapshot['volume_tete']),
            volume_aval=float(snapshot['volume_aval']),
        ),
        svc_seuils.seuil_pour_classement(_seuil_modele_du_compteur(compteur)),
    )

    return JsonResponse({
        'success': True,
        'data': {
            'compteur_id': str(compteur.id),
            'compteur_numero': compteur.numerocompteur,
            'ancien_index': float(snapshot['ancien_index']),
            'nouvel_index': float(nouvel_index),
            'volume_tete': float(snapshot['volume_tete']),
            'volume_aval': float(snapshot['volume_aval']),
            'ecart_volume': float(snapshot['ecart_volume']),
            'nb_points_eau_aval': snapshot['nb_points_eau_aval'],
            'points_details': snapshot['points_details'],
            'date_debut_calcul': snapshot['date_debut_calcul'].strftime('%Y-%m-%d'),
            'date_debut_calcul_display': snapshot['date_debut_calcul'].strftime('%d/%m/%Y'),
            'date_fin_calcul': snapshot['date_fin_calcul'].strftime('%Y-%m-%d'),
            'date_fin_calcul_display': snapshot['date_fin_calcul'].strftime('%d/%m/%Y'),
            'duree_calcul_jours': max((snapshot['date_fin_calcul'] - snapshot['date_debut_calcul']).days, 0),
            'aval_estime': snapshot['aval_estime'],
            'explication_required': classement_apercu in (sc.RUPTURE_TETE, sc.RUPTURE_AVAL),
            'classement': classement_apercu,
            'classement_label': CLASSEMENT_LABELS[classement_apercu],
        }
    })


@login_required
@require_GET
def api_compteurs_releves_detail(request, releve_id):
    releve = get_object_or_404(
        ReleveCompteurTete.objects.select_related('compteur_tete', 'compteur_tete__ouvrage').filter(
            compteur_tete__in=_allowed_compteurs_queryset(request.user)
        ),
        id=releve_id,
    )
    previous_releve = _get_previous_releve(
        releve.compteur_tete,
        releve.date_releve,
        exclude_id=releve.id,
    )
    date_debut_calcul = (
        previous_releve.date_releve
        if previous_releve else
        _first_compteur_calculation_start(releve.compteur_tete, releve.date_releve)
    )
    volume_aval, points_details = _get_downstream_breakdown(
        releve.compteur_tete,
        date_debut_calcul,
        releve.date_releve,
    )
    serialized_releve = _serialize_releve(
        releve,
        downstream_data=(volume_aval, points_details),
    )
    serialized_releve['volume_aval'] = float(volume_aval)
    serialized_releve['ecart_volume'] = float(_decimal_or_zero(releve.volume_tete) - volume_aval)
    serialized_releve['aval_estime'] = any(
        detail['estimation_utilisee'] for detail in points_details
    )
    return JsonResponse({
        'success': True,
        'releve': serialized_releve,
        'points_details': points_details,
        'point_assignment': _build_compteur_points_payload(request.user, releve.compteur_tete),
    })


@login_required
@require_GET
def api_compteurs_points_management(request):
    compteur = _get_compteur_from_request(request.user, request.GET.get('compteur_id'))
    return JsonResponse({
        'success': True,
        'data': _build_compteur_points_payload(request.user, compteur),
    })


@login_required
@require_http_methods(["POST"])
def api_compteurs_points_attach(request):
    try:
        compteur = _get_compteur_from_request(request.user, request.POST.get('compteur_id'))
        point = _get_allowed_point_for_compteur(request.user, compteur, request.POST.get('point_id'))
        old_compteur = point.compteur_tete

        with transaction.atomic():
            point.compteur_tete = compteur
            point.save(update_fields=['compteur_tete'])
            if old_compteur and old_compteur.id != compteur.id:
                _resequence_releves(old_compteur)
            _resequence_releves(compteur)
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)

    return JsonResponse({
        'success': True,
        'message': "Point d'eau affecte au compteur.",
        'data': _build_compteur_points_payload(request.user, compteur),
    })


@login_required
@require_http_methods(["POST"])
def api_compteurs_points_detach(request, point_id):
    point = get_object_or_404(_allowed_points_queryset(request.user), id=point_id)
    old_compteur = point.compteur_tete

    if old_compteur_id := (request.POST.get('compteur_id') or '').strip():
        if not old_compteur or str(old_compteur.id) != old_compteur_id:
            return JsonResponse({
                'success': False,
                'errors': {'point_id': ["Le point d'eau n'est plus rattache a ce compteur."]},
            }, status=400)

    if not old_compteur:
        return JsonResponse({
            'success': False,
            'errors': {'point_id': ["Le point d'eau n'est rattache a aucun compteur."]},
        }, status=400)

    try:
        with transaction.atomic():
            point.compteur_tete = None
            point.save(update_fields=['compteur_tete'])
            _resequence_releves(old_compteur)
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)

    return JsonResponse({
        'success': True,
        'message': "Point d'eau retire du compteur.",
        'data': _build_compteur_points_payload(request.user, old_compteur),
    })


@login_required
@require_http_methods(["POST"])
def api_compteurs_points_move(request, point_id):
    point = get_object_or_404(_allowed_points_queryset(request.user), id=point_id)
    old_compteur = point.compteur_tete

    try:
        target_compteur = _get_compteur_from_request(request.user, request.POST.get('target_compteur_id'))
        if not old_compteur:
            raise ValidationError({'point_id': ["Le point d'eau n'est rattache a aucun compteur."]})
        if _reseau_source_id(point.ouvrage) != _reseau_source_id(target_compteur.ouvrage):
            raise ValidationError({
                'target_compteur_id': ["Le nouveau compteur doit appartenir au meme ouvrage."]
            })
        if old_compteur.id == target_compteur.id:
            raise ValidationError({
                'target_compteur_id': ["Choisissez un autre compteur pour effectuer le changement."]
            })

        with transaction.atomic():
            point.compteur_tete = target_compteur
            point.save(update_fields=['compteur_tete'])
            _resequence_releves(old_compteur)
            _resequence_releves(target_compteur)
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)

    return JsonResponse({
        'success': True,
        'message': "Point d'eau deplace vers un autre compteur.",
        'data': _build_compteur_points_payload(request.user, old_compteur),
    })


@login_required
@require_http_methods(["POST"])
def api_compteurs_releves_create(request):
    try:
        compteur = _get_compteur_from_request(request.user, request.POST.get('compteur_id'))
        date_releve = _parse_date(request.POST.get('date_releve'))
        nouvel_index = _parse_decimal(request.POST.get('nouvel_index'), 'nouvel_index', 'Le nouvel index')
        snapshot = _build_snapshot(compteur, date_releve, nouvel_index)
        cause_ecart, explication_ecart = _validate_cause_rupture(
            compteur, date_releve, snapshot,
            request.POST.get('cause_ecart'), request.POST.get('explication_ecart'),
        )

        with transaction.atomic():
            releve = ReleveCompteurTete.objects.create(
                compteur_tete=compteur,
                date_releve=date_releve,
                ancien_index=snapshot['ancien_index'],
                nouvel_index=nouvel_index,
                volume_tete=snapshot['volume_tete'],
                volume_aval=snapshot['volume_aval'],
                ecart_volume=snapshot['ecart_volume'],
                nb_points_eau_aval=snapshot['nb_points_eau_aval'],
                explication_ecart=explication_ecart,
                cause_ecart=cause_ecart,
            )
            _resequence_releves(compteur)
            releve.refresh_from_db()
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)
    except IntegrityError:
        return JsonResponse({
            'success': False,
            'errors': {'date_releve': ["Un releve existe deja pour ce compteur a cette date."]},
        }, status=400)

    return JsonResponse({
        'success': True,
        'message': 'Releve enregistre avec succes.',
        'releve': _serialize_releve(releve),
    })


@login_required
@require_http_methods(["POST"])
def api_compteurs_releves_update(request, releve_id):
    releve = get_object_or_404(
        ReleveCompteurTete.objects.select_related('compteur_tete').filter(
            compteur_tete__in=_allowed_compteurs_queryset(request.user)
        ),
        id=releve_id,
    )

    ancien_compteur = releve.compteur_tete

    try:
        compteur = _get_compteur_from_request(request.user, request.POST.get('compteur_id'))
        date_releve = _parse_date(request.POST.get('date_releve'))
        nouvel_index = _parse_decimal(request.POST.get('nouvel_index'), 'nouvel_index', 'Le nouvel index')
        snapshot = _build_snapshot(compteur, date_releve, nouvel_index, exclude_releve_id=str(releve.id))
        cause_ecart, explication_ecart = _validate_cause_rupture(
            compteur, date_releve, snapshot,
            request.POST.get('cause_ecart'), request.POST.get('explication_ecart'),
        )

        with transaction.atomic():
            releve.cause_ecart = cause_ecart
            releve.compteur_tete = compteur
            releve.date_releve = date_releve
            releve.nouvel_index = nouvel_index
            releve.explication_ecart = explication_ecart
            releve.ancien_index = snapshot['ancien_index']
            releve.volume_tete = snapshot['volume_tete']
            releve.volume_aval = snapshot['volume_aval']
            releve.ecart_volume = snapshot['ecart_volume']
            releve.nb_points_eau_aval = snapshot['nb_points_eau_aval']
            releve.save()

            if ancien_compteur_id := getattr(ancien_compteur, 'id', None):
                if ancien_compteur_id != compteur.id:
                    _resequence_releves(ancien_compteur)
            _resequence_releves(compteur)
            releve.refresh_from_db()
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)
    except IntegrityError:
        return JsonResponse({
            'success': False,
            'errors': {'date_releve': ["Un releve existe deja pour ce compteur a cette date."]},
        }, status=400)

    return JsonResponse({
        'success': True,
        'message': 'Releve modifie avec succes.',
        'releve': _serialize_releve(releve),
    })


@login_required
@require_http_methods(["POST"])
def api_compteurs_releves_delete(request, releve_id):
    releve = get_object_or_404(
        ReleveCompteurTete.objects.select_related('compteur_tete').filter(
            compteur_tete__in=_allowed_compteurs_queryset(request.user)
        ),
        id=releve_id,
    )
    compteur = releve.compteur_tete

    try:
        with transaction.atomic():
            releve.delete()
            _resequence_releves(compteur)
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': {'__all__': exc.messages}}, status=400)

    return JsonResponse({
        'success': True,
        'message': 'Releve supprime avec succes.',
    })


@login_required
@require_GET
def compteurs_releves_template_excel(request, ouvrage_id=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = 'Template Releves'

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="28A745", end_color="28A745", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center")

    headers = ['ID Compteur', 'Numero Compteur', 'Date Releve (JJ/MM/AAAA)', 'Nouvel Index', 'Explication (si ecart)']
    
    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment

    ouvrages, selected_ouvrage = _selected_ouvrage_from_request(request.user, ouvrage_id)
    compteurs_qs = _allowed_compteurs_queryset(request.user)
    if selected_ouvrage:
         compteurs_qs = compteurs_qs.filter(ouvrage=selected_ouvrage)

    for row_num, compteur in enumerate(compteurs_qs.order_by('ouvrage__nom_ouvrage', 'numerocompteur')[:50], 2):
        ws.cell(row=row_num, column=1, value=str(compteur.id))
        ws.cell(row=row_num, column=2, value=str(compteur.numerocompteur))
        ws.cell(row=row_num, column=3, value=timezone.now().strftime('%d/%m/%Y'))
        ws.cell(row=row_num, column=4, value='')
        ws.cell(row=row_num, column=5, value='')

    for column in ws.columns:
        max_length = 0
        column_letter = get_column_letter(column[0].column)
        for cell in column:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        ws.column_dimensions[column_letter].width = min(max_length + 2, 40)

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="template_releves_compteurs.xlsx"'
    wb.save(response)
    return response


def _ajouter_onglet_categories_par_ouvrage(
    wb, user, selected_ouvrage, details_par_compteur, header_font, header_fill, header_alignment,
):
    """Onglet « Categories par ouvrage » : une ligne par compteur, regroupee par ouvrage, avec
    stabilite, rupture et taille de branche (memes regles que la page)."""
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    compteurs = _allowed_compteurs_queryset(user).select_related('ouvrage', 'seuil').prefetch_related(
        'releves_compteur_tete'
    )
    if selected_ouvrage:
        compteurs = compteurs.filter(ouvrage=selected_ouvrage)
    compteurs = sorted(
        compteurs,
        key=lambda c: ((c.ouvrage.nom_ouvrage if c.ouvrage else '').lower(), (c.numerocompteur or '').lower()),
    )

    parametres = _seuils_m3_jour()
    ws = wb.create_sheet('Categories par ouvrage')
    headers = [
        'Ouvrage', 'Compteur', 'Nb releves',
        'Stabilite', 'Origine stabilite',
        'Rupture (dernier releve)', 'Nb ruptures en tete', 'Nb ruptures en aval',
        'Taille de branche', 'Conso mediane (L/j)',
    ]
    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment

    groupe_font = Font(bold=True)
    groupe_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    row_num = 2
    ouvrage_courant = object()
    for compteur in compteurs:
        nom_ouvrage = compteur.ouvrage.nom_ouvrage if compteur.ouvrage else 'Sans ouvrage'
        if nom_ouvrage != ouvrage_courant:
            ouvrage_courant = nom_ouvrage
            nb = sum(1 for c in compteurs if (c.ouvrage.nom_ouvrage if c.ouvrage else 'Sans ouvrage') == nom_ouvrage)
            for col in range(1, len(headers) + 1):
                ws.cell(row=row_num, column=col).fill = groupe_fill
            titre = ws.cell(row=row_num, column=1, value=f"{nom_ouvrage} ({nb} compteur{'s' if nb > 1 else ''})")
            titre.font = groupe_font
            row_num += 1

        details = details_par_compteur.get(compteur.pk, [])  # du plus recent au plus ancien
        code, source = _categorie_compteur(compteur, parametres)
        valeurs = [d['m3_jour'] for d in details if d['m3_jour'] is not None and d['volume_tete'] > sc.VOLUME_TETE_MIN]
        conso_l_jour = _en_litres(statistics.median(valeurs)) if valeurs else None
        suivi = _recommandation_suivi(conso_l_jour)

        ws.cell(row=row_num, column=1, value=nom_ouvrage)
        ws.cell(row=row_num, column=2, value=compteur.numerocompteur)
        ws.cell(row=row_num, column=3, value=len(details))
        ws.cell(row=row_num, column=4, value=CATEGORIE_LABELS.get(code, code))
        ws.cell(row=row_num, column=5, value='Validee' if source == 'valide' else 'Proposition auto')
        ws.cell(row=row_num, column=6, value=details[0]['classement_label'] if details else '')
        ws.cell(row=row_num, column=7, value=sum(1 for d in details if d['classement'] == sc.RUPTURE_TETE))
        ws.cell(row=row_num, column=8, value=sum(1 for d in details if d['classement'] == sc.RUPTURE_AVAL))
        ws.cell(row=row_num, column=9, value=suivi['suivi_label'])
        ws.cell(row=row_num, column=10, value=None if conso_l_jour is None else round(conso_l_jour))
        row_num += 1

    for col_num in range(1, len(headers) + 1):
        letter = get_column_letter(col_num)
        longueur = max(len(str(c.value)) for c in ws[letter] if c.value is not None)
        ws.column_dimensions[letter].width = min(longueur + 2, 45)
    ws.freeze_panes = 'A2'


@login_required
@require_GET
@_avec_cache_calculs
def compteurs_releves_export_excel(request, ouvrage_id=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    ouvrages, selected_ouvrage = _selected_ouvrage_from_request(request.user, ouvrage_id)
    
    releves_qs = ReleveCompteurTete.objects.select_related(
        'compteur_tete', 'compteur_tete__ouvrage', 'compteur_tete__seuil'
    ).filter(
        compteur_tete__in=_allowed_compteurs_queryset(request.user)
    )

    if selected_ouvrage:
        releves_qs = releves_qs.filter(compteur_tete__ouvrage=selected_ouvrage)

    releves_qs = releves_qs.order_by('compteur_tete__numerocompteur', '-date_releve')

    wb = Workbook()
    ws = wb.active
    ws.title = 'Releves Compteurs'

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center")

    headers = [
        'ID Releve', 'ID Compteur', 'Numero Compteur', 'Nom Ouvrage', 'Date Releve', 
        'Ancien Index', 'Nouvel Index', 'Volume Tete', 'Volume Aval', 'Ecart Volume', 
        'Nb Points Eau Aval', 'Explication Ecart',
        'Ecart signe (%)', 'Classement', 'Categorie compteur', 'Ecart reference (%)', 'Tolerance (points)',
        'Cause rupture', 'Saisie a verifier',
        'Ecart L/jour', 'Ecart L/point d\'eau/jour', 'Exces vs norme (L/jour)', 'Conclusion',
    ]

    for col_num, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment

    details_par_compteur = {}
    for row_num, releve in enumerate(releves_qs, 2):
        ws.cell(row=row_num, column=1, value=str(releve.id))
        ws.cell(row=row_num, column=2, value=str(releve.compteur_tete.id))
        ws.cell(row=row_num, column=3, value=releve.compteur_tete.numerocompteur)
        ws.cell(row=row_num, column=4, value=releve.compteur_tete.ouvrage.nom_ouvrage if releve.compteur_tete.ouvrage else '')
        ws.cell(row=row_num, column=5, value=releve.date_releve.strftime('%d/%m/%Y'))
        ws.cell(row=row_num, column=6, value=float(_decimal_or_zero(releve.ancien_index)))
        ws.cell(row=row_num, column=7, value=float(_decimal_or_zero(releve.nouvel_index)))
        ws.cell(row=row_num, column=8, value=float(_decimal_or_zero(releve.volume_tete)))
        ws.cell(row=row_num, column=9, value=float(_decimal_or_zero(releve.volume_aval)))
        ws.cell(row=row_num, column=10, value=float(_decimal_or_zero(releve.ecart_volume)))
        ws.cell(row=row_num, column=11, value=int(releve.nb_points_eau_aval or 0))
        ws.cell(row=row_num, column=12, value=releve.explication_ecart or '')
        detail = _serialize_releve(releve)
        ws.cell(row=row_num, column=13, value=None if detail['ecart_signe'] is None else round(detail['ecart_signe'], 1))
        ws.cell(row=row_num, column=14, value=detail['classement_label'])
        ws.cell(row=row_num, column=15, value=detail['categorie_label'])
        ws.cell(row=row_num, column=16, value=detail['ecart_reference'])
        ws.cell(row=row_num, column=17, value=detail['tolerance'])
        ws.cell(row=row_num, column=18, value=detail['cause_ecart_label'])
        ws.cell(row=row_num, column=19, value='Oui' if detail['a_verifier'] else '')
        arrondi = lambda v, n: None if v is None else round(v, n)
        ws.cell(row=row_num, column=20, value=arrondi(detail['ecart_l_jour'], 0))
        ws.cell(row=row_num, column=21, value=arrondi(detail['ecart_l_point_jour'], 1))
        ws.cell(row=row_num, column=22, value=arrondi(detail['exces_l_jour'], 0))
        ws.cell(row=row_num, column=23, value=detail['niveau_label'])
        details_par_compteur.setdefault(releve.compteur_tete_id, []).append(detail)

    _ajouter_onglet_categories_par_ouvrage(
        wb, request.user, selected_ouvrage, details_par_compteur,
        header_font, header_fill, header_alignment,
    )

    for column in ws.columns:
        max_length = 0
        column_letter = get_column_letter(column[0].column)
        for cell in column:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        ws.column_dimensions[column_letter].width = min(max_length + 2, 40)

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    
    filename = "export_releves_compteurs.xlsx"
    if selected_ouvrage:
        import re
        safe_name = re.sub(r'[^a-zA-Z0-9_\-]', '_', selected_ouvrage.nom_ouvrage)
        filename = f"export_releves_compteurs_{safe_name}.xlsx"
    
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


@login_required
@require_http_methods(["POST"])
def compteurs_releves_import_excel(request, ouvrage_id=None):
    from openpyxl import load_workbook
    from datetime import datetime

    redirect_url = 'organization:compteurs_releves_list_ouvrage' if ouvrage_id else 'organization:compteurs_releves_list'
    kwargs = {'ouvrage_id': ouvrage_id} if ouvrage_id else {}

    if 'excel_file' not in request.FILES:
        messages.error(request, 'Aucun fichier sélectionné.')
        return redirect(redirect_url, **kwargs)

    excel_file = request.FILES['excel_file']
    if not (excel_file.name.endswith('.xlsx') or excel_file.name.endswith('.xls')):
        messages.error(request, 'Le fichier doit être un fichier Excel (.xlsx ou .xls).')
        return redirect(redirect_url, **kwargs)

    try:
        wb = load_workbook(excel_file, data_only=True)
        ws = wb.active

        headers = []
        for cell in ws[1]:
            headers.append(str(cell.value or '').lower().replace(' ', '_').strip())

        if not headers or 'nouvel_index' not in headers:
             messages.error(request, "Format de fichier invalide. Utilisez le template Excel recommandé.")
             return redirect(redirect_url, **kwargs)

        created_count = 0
        updated_count = 0
        error_messages = []

        allowed_compteurs = {str(c.id): c for c in _allowed_compteurs_queryset(request.user)}

        for row_num in range(2, ws.max_row + 1):
            row_data = {}
            for col_num, header in enumerate(headers, 1):
                if not header: continue
                val = ws.cell(row=row_num, column=col_num).value
                if isinstance(val, datetime):
                     val = val.strftime('%d/%m/%Y')
                row_data[header] = str(val).strip() if val is not None else ''

            id_compteur = row_data.get('id_compteur', '')
            numero = row_data.get('numero_compteur', '')
            nouvel_index_str = row_data.get('nouvel_index', '')
            date_releve_str = row_data.get('date_releve_(jj/mm/aaaa)', '') or row_data.get('date_releve', '')
            explication = row_data.get('explication_(si_ecart)', '') or row_data.get('explication_ecart', '') or row_data.get('explication', '')

            if not nouvel_index_str and not date_releve_str:
                continue

            try:
                compteur = None
                if id_compteur in allowed_compteurs:
                    compteur = allowed_compteurs[id_compteur]
                else:
                    found = [c for c in allowed_compteurs.values() if c.numerocompteur == numero]
                    if found: 
                        compteur = found[0]

                if not compteur:
                    raise Exception(f"Compteur introuvable ou non autorisé (ID: '{id_compteur}', numero: '{numero}')")

                try:
                     date_releve = _parse_date(date_releve_str)
                except ValidationError:
                     raise Exception(f"Date de relevé invalide ou manquante: {date_releve_str}")

                try:
                     nouvel_index = _parse_decimal(nouvel_index_str, 'nouvel_index', 'Le nouvel index')
                except ValidationError:
                     raise Exception(f"Nouvel index invalide ou manquant: {nouvel_index_str}")

                existing_releve = ReleveCompteurTete.objects.filter(compteur_tete=compteur, date_releve=date_releve).first()
                if existing_releve:
                    snapshot = _build_snapshot(compteur, date_releve, nouvel_index, exclude_releve_id=str(existing_releve.id))
                    explic = _validate_gap_explanation(
                        snapshot['ecart_volume'],
                        explication,
                        volume_tete=snapshot['volume_tete'],
                        require_explanation=False,
                    )
                    with transaction.atomic():
                        existing_releve.nouvel_index = nouvel_index
                        existing_releve.ancien_index = snapshot['ancien_index']
                        existing_releve.volume_tete = snapshot['volume_tete']
                        existing_releve.volume_aval = snapshot['volume_aval']
                        existing_releve.ecart_volume = snapshot['ecart_volume']
                        existing_releve.nb_points_eau_aval = snapshot['nb_points_eau_aval']
                        existing_releve.explication_ecart = explic
                        existing_releve.save()
                        _resequence_releves(compteur)
                    updated_count += 1
                else:
                    snapshot = _build_snapshot(compteur, date_releve, nouvel_index)
                    explic = _validate_gap_explanation(
                        snapshot['ecart_volume'],
                        explication,
                        volume_tete=snapshot['volume_tete'],
                        require_explanation=False,
                    )
                    with transaction.atomic():
                        ReleveCompteurTete.objects.create(
                            compteur_tete=compteur,
                            date_releve=date_releve,
                            ancien_index=snapshot['ancien_index'],
                            nouvel_index=nouvel_index,
                            volume_tete=snapshot['volume_tete'],
                            volume_aval=snapshot['volume_aval'],
                            ecart_volume=snapshot['ecart_volume'],
                            nb_points_eau_aval=snapshot['nb_points_eau_aval'],
                            explication_ecart=explic,
                        )
                        _resequence_releves(compteur)
                    created_count += 1

            except Exception as e:
                msg = getattr(e, 'messages', [str(e)])[0] if hasattr(e, 'messages') else str(e)
                error_messages.append(f"Ligne {row_num}: {msg}")

        if created_count > 0:
            messages.success(request, f"{created_count} relevé(s) importé(s) avec succès.")
        if updated_count > 0:
            messages.success(request, f"{updated_count} relevé(s) mis à jour avec succès.")
            
        if error_messages:
            for error in error_messages[:5]:
                messages.error(request, error)
            if len(error_messages) > 5:
                messages.warning(request, f"...et {len(error_messages) - 5} autres erreurs.")
        elif created_count == 0 and updated_count == 0:
            messages.warning(request, "Aucune donnée n'a été importée.")

    except Exception as e:
        messages.error(request, f"Erreur système lors de l'import : {str(e)}")

    return redirect(redirect_url, **kwargs)


# ---------------------------------------------------------------------------
# Seuils par compteur (proposition, validation, causes)
# ---------------------------------------------------------------------------

def _decimal_ou_none(valeur, champ):
    valeur = (valeur if valeur is not None else '').strip() if isinstance(valeur, str) else valeur
    if valeur in (None, ''):
        return None
    try:
        return Decimal(str(valeur).replace(',', '.'))
    except InvalidOperation:
        raise ValidationError({champ: "Valeur numerique invalide."})


def _facteur_bande_compteur(compteur, nombre_elements_par_releve=None):
    """Facteur de bande d'un compteur (memoise pendant une requete en lecture seule).

    Le resultat ne depend que du compteur : `nombre_elements_par_releve` n'est qu'un raccourci
    (les periodes absentes sont recalculees par le calcul aval, avec le meme resultat).
    """
    cache = _cache_calculs.get()
    cle = str(compteur.pk)
    if cache is not None and cle in cache.facteurs:
        return cache.facteurs[cle]
    resultat = _facteur_bande_compteur_calcul(compteur, nombre_elements_par_releve)
    if cache is not None:
        cache.facteurs[cle] = resultat
    return resultat


def _facteur_bande_compteur_calcul(compteur, nombre_elements_par_releve=None):
    """Convertit l'échelle de référence en L/pt/j avec les rattachements mesurés.

    ``nombre_elements_par_releve`` est indexé par l'identifiant du relevé de fin
    de période; chaque effectif inclut compteurs secondaires et points terminaux.
    """
    releves = sorted(compteur.releves_compteur_tete.all(), key=lambda r: (r.date_releve, r.created_at))
    valeurs = []
    for precedent, courant in zip(releves, releves[1:]):
        volume_tete = float(courant.volume_tete or 0)
        nb_points = None
        if nombre_elements_par_releve is not None:
            nb_points = nombre_elements_par_releve.get(str(courant.pk))
        if nb_points is None:
            _, details_aval = _get_downstream_breakdown(
                compteur, precedent.date_releve, courant.date_releve,
            )
            nb_points = len(details_aval)
        if volume_tete <= sc.VOLUME_TETE_MIN or nb_points <= 0:
            continue
        jours = max((courant.date_releve - precedent.date_releve).days, 1)
        valeurs.append(volume_tete / jours / nb_points)
    if not valeurs:
        return None
    # Une unité de l'écart relatif est convertie en L/pt/j par le volume tête
    # médian par élément et par jour de la série, multiplié par 10 (100 %).
    # Les valeurs sont déjà normalisées par le nombre mesuré sur chaque période.
    return statistics.median(valeurs) * 1000 / 100.0


def _l_point_jour_par_pourcent(compteur):
    """Alias historique conservé pour l'API du graphique."""
    return _facteur_bande_compteur(compteur)


def _serialize_seuil(compteur):
    seuil = _seuil_modele_du_compteur(compteur) or svc_seuils.obtenir_seuil(compteur)

    def num(valeur):
        return None if valeur is None else float(valeur)

    return {
        'l_point_jour_par_pct': _l_point_jour_par_pourcent(compteur),
        'compteur_id': str(compteur.id),
        'compteur_numero': compteur.numerocompteur,
        'ouvrage_nom': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
        'mode': seuil.mode,
        'categorie': seuil.categorie,
        'categorie_label': CATEGORIE_LABELS.get(seuil.categorie, seuil.categorie),
        'ecart_reference': num(seuil.ecart_reference),
        'tolerance': num(seuil.tolerance),
        'plancher_m3_jour': num(seuil.plancher_m3_jour),
        'commentaire': seuil.commentaire,
        'valide_par': seuil.valide_par.get_username() if seuil.valide_par else '',
        'valide_le': seuil.valide_le.strftime('%d/%m/%Y %H:%M') if seuil.valide_le else '',
        'fenetre_debut': seuil.fenetre_debut.strftime('%Y-%m-%d') if seuil.fenetre_debut else '',
        'proposition': {
            'categorie': seuil.proposition_categorie,
            'categorie_label': CATEGORIE_LABELS.get(seuil.proposition_categorie, ''),
            'ecart_reference': num(seuil.proposition_ecart_reference),
            'tolerance': num(seuil.proposition_tolerance),
            'alertes': [CATEGORIE_LABELS.get(a, a) for a in (seuil.proposition_alertes or [])],
            'nb_periodes': seuil.proposition_nb_periodes,
            'calculee_le': seuil.proposition_calculee_le.strftime('%d/%m/%Y %H:%M') if seuil.proposition_calculee_le else '',
        },
        'historique': [
            {
                'categorie': CATEGORIE_LABELS.get(h.categorie, h.categorie),
                'ecart_reference': num(h.ecart_reference),
                'tolerance': num(h.tolerance),
                'mode': h.mode,
                'modifie_le': h.modifie_le.strftime('%d/%m/%Y %H:%M'),
                'modifie_par': h.modifie_par.get_username() if h.modifie_par else '',
            }
            for h in seuil.historique.select_related('modifie_par')[:5]
        ],
    }


@login_required
@require_GET
@_avec_cache_calculs
def api_compteur_historique(request, compteur_id):
    """Evolution de l'ecart (L/point/j) d'un compteur dans le temps, avec sa bande toleree a chaque periode."""
    compteur = get_object_or_404(
        _allowed_compteurs_queryset(request.user).select_related('ouvrage'), id=compteur_id,
    )
    releves_qs = compteur.releves_compteur_tete.select_related('compteur_tete__ouvrage').order_by('date_releve', 'created_at')
    releves = list(releves_qs)
    downstream_data_by_releve = {}
    for precedent, courant in zip(releves, releves[1:]):
        downstream_data_by_releve[str(courant.pk)] = _get_downstream_breakdown(
            compteur, precedent.date_releve, courant.date_releve,
        )
    details_par_releve = {
        releve_id: data[1] for releve_id, data in downstream_data_by_releve.items()
    }
    categorie, _source = _categorie_compteur(compteur, _seuils_m3_jour(), details_par_releve)
    rows = []
    nombre_elements_par_releve = {
        releve_id: len(details)
        for releve_id, details in details_par_releve.items()
    }
    facteur_historique = _facteur_bande_compteur(compteur, nombre_elements_par_releve)
    for previous, courant in zip(releves, releves[1:]):
        downstream_data = downstream_data_by_releve[str(courant.pk)]
        rows.append(_serialize_releve(courant, downstream_data=downstream_data))
    seuil_historique = _seuil_modele_du_compteur(compteur)
    borne_basse = borne_haute = None
    if (
        facteur_historique is not None and facteur_historique > 0
        and seuil_historique and seuil_historique.mode == 'valide'
        and categorie in (sc.STABLE, sc.ECART_STRUCTUREL)
        and seuil_historique.ecart_reference is not None
        and seuil_historique.tolerance is not None
    ):
        borne_basse = (
            float(seuil_historique.ecart_reference) - float(seuil_historique.tolerance)
        ) * facteur_historique
        borne_haute = (
            float(seuil_historique.ecart_reference) + float(seuil_historique.tolerance)
        ) * facteur_historique
    for row in rows:
        row['borne_basse_l_point_jour'] = borne_basse
        row['borne_haute_l_point_jour'] = borne_haute
        details = details_par_releve.get(row['id'], [])
        periode = sc.Periode(
            date_fin=date.fromisoformat(row['date_fin_calcul']),
            jours=max(row['duree_calcul_jours'], 1),
            volume_tete=row['volume_tete'], volume_aval=row['volume_aval'],
            nb_points=len(details),
        )
        calage = sc.calculer_rendement_cale(periode, categorie, borne_basse, borne_haute)
        row.update(calage)
        row['rendement_cale'] = calage['rendement_cale']
        row['rendement_cale_display'] = (
            sc.formater_pourcentage(calage['rendement_cale']) if calage['calable'] else 'non calé'
        )
        row['rendement_calable'] = calage['calable']
    utiles = [r['m3_jour'] for r in rows if r['m3_jour'] is not None and r['volume_tete'] > sc.VOLUME_TETE_MIN]
    mediane = statistics.median(utiles) if utiles else None
    suivi = _recommandation_suivi(_en_litres(mediane) if mediane is not None else None)
    if suivi['suivi_niveau'] == 'micro':
        groupe = 'micro'
    elif categorie == 'stable':
        groupe = 'stable'
    else:
        groupe = 'autre'

    points = []
    for row in rows:
        nb_points = row.get('nb_elements_mesures_aval') or 0
        bande_min = row.get('borne_basse_l_point_jour')
        bande_max = row.get('borne_haute_l_point_jour')
        mesure = row['ecart_l_point_jour'] if row['volume_tete'] > sc.VOLUME_TETE_MIN else None
        points.append({
            'date': row['date_releve_display'],
            'mesure': None if mesure is None else round(mesure, 1),
            'min': None if bande_min is None else round(bande_min, 1),
            'max': None if bande_max is None else round(bande_max, 1),
            'classement': row['classement'],
            'classement_label': row['classement_label'],
            'nb_points': nb_points,
        })
    return JsonResponse({
        'success': True,
        'compteur': compteur.numerocompteur,
        'ouvrage': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
        'groupe': groupe,
        'categorie': CATEGORIE_LABELS.get(categorie, categorie),
        'suivi': suivi['suivi_label'],
        'points': points,
        'peut_valider': _peut_valider_seuils(request.user),
        'facteur': _facteur_bande_courant(rows, mediane),
    })


def _facteur_bande_courant(rows, mediane):
    """L/pt/j que represente 1 % d'ecart au dernier releve (meme conversion que la bande du graphique)."""
    if mediane is None:
        return None
    for row in reversed(rows):
        nb_points = row.get('nb_points_eau_aval') or 0
        if nb_points > 0:
            return mediane * 1000.0 / 100.0 / nb_points
    return None


@login_required
@require_http_methods(["POST"])
def api_compteur_bande_enregistrer(request, compteur_id):
    """Enregistre (valide) la bande tolerée d'un compteur a partir d'un min et d'un max en L/pt/j.

    Reference = milieu de la bande, tolerance = demi-largeur, stockes en % comme les autres seuils.
    """
    if not _peut_valider_seuils(request.user):
        return JsonResponse({'success': False, 'error': "Reserve aux responsables."}, status=403)
    compteur = get_object_or_404(
        _allowed_compteurs_queryset(request.user).select_related('ouvrage', 'seuil'), id=compteur_id,
    )
    try:
        bande_min = _decimal_ou_none(request.POST.get('min'), 'min')
        bande_max = _decimal_ou_none(request.POST.get('max'), 'max')
        if bande_min is None or bande_max is None:
            raise ValidationError({'min': "Saisissez un min et un max."})
        if bande_max <= bande_min:
            raise ValidationError({'max': "Le max doit etre superieur au min."})
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)

    rows = [_serialize_releve(r) for r in compteur.releves_compteur_tete.select_related('compteur_tete__ouvrage').order_by('date_releve')]
    utiles = [r['m3_jour'] for r in rows if r['m3_jour'] is not None and r['volume_tete'] > sc.VOLUME_TETE_MIN]
    facteur = _facteur_bande_courant(rows, statistics.median(utiles) if utiles else None)
    if not facteur:
        return JsonResponse({'success': False, 'error': "Pas assez de releves pour convertir en L/pt/j."}, status=400)

    seuil = svc_seuils.obtenir_seuil(compteur)
    categorie = seuil.categorie
    if categorie not in sc.CATEGORIES_AVEC_SEUIL:
        categorie = seuil.proposition_categorie if seuil.proposition_categorie in sc.CATEGORIES_AVEC_SEUIL else sc.STABLE
    f = Decimal(str(facteur))
    reference = (bande_min + bande_max) / 2 / f
    tolerance = (bande_max - bande_min) / 2 / f
    svc_seuils.valider_seuil(
        seuil, request.user, categorie=categorie, ecart_reference=reference.quantize(Decimal('0.001')),
        tolerance=tolerance.quantize(Decimal('0.001')), commentaire='Bande saisie sur le graphique historique',
    )
    return JsonResponse({
        'success': True,
        'message': f"Bande enregistree : {bande_min} a {bande_max} L/pt/j (categorie {CATEGORIE_LABELS.get(categorie, categorie)}).",
    })


@login_required
@require_GET
def api_compteurs_seuils_list(request):
    ouvrage_id = (request.GET.get('ouvrage_id') or '').strip()
    compteurs = _allowed_compteurs_queryset(request.user).select_related('ouvrage', 'seuil').prefetch_related(
        'releves_compteur_tete'
    )
    if ouvrage_id:
        compteurs = compteurs.filter(ouvrage_id=ouvrage_id)
    compteurs = compteurs.order_by('ouvrage__nom_ouvrage', 'numerocompteur')
    return JsonResponse({
        'success': True,
        'peut_valider': _peut_valider_seuils(request.user),
        'seuils': [_serialize_seuil(compteur) for compteur in compteurs],
    })


@login_required
@require_http_methods(["POST"])
def api_compteurs_seuil_recalculer(request, compteur_id):
    if not _peut_valider_seuils(request.user):
        return JsonResponse({'success': False, 'error': "Reserve aux responsables."}, status=403)
    compteur = get_object_or_404(_allowed_compteurs_queryset(request.user), id=compteur_id)
    try:
        depuis = _parse_date(request.POST.get('depuis'), 'depuis') if request.POST.get('depuis') else None
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)
    svc_seuils.recalculer_proposition(compteur, depuis=depuis)
    compteur = _allowed_compteurs_queryset(request.user).select_related('ouvrage', 'seuil').get(id=compteur.id)
    return JsonResponse({'success': True, 'seuil': _serialize_seuil(compteur)})


@login_required
@require_http_methods(["POST"])
def api_compteurs_seuil_valider(request, compteur_id):
    if not _peut_valider_seuils(request.user):
        return JsonResponse({'success': False, 'error': "Reserve aux responsables."}, status=403)
    compteur = get_object_or_404(_allowed_compteurs_queryset(request.user), id=compteur_id)
    seuil = svc_seuils.obtenir_seuil(compteur)
    try:
        categorie = (request.POST.get('categorie') or '').strip() or None
        if categorie and categorie not in CATEGORIE_LABELS:
            raise ValidationError({'categorie': "Categorie inconnue."})
        ecart_reference = _decimal_ou_none(request.POST.get('ecart_reference'), 'ecart_reference')
        tolerance = _decimal_ou_none(request.POST.get('tolerance'), 'tolerance')
        plancher = _decimal_ou_none(request.POST.get('plancher_m3_jour'), 'plancher_m3_jour')
        if tolerance is not None and tolerance < 0:
            raise ValidationError({'tolerance': "La tolerance doit etre positive."})
        categorie_finale = categorie or seuil.proposition_categorie or seuil.categorie
        if categorie_finale in sc.CATEGORIES_AVEC_SEUIL:
            ref_finale = ecart_reference if ecart_reference is not None else seuil.proposition_ecart_reference
            tol_finale = tolerance if tolerance is not None else seuil.proposition_tolerance
            if ref_finale is None or tol_finale is None:
                raise ValidationError({'ecart_reference': "Aucune proposition disponible : recalculez d'abord."})
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)
    svc_seuils.valider_seuil(
        seuil, request.user, categorie=categorie, ecart_reference=ecart_reference,
        tolerance=tolerance, plancher_m3_jour=plancher,
        commentaire=(request.POST.get('commentaire') or '').strip(),
    )
    compteur = _allowed_compteurs_queryset(request.user).select_related('ouvrage', 'seuil').get(id=compteur.id)
    return JsonResponse({'success': True, 'message': 'Seuil valide.', 'seuil': _serialize_seuil(compteur)})


@login_required
@require_http_methods(["POST"])
def api_compteurs_releves_cause(request, releve_id):
    """Renseigne la cause d'une rupture et/ou marque la saisie « a verifier »."""
    releve = get_object_or_404(
        ReleveCompteurTete.objects.select_related('compteur_tete__ouvrage', 'compteur_tete__seuil').filter(
            compteur_tete__in=_allowed_compteurs_queryset(request.user)
        ),
        id=releve_id,
    )
    cause = (request.POST.get('cause_ecart') or '').strip()
    explication = (request.POST.get('explication_ecart') or '').strip()
    if cause and cause not in CAUSE_LABELS:
        return JsonResponse({'success': False, 'errors': {'cause_ecart': ["Cause inconnue."]}}, status=400)
    if cause == 'autre' and not explication:
        return JsonResponse({
            'success': False,
            'errors': {'explication_ecart': ["Precisez la cause (texte libre) lorsque vous choisissez Autre."]},
        }, status=400)
    releve.cause_ecart = cause
    if explication or cause:
        releve.explication_ecart = explication or releve.explication_ecart
    if 'a_verifier' in request.POST:
        releve.a_verifier = request.POST.get('a_verifier') in ('1', 'true', 'on')
    releve.save(update_fields=['cause_ecart', 'explication_ecart', 'a_verifier', 'updated_at'])
    return JsonResponse({'success': True, 'releve': _serialize_releve(releve)})


@login_required
@require_http_methods(["GET", "POST"])
def api_compteurs_parametres_conclusions(request):
    """Lit ou modifie les seuils des conclusions (m3/jour, m3/point/jour)."""
    if request.method == 'GET':
        parametres = svc_seuils.parametres_m3_jour()
        return JsonResponse({
            'success': True,
            'peut_modifier': _peut_valider_seuils(request.user),
            'parametres': {champ: getattr(parametres, champ) for champ in parametres.__dataclass_fields__},
        })
    if not _peut_valider_seuils(request.user):
        return JsonResponse({'success': False, 'error': "Reserve aux responsables."}, status=403)
    valeurs = {}
    try:
        for champ in sc.SeuilsM3Jour.__dataclass_fields__:
            brut = request.POST.get(champ)
            if brut not in (None, ''):
                valeurs[champ] = Decimal(brut.replace(',', '.'))
        svc_seuils.enregistrer_parametres(valeurs, request.user)
    except (InvalidOperation, ValueError) as exc:
        return JsonResponse({'success': False, 'error': str(exc)}, status=400)
    parametres = svc_seuils.parametres_m3_jour()
    return JsonResponse({
        'success': True, 'message': 'Seuils enregistres.',
        'parametres': {champ: getattr(parametres, champ) for champ in parametres.__dataclass_fields__},
    })


def _compteurs_pour_seuils(request):
    compteurs = _allowed_compteurs_queryset(request.user).select_related('ouvrage', 'seuil')
    ouvrage_id = (request.POST.get('ouvrage_id') or request.GET.get('ouvrage_id') or '').strip()
    if ouvrage_id:
        compteurs = compteurs.filter(ouvrage_id=ouvrage_id)
    return compteurs.order_by('ouvrage__nom_ouvrage', 'numerocompteur')


@login_required
@require_http_methods(["POST"])
def api_compteurs_seuils_recalculer_tout(request):
    if not _peut_valider_seuils(request.user):
        return JsonResponse({'success': False, 'error': "Reserve aux responsables."}, status=403)
    try:
        depuis = _parse_date(request.POST.get('depuis'), 'depuis') if request.POST.get('depuis') else None
    except ValidationError as exc:
        return JsonResponse({'success': False, 'errors': _validation_errors(exc)}, status=400)
    seuils = svc_seuils.recalculer_tout(_compteurs_pour_seuils(request), depuis=depuis)
    return JsonResponse({'success': True, 'message': f"{len(seuils)} proposition(s) recalculee(s)."})


@login_required
@require_http_methods(["POST"])
def api_compteurs_seuils_valider_propositions(request):
    """Valide d'un coup les propositions des categories choisies (par defaut : stables et ecart structurel)."""
    if not _peut_valider_seuils(request.user):
        return JsonResponse({'success': False, 'error': "Reserve aux responsables."}, status=403)
    categories = [c for c in request.POST.getlist('categories') if c in CATEGORIE_LABELS]
    if not categories:
        categories = [sc.STABLE, sc.ECART_STRUCTUREL]
    compteurs = list(_compteurs_pour_seuils(request))
    svc_seuils.recalculer_tout(compteurs)   # propositions a jour avant validation
    nombre = svc_seuils.valider_propositions(compteurs, request.user, categories)
    return JsonResponse({'success': True, 'valides': nombre, 'message': f"{nombre} seuil(s) valide(s)."})
