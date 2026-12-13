from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from statistics import median
from io import BytesIO

from apps.billing.tarifs_forfaitaires import tarif_pour_annee
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Q, Sum
from django.core.paginator import Paginator
from django.urls import reverse
from django.shortcuts import render
from django.http import HttpResponse
from django.utils import timezone

from apps.accounting.extracteurs_description import extraire_ouvrage_et_mois_generique
from apps.accounting.models import BaseDiameX
from apps.billing.models import ConsoCarteSociale, PaiementForfaitaire, PointEau, Releve
from apps.geography.models import Commune, District, Region
from apps.organization.models import Ouvrage

from .views import (
    _build_coupure_periods_by_point,
    _get_gestionnaire_organisations_for_filter,
    _get_ouvrages_ids_by_effective_gestionnaire_ids,
    _get_responsable_scoped_ouvrage_ids,
    _is_releve_non_recouvrable,
    _resolve_effective_gestionnaire_scope,
    diviser_paiement_volume_multi,
    extraire_ouvrage_et_mois_generique as extraire_ouvrage_et_mois_generique_views,
)
from .views_dashboard_forfaitaire import (
    FORFAITAIRE_MODALITES_PAIEMENT,
    _apply_forfaitaire_point_eau_geo_filters,
    _forfait_points_queryset,
    _get_modalite_active_map,
    _get_ouvrages_ids_by_organisation_for_annee,
    _get_scoped_forfaitaire_ouvrage_ids,
    _resolve_gestionnaire_scope,
    calculer_decote_coupures,
)


def _safe_int(value, fallback):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


MOIS_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]


def _resoudre_periode(annee, mois_debut=None, mois_fin=None):
    """
    Période (mois de facturation) retenue dans l'année.

    Par défaut : de janvier au mois courant pour l'année en cours (le reste de
    l'année est alors le « reste à collecter »), toute l'année sinon.
    """
    today = timezone.localdate()
    fin_defaut = today.month if annee == today.year else 12
    debut = _safe_int(mois_debut, 1) if mois_debut not in (None, "") else 1
    fin = _safe_int(mois_fin, fin_defaut) if mois_fin not in (None, "") else fin_defaut
    debut = min(max(debut, 1), 12)
    fin = min(max(fin, 1), 12)
    if debut > fin:
        debut, fin = fin, debut
    return debut, fin


def _get_filter_params(request):
    current_year = datetime.now().year
    annee = _safe_int(request.GET.get("annee", str(current_year)), current_year)
    mois_debut, mois_fin = _resoudre_periode(annee, request.GET.get("mois_debut"), request.GET.get("mois_fin"))
    return {
        "annee": annee,
        "mois_debut": mois_debut,
        "mois_fin": mois_fin,
        "filter_organisation": (request.GET.get("organisation", "") or "").strip(),
        "filter_region": (request.GET.get("region", "") or "").strip(),
        "filter_district": (request.GET.get("district", "") or "").strip(),
        "filter_commune": (request.GET.get("commune", "") or "").strip(),
        "filter_ouvrage": (request.GET.get("ouvrage", "") or "").strip(),
        "epe_page": _safe_int(request.GET.get("epe_page", "1"), 1),
    }


# Photos are stored inline in the database (hundreds of Ko per row, up to
# tens of Mo for a water point). This dashboard never displays them, so they
# are deferred on every query that walks the water point / geography chain;
# loading them made one gunicorn worker reach 2-3 Go and get OOM-killed.
_PHOTO_FIELDS_GEO_CHAIN = (
    "parcelle__photo",
    "parcelle__photos",
    "parcelle__village__photo",
    "parcelle__village__photos",
    "parcelle__village__fokontany__photo",
    "parcelle__village__fokontany__photos",
    "parcelle__village__fokontany__commune__photo",
    "parcelle__village__fokontany__commune__photos",
    "parcelle__village__fokontany__commune__district__photo",
    "parcelle__village__fokontany__commune__district__photos",
    "parcelle__village__fokontany__commune__district__region__photo",
    "parcelle__village__fokontany__commune__district__region__photos",
)


def _sans_photos(queryset, prefix="", geo_chain=True):
    """Defer the inline photo columns of a water point (and its geography chain)."""
    fields = ["photos"] + (list(_PHOTO_FIELDS_GEO_CHAIN) if geo_chain else [])
    return queryset.defer(*[f"{prefix}{field}" for field in fields])


def _build_ouvrage_geo_data(ouvrage_ids):
    ouvrages_geo = defaultdict(
        lambda: {
            "region_ids": set(),
            "district_ids": set(),
            "commune_ids": set(),
            "region_id": "",
            "district_id": "",
            "commune_id": "",
            "region_nom": "Sans region",
            "district_nom": "Sans district",
            "commune_nom": "Sans commune",
        }
    )
    regions_map = {}
    districts_map = {}
    communes_map = {}

    if not ouvrage_ids:
        return {
            "regions_map": regions_map,
            "districts_map": districts_map,
            "communes_map": communes_map,
            "ouvrages_geo": ouvrages_geo,
        }

    point_eau_scope = _sans_photos(PointEau.objects.filter(
        ouvrage_id__in=list(ouvrage_ids)
    ).select_related(
        "ouvrage",
        "parcelle__village__fokontany__commune__district__region",
    )).order_by("ouvrage_id", "id")

    for point_eau in point_eau_scope:
        ouvrage = point_eau.ouvrage
        if not ouvrage:
            continue

        commune = None
        district = None
        region = None
        if point_eau.parcelle and point_eau.parcelle.village and point_eau.parcelle.village.fokontany:
            commune = point_eau.parcelle.village.fokontany.commune
            if commune and commune.district:
                district = commune.district
                if district.region:
                    region = district.region

        ouvrage_key = str(ouvrage.id)
        geo = ouvrages_geo[ouvrage_key]

        if commune:
            commune_id = str(commune.id)
            communes_map[commune_id] = commune
            geo["commune_ids"].add(commune_id)
            if not geo["commune_id"]:
                geo["commune_id"] = commune_id
                geo["commune_nom"] = commune.nom_commune
        if district:
            district_id = str(district.id)
            districts_map[district_id] = district
            geo["district_ids"].add(district_id)
            if not geo["district_id"]:
                geo["district_id"] = district_id
                geo["district_nom"] = district.nom_district
        if region:
            region_id = str(region.id)
            regions_map[region_id] = region
            geo["region_ids"].add(region_id)
            if not geo["region_id"]:
                geo["region_id"] = region_id
                geo["region_nom"] = region.nom_region

    return {
        "regions_map": regions_map,
        "districts_map": districts_map,
        "communes_map": communes_map,
        "ouvrages_geo": ouvrages_geo,
    }


def _build_geo_filter_options(annee, effective_gestionnaire_ids, filter_region, filter_district, filter_commune):
    ouvrage_ids = set(_get_ouvrages_ids_by_effective_gestionnaire_ids(effective_gestionnaire_ids))
    ouvrage_ids |= set(_get_ouvrages_ids_by_organisation_for_annee(effective_gestionnaire_ids, annee))

    if not ouvrage_ids:
        return {
            "regions": Region.objects.none(),
            "districts": District.objects.none(),
            "communes": Commune.objects.none(),
            "ouvrages": Ouvrage.objects.none(),
            "ouvrages_geo": {},
        }

    geo_data = _build_ouvrage_geo_data(ouvrage_ids)
    regions_map = geo_data["regions_map"]
    districts_map = geo_data["districts_map"]
    communes_map = geo_data["communes_map"]
    ouvrages_geo = geo_data["ouvrages_geo"]

    regions = sorted(regions_map.values(), key=lambda region: region.nom_region)
    districts = sorted(
        [
            district
            for district in districts_map.values()
            if not filter_region or str(district.region_id) == filter_region
        ],
        key=lambda district: district.nom_district,
    )
    communes = sorted(
        [
            commune
            for commune in communes_map.values()
            if (
                (not filter_district or str(commune.district_id) == filter_district)
                and (not filter_region or str(commune.district.region_id) == filter_region)
            )
        ],
        key=lambda commune: commune.nom_commune,
    )

    ouvrages = []
    for ouvrage in Ouvrage.objects.filter(id__in=list(ouvrage_ids)).order_by("nom_ouvrage"):
        geo = ouvrages_geo.get(str(ouvrage.id), {"region_ids": set(), "district_ids": set(), "commune_ids": set()})
        if filter_region and filter_region not in geo["region_ids"]:
            continue
        if filter_district and filter_district not in geo["district_ids"]:
            continue
        if filter_commune and filter_commune not in geo["commune_ids"]:
            continue
        ouvrages.append(ouvrage)

    return {
        "regions": regions,
        "districts": districts,
        "communes": communes,
        "ouvrages": ouvrages,
        "ouvrages_geo": ouvrages_geo,
    }


