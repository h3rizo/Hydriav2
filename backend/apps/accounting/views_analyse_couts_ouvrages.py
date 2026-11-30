"""Pages d'analyse des coûts par ouvrage / par commune (dépenses vs recettes, modélisable)."""

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render

from apps.accounting.services.analyse_couts_ouvrages import (
    ParamsAnalyse,
    construire_analyse,
    construire_analyse_communes,
    construire_detail,
    construire_detail_commune,
    options_geo_soakoja,
)
from apps.accounting.services.charge_travail_mi import construire_charge_travail_mi


def _bases_soakoja():
    from apps.organization.models import Base

    return list(
        Base.objects.filter(organisation__nom_organisation__icontains="soakoja")
        .order_by("nom_base")
        .values("id", "nom_base")
    )


def _filtres_contexte(params: ParamsAnalyse) -> dict:
    return {
        "bases": _bases_soakoja(),
        "geo": options_geo_soakoja(),
        "base_selected": params.base_id,
        "region_selected": params.region_id,
        "district_selected": params.district_id,
        "commune_selected": params.commune_id,
    }


def _construire_analyse_avec_charge_mi(params):
    analyse = construire_analyse(params)
    charge_mi = construire_charge_travail_mi(
        ouvrage_ids=[ligne["ouvrage_id"] for ligne in analyse["lignes"]]
    )
    analyse["charge_mi"] = charge_mi
    par_ouvrage = {}
    for agent in charge_mi.get("employes", []):
        for detail in agent.get("ouvrages", []):
            par_ouvrage.setdefault(str(detail["ouvrage_id"]), []).append({
                **detail,
                "employe_id": agent["employe_id"],
                "employe_nom": agent["employe_nom"],
                "village_base": agent["village_base"],
            })
    for ligne in analyse.get("lignes", []):
        details = par_ouvrage.get(str(ligne["ouvrage_id"]), [])
        ligne["charge_mi_details"] = details
        ligne["charge_mi_km_annuels"] = round(sum(
            detail["km_annuels"] or 0 for detail in details
        ), 2)
    return analyse


@login_required
def analyse_couts_ouvrages(request):
    params = ParamsAnalyse.from_request(request)
    analyse = _construire_analyse_avec_charge_mi(params)
    return render(
        request,
        "accounting/analyse_couts_ouvrages.html",
        {"analyse": analyse, "charge_mi": analyse["charge_mi"], **_filtres_contexte(params)},
    )


@login_required
def api_analyse_couts_ouvrages(request):
    params = ParamsAnalyse.from_request(request)
    analyse = _construire_analyse_avec_charge_mi(params)
    return JsonResponse(analyse)


@login_required
def api_analyse_couts_ouvrages_detail(request):
    params = ParamsAnalyse.from_request(request)
    ouvrage_id = (request.GET.get("ouvrage_id") or "").strip()
    categorie = (request.GET.get("categorie") or "").strip()
    if not ouvrage_id or not categorie:
        return JsonResponse({"error": "ouvrage_id et categorie requis"}, status=400)
    return JsonResponse(construire_detail(params, ouvrage_id, categorie))


@login_required
def analyse_couts_communes(request):
    params = ParamsAnalyse.from_request(request)
    analyse = construire_analyse_communes(params)
    return render(
        request,
        "accounting/analyse_couts_communes.html",
        {"analyse": analyse, **_filtres_contexte(params)},
    )


@login_required
def api_analyse_couts_communes(request):
    params = ParamsAnalyse.from_request(request)
    analyse = construire_analyse_communes(params)
    return JsonResponse(analyse)


@login_required
def api_analyse_couts_communes_detail(request):
    params = ParamsAnalyse.from_request(request)
    commune_id = (request.GET.get("commune_id") or "").strip()
    categorie = (request.GET.get("categorie") or "").strip()
    if not commune_id or not categorie:
        return JsonResponse({"error": "commune_id et categorie requis"}, status=400)
    return JsonResponse(construire_detail_commune(params, commune_id, categorie))
