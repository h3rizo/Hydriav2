"""Raccordement des comptes d'avant 2025 aux comptes actuels (compta.hydria.mg)."""
import json

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from apps.accounting.services import raccordement_comptes as service

from .views_historique import _autorise

CLASSES = [("6", "6 - Charges"), ("7", "7 - Produits"), ("2", "2 - Immobilisations"), ("", "Toutes")]
ETATS = [("", "Tous"), ("aucun", "Sans proposition"), ("propose", "Proposés, à valider"),
         ("valide", "Raccordés"), ("ignore", "Ignorés")]


@login_required
def raccordement_comptes_historique(request):
    if not _autorise(request.user):
        return HttpResponseForbidden("Accès réservé à l'administration comptable.")
    classe = request.GET.get("classe", "6")
    if classe not in {c for c, _ in CLASSES}:
        classe = "6"
    statut = request.GET.get("statut", "")
    if statut not in {e for e, _ in ETATS}:
        statut = ""
    recherche = (request.GET.get("q") or "").strip()
    donnees = service.lister_anciens_comptes(classe=classe, recherche=recherche, statut=statut)
    return render(request, "accounting/raccordement_comptes_historique.html", {
        "title": "Raccordement des comptes d'avant 2025",
        "lignes": donnees["lignes"],
        "compteurs": donnees["compteurs"],
        "comptes_actuels": donnees["comptes_actuels"],
        "classes": CLASSES,
        "etats": ETATS,
        "filtres": {"classe": classe, "statut": statut, "q": recherche},
    })


@login_required
@require_POST
def api_raccordement_enregistrer(request):
    """Enregistre un ou plusieurs raccordements : {"items": [{ancien, actuel, ignore, note}]}."""
    try:
        if not _autorise(request.user):
            return JsonResponse({"success": False, "error": "Accès refusé"}, status=403)
        data = json.loads(request.body or "{}")
        items = data.get("items") or []
        if not isinstance(items, list) or not items:
            return JsonResponse({"success": False, "error": "Aucun raccordement envoyé"}, status=400)
        utilisateur = request.user.get_username()
        faits, erreurs = 0, []
        for item in items[:2000]:
            try:
                service.enregistrer(
                    item.get("ancien"), item.get("actuel"), bool(item.get("ignore")),
                    utilisateur, item.get("note") or "",
                )
                faits += 1
            except ValueError as exc:
                erreurs.append(str(exc))
        return JsonResponse({"success": not erreurs, "enregistres": faits, "erreurs": erreurs})
    except Exception as exc:  # toujours du JSON
        return JsonResponse({"success": False, "error": str(exc)}, status=500)
