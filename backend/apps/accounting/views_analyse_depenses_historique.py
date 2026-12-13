"""Analyse des dépenses sur toute l'existence (analyses.hydria.mg)."""
import json

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounting.models_historique import RegroupementAnalyse
from apps.accounting.services import analyse_depenses_historique as service
from apps.accounting.services.raccordement_comptes import comptes_actuels

from .views_historique import _autorise


def _base_template(request):
    return "analyses/base.html" if getattr(request, "is_analyses_subdomain", False) else "accounting/base.html"


@login_required
def analyse_depenses_historique(request):
    if not _autorise(request.user):
        return render(request, "accounting/analyse_depenses_historique.html", {
            "base_template": _base_template(request), "acces_refuse": True,
        }, status=403)
    params = service.ParamsAnalyse.from_request(request)
    if not params.selection and not request.GET:
        premier = RegroupementAnalyse.objects.order_by("nom").first()
        if premier:
            request.GET = request.GET.copy()
            request.GET["regroupement"] = str(premier.pk)
            params = service.ParamsAnalyse.from_request(request)
    return render(request, "accounting/analyse_depenses_historique.html", {
        "base_template": _base_template(request),
        "title": "Dépenses sur toute l'existence",
        "params": params,
        "donnees": service.construire_donnees(params),
        "regroupements": service.regroupements(),
        "comptes_actuels": comptes_actuels(),
        "annees": list(range(2019, timezone.localdate().year + 1)),
    })


@login_required
@require_POST
def api_regroupement_enregistrer(request):
    try:
        if not _autorise(request.user):
            return JsonResponse({"success": False, "error": "Accès refusé"}, status=403)
        regroupement = service.enregistrer_regroupement(json.loads(request.body or "{}"), request.user.get_username())
        return JsonResponse({"success": True, "id": regroupement.pk})
    except ValueError as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=500)


@login_required
@require_POST
def api_regroupement_supprimer(request):
    try:
        if not _autorise(request.user):
            return JsonResponse({"success": False, "error": "Accès refusé"}, status=403)
        rid = (json.loads(request.body or "{}") or {}).get("id")
        supprimes, _ = RegroupementAnalyse.objects.filter(pk=rid).delete()
        return JsonResponse({"success": bool(supprimes)})
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=500)