def _trimestres_forfait(annee, date_debut):
    """
    (trimestres exigibles à ce jour, trimestres de l'année) d'un ouvrage
    forfaitaire, en numéros 1 à 4.

    Même règle que _trimestres_exigibles_depuis_date_debut : le renouvellement
    a lieu chaque année au trimestre de la date de début ; dans l'année en
    cours, seuls les trimestres commencés sont exigibles.
    """
    today = timezone.localdate()
    if date_debut and annee < date_debut.year:
        return [], []
    trimestre_debut = ((date_debut.month - 1) // 3) + 1 if date_debut else 1
    trimestres_annee = list(range(trimestre_debut, 5))
    if annee < today.year:
        dernier_exigible = 4
    elif annee == today.year:
        dernier_exigible = ((today.month - 1) // 3) + 1
    else:
        dernier_exigible = 0
    return [q for q in trimestres_annee if q <= dernier_exigible], trimestres_annee


def _estimer_factures_volume_reste(annee, mois_fin, points_factures_annee, factures_reste, periodes_coupure):
    """
    Estime les factures au volume pas encore émises après la période.

    Seuls les mois de facturation dont les relevés ne sont pas encore faits
    sont estimés (à partir du mois suivant le mois courant). Un point facturé
    dans l'année et pas coupé aujourd'hui sans facture pour ce mois reçoit :
    sa facture du même mois l'an passé, sinon la moyenne de ses factures des
    douze mois précédents.

    Renvoie ({(ouvrage_id, mois): montant estimé}, nombre de points estimés).
    """
    today = timezone.localdate()
    if annee < today.year:
        premier_mois = 13
    elif annee == today.year:
        premier_mois = today.month + 1
    else:
        premier_mois = 1
    mois_a_estimer = list(range(max(mois_fin + 1, premier_mois), 13))
    if not mois_a_estimer or not points_factures_annee:
        return {}, 0

    points_actifs = {
        point_id: ouvrage_id
        for point_id, ouvrage_id in points_factures_annee.items()
        if not any(fin is None for _debut, fin in periodes_coupure.get(point_id, []))
    }
    if not points_actifs:
        return {}, 0

    # Invoices of the previous year and of this year, by billing month (the
    # month after the reading).
    historique = defaultdict(dict)
    lignes = Releve.objects.filter(
        point_eau_id__in=list(points_actifs),
        montant__gt=0,
        datereleve__gte=date(annee - 2, 12, 1),
        datereleve__lt=date(annee, 12, 1),
    ).exclude(
        remarque__icontains="coupé"
    ).values("point_eau_id", "datereleve__year", "datereleve__month").annotate(total=Sum("montant"))
    for ligne in lignes:
        annee_releve = ligne["datereleve__year"]
        mois_releve = ligne["datereleve__month"]
        cle = (annee_releve + 1, 1) if mois_releve == 12 else (annee_releve, mois_releve + 1)
        historique[str(ligne["point_eau_id"])][cle] = Decimal(str(ligne["total"] or 0))

    estimations = defaultdict(lambda: Decimal("0"))
    points_estimes = set()
    for point_id, ouvrage_id in points_actifs.items():
        factures_point = historique.get(point_id, {})
        for mois in mois_a_estimer:
            if point_id in factures_reste.get((ouvrage_id, mois), {}):
                continue
            montant = factures_point.get((annee - 1, mois))
            if montant is None:
                recentes = [
                    valeur for cle, valeur in factures_point.items()
                    if (annee - 1, mois) < cle < (annee, mois)
                ]
                montant = sum(recentes, Decimal("0")) / len(recentes) if recentes else None
            if montant:
                estimations[(ouvrage_id, mois)] += montant.quantize(Decimal("1"))
                points_estimes.add(point_id)
    return estimations, len(points_estimes)


def _compute_volume_summary(
    annee,
    effective_gestionnaire_ids,
    filter_region,
    filter_district,
    filter_commune,
    filter_ouvrage,
    mois_debut=1,
    mois_fin=12,
    user=None,
):
    """Meme perimetre et meme prevu que la page Paiements au volume."""
    recouvrement_par_ouvrage_mois = {}
    recouvrement_par_ouvrage_annee = {}
    # Months after the period: issued invoices per (ouvrage, month) and point,
    # payments already received for them, and the points billed this year.
    factures_reste = defaultdict(lambda: defaultdict(lambda: Decimal("0")))
    paye_reste = defaultdict(lambda: Decimal("0"))
    points_factures_annee = {}

    releves_qs = Releve.objects.filter(
        montant__isnull=False,
        montant__gt=0,
        point_eau__ouvrage__isnull=False,
    ).filter(
        Q(datereleve__year__gte=2025) | Q(datereleve__year=2024, datereleve__month=12)
    ).exclude(
        remarque__icontains="coupé"
    ).select_related(
        "point_eau",
        "point_eau__ouvrage",
        "point_eau__parcelle__village__fokontany__commune__district__region",
    )
    releves_qs = _sans_photos(releves_qs, prefix="point_eau__")

    releves_filtered = []
    for releve in releves_qs:
        if not releve.datereleve:
            continue
        if releve.datereleve.year == annee:
            releves_filtered.append(releve)
            continue
        if releve.datereleve.year == (annee - 1) and releve.datereleve.month == 12:
            releves_filtered.append(releve)
    releves_qs = releves_filtered

    if user is not None:
        ouvrages_scope_ids = _get_responsable_scoped_ouvrage_ids(
            user,
            effective_gestionnaire_ids=effective_gestionnaire_ids,
        )
    else:
        ouvrages_scope_ids = _get_ouvrages_ids_by_effective_gestionnaire_ids(effective_gestionnaire_ids)
    if user is not None or effective_gestionnaire_ids is not None:
        releves_qs = [
            releve
            for releve in releves_qs
            if releve.point_eau and releve.point_eau.ouvrage and releve.point_eau.ouvrage.id in ouvrages_scope_ids
        ]

    if filter_region:
        releves_qs = [
            releve
            for releve in releves_qs
            if releve.point_eau
            and releve.point_eau.parcelle
            and releve.point_eau.parcelle.village
            and releve.point_eau.parcelle.village.fokontany
            and releve.point_eau.parcelle.village.fokontany.commune
            and releve.point_eau.parcelle.village.fokontany.commune.district
            and releve.point_eau.parcelle.village.fokontany.commune.district.region
            and str(releve.point_eau.parcelle.village.fokontany.commune.district.region.id) == filter_region
        ]
    if filter_district:
        releves_qs = [
            releve
            for releve in releves_qs
            if releve.point_eau
            and releve.point_eau.parcelle
            and releve.point_eau.parcelle.village
            and releve.point_eau.parcelle.village.fokontany
            and releve.point_eau.parcelle.village.fokontany.commune
            and releve.point_eau.parcelle.village.fokontany.commune.district
            and str(releve.point_eau.parcelle.village.fokontany.commune.district.id) == filter_district
        ]
    if filter_commune:
        releves_qs = [
            releve
            for releve in releves_qs
            if releve.point_eau
            and releve.point_eau.parcelle
            and releve.point_eau.parcelle.village
            and releve.point_eau.parcelle.village.fokontany
            and releve.point_eau.parcelle.village.fokontany.commune
            and str(releve.point_eau.parcelle.village.fokontany.commune.id) == filter_commune
        ]
    if filter_ouvrage:
        releves_qs = [
            releve
            for releve in releves_qs
            if releve.point_eau and releve.point_eau.ouvrage and str(releve.point_eau.ouvrage.id) == filter_ouvrage
        ]

    point_eau_ids = {str(releve.point_eau.id) for releve in releves_qs if releve.point_eau}
    periodes_coupure = _build_coupure_periods_by_point(point_eau_ids)
    # Meme regle que la page Paiements au volume : les factures non pointees
    # d'un point d'eau actuellement coupe sortent du prevu.
    releves_qs = [
        releve
        for releve in releves_qs
        if not _is_releve_non_recouvrable(releve, periodes_coupure)
    ]

    for releve in releves_qs:
        if not releve.point_eau or not releve.point_eau.ouvrage:
            continue

        ouvrage = releve.point_eau.ouvrage
        ouvrage_id = str(ouvrage.id)
        mois_source = releve.datereleve.month
        if mois_source == 12:
            mois = 1
            annee_cible = releve.datereleve.year + 1
        else:
            mois = mois_source + 1
            annee_cible = releve.datereleve.year

        if annee_cible != annee:
            continue

        montant = Decimal(str(releve.montant or 0))
        points_factures_annee[str(releve.point_eau.id)] = ouvrage_id
        if mois > mois_fin:
            factures_reste[(ouvrage_id, mois)][str(releve.point_eau.id)] += montant
            continue
        if mois < mois_debut:
            continue

        cle_mois = f"{ouvrage_id}_{annee}_{mois:02d}"
        if cle_mois not in recouvrement_par_ouvrage_mois:
            recouvrement_par_ouvrage_mois[cle_mois] = {
                "ouvrage_id": ouvrage_id,
                "mois": mois,
                "total_prevu": Decimal("0"),
                "total_paye": Decimal("0"),
            }
        if ouvrage_id not in recouvrement_par_ouvrage_annee:
            recouvrement_par_ouvrage_annee[ouvrage_id] = {
                "total_prevu": Decimal("0"),
                "total_paye": Decimal("0"),
            }

        recouvrement_par_ouvrage_mois[cle_mois]["total_prevu"] += montant
        recouvrement_par_ouvrage_annee[ouvrage_id]["total_prevu"] += montant

    ouvrages_filtres_ids = {str(releve.point_eau.ouvrage.id) for releve in releves_qs if releve.point_eau and releve.point_eau.ouvrage}

    def _ajouter_paiement(ouvrage_id, mois, montant):
        if mois > mois_fin:
            paye_reste[(ouvrage_id, mois)] += montant
            return
        if mois < mois_debut:
            return
        cle_mois = f"{ouvrage_id}_{annee}_{mois:02d}"
        recouvrement_par_ouvrage_mois.setdefault(
            cle_mois,
            {
                "ouvrage_id": ouvrage_id,
                "mois": mois,
                "total_prevu": Decimal("0"),
                "total_paye": Decimal("0"),
            },
        )
        recouvrement_par_ouvrage_annee.setdefault(
            ouvrage_id,
            {"total_prevu": Decimal("0"), "total_paye": Decimal("0")},
        )
        recouvrement_par_ouvrage_mois[cle_mois]["total_paye"] += montant
        recouvrement_par_ouvrage_annee[ouvrage_id]["total_paye"] += montant

    if ouvrages_filtres_ids:
        diamex_707401 = BaseDiameX.objects.filter(compte_code="707401")
        for entry in diamex_707401:
            segments = []
            if entry.description and ";" in entry.description:
                segments = diviser_paiement_volume_multi(
                    entry.description,
                    entry.compte_code,
                    entry.montant_in if entry.montant_in else 0,
                )

            if segments:
                for segment in segments:
                    extraction = segment["extraction"]
                    ouvrage_obj = extraction.get("ouvrage_obj")
                    mois = extraction.get("mois")
                    annee_entry = extraction.get("annee")
                    if not ouvrage_obj or not mois or annee_entry != annee:
                        continue
                    ouvrage_id = str(ouvrage_obj.id)
                    if ouvrage_id not in ouvrages_filtres_ids:
                        continue
                    _ajouter_paiement(ouvrage_id, mois, Decimal(str(segment["montant"])))
            else:
                extraction = extraire_ouvrage_et_mois_generique_views(entry.description or "", entry.compte_code)
                ouvrage_obj = extraction.get("ouvrage_obj")
                mois = extraction.get("mois")
                annee_entry = extraction.get("annee")
                if not ouvrage_obj or not mois or annee_entry != annee:
                    continue
                ouvrage_id = str(ouvrage_obj.id)
                if ouvrage_id not in ouvrages_filtres_ids:
                    continue
                _ajouter_paiement(ouvrage_id, mois, Decimal(str(entry.montant_in or 0)))

    total_prevu = sum((item["total_prevu"] for item in recouvrement_par_ouvrage_annee.values()), Decimal("0"))
    total_paye = sum((item["total_paye"] for item in recouvrement_par_ouvrage_annee.values()), Decimal("0"))

    estimation_reste, nb_points_estimes = _estimer_factures_volume_reste(
        annee, mois_fin, points_factures_annee, factures_reste, periodes_coupure
    )
    reste_factures = Decimal("0")
    reste_estimation = Decimal("0")
    reste_deja_paye = Decimal("0")
    reste_total = Decimal("0")
    for cle in set(factures_reste) | set(estimation_reste):
        factures = sum(factures_reste.get(cle, {}).values(), Decimal("0"))
        estimation = estimation_reste.get(cle, Decimal("0"))
        deja_paye = min(paye_reste.get(cle, Decimal("0")), factures + estimation)
        reste_factures += factures
        reste_estimation += estimation
        reste_deja_paye += deja_paye
        reste_total += factures + estimation - deja_paye

    return {
        "key": "volume",
        "reste": reste_total,
        "reste_factures": reste_factures,
        "reste_estimation": reste_estimation,
        "reste_deja_paye": reste_deja_paye,
        "reste_nb_points_estimes": nb_points_estimes,
        "label": "Paiements au volume",
        "description": "Prevu = releves. Paye = comptabilite DiameX 707401.",
        "prevision_label": "Prevu",
        "prevision": total_prevu,
        "paye": total_paye,
        "ecart": total_prevu - total_paye,
        "taux": int((total_paye / total_prevu) * 100) if total_prevu > 0 else 0,
        "nb_ouvrages": len(recouvrement_par_ouvrage_annee),
        "ouvrage_ids": set(recouvrement_par_ouvrage_annee.keys()),
        "rows_by_ouvrage": {
            ouvrage_id: {
                "prevision": data["total_prevu"],
                "paye": data["total_paye"],
            }
            for ouvrage_id, data in recouvrement_par_ouvrage_annee.items()
        },
        "detail_url_name": "accounting:dashboard_paiements_volume",
    }


def _compute_cartes_sociales_summary(
    annee,
    effective_gestionnaire_ids,
    filter_region,
    filter_district,
    filter_commune,
    filter_ouvrage,
    mois_debut=1,
    mois_fin=12,
):
    ouvrages_scope_qs = Ouvrage.objects.filter(
        cartes_sociales_infra__isnull=False,
        modalites_gestion__date_fin__isnull=True,
        modalites_gestion__modalitepaiement__in=["au_volume", "mixte"],
    )
    if effective_gestionnaire_ids is not None:
        if effective_gestionnaire_ids:
            ouvrages_scope_qs = ouvrages_scope_qs.filter(
                modalites_gestion__gestionnaire_id__in=effective_gestionnaire_ids
            )
        else:
            ouvrages_scope_qs = ouvrages_scope_qs.none()
    ouvrages_scope_qs = ouvrages_scope_qs.distinct()

    point_eau_scope = _sans_photos(PointEau.objects.filter(
        cartes_sociales__ouvrage_id__in=ouvrages_scope_qs.values_list("id", flat=True)
    ).select_related(
        "ouvrage",
        "parcelle__village__fokontany__commune__district__region",
    )).distinct()

    ouvrages_geo = defaultdict(lambda: {"region_ids": set(), "district_ids": set(), "commune_ids": set()})

    for point_eau in point_eau_scope:
        ouvrage = point_eau.ouvrage
        if not ouvrage:
            continue
        ouvrage_key = str(ouvrage.id)

        if point_eau.parcelle and point_eau.parcelle.village and point_eau.parcelle.village.fokontany:
            commune = point_eau.parcelle.village.fokontany.commune
            if commune:
                ouvrages_geo[ouvrage_key]["commune_ids"].add(str(commune.id))
                if commune.district:
                    ouvrages_geo[ouvrage_key]["district_ids"].add(str(commune.district.id))
                    if commune.district.region:
                        ouvrages_geo[ouvrage_key]["region_ids"].add(str(commune.district.region.id))

    ouvrages_filtres_ids = set(str(ouvrage.id) for ouvrage in ouvrages_scope_qs)
    if filter_region:
        ouvrages_filtres_ids = {
            ouvrage_id
            for ouvrage_id in ouvrages_filtres_ids
            if filter_region in ouvrages_geo.get(ouvrage_id, {}).get("region_ids", set())
        }
    if filter_district:
        ouvrages_filtres_ids = {
            ouvrage_id
            for ouvrage_id in ouvrages_filtres_ids
            if filter_district in ouvrages_geo.get(ouvrage_id, {}).get("district_ids", set())
        }
    if filter_commune:
        ouvrages_filtres_ids = {
            ouvrage_id
            for ouvrage_id in ouvrages_filtres_ids
            if filter_commune in ouvrages_geo.get(ouvrage_id, {}).get("commune_ids", set())
        }
    if filter_ouvrage:
        ouvrages_filtres_ids = {ouvrage_id for ouvrage_id in ouvrages_filtres_ids if ouvrage_id == filter_ouvrage}

    recouvrement_par_ouvrage = {}

    consos_qs = ConsoCarteSociale.objects.filter(
        date__year=annee,
        date__month__gte=mois_debut,
        date__month__lte=mois_fin,
        carte_sociale__ouvrage__isnull=False,
        carte_sociale__ouvrage_id__in=list(ouvrages_filtres_ids),
    ).select_related("carte_sociale__ouvrage")

    for conso in consos_qs:
        ouvrage = conso.carte_sociale.ouvrage
        if not ouvrage:
            continue
        ouvrage_id = str(ouvrage.id)
        recouvrement_par_ouvrage.setdefault(
            ouvrage_id,
            {"total_prevu": Decimal("0"), "total_paye": Decimal("0")},
        )
        recouvrement_par_ouvrage[ouvrage_id]["total_prevu"] += Decimal(str(conso.montant_paye or 0))

    diamex_748415 = BaseDiameX.objects.filter(compte_code="748415")
    for entry in diamex_748415:
        extraction = extraire_ouvrage_et_mois_generique(entry.description or "", entry.compte_code)
        ouvrage_obj = extraction.get("ouvrage_obj")
        mois = extraction.get("mois")
        annee_entry = extraction.get("annee")
        if not ouvrage_obj or not mois or annee_entry != annee:
            continue
        if mois < mois_debut or mois > mois_fin:
            continue

        ouvrage_id = str(ouvrage_obj.id)
        if ouvrage_id not in ouvrages_filtres_ids:
            continue

        recouvrement_par_ouvrage.setdefault(
            ouvrage_id,
            {"total_prevu": Decimal("0"), "total_paye": Decimal("0")},
        )
        recouvrement_par_ouvrage[ouvrage_id]["total_paye"] += Decimal(str(entry.montant_in or 0))

    total_prevu = sum((item["total_prevu"] for item in recouvrement_par_ouvrage.values()), Decimal("0"))
    total_paye = sum((item["total_paye"] for item in recouvrement_par_ouvrage.values()), Decimal("0"))

    return {
        "key": "cartes_sociales",
        "label": "Paiements cartes sociales",
        "description": "Prevu = consommations cartes sociales. Paye = comptabilite DiameX 748415.",
        "prevision_label": "Prevu",
        "prevision": total_prevu,
        "paye": total_paye,
        "ecart": total_prevu - total_paye,
        "taux": int((total_paye / total_prevu) * 100) if total_prevu > 0 else 0,
        "nb_ouvrages": len(recouvrement_par_ouvrage),
        "ouvrage_ids": set(recouvrement_par_ouvrage.keys()),
        "rows_by_ouvrage": {
            ouvrage_id: {
                "prevision": data["total_prevu"],
                "paye": data["total_paye"],
            }
            for ouvrage_id, data in recouvrement_par_ouvrage.items()
        },
        "detail_url_name": "accounting:dashboard_paiements_cartes_sociales",
    }


def _compute_forfaitaire_summary(
    request,
    annee,
    filter_organisation,
    filter_region,
    filter_district,
    filter_commune,
    filter_ouvrage,
    mois_debut=1,
    mois_fin=12,
    prevu_factures=False,
):
    """
    prevu_factures=True (Synthese Recettes) : le prevu = factures forfaitaires
    datees dans la periode, comme la tuile « Mois passes » de la page
    Paiements forfaitaires ; le montant theorique (tarif x trimestres - decotes)
    passe en montant secondaire.
    """
    accessible_gestionnaire_ids = _resolve_effective_gestionnaire_scope(
        request.user,
        filter_organisation,
    )["accessible_gestionnaire_ids"]
    gestionnaire_ids, _selected_organisation = _resolve_gestionnaire_scope(
        accessible_gestionnaire_ids,
        filter_organisation,
    )

    transactions_qs = BaseDiameX.objects.filter(
        compte_code="748411",
        date_m__year=annee,
        date_m__month__gte=mois_debut,
        date_m__month__lte=mois_fin,
    )
    # Meme perimetre que la page Paiements forfaitaires : ouvrages dont la
    # modalite active est forfaitaire ou mixte (+ perimetre du responsable).
    ouvrages_scope_ids = set(_get_scoped_forfaitaire_ouvrage_ids(
        request.user,
        annee=annee,
        gestionnaire_ids=gestionnaire_ids,
    ))

    transactions_avec_ouvrage = []
    for transaction in transactions_qs:
        extraction = extraire_ouvrage_et_mois_generique(transaction.description or "", "748411")
        ouvrage_obj = extraction.get("ouvrage_obj")
        if not ouvrage_obj:
            continue
        if ouvrage_obj.id not in ouvrages_scope_ids:
            continue
        transactions_avec_ouvrage.append(
            {
                "ouvrage": ouvrage_obj,
                "montant": Decimal(str(transaction.montant_in or 0)),
            }
        )

    paiements_forfaitaires_qs = PaiementForfaitaire.objects.filter(
        date_facture__year=annee,
        date_facture__month__gte=mois_debut,
        date_facture__month__lte=mois_fin,
        date_facture__lte=timezone.localdate(),
    ).select_related(
        "point_eau",
        "point_eau__ouvrage",
    ).defer("point_eau__photos").filter(point_eau__ouvrage_id__in=ouvrages_scope_ids)

    montant_facture_par_ouvrage = defaultdict(lambda: Decimal("0"))
    for paiement in paiements_forfaitaires_qs:
        ouvrage = paiement.point_eau.ouvrage if paiement.point_eau else None
        if not ouvrage:
            continue
        montant_facture_par_ouvrage[ouvrage.id] += Decimal(str(paiement.montant or 0))

    ouvrages_ids = set(item["ouvrage"].id for item in transactions_avec_ouvrage) | set(montant_facture_par_ouvrage.keys())
    points_eau_forfait_qs = _forfait_points_queryset().filter(ouvrage_id__in=ouvrages_scope_ids)
    ouvrages_ids |= set(points_eau_forfait_qs.values_list("ouvrage_id", flat=True).distinct())
    ouvrages_ids &= ouvrages_scope_ids

    ouvrages_qs = Ouvrage.objects.filter(id__in=ouvrages_ids)
    if filter_ouvrage:
        ouvrages_qs = ouvrages_qs.filter(id=filter_ouvrage)
    if filter_commune:
        ouvrages_qs = ouvrages_qs.filter(
            id__in=PointEau.objects.filter(
                parcelle__village__fokontany__commune_id=filter_commune
            ).values_list("ouvrage_id", flat=True).distinct()
        )
    if filter_district:
        ouvrages_qs = ouvrages_qs.filter(
            id__in=PointEau.objects.filter(
                parcelle__village__fokontany__commune__district_id=filter_district
            ).values_list("ouvrage_id", flat=True).distinct()
        )
    if filter_region:
        ouvrages_qs = ouvrages_qs.filter(
            id__in=PointEau.objects.filter(
                parcelle__village__fokontany__commune__district__region_id=filter_region
            ).values_list("ouvrage_id", flat=True).distinct()
        )

    ouvrages_filtre = list(ouvrages_qs)
    modalite_active_map = _get_modalite_active_map(
        [ouvrage.id for ouvrage in ouvrages_filtre],
        annee=annee,
        gestionnaire_ids=gestionnaire_ids,
        modalites_paiement=FORFAITAIRE_MODALITES_PAIEMENT,
    )

    total_a_collecter = Decimal("0")
    total_facture = Decimal("0")
    total_paye = Decimal("0")
    rows_by_ouvrage = {}
    rows_by_ouvrage_annuel = {}
    periode_debut = date(annee, mois_debut, 1)
    periode_fin = date(annee + 1, 1, 1) if mois_fin == 12 else date(annee, mois_fin + 1, 1)
    periode_fin = date.fromordinal(periode_fin.toordinal() - 1)

    for ouvrage in ouvrages_filtre:
        # Points retenus comme sur la page Paiements forfaitaires : tarif > 0,
        # sans les arrets anciens, et filtre geographique point par point.
        points_eau = list(_apply_forfaitaire_point_eau_geo_filters(
            _forfait_points_queryset().filter(ouvrage_id=ouvrage.id),
            filter_region=filter_region,
            filter_district=filter_district,
            filter_commune=filter_commune,
        ))

        modalite_active = modalite_active_map.get(ouvrage.id)
        trimestres_exigibles, trimestres_annee = _trimestres_forfait(
            annee,
            getattr(modalite_active, "date_debut", None),
        )
        # A quarter belongs to the period of its first month (it is due as
        # soon as it starts); quarters starting after the period are the rest
        # of the year still to collect.
        trimestres_periode = [q for q in trimestres_exigibles if mois_debut <= 3 * q - 2 <= mois_fin]

        montant_brut_annuel = Decimal("0")
        montant_brut = Decimal("0")
        for point_eau in points_eau:
            tarif = tarif_pour_annee(point_eau, annee)
            montant_brut_annuel += tarif * Decimal(len(trimestres_exigibles))
            montant_brut += tarif * Decimal(len(trimestres_periode))

        decote_annuelle = calculer_decote_coupures(points_eau, annee)
        if mois_debut == 1 and trimestres_periode == trimestres_exigibles:
            decote = decote_annuelle
        elif trimestres_periode:
            decote = calculer_decote_coupures(
                points_eau, annee, periode_debut=periode_debut, periode_fin=periode_fin
            )
        else:
            decote = Decimal("0")
        montant_collectable = max(montant_brut - decote, Decimal("0"))
        montant_annuel = max(montant_brut_annuel - decote_annuelle, Decimal("0"))
        rows_by_ouvrage_annuel[str(ouvrage.id)] = {"prevision": montant_annuel}

        montant_facture = montant_facture_par_ouvrage.get(ouvrage.id, Decimal("0"))
        montant_encaisse = sum(
            item["montant"]
            for item in transactions_avec_ouvrage
            if item["ouvrage"].id == ouvrage.id
        )

        total_a_collecter += montant_collectable
        total_facture += montant_facture
        total_paye += montant_encaisse
        rows_by_ouvrage[str(ouvrage.id)] = {
            "prevision": montant_facture if prevu_factures else montant_collectable,
            "paye": montant_encaisse,
            "prevision_secondaire": montant_collectable if prevu_factures else montant_facture,
        }

    # Rest of the year = flat-rate invoices dated after the period, minus those
    # already reconciled with DiameX (same rule as the Stats widget).
    reste_factures = Decimal("0")
    reste_deja_paye = Decimal("0")
    if mois_fin < 12 and ouvrages_filtre:
        factures_reste_qs = PaiementForfaitaire.objects.filter(
            point_eau__ouvrage_id__in=[ouvrage.id for ouvrage in ouvrages_filtre],
            montant__isnull=False,
            date_facture__gte=date(annee, mois_fin + 1, 1),
            date_facture__lt=date(annee + 1, 1, 1),
        )
        pointe = Q(numeroDiameX__isnull=False) & ~Q(numeroDiameX="") & Q(baseDiameX__isnull=False) & ~Q(baseDiameX="")
        reste_factures = Decimal(str(factures_reste_qs.aggregate(total=Sum("montant"))["total"] or 0))
        reste_deja_paye = Decimal(str(factures_reste_qs.filter(pointe).aggregate(total=Sum("montant"))["total"] or 0))
    total_reste = max(reste_factures - reste_deja_paye, Decimal("0"))

    if prevu_factures:
        prevision, prevision_label = total_facture, "Facturé"
        secondaire, secondaire_label = total_a_collecter, "Théorique (tarif × trimestres − décotes)"
        description = "Prevu = factures forfaitaires de la periode. Paye = comptabilite DiameX 748411."
    else:
        prevision, prevision_label = total_a_collecter, "A collecter"
        secondaire, secondaire_label = total_facture, "Facture"
        description = "Prevu retenu = a collecter apres decotes. Paye = comptabilite DiameX 748411."

    return {
        "key": "forfaitaire",
        "reste": total_reste,
        "reste_factures": reste_factures,
        "reste_deja_paye": reste_deja_paye,
        "rows_by_ouvrage_annuel": rows_by_ouvrage_annuel,
        "label": "Paiements forfaitaires",
        "description": description,
        "prevision_label": prevision_label,
        "prevision": prevision,
        "paye": total_paye,
        "ecart": prevision - total_paye,
        "taux": int((total_paye / prevision) * 100) if prevision > 0 else 0,
        "nb_ouvrages": len(ouvrages_filtre),
        "ouvrage_ids": {str(ouvrage.id) for ouvrage in ouvrages_filtre},
        "rows_by_ouvrage": rows_by_ouvrage,
        "detail_url_name": "accounting:dashboard_paiements_forfaitaire",
        "prevision_secondaire_label": secondaire_label,
        "prevision_secondaire": secondaire,
    }


def _build_communes_breakdown(categories):
    def _init_commune_row(region_nom, district_nom, commune_nom, commune_id):
        return {
            "region_nom": region_nom,
            "district_nom": district_nom,
            "commune_nom": commune_nom,
            "commune_id": commune_id,
            "forfaitaire_prevision": Decimal("0"),
            "forfaitaire_paye": Decimal("0"),
            "volume_prevision": Decimal("0"),
            "volume_paye": Decimal("0"),
            "cartes_sociales_prevision": Decimal("0"),
            "cartes_sociales_paye": Decimal("0"),
            "total_prevu": Decimal("0"),
            "total_paye": Decimal("0"),
            "ouvrage_ids": set(),
        }

    def _build_totals(rows):
        totals = {
            "forfaitaire_prevision": sum((Decimal(str(row["forfaitaire_prevision"] or 0)) for row in rows), Decimal("0")),
            "forfaitaire_paye": sum((Decimal(str(row["forfaitaire_paye"] or 0)) for row in rows), Decimal("0")),
            "volume_prevision": sum((Decimal(str(row["volume_prevision"] or 0)) for row in rows), Decimal("0")),
            "volume_paye": sum((Decimal(str(row["volume_paye"] or 0)) for row in rows), Decimal("0")),
            "cartes_sociales_prevision": sum((Decimal(str(row["cartes_sociales_prevision"] or 0)) for row in rows), Decimal("0")),
            "cartes_sociales_paye": sum((Decimal(str(row["cartes_sociales_paye"] or 0)) for row in rows), Decimal("0")),
            "total_prevu": sum((Decimal(str(row["total_prevu"] or 0)) for row in rows), Decimal("0")),
            "total_paye": sum((Decimal(str(row["total_paye"] or 0)) for row in rows), Decimal("0")),
            "nb_communes": len(rows),
            "nb_ouvrages": len(set().union(*(row["ouvrage_ids"] for row in rows))) if rows else 0,
        }
        totals["ecart"] = totals["total_prevu"] - totals["total_paye"]
        totals["taux"] = int((totals["total_paye"] / totals["total_prevu"]) * 100) if totals["total_prevu"] > 0 else 0
        return totals

    ouvrage_ids = set().union(*(category.get("ouvrage_ids", set()) for category in categories))
    geo_data = _build_ouvrage_geo_data(ouvrage_ids)
    ouvrages_geo = geo_data["ouvrages_geo"]
    rows_by_commune = {}

    for category in categories:
        category_key = category["key"]
        for ouvrage_id, row_data in category.get("rows_by_ouvrage", {}).items():
            ouvrage_key = str(ouvrage_id)
            geo = ouvrages_geo.get(ouvrage_key, {})
            region_nom = geo.get("region_nom") or "Sans region"
            district_nom = geo.get("district_nom") or "Sans district"
            commune_nom = geo.get("commune_nom") or "Sans commune"
            commune_id = geo.get("commune_id") or commune_nom
            key = (region_nom, district_nom, commune_id)
            commune_row = rows_by_commune.setdefault(
                key,
                _init_commune_row(region_nom, district_nom, commune_nom, commune_id),
            )

            prevision = Decimal(str(row_data.get("prevision") or 0))
            paye = Decimal(str(row_data.get("paye") or 0))
            commune_row[f"{category_key}_prevision"] += prevision
            commune_row[f"{category_key}_paye"] += paye
            commune_row["total_prevu"] += prevision
            commune_row["total_paye"] += paye
            commune_row["ouvrage_ids"].add(ouvrage_key)

    sorted_rows = sorted(
        rows_by_commune.values(),
        key=lambda row: (
            (row["region_nom"] or "").lower(),
            (row["district_nom"] or "").lower(),
            (row["commune_nom"] or "").lower(),
        ),
    )

    grouped_rows = defaultdict(lambda: defaultdict(list))
    for row in sorted_rows:
        row["nb_ouvrages"] = len(row["ouvrage_ids"])
        row["ecart"] = row["total_prevu"] - row["total_paye"]
        row["taux"] = int((row["total_paye"] / row["total_prevu"]) * 100) if row["total_prevu"] > 0 else 0
        grouped_rows[row["region_nom"]][row["district_nom"]].append(row)

    grouped = []
    for region_nom in sorted(grouped_rows.keys(), key=lambda value: value.lower()):
        districts = []
        for district_nom in sorted(grouped_rows[region_nom].keys(), key=lambda value: value.lower()):
            district_rows = grouped_rows[region_nom][district_nom]
            districts.append(
                {
                    "district_nom": district_nom,
                    "rows": district_rows,
                    "totals": _build_totals(district_rows),
                }
            )
        region_rows = [row for district in districts for row in district["rows"]]
        grouped.append(
            {
                "region_nom": region_nom,
                "districts": districts,
                "totals": _build_totals(region_rows),
            }
        )

    for group in grouped:
        for district in group["districts"]:
            district["totals"] = {
                key: (float(value) if isinstance(value, Decimal) else value)
                for key, value in district["totals"].items()
            }
            for row in district["rows"]:
                row["ouvrage_ids"] = sorted(row["ouvrage_ids"])
                for field in (
                    "forfaitaire_prevision",
                    "forfaitaire_paye",
                    "volume_prevision",
                    "volume_paye",
                    "cartes_sociales_prevision",
                    "cartes_sociales_paye",
                    "total_prevu",
                    "total_paye",
                    "ecart",
                ):
                    row[field] = float(row[field])
        group["totals"] = {
            key: (float(value) if isinstance(value, Decimal) else value)
            for key, value in group["totals"].items()
        }

    global_totals = _build_totals(sorted_rows)
    global_totals = {
        key: (float(value) if isinstance(value, Decimal) else value)
        for key, value in global_totals.items()
    }

    return {
        "groups": grouped,
        "totals": global_totals,
    }


def _compute_equivalent_points_analysis(
    annee,
    effective_gestionnaire_ids,
    filters,
    forfaitaire_category,
):
    """Estimate annual revenue per water point and compare it to local medians."""
    from apps.billing.tarifs_forfaitaires import tarif_pour_annee

    ouvrage_ids = set(_get_ouvrages_ids_by_effective_gestionnaire_ids(effective_gestionnaire_ids))
    ouvrage_ids |= set(_get_ouvrages_ids_by_organisation_for_annee(effective_gestionnaire_ids, annee))
    ouvrage_ids = {str(ouvrage_id) for ouvrage_id in ouvrage_ids}
    if filters["filter_ouvrage"]:
        ouvrage_ids &= {filters["filter_ouvrage"]}

    points_qs = _sans_photos(PointEau.objects.filter(ouvrage_id__in=ouvrage_ids).select_related(
        "ouvrage",
        "type_point_eau",
        "parcelle__village__fokontany__commune__district__region",
    )).order_by("ouvrage__nom_ouvrage", "nomabonne")
    if filters["filter_region"]:
        points_qs = points_qs.filter(
            parcelle__village__fokontany__commune__district__region_id=filters["filter_region"]
        )
    if filters["filter_district"]:
        points_qs = points_qs.filter(
            parcelle__village__fokontany__commune__district_id=filters["filter_district"]
        )
    if filters["filter_commune"]:
        points_qs = points_qs.filter(
            parcelle__village__fokontany__commune_id=filters["filter_commune"]
        )
    points = list(points_qs)
    if not points:
        return {
            "zones": [],
            "points": [],
            "all_points": [],
            "point_page": None,
            "totals": {"nb_points": 0, "nb_calculables": 0, "nb_incomplets": 0},
            "points_sans_region": [],
        }

    # Reprendre le même périmètre de points actifs et la même règle BP/public
    # que le dashboard principal pour l'attribution des habitants.
    from hydria.views import _build_dashboard_service_scope

    population_scope_qs = PointEau.objects.filter(id__in=[point.id for point in points])
    _, _, population_active_qs, _, _ = _build_dashboard_service_scope(
        population_scope_qs,
        Ouvrage.objects.filter(id__in=ouvrage_ids),
        annee=annee,
    )
    population_active_points = list(
        _sans_photos(population_active_qs.select_related(
            "parcelle__village__fokontany__commune__district__region"
        ))
    )
    all_forfaitaire_points = list(
        PointEau.objects.filter(ouvrage_id__in=ouvrage_ids, est_forfaitaire=True)
        .select_related("type_point_eau")
        .defer("photos")
    )

    revenue_by_point = {}
    imputed_months_by_point = defaultdict(int)
    method_by_point = {}

    # Keep the dashboard's forfaitaire forecast, including its existing
    # modality and cutoff adjustments, then allocate each ouvrage amount to
    # its forfaitaire points by their annual tariff weights.
    forfaitaire_by_ouvrage = forfaitaire_category.get(
        "rows_by_ouvrage_annuel", forfaitaire_category.get("rows_by_ouvrage", {})
    )
    forfaitaire_points_by_ouvrage = defaultdict(list)
    selected_points_by_ouvrage = defaultdict(list)
    for point in points:
        if point.ouvrage_id:
            selected_points_by_ouvrage[str(point.ouvrage_id)].append(point)
    point_tariff_weights = {}
    for point in all_forfaitaire_points:
        if not point.ouvrage_id:
            continue
        tarif = tarif_pour_annee(point, annee)
        if tarif > 0:
            forfaitaire_points_by_ouvrage[str(point.ouvrage_id)].append((point, Decimal(str(tarif))))
            point_tariff_weights[str(point.id)] = Decimal(str(tarif))

    for ouvrage_id, weighted_points in forfaitaire_points_by_ouvrage.items():
        ouvrage_data = forfaitaire_by_ouvrage.get(ouvrage_id)
        if ouvrage_data is None:
            continue
        ouvrage_forecast = Decimal(str(ouvrage_data.get("prevision", 0) or 0))
        total_weight = sum((weight for _, weight in weighted_points), Decimal("0"))
        if total_weight <= 0:
            continue
        for point in selected_points_by_ouvrage.get(ouvrage_id, []):
            point_key = str(point.id)
            weight = point_tariff_weights.get(point_key)
            if weight is None:
                continue
            revenue_by_point[point_key] = ouvrage_forecast * weight / total_weight
            method_by_point[point_key] = "Forfaitaire"

    for point in points:
        point_key = str(point.id)
        if point_key in point_tariff_weights and point_key not in revenue_by_point:
            method_by_point[point_key] = "Forfaitaire indisponible"

    # Volumetric readings belong to a water point. The billing month is the
    # month after the reading, matching the existing global-revenue dashboard.
    volume_points = [point for point in points if not point.est_forfaitaire]
    candidate_volume_point_ids = {str(point.id) for point in volume_points}
    monthly_by_point_year = defaultdict(lambda: defaultdict(lambda: Decimal("0")))
    known_months_by_point = defaultdict(int)
    points_with_history = set()
    if candidate_volume_point_ids:
        volume_points_by_id = {str(point.id): point for point in volume_points}
        readings = Releve.objects.filter(
            point_eau_id__in=[point.id for point in volume_points],
            montant__isnull=False,
            montant__gt=0,
            datereleve__lt=date(annee + 1, 1, 1),
            # Borne l'historique : même mois sur les cinq dernières années
            # disponibles suffit à compléter les mois manquants sans charger
            # toute l'historique de relevés à chaque affichage.
            datereleve__gte=date(annee - 5, 1, 1),
        ).exclude(remarque__icontains="coupé").values_list(
            "point_eau_id", "datereleve", "montant"
        )
        reading_rows = list(readings)
        points_with_history = {str(point_id) for point_id, _, _ in reading_rows if point_id}
        volume_points = [point for point in volume_points if str(point.id) in points_with_history]
        volume_point_ids = {str(point.id) for point in volume_points}
        coupure_periods = _build_coupure_periods_by_point(volume_point_ids)
        for point_id, reading_date, amount in reading_rows:
            if not reading_date or not point_id:
                continue
            if reading_date.month == 12:
                billing_year, billing_month = reading_date.year + 1, 1
                billing_start = date(billing_year, 1, 1)
                billing_end = date(billing_year, 2, 1)
            else:
                billing_year, billing_month = reading_date.year, reading_date.month + 1
                billing_start = date(billing_year, billing_month, 1)
                billing_end = date(billing_year + (billing_month == 12), (billing_month % 12) + 1, 1)
            if billing_year > annee:
                continue
            point_obj = volume_points_by_id.get(str(point_id))
            date_arret = getattr(point_obj, "datearretbranchement", None)
            if isinstance(date_arret, datetime):
                date_arret = date_arret.date()
            cut_periods = coupure_periods.get(str(point_id), [])
            if (date_arret and date_arret < billing_end) or any(
                start < billing_end and (end is None or end > billing_start)
                for start, end in cut_periods
            ):
                continue
            point_key = str(point_id)
            monthly_by_point_year[(point_key, billing_month)][billing_year] += Decimal(str(amount or 0))

        for point in volume_points:
            point_key = str(point.id)
            estimated_months = []
            for month in range(1, 13):
                monthly_values = monthly_by_point_year.get((point_key, month), {})
                current_value = monthly_values.get(annee)
                if current_value is not None:
                    estimated_months.append(current_value)
                    known_months_by_point[point_key] += 1
                    continue

                previous_values = [
                    value for year, value in monthly_values.items()
                    if year < annee and value > 0
                ]
                if previous_values:
                    estimated_months.append(Decimal(str(median(previous_values))))
                    imputed_months_by_point[point_key] += 1
                    known_months_by_point[point_key] += 1

            # Do not turn months with no history into zero: such points are
            # kept visible but excluded from medians and EPE totals.
            if len(estimated_months) == 12:
                revenue_by_point[point_key] = sum(estimated_months, Decimal("0"))
                method_by_point[point_key] = "Volumétrique"

    point_rows = []
    population_by_point_level = {}
    population_zones = defaultdict(lambda: {"points": {}, "parcelles": {}, "recettes_publics": [], "recettes_prives": [], "recettes_kiosques": []})

    def _point_geo(point):
        commune = district = region = None
        if point.parcelle and point.parcelle.village and point.parcelle.village.fokontany:
            commune = point.parcelle.village.fokontany.commune
            district = commune.district if commune else None
            region = district.region if district else None
        return region, district, commune

    for point in population_active_points:
        region, district, commune = _point_geo(point)
        is_private = point.typeabonne == "prive"
        for level, geo_obj in (("Région", region), ("District", district), ("Commune", commune)):
            if not geo_obj:
                continue
            zone = population_zones[(level, str(geo_obj.id))]
            zone["points"][str(point.id)] = is_private
            if point.parcelle_id:
                zone["parcelles"][str(point.parcelle_id)] = point.parcelle.nombre_habitants if point.parcelle else None

    population_zone_stats = {}
    for (level, zone_id), zone in population_zones.items():
        point_flags = zone["points"]
        private_count = sum(1 for is_private in point_flags.values() if is_private)
        point_count = len(point_flags)
        public_count = point_count - private_count
        parcel_values = list(zone["parcelles"].values())
        population_known = any(value is not None for value in parcel_values)
        habitants_desservis = sum(int(value or 0) for value in parcel_values)
        habitants_publics = max(0, habitants_desservis - private_count * 4) if population_known else None
        habitants_par_point_public = (
            Decimal(habitants_publics) / Decimal(public_count)
            if habitants_publics is not None and public_count > 0
            else None
        )
        point_values = []
        for point_key, is_private in point_flags.items():
            value = Decimal("4") if is_private else habitants_par_point_public
            population_by_point_level[(point_key, level)] = value
            if value is not None:
                point_values.append(value)

        median_population = Decimal(str(median(point_values))) if point_values else None
        population_total = sum(point_values, Decimal("0")) if point_values else Decimal("0")
        population_equivalents = (
            population_total / median_population
            if median_population is not None and median_population > 0
            else None
        )
        population_zone_stats[(level, zone_id)] = {
            "nb_points_habitants": len(point_values),
            "habitants_desservis": habitants_desservis if population_known else None,
            "population_attribuee": population_total if point_values else None,
            "mediane_habitants": median_population,
            "equivalents_habitants": population_equivalents,
            "recette_mediane_public": None,
            "recette_mediane_prive": None,
        }

    for point in points:
        point_key = str(point.id)
        region, district, commune = _point_geo(point)
        point_population = {
            level: population_by_point_level.get((point_key, level))
            for level in ("Région", "District", "Commune")
        }
        has_population_value = any(value is not None for value in point_population.values())
        if (
            point_key not in point_tariff_weights
            and point_key not in points_with_history
            and not has_population_value
            and region is not None
        ):
            continue
        amount = revenue_by_point.get(point_key)
        if amount is None:
            # A point can lack a tariff while still having a complete monthly
            # volumetric estimate. It remains uncalculable when neither source
            # yields a full-year amount.
            amount = None

        type_nom = (point.type_point_eau.nom_type if point.type_point_eau else "").strip().lower()
        is_kiosk = "kiosque" in type_nom
        point_rows.append({
            "point_id": point_key,
            "point_code": point.code_point_eau or str(point.id),
            "point_nom": point.nomabonne or "Point sans nom",
            "ouvrage_id": str(point.ouvrage_id) if point.ouvrage_id else "",
            "ouvrage_nom": point.ouvrage.nom_ouvrage if point.ouvrage else "Sans ouvrage",
            "region_id": str(region.id) if region else "",
            "region_nom": region.nom_region if region else "Sans région",
            "district_id": str(district.id) if district else "",
            "district_nom": district.nom_district if district else "Sans district",
            "commune_id": str(commune.id) if commune else "",
            "commune_nom": commune.nom_commune if commune else "Sans commune",
            "recette_annuelle": amount,
            "type_abonne": point.typeabonne or "",
            "est_kiosque": is_kiosk,
            "mois_completes": 12 if method_by_point.get(point_key) == "Forfaitaire" else known_months_by_point.get(point_key, 0),
            "mois_estimes": imputed_months_by_point.get(point_key, 0),
            "habitants_region": point_population["Région"],
            "habitants_district": point_population["District"],
            "habitants_commune": point_population["Commune"],
            "methode": method_by_point.get(
                point_key,
                "Historique insuffisant"
                if point_key in points_with_history or point_key in point_tariff_weights
                else "Recette non calculable",
            ),
        })

    zone_points = defaultdict(list)
    for point_row in point_rows:
        for level, id_field in (("Région", "region_id"), ("District", "district_id"), ("Commune", "commune_id")):
            zone_points[(level, point_row[id_field])].append(point_row)

    # Inverse of the revenue EPE: one public connection is worth
    # median(annual revenue of public points, kiosks included) /
    # median(annual revenue of private points) private connections in the
    # same zone. Uncalculable points are ignored.
    for (level, zone_id), members in zone_points.items():
        category_amounts = {"public": [], "prive": []}
        for row in members:
            amount = row["recette_annuelle"]
            if amount is None:
                continue
            category = _categorie_ratio_public_prive(row)
            if category:
                category_amounts[category].append(amount)
        stats = population_zone_stats.setdefault((level, zone_id), {})
        for category in ("public", "prive"):
            amounts = category_amounts[category]
            stats[f"recette_mediane_{category}"] = Decimal(str(median(amounts))) if amounts else None
            stats[f"nb_recettes_{category}"] = len(amounts)

    zone_stats = {}
    zones = []
    for (level, zone_id), members in zone_points.items():
        calculable = [row for row in members if row["recette_annuelle"] is not None]
        values = [row["recette_annuelle"] for row in calculable]
        median_value = Decimal(str(median(values))) if values else None
        total_revenue = sum(values, Decimal("0"))
        equivalent_total = total_revenue / median_value if median_value and median_value > 0 else None
        names = {field: members[0][field] for field in ("region_nom", "district_nom", "commune_nom")}
        population_stats = population_zone_stats.get((level, zone_id), {})
        zone_stat = {
            "level": level,
            "zone_id": zone_id,
            **names,
            "nb_points": len(members),
            "nb_calculables": len(calculable),
            "nb_incomplets": len(members) - len(calculable),
            "nb_mois_estimes": sum(row["mois_estimes"] for row in calculable),
            "mediane": median_value,
            "recette_totale": total_revenue,
            "equivalents": equivalent_total,
            "nb_points_habitants": population_stats.get("nb_points_habitants", 0),
            "habitants_desservis": population_stats.get("habitants_desservis"),
            "population_attribuee": population_stats.get("population_attribuee"),
            "mediane_habitants": population_stats.get("mediane_habitants"),
            "equivalents_habitants": population_stats.get("equivalents_habitants"),
            "recette_mediane_public": population_stats.get("recette_mediane_public"),
            "recette_mediane_prive": population_stats.get("recette_mediane_prive"),
            "nb_recettes_public": population_stats.get("nb_recettes_public", 0),
            "nb_recettes_prive": population_stats.get("nb_recettes_prive", 0),
            "public_vers_prive": _ratio_recettes(
                population_stats.get("recette_mediane_public"), population_stats.get("recette_mediane_prive")
            ),
        }
        zone_stats[(level, zone_id)] = zone_stat
        zones.append(zone_stat)

    for point_row in point_rows:
        amount = point_row["recette_annuelle"]
        point_row["epe_region"] = None
        point_row["epe_district"] = None
        point_row["epe_commune"] = None
        point_row["epe_habitants_region"] = None
        point_row["epe_habitants_district"] = None
        point_row["epe_habitants_commune"] = None
        if amount is not None:
            for level, id_field, output_field in (
                ("Région", "region_id", "epe_region"),
                ("District", "district_id", "epe_district"),
                ("Commune", "commune_id", "epe_commune"),
            ):
                reference = zone_stats.get((level, point_row[id_field]), {}).get("mediane")
                if reference and reference > 0:
                    point_row[output_field] = amount / reference

        for level, id_field, population_field, epe_field in (
            ("Région", "region_id", "habitants_region", "epe_habitants_region"),
            ("District", "district_id", "habitants_district", "epe_habitants_district"),
            ("Commune", "commune_id", "habitants_commune", "epe_habitants_commune"),
        ):
            inhabitants = point_row[population_field]
            reference = population_zone_stats.get((level, point_row[id_field]), {}).get("mediane_habitants")
            if inhabitants is not None and reference is not None and reference > 0:
                point_row[epe_field] = inhabitants / reference

        if amount is not None:
            point_row["recette_annuelle"] = float(amount)
        for key in (
            "epe_region", "epe_district", "epe_commune",
            "epe_habitants_region", "epe_habitants_district", "epe_habitants_commune",
            "habitants_region", "habitants_district", "habitants_commune",
        ):
            if point_row[key] is not None:
                point_row[key] = float(point_row[key])

    for zone in zones:
        for key in (
            "mediane", "recette_totale", "equivalents", "habitants_desservis",
            "population_attribuee", "mediane_habitants", "equivalents_habitants",
            "public_vers_prive",
            "recette_mediane_public", "recette_mediane_prive",
        ):
            if zone[key] is not None:
                zone[key] = float(zone[key])
    level_order = {"Région": 0, "District": 1, "Commune": 2}
    zones.sort(key=lambda row: (level_order[row["level"]], row["region_nom"].lower(), row["district_nom"].lower(), row["commune_nom"].lower()))
    point_rows.sort(key=lambda row: (row["region_nom"].lower(), row["district_nom"].lower(), row["commune_nom"].lower(), row["ouvrage_nom"].lower(), row["point_code"].lower()))
    point_page = Paginator(point_rows, 100).get_page(filters.get("epe_page", 1))

    return {
        "zones": zones,
        "all_points": point_rows,
        "points": point_page.object_list,
        "point_page": point_page,
        "points_sans_region": [row for row in point_rows if not row["region_id"]],
        "totals": {
            "nb_points": len(point_rows),
            "nb_calculables": sum(1 for row in point_rows if row["recette_annuelle"] is not None),
            "nb_incomplets": sum(1 for row in point_rows if row["recette_annuelle"] is None),
        },
    }


def _categorie_point_epe(row):
    if row.get("est_kiosque"):
        return "kiosque"
    if row.get("type_abonne") == "public":
        return "public"
    if row.get("type_abonne") == "prive":
        return "prive"
    return "autre"


def _categorie_ratio_public_prive(row):
    """Side of the « 1 public rapporte autant que … privés » ratio: kiosks count as public."""
    categorie = _categorie_point_epe(row)
    if categorie in ("public", "kiosque"):
        return "public"
    if categorie == "prive":
        return "prive"
    return None


def _build_epe_commune_details(all_points, zones):
    """Per-ouvrage breakdown of each displayed commune row (magnifier modal).

    Every figure reuses the commune-level values already computed per point
    (epe_commune, habitants_commune, epe_habitants_commune), so the ouvrage
    contributions add up to the commune row.
    """
    commune_ids = {zone["zone_id"] for zone in zones if zone["level"] == "Commune" and zone["zone_id"]}
    if not commune_ids:
        return {}

    def _round(value, digits):
        return round(value, digits) if value is not None else None

    by_commune = defaultdict(lambda: defaultdict(list))
    for row in all_points:
        if row["commune_id"] in commune_ids:
            by_commune[row["commune_id"]][(row.get("ouvrage_id") or "", row["ouvrage_nom"])].append(row)

    zone_keys = (
        "region_nom", "district_nom", "commune_nom", "nb_points", "nb_calculables", "recette_totale",
        "mediane", "equivalents", "population_attribuee", "mediane_habitants", "equivalents_habitants",
        "nb_mois_estimes", "recette_mediane_public", "recette_mediane_prive",
        "nb_recettes_public", "nb_recettes_prive", "public_vers_prive",
    )
    zones_by_id = {
        zone["zone_id"]: {key: zone.get(key) for key in zone_keys}
        for zone in zones if zone["level"] == "Commune"
    }
    details = {}
    for commune_id, ouvrages in by_commune.items():
        ouvrage_rows = []
        for (ouvrage_id, ouvrage_nom), rows in ouvrages.items():
            revenues = {"public": [], "prive": []}
            points = []
            for row in rows:
                categorie = _categorie_point_epe(row)
                amount = row["recette_annuelle"]
                cote = _categorie_ratio_public_prive(row)
                if amount is not None and cote:
                    revenues[cote].append(amount)
                points.append([
                    row["point_code"],
                    row["point_nom"],
                    categorie,
                    row["methode"],
                    _round(amount, 0),
                    row["mois_estimes"],
                    _round(row["epe_commune"], 3),
                    _round(row["habitants_commune"], 1),
                    _round(row["epe_habitants_commune"], 3),
                ])
            calculables = [row for row in rows if row["recette_annuelle"] is not None]
            with_population = [row for row in rows if row["habitants_commune"] is not None]
            medianes = {key: (median(values) if values else None) for key, values in revenues.items()}
            ouvrage_rows.append({
                "ouvrage_id": ouvrage_id,
                "ouvrage_nom": ouvrage_nom,
                "nb_points": len(rows),
                "nb_calculables": len(calculables),
                "recette_totale": round(sum(row["recette_annuelle"] for row in calculables), 0),
                "epe": _round(sum(row["epe_commune"] or 0 for row in calculables), 3) if calculables else None,
                "population": _round(sum(row["habitants_commune"] for row in with_population), 1) if with_population else None,
                "epe_habitants": _round(sum(row["epe_habitants_commune"] or 0 for row in with_population), 3) if with_population else None,
                "nb_mois_estimes": sum(row["mois_estimes"] for row in calculables),
                "nb": {key: len(values) for key, values in revenues.items()},
                "mediane": {key: _round(value, 0) for key, value in medianes.items()},
                "public_vers_prive": _round(_ratio_recettes(medianes["public"], medianes["prive"]), 3),
                "points": points,
            })
        ouvrage_rows.sort(key=lambda item: (-(item["epe"] or 0), item["ouvrage_nom"].lower()))
        details[commune_id] = {"zone": zones_by_id.get(commune_id, {}), "ouvrages": ouvrage_rows}
    return details


def _ratio_recettes(numerateur, denominateur):
    """Ratio of two revenue medians, None when either side is missing or zero."""
    if numerateur is None or denominateur is None or denominateur <= 0:
        return None
    return numerateur / denominateur


def _epe_excel_response(points, annee, level):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Équivalents points d'eau"
    headers = ["Point d'eau", "Nom du point", "Ouvrage", "Région", "District", "Commune", "Recette annuelle estimée (Ar)", "Habitants attribués"]
    if level == "hierarchie":
        headers += ["EPE recettes région", "EPE recettes district", "EPE recettes commune", "EPE habitants région", "EPE habitants district", "EPE habitants commune"]
    else:
        headers += ["EPE recettes", "EPE habitants"]
    headers += ["Mois estimés", "Méthode"]
    sheet.append([f"Équivalents points d'eau — {annee}"])
    sheet.append(headers)
    for cell in sheet[2]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="2563EB")
        cell.alignment = Alignment(wrap_text=True)
    for point in points:
        row = [point.get("point_code"), point.get("point_nom"), point.get("ouvrage_nom"), point.get("region_nom"), point.get("district_nom"), point.get("commune_nom"), point.get("recette_annuelle")]
        if level == "hierarchie":
            row.append(point.get("habitants_commune"))
            row.extend(point.get(key) for key in ("epe_region", "epe_district", "epe_commune", "epe_habitants_region", "epe_habitants_district", "epe_habitants_commune"))
        else:
            suffix = {"region": "region", "district": "district", "commune": "commune"}[level]
            row.extend([point.get(f"habitants_{suffix}"), point.get(f"epe_{suffix}"), point.get(f"epe_habitants_{suffix}")])
        row.extend([point.get("mois_estimes"), point.get("methode")])
        sheet.append(row)
    sheet.freeze_panes = "A3"
    last_column = sheet.max_column
    from openpyxl.utils import get_column_letter
    sheet.auto_filter.ref = f"A2:{get_column_letter(last_column)}{sheet.max_row}"
    for index, width in enumerate([20, 28, 28, 22, 22, 22, 24, 20] + ([19] * (6 if level == "hierarchie" else 2)) + [16, 26], start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="equivalents_points_eau_{annee}.xlsx"'
    return response


def filtres_recettes(
    annee=None, organisation="", region="", district="", commune="", ouvrage="", mois_debut=None, mois_fin=None
):
    """Construit le dict de filtres attendu par calculer_synthese_recettes (hors requete HTTP)."""
    current_year = datetime.now().year
    annee = _safe_int(annee, current_year) if annee else current_year
    mois_debut, mois_fin = _resoudre_periode(annee, mois_debut, mois_fin)
    return {
        "annee": annee,
        "mois_debut": mois_debut,
        "mois_fin": mois_fin,
        "filter_organisation": (organisation or "").strip(),
        "filter_region": (region or "").strip(),
        "filter_district": (district or "").strip(),
        "filter_commune": (commune or "").strip(),
        "filter_ouvrage": (ouvrage or "").strip(),
        "epe_page": 1,
    }


def calculer_synthese_recettes(request, filters):
    """
    Calcule la synthese des recettes (prevu / paye / ecart par categorie) pour
    l'utilisateur de `request` et les `filters` donnes.

    Source unique partagee par la page « Synthese Recettes Eau » et par
    l'assistant IA (chatbot.services.bot_tools) : les deux affichent donc
    toujours les memes chiffres. `filters` peut etre complete (organisation
    par defaut) : il est modifie sur place.
    """
    scope_info = _resolve_effective_gestionnaire_scope(request.user, filters["filter_organisation"])
    if not filters["filter_organisation"]:
        accessible_ids = scope_info["accessible_gestionnaire_ids"]
        connected_org = scope_info["organisation_user"]
        connected_org_id = str(getattr(connected_org, "id", "") or "")
        if connected_org_id and (accessible_ids is None or connected_org_id in accessible_ids):
            filters["filter_organisation"] = connected_org_id
            scope_info = _resolve_effective_gestionnaire_scope(request.user, filters["filter_organisation"])
        elif accessible_ids is not None and len(accessible_ids) == 1:
            filters["filter_organisation"] = accessible_ids[0]
            scope_info = _resolve_effective_gestionnaire_scope(request.user, filters["filter_organisation"])
    effective_gestionnaire_ids = scope_info["effective_gestionnaire_ids"]
    selected_organisation_id = scope_info["selected_organisation_id"]

    categories = [
        _compute_forfaitaire_summary(
            request,
            filters["annee"],
            selected_organisation_id,
            filters["filter_region"],
            filters["filter_district"],
            filters["filter_commune"],
            filters["filter_ouvrage"],
            filters["mois_debut"],
            filters["mois_fin"],
            prevu_factures=True,
        ),
        _compute_volume_summary(
            filters["annee"],
            effective_gestionnaire_ids,
            filters["filter_region"],
            filters["filter_district"],
            filters["filter_commune"],
            filters["filter_ouvrage"],
            filters["mois_debut"],
            filters["mois_fin"],
            user=request.user,
        ),
        _compute_cartes_sociales_summary(
            filters["annee"],
            effective_gestionnaire_ids,
            filters["filter_region"],
            filters["filter_district"],
            filters["filter_commune"],
            filters["filter_ouvrage"],
            filters["mois_debut"],
            filters["mois_fin"],
        ),
    ]

    total_prevu_global = sum((category["prevision"] for category in categories), Decimal("0"))
    total_paye_global = sum((category["paye"] for category in categories), Decimal("0"))
    return {
        "scope_info": scope_info,
        "selected_organisation_id": selected_organisation_id,
        "effective_gestionnaire_ids": effective_gestionnaire_ids,
        "categories": categories,
        "total_prevu": total_prevu_global,
        "total_paye": total_paye_global,
        "ecart": total_prevu_global - total_paye_global,
        "total_reste": sum((category.get("reste") or Decimal("0") for category in categories), Decimal("0")),
        "ouvrages_couverts": set().union(*(category.get("ouvrage_ids", set()) for category in categories)),
    }


@login_required
def dashboard_recettes_globales(request):
    filters = _get_filter_params(request)

    synthese = calculer_synthese_recettes(request, filters)
    scope_info = synthese["scope_info"]
    organisation_user = scope_info["organisation_user"]
    accessible_gestionnaire_ids = scope_info["accessible_gestionnaire_ids"]
    effective_gestionnaire_ids = synthese["effective_gestionnaire_ids"]
    selected_organisation_id = synthese["selected_organisation_id"]
    categories = synthese["categories"]

    filter_options = _build_geo_filter_options(
        filters["annee"],
        effective_gestionnaire_ids,
        filters["filter_region"],
        filters["filter_district"],
        filters["filter_commune"],
    )

    total_prevu_global = synthese["total_prevu"]
    total_paye_global = synthese["total_paye"]
    total_ecart_global = synthese["ecart"]
    ouvrages_couverts = synthese["ouvrages_couverts"]
    communes_breakdown = _build_communes_breakdown(categories)
    epe_analysis = _compute_equivalent_points_analysis(
        filters["annee"],
        effective_gestionnaire_ids,
        filters,
        categories[0],
    )
    epe_level = request.GET.get("epe_niveau", "region")
    if epe_level not in {"region", "district", "commune", "hierarchie"}:
        epe_level = "region"
    epe_level_names = {"region": "Région", "district": "District", "commune": "Commune"}
    epe_analysis["zones_affichees"] = (
        epe_analysis["zones"] if epe_level == "hierarchie"
        else [zone for zone in epe_analysis["zones"] if zone["level"] == epe_level_names[epe_level]]
    )
    epe_analysis["graphique_zones"] = epe_analysis["zones"]
    epe_analysis["detail_communes"] = (
        _build_epe_commune_details(epe_analysis["all_points"], epe_analysis["zones_affichees"])
        if epe_level in {"commune", "hierarchie"} else {}
    )
    if request.GET.get("export_epe") == "xlsx":
        return _epe_excel_response(epe_analysis["all_points"], filters["annee"], epe_level)

    query_string = request.GET.urlencode()
    for category in categories:
        detail_href = reverse(category["detail_url_name"])
        if getattr(request, "is_analyses_subdomain", False):
            main_site_url = (getattr(settings, "MAIN_SITE_URL", "https://www.hydria.mg") or "https://www.hydria.mg").rstrip("/")
            detail_href = f"{main_site_url}{detail_href}"
        category["detail_href"] = f"{detail_href}?{query_string}" if query_string else detail_href
        category.pop("rows_by_ouvrage", None)
        category.pop("rows_by_ouvrage_annuel", None)
        category.pop("ouvrage_ids", None)
        for field in ("reste", "reste_factures", "reste_estimation", "reste_deja_paye"):
            if field in category:
                category[field] = float(category[field])
        category["prevision"] = float(category["prevision"])
        category["paye"] = float(category["paye"])
        category["ecart"] = float(category["ecart"])
        if "prevision_secondaire" in category:
            category["prevision_secondaire"] = float(category["prevision_secondaire"])

    context = {
        "base_template": "analyses/base.html" if getattr(request, "is_analyses_subdomain", False) else "accounting/base.html",
        "title": "Synthese Recettes Eau",
        "annee": filters["annee"],
        "mois_debut": filters["mois_debut"],
        "mois_fin": filters["mois_fin"],
        "mois_choices": list(enumerate(MOIS_FR, start=1)),
        "periode_label": (
            f"{MOIS_FR[filters['mois_debut'] - 1]} à {MOIS_FR[filters['mois_fin'] - 1]} {filters['annee']}"
            if filters["mois_debut"] != filters["mois_fin"]
            else f"{MOIS_FR[filters['mois_debut'] - 1]} {filters['annee']}"
        ),
        "reste_label": (
            f"{MOIS_FR[filters['mois_fin']]} à décembre" if filters["mois_fin"] < 11
            else ("décembre" if filters["mois_fin"] == 11 else "")
        ),
        "filter_organisation": selected_organisation_id,
        "filter_region": filters["filter_region"],
        "filter_district": filters["filter_district"],
        "filter_commune": filters["filter_commune"],
        "filter_ouvrage": filters["filter_ouvrage"],
        "organisations": _get_gestionnaire_organisations_for_filter(accessible_gestionnaire_ids),
        "show_organisation_filter": bool(
            accessible_gestionnaire_ids is None
            or (organisation_user and getattr(organisation_user, "is_partenaire", False))
        ),
        "regions": filter_options["regions"],
        "districts": filter_options["districts"],
        "communes": filter_options["communes"],
        "ouvrages": filter_options["ouvrages"],
        "categories": categories,
        "communes_breakdown": communes_breakdown["groups"],
        "communes_totals": communes_breakdown["totals"],
        "epe_analysis": epe_analysis,
        "epe_niveau": epe_level,
        "stats_global": {
            "total_prevu": float(total_prevu_global),
            "total_paye": float(total_paye_global),
            "ecart": float(total_ecart_global),
            "taux_recouvrement": int((total_paye_global / total_prevu_global) * 100) if total_prevu_global > 0 else 0,
            "nb_categories": len(categories),
            "nb_ouvrages_total": len(ouvrages_couverts),
            "total_reste": float(synthese["total_reste"]),
        },
        "current_query_string": query_string,
    }
    return render(request, "accounting/dashboard_recettes_globales.html", context)
