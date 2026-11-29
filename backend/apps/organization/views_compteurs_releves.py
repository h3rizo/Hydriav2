import statistics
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


def _categorie_compteur(compteur, parametres):
    """Categorie d'un compteur : celle du seuil valide, sinon proposition automatique."""
    seuil = _seuil_modele_du_compteur(compteur)
    if seuil is not None and seuil.mode == 'valide':
        return seuil.categorie, 'valide'
    releves = sorted(compteur.releves_compteur_tete.all(), key=lambda r: (r.date_releve, r.created_at))
    periodes = [
        sc.Periode(
            date_fin=courant.date_releve,
            jours=max((courant.date_releve - precedent.date_releve).days, 1),
            volume_tete=float(courant.volume_tete or 0),
            volume_aval=float(courant.volume_aval or 0),
            a_verifier=courant.a_verifier,
            nb_points=courant.nb_points_eau_aval,
        )
        for precedent, courant in zip(releves, releves[1:])
    ]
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
        return PointEau.objects.none()

    return PointEau.objects.filter(
        id__in=point_ids,
    ).select_related(
        'parcelle__village'
    ).order_by('nomabonne', 'code_point_eau')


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
    if point.ouvrage_id != compteur.ouvrage_id:
        raise ValidationError({
            'point_id': ["Le point d'eau doit appartenir au meme ouvrage que le compteur."]
        })
    return point


def _serialize_compteur_option(compteur):
    return {
        'id': str(compteur.id),
        'numero': compteur.numerocompteur,
        'ouvrage_nom': compteur.ouvrage.nom_ouvrage if compteur.ouvrage else '',
    }


def _build_compteur_points_payload(user, compteur):
    linked_points = list(_linked_points_queryset(compteur))
    available_points = list(
        _allowed_points_queryset(user).filter(
            ouvrage=compteur.ouvrage,
        ).exclude(
            compteur_tete=compteur,
        ).order_by('nomabonne', 'code_point_eau')[:300]
    )
    target_compteurs = list(
        _allowed_compteurs_queryset(user).filter(
            ouvrage=compteur.ouvrage,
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


def _get_downstream_breakdown(compteur, date_debut, date_fin):
    meters, points = _get_downstream_measured_elements(compteur)
    meter_ids = [meter.pk for meter in meters]
    point_ids = [point.pk for point in points]
    meter_reads = ReleveCompteurTete.objects.filter(
        compteur_tete_id__in=meter_ids,
    ).select_related('compteur_tete', 'compteur_tete__ouvrage').order_by(
        'date_releve', 'created_at'
    )
    point_reads = Releve.objects.filter(
        point_eau_id__in=point_ids,
    ).select_related('point_eau').prefetch_related('segments_consommation').order_by('datereleve')

    reads_by_meter = {str(meter_id): [] for meter_id in meter_ids}
    reads_by_point = {str(point_id): [] for point_id in point_ids}
    for releve in meter_reads:
        reads_by_meter.setdefault(str(releve.compteur_tete_id), []).append(releve)
    for releve in point_reads:
        reads_by_point.setdefault(str(releve.point_eau_id), []).append(releve)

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
    volume_tete = nouvel_index - ancien_index
    volume_aval, points_details = _get_downstream_breakdown(compteur, date_debut_calcul, date_releve)
    ecart_volume = volume_tete - volume_aval

    return {
        'ancien_index': ancien_index,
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


def _serialize_releve(releve, downstream_data=None):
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
    categorie = seuil_modele.categorie if seuil_modele else 'jamais_releve'
    # Explication obligatoire uniquement pour les ruptures, via une cause de la liste
    explication_required = sc.explication_requise(classement) and not releve.cause_ecart
    nb_points = len(downstream_details)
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
        releve.volume_tete = nouvel_index - previous_index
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


def _get_compteur_from_request(user, compteur_id):
    compteur_id = (compteur_id or '').strip()
    if not compteur_id:
        raise ValidationError({'compteur_id': ["Le compteur est obligatoire."]})
    return get_object_or_404(_allowed_compteurs_queryset(user), id=compteur_id)


@login_required
def compteurs_releves_list(request, ouvrage_id=None):
    ouvrages, selected_ouvrage = _selected_ouvrage_from_request(request.user, ouvrage_id=ouvrage_id)

    compteurs = CompteurTete.objects.none()
    selected_compteur = None
    releves_queryset = ReleveCompteurTete.objects.none()

    compteurs = _allowed_compteurs_queryset(request.user).select_related(
        'ouvrage',
        'changement_sortant',
        'seuil',
    ).prefetch_related('releves_compteur_tete').order_by(
        'ouvrage__nom_ouvrage',
        'numerocompteur',
    )
    if selected_ouvrage:
        compteurs = compteurs.filter(ouvrage=selected_ouvrage)

    compteur_filter = (request.GET.get('compteur') or '').strip()
    if compteur_filter:
        selected_compteur = compteurs.filter(id=compteur_filter).first()

    releves_queryset = ReleveCompteurTete.objects.select_related(
        'compteur_tete',
        'compteur_tete__ouvrage',
        'compteur_tete__seuil',
    ).filter(compteur_tete__in=compteurs)

    if selected_compteur:
        releves_queryset = releves_queryset.filter(compteur_tete=selected_compteur)

    releves_queryset = releves_queryset.order_by('-date_releve', '-created_at')
    initial_releve_ids = _get_initial_releve_ids(releves_queryset)
    base_queryset = releves_queryset.exclude(id__in=initial_releve_ids) if initial_releve_ids else releves_queryset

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
    downstream_counts = {
        str(compteur.pk): sum(
            len(items) for items in _get_downstream_measured_elements(compteur)
        )
        for compteur in compteurs_list
    }
    overview_rows = [_serialize_releve(releve) for releve in working_queryset]
    parametres_conclusions = _seuils_m3_jour()
    categories_compteurs = {
        str(compteur.pk): _categorie_compteur(compteur, parametres_conclusions) for compteur in compteurs_list
    }
    for row in overview_rows:
        code, source = categories_compteurs.get(row['compteur_id'], (row['categorie'], 'auto'))
        row['categorie'] = code
        row['categorie_label'] = CATEGORIE_LABELS.get(code, code)
        row['categorie_source'] = source
        row['categorie_badge'] = CATEGORIE_BADGES.get(code, 'badge-ghost')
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
                    'latest': row,
                    'rows': [],
                }
                groups_by_compteur[row['compteur_id']] = group
                grouped_rows.append(group)
            group['rows'].append(row)
        for group in grouped_rows:
            group['nb_releves'] = len(group['rows'])

        grouped_rows.sort(key=lambda group: (
            (group['ouvrage_nom'] or '').lower(),
            (group['compteur_numero'] or '').lower(),
        ))
        ouvrages_groups_map = {}
        all_ouvrage_groups = []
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
                }
                ouvrages_groups_map[ouvrage_key] = ouvrage_group
                all_ouvrage_groups.append(ouvrage_group)
            ouvrage_group['compteurs'].append(compteur_group)
            ouvrage_group['nb_compteurs'] += 1
            ouvrage_group['nb_releves'] += compteur_group['nb_releves']
            severity_count_key = {
                'good': 'good_count',
                'acceptable': 'acceptable_count',
                'investigate': 'investigate_count',
                'critical': 'critical_count',
            }.get(compteur_group['latest']['severity'])
            if severity_count_key:
                ouvrage_group[severity_count_key] += 1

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
    ecarts_sans_explication = sum(1 for releve in severity_rows if releve['explication_required'])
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
    suivi_flux = [
        {'suivi': suivi, 'classement': classement, 'categorie': categorie, 'n': n}
        for (suivi, classement, categorie), n in flux_comptes.items()
    ]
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
        compteurs_options.append({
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
    if selected_compteur:
        changements_queryset = changements_queryset.filter(
            Q(ancien_compteur=selected_compteur) | Q(nouveau_compteur=selected_compteur)
        )
    changements_compteurs = [
        _serialize_changement_compteur(changement)
        for changement in changements_queryset[:50]
    ]

    context = {
        'title': 'Releves compteurs de tete',
        'ouvrages': ouvrages,
        'selected_ouvrage': selected_ouvrage,
        'compteurs_options': compteurs_options,
        'changements_compteurs': changements_compteurs,
        'motifs_changement_compteur': ChangementCompteurTete.MOTIF_CHOICES,
        'selected_compteur_id': str(selected_compteur.id) if selected_compteur else '',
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
            (f"&compteur={selected_compteur.id}" if selected_compteur else "")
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
        if point.ouvrage_id != target_compteur.ouvrage_id:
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


def _serialize_seuil(compteur):
    seuil = _seuil_modele_du_compteur(compteur) or svc_seuils.obtenir_seuil(compteur)

    def num(valeur):
        return None if valeur is None else float(valeur)

    return {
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
def api_compteurs_seuils_list(request):
    ouvrage_id = (request.GET.get('ouvrage_id') or '').strip()
    compteurs = _allowed_compteurs_queryset(request.user).select_related('ouvrage', 'seuil')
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
