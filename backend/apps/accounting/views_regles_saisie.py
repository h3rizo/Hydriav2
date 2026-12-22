"""
Phase B - CRUD des regles de saisie guidee par compte + fournisseurs autorises.

Pages :
  GET  /comptabilite/regles-saisie/                      -> liste
  GET  /comptabilite/regles-saisie/<id>/                 -> editeur
APIs :
  GET  .../api/list/                                     -> regles de l'organisation
  GET  .../api/<id>/                                     -> une regle (config complete)
  POST .../api/<id>/update/                              -> maj mode/sens/libelle/actif/config
  POST .../api/<id>/preview/                             -> {valeurs} -> ecriture composee
  GET  .../api/<id>/fournisseurs/                        -> fournisseurs autorises + total
  POST .../api/<id>/fournisseurs/                        -> {ajouter:[ids]} / {retirer:[ids]}
  GET  .../api/fournisseurs-search/?q=                   -> autocompletion fournisseur
"""
import json
import logging
import re
from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_http_methods

from apps.billing.models import Fournisseur
from apps.organization.models import Compte, Organisation
from apps.organization.scoping import get_user_organisation

from .models_regles_saisie import CompteFournisseurAutorise, RegleSaisieCompte
from .regles_saisie.engine import (
    composer_ecriture, regle_fournisseur_dynamique, resoudre_regle,
)
from .regles_saisie.libelles_comptes import (
    appliquer_libelles_compte, suggestions_libelles, verifier_libelle,
)
from .regles_saisie.schema import valider_config
from .regles_saisie.seed_fournisseurs import (
    idxls_depuis_texte, peupler_fournisseurs_pour_compte, progs_organisation,
)

logger = logging.getLogger(__name__)


def _org(request):
    org = get_user_organisation(request.user)
    if org is None and request.user.is_superuser:
        oid = request.GET.get("organisation") or request.POST.get("organisation")
        org = Organisation.objects.filter(id=oid).first() if oid else Organisation.objects.first()
    return org


def _regle_qs(request):
    org = _org(request)
    if org is None:
        return RegleSaisieCompte.objects.none()
    return RegleSaisieCompte.objects.filter(organisation=org)


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #

@login_required
def regles_saisie_list(request):
    org = _org(request)
    return render(request, "accounting/regles_saisie_list.html", {
        "organisation": org,
        "organisations": Organisation.objects.all() if request.user.is_superuser else None,
    })


@login_required
def regle_saisie_edit(request, regle_id):
    regle = get_object_or_404(_regle_qs(request), id=regle_id)
    return render(request, "accounting/regles_saisie_edit.html", {"regle": regle})


# --------------------------------------------------------------------------- #
# APIs
# --------------------------------------------------------------------------- #

@login_required
@require_http_methods(["GET"])
def api_regles_list(request):
    org = _org(request)
    if org is None:
        return JsonResponse({"success": False, "error": "Aucune organisation"}, status=400)

    cfa = {}
    for row in (CompteFournisseurAutorise.objects
                .filter(organisation=org).values("compte_code")):
        cfa[row["compte_code"]] = cfa.get(row["compte_code"], 0) + 1

    regles = list(_regle_qs(request))

    data = []
    for c in (Compte.objects.filter(organisation=org)
              .exclude(compte__isnull=True).exclude(compte="")
              .order_by("compte")):
        r = resoudre_regle(org.id, c.compte, regles=regles, compte=c)
        herite = bool(r and r.est_prefixe)
        dynamique = bool(r and getattr(r, "_regle_dynamique", False))
        data.append({
            "compte": c.compte,
            "nom_compte": c.nom_compte,
            "id": str(r.id) if r and r.id else None,
            "compte_cible": r.compte_cible if r else None,
            "est_prefixe": r.est_prefixe if r else False,
            "herite": herite,
            "dynamique": dynamique,
            "mode": r.mode if r else None,
            "sens": r.sens if r else None,
            "libelle": r.libelle if r else "",
            "actif": r.actif if r else False,
            "nb_champs": len((r.config or {}).get("champs", [])) if r else 0,
            "nb_fournisseurs": cfa.get(r.compte_cible, 0) if r else 0,
        })
    return JsonResponse({"success": True, "organisation": org.nom_organisation, "regles": data})


@login_required
@require_http_methods(["POST"])
def api_regle_creer_pour_compte(request):
    """Cree (ou recupere) la regle exacte du compte donne, pour permettre l'edition
    d'un compte qui n'a pas encore de regle configuree."""
    org = _org(request)
    if org is None:
        return JsonResponse({"success": False, "error": "Aucune organisation"}, status=400)
    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)
    compte_code = (payload.get("compte") or "").strip()
    if not compte_code:
        return JsonResponse({"success": False, "error": "Code compte manquant"}, status=400)
    compte_obj = Compte.objects.filter(organisation=org, compte=compte_code).first()
    if compte_obj is None:
        return JsonResponse({"success": False, "error": "Compte introuvable pour cette organisation"}, status=404)

    defaults = {"mode": "libre", "sens": "out", "config": {}, "actif": True}
    if compte_obj.fournisseur_obligatoire:
        auto = regle_fournisseur_dynamique(compte_obj)
        defaults.update({
            "mode": auto.mode, "sens": auto.sens,
            "config": auto.config, "libelle": auto.libelle,
        })
    r, _created = RegleSaisieCompte.objects.get_or_create(
        organisation=org, compte_cible=compte_code, defaults=defaults,
    )
    return JsonResponse({"success": True, "id": str(r.id)})


@login_required
@require_http_methods(["POST"])
def api_regle_peupler_fournisseurs(request):
    """Pour un compte pas encore configure : cree la regle (mode fournisseur) et
    autorise automatiquement les fournisseurs deja utilises sur ce compte dans
    l'historique BaseDiameX (meme logique que la commande
    seed_compte_fournisseurs_autorises, appliquee ici a un seul compte)."""
    org = _org(request)
    if org is None:
        return JsonResponse({"success": False, "error": "Aucune organisation"}, status=400)
    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)
    compte_code = (payload.get("compte") or "").strip()
    if not compte_code:
        return JsonResponse({"success": False, "error": "Code compte manquant"}, status=400)
    compte_obj = Compte.objects.filter(organisation=org, compte=compte_code).first()
    if compte_obj is None:
        return JsonResponse({"success": False, "error": "Compte introuvable pour cette organisation"}, status=404)

    regle_existante = resoudre_regle(org.id, compte_code)
    if regle_existante is not None and not getattr(regle_existante, "_regle_dynamique", False):
        return JsonResponse({"success": False, "error": "Ce compte a deja une regle configuree"}, status=400)

    min_occ = max(1, int(payload.get("min_occurrences") or 1))
    stats = peupler_fournisseurs_pour_compte(org, compte_code, min_occurrences=min_occ, dry_run=True)
    if not stats["nb_ecritures"]:
        return JsonResponse({
            "success": False,
            "error": "Aucune ecriture DiameX historique pour ce compte.",
        }, status=404)

    config = {}
    libelle = ""
    if compte_obj.fournisseur_obligatoire:
        auto = regle_fournisseur_dynamique(compte_obj)
        config, libelle = auto.config, auto.libelle
    r = RegleSaisieCompte.objects.create(
        organisation=org, compte_cible=compte_code, mode="fournisseur",
        sens=stats["sens_suggere"] or "out", config=config,
        libelle=libelle, actif=True,
    )
    stats = peupler_fournisseurs_pour_compte(org, compte_code, min_occurrences=min_occ)
    return JsonResponse({
        "success": True,
        "id": str(r.id),
        "sens": r.sens,
        "nb_ecritures": stats["nb_ecritures"],
        "crees": stats["crees"],
        "trouves": stats["trouves"],
        "ignores": stats["ignores"],
        "inconnus": [{"libelle": raw, "occurrences": n} for raw, n in stats["inconnus"][:10]],
    })


@login_required
@require_http_methods(["GET"])
def api_regle_detail(request, regle_id):
    r = get_object_or_404(_regle_qs(request), id=regle_id)
    return JsonResponse({
        "success": True,
        "regle": {
            "id": str(r.id),
            "compte_cible": r.compte_cible,
            "est_prefixe": r.est_prefixe,
            "mode": r.mode,
            "sens": r.sens,
            "libelle": r.libelle,
            "actif": r.actif,
            "config": r.config or {},
        },
        "modes": [c[0] for c in RegleSaisieCompte.MODE_CHOICES],
        "sens_choices": [c[0] for c in RegleSaisieCompte.SENS_CHOICES],
    })


@login_required
@require_http_methods(["POST"])
def api_regle_update(request, regle_id):
    r = get_object_or_404(_regle_qs(request), id=regle_id)
    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)

    config = payload.get("config", r.config)
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except json.JSONDecodeError as exc:
            return JsonResponse({"success": False, "error": f"config : JSON invalide ({exc})"}, status=400)

    errs = valider_config(config)
    if errs:
        return JsonResponse({"success": False, "error": "Config invalide", "details": errs}, status=400)

    if payload.get("mode") in dict(RegleSaisieCompte.MODE_CHOICES):
        r.mode = payload["mode"]
    if payload.get("sens") in dict(RegleSaisieCompte.SENS_CHOICES):
        r.sens = payload["sens"]
    if "libelle" in payload:
        r.libelle = (payload["libelle"] or "")[:255]
    if "actif" in payload:
        r.actif = bool(payload["actif"])
    r.config = config
    r.save()
    return JsonResponse({"success": True})


@login_required
@require_http_methods(["POST"])
def api_regle_preview(request, regle_id):
    r = get_object_or_404(_regle_qs(request), id=regle_id)
    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)

    # config editee non encore sauvee : on l'utilise si fournie
    config = payload.get("config")
    if config:
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except json.JSONDecodeError:
                config = None
        if config and not valider_config(config):
            r = RegleSaisieCompte(compte_cible=r.compte_cible, mode=r.mode, sens=r.sens, config=config)

    out = composer_ecriture(r, payload.get("valeurs", {}) or {})
    return JsonResponse({"success": True, "resultat": out.as_dict()})


@login_required
@require_http_methods(["GET", "POST"])
def api_regle_fournisseurs(request, regle_id):
    r = get_object_or_404(_regle_qs(request), id=regle_id)
    org = r.organisation

    if request.method == "POST":
        try:
            payload = json.loads(request.body or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)
        for fid in payload.get("ajouter", []) or []:
            f = Fournisseur.objects.filter(id=fid).first()
            if f:
                CompteFournisseurAutorise.objects.get_or_create(
                    organisation=org, compte_code=r.compte_cible, fournisseur=f)
        if payload.get("retirer"):
            CompteFournisseurAutorise.objects.filter(
                organisation=org, compte_code=r.compte_cible,
                fournisseur_id__in=payload["retirer"]).delete()

    liens = (CompteFournisseurAutorise.objects
             .filter(organisation=org, compte_code=r.compte_cible)
             .select_related("fournisseur"))
    return JsonResponse({
        "success": True,
        "compte": r.compte_cible,
        "fournisseurs": [
            {"id": str(l.fournisseur_id), "idxls": l.fournisseur.idxls,
             "nom": l.fournisseur.nom_fournisseur}
            for l in liens
        ],
        "note": "Liste vide = tous les fournisseurs sont autorises pour ce compte.",
    })


@login_required
@require_http_methods(["GET"])
def api_fournisseurs_search(request):
    q = (request.GET.get("q") or "").strip()
    qs = Fournisseur.objects.filter(actif=True)
    if q:
        qs = qs.filter(nom_fournisseur__icontains=q)
    qs = qs.order_by("nom_fournisseur")[:25]
    return JsonResponse({"success": True, "fournisseurs": [
        {"id": str(f.id), "idxls": f.idxls, "nom": f.nom_fournisseur} for f in qs
    ]})


def _fournisseur_json(fournisseur):
    """Representation utilisee par l'autocompletion apres creation."""
    label = (
        f"{fournisseur.idxls} - {fournisseur.nom_fournisseur}"
        if fournisseur.idxls is not None else fournisseur.nom_fournisseur
    )
    return {
        "id": str(fournisseur.id),
        "idxls": fournisseur.idxls,
        "nom": fournisseur.nom_fournisseur,
        "label": label,
        "numero_nif": fournisseur.numero_nif or "",
        "cin": fournisseur.cin or "",
        "date_cin": fournisseur.date_cin.isoformat() if fournisseur.date_cin else "",
        "adresse": fournisseur.adresse or "",
    }


@login_required
@require_http_methods(["POST"])
def api_fournisseur_create(request):
    """Cree un fournisseur depuis le formulaire de saisie guidee.

    Le nom est preconstrui depuis la recherche. NIF, CIN, date CIN et adresse
    sont optionnels (un fournisseur sans NIF est un ISI), mais sont valides
    par le modele si ils sont fournis. L'IDXLS est attribue automatiquement
    lorsqu'il n'est pas envoye.
    """
    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)

    nom = str(data.get("nom_fournisseur") or data.get("nom") or "").strip()
    if not nom:
        return JsonResponse(
            {"success": False, "error": "Le nom du fournisseur est obligatoire"},
            status=400,
        )

    # Ne pas creer un doublon si le nom a ete ajoute entre-temps.
    existant = Fournisseur.objects.filter(nom_fournisseur__iexact=nom).first()
    if existant:
        return JsonResponse({
            "success": True,
            "created": False,
            "message": "Ce fournisseur existe deja.",
            "fournisseur": _fournisseur_json(existant),
        })

    from .saisie_indemnites import prochain_idxls_disponible

    idxls_raw = str(data.get("idxls") or "").strip()
    if idxls_raw:
        if not idxls_raw.isdigit():
            return JsonResponse(
                {"success": False, "error": "L'IDXLS doit etre numerique"}, status=400,
            )
        idxls = int(idxls_raw)
        if Fournisseur.objects.filter(idxls=idxls).exists():
            return JsonResponse(
                {"success": False, "error": "Cet IDXLS est deja utilise"}, status=409,
            )
    else:
        idxls = prochain_idxls_disponible()

    date_cin_raw = str(data.get("date_cin") or "").strip()
    date_cin = None
    if date_cin_raw:
        try:
            date_cin = datetime.strptime(date_cin_raw, "%Y-%m-%d").date()
        except ValueError:
            return JsonResponse(
                {"success": False, "error": "Date CIN invalide (YYYY-MM-DD)"}, status=400,
            )

    numero_nif = str(data.get("numero_nif") or data.get("nif") or "").strip() or None
    cin = str(data.get("cin") or "").strip() or None
    adresse = str(data.get("adresse") or "").strip() or None
    adresse_obj = None
    if adresse:
        adresse_obj, confirmation = _adresse_ou_confirmation(adresse, bool(data.get("nouvelle_adresse")))
        if confirmation is not None:
            return confirmation
        adresse = adresse_obj.adresse
    if numero_nif and (len(numero_nif) != 10 or not numero_nif.isdigit()):
        return JsonResponse(
            {"success": False, "error": "Le NIF doit contenir exactement 10 chiffres"}, status=400,
        )
    if cin and (len(cin) != 12 or not cin.isdigit()):
        return JsonResponse(
            {"success": False, "error": "La CIN doit contenir exactement 12 chiffres"}, status=400,
        )

    try:
        with transaction.atomic():
            fournisseur = Fournisseur(
                idxls=idxls,
                nom_fournisseur=nom,
                numero_nif=numero_nif,
                nif_ou_isi="NIF" if numero_nif else "ISI",
                cin=cin,
                date_cin=date_cin,
                adresse=adresse,
                adresse_fournisseur=adresse_obj,
                type_fournisseur="autre",
                actif=True,
            )
            fournisseur.full_clean()
            fournisseur.save()
    except ValidationError as exc:
        return JsonResponse(
            {"success": False, "error": "; ".join(exc.messages)}, status=400,
        )
    except Exception as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=500)

    return JsonResponse({
        "success": True,
        "created": True,
        "message": "Fournisseur cree avec succes.",
        "fournisseur": _fournisseur_json(fournisseur),
    })


# --------------------------------------------------------------------------- #
# Phase C - integration au formulaire de saisie guidee
# --------------------------------------------------------------------------- #

def _regle_avec_libelles(r, compte):
    """Regle dont les champs libelle/unite suivent la compta du compte choisi
    (copie en memoire, rien n'est enregistre)."""
    if r is not None:
        r.config = appliquer_libelles_compte(r.config or {}, compte)
    return r


def _regle_public(r):
    return {
        "compte_cible": r.compte_cible,
        "est_prefixe": r.est_prefixe,
        "mode": r.mode,
        "sens": r.sens,
        "libelle": r.libelle,
        "config": r.config or {},
        "dynamique": bool(getattr(r, "_regle_dynamique", False)),
    }


@login_required
@require_http_methods(["GET"])
def api_regle_pour_compte(request):
    """Regle applicable au compte cat selectionne (ou null -> saisie libre)."""
    org = _org(request)
    compte = (request.GET.get("compte") or "").strip()
    if org is None or not compte:
        return JsonResponse({"success": True, "regle": None})
    r = _regle_avec_libelles(resoudre_regle(org.id, compte), compte)
    return JsonResponse({"success": True, "regle": _regle_public(r) if r else None})


@login_required
@require_http_methods(["POST"])
def api_composer_compte(request):
    """{compte, valeurs} -> ecriture composee (description + colonnes + sens)."""
    org = _org(request)
    try:
        payload = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)
    compte = (payload.get("compte") or "").strip()
    r = _regle_avec_libelles(resoudre_regle(org.id, compte), compte) if org else None
    if r is None:
        return JsonResponse({"success": True, "regle": None})
    valeurs = payload.get("valeurs", {}) or {}
    out = composer_ecriture(r, valeurs)
    out.warnings.extend(verifier_libelle(compte, valeurs))
    return JsonResponse({
        "success": True,
        "regle": {"mode": r.mode, "sens": r.sens, "compte_cible": r.compte_cible},
        "resultat": out.as_dict(),
    })


@login_required
@require_http_methods(["GET"])
def api_ac(request):
    """Autocompletion pour les champs du formulaire guide.

    ?kind=fournisseur|ouvrage|employe|vehicule &q= &compte= [&filtre_poste= &filtre=]
    """
    org = _org(request)
    kind = (request.GET.get("kind") or "").strip()
    q = (request.GET.get("q") or "").strip()
    compte = (request.GET.get("compte") or "").strip()
    items = []

    if kind == "fournisseur":
        qs = Fournisseur.objects.filter(actif=True)
        autorises = []
        if org and compte:
            # la liste blanche est stockee sous la cle de la regle (compte_cible),
            # qui peut etre un prefixe -> resoudre d'abord.
            r = resoudre_regle(org.id, compte)
            cle = r.compte_cible if r else compte
            autorises = list(
                CompteFournisseurAutorise.objects
                .filter(organisation=org, compte_code__in={compte, cle})
                .values_list("fournisseur_id", flat=True)
            )
        if q:
            # La liste blanche ne fait que classer : une recherche porte sur tous
            # les fournisseurs actifs (nom ou IDXLS), habituels du compte en tete.
            filtre = Q(nom_fournisseur__icontains=q)
            if q.isdigit():
                filtre |= Q(idxls=int(q))
            qs = qs.filter(filtre).annotate(
                habituel=Case(When(id__in=autorises, then=Value(0)),
                              default=Value(1), output_field=IntegerField())
            ).order_by("habituel", "nom_fournisseur")
        else:
            if autorises:
                qs = qs.filter(id__in=autorises)
            qs = qs.order_by("nom_fournisseur")
        for f in qs[:25]:
            label = f"{f.idxls} - {f.nom_fournisseur}" if f.idxls is not None else f.nom_fournisseur
            items.append({"id": str(f.id), "label": label})

    elif kind == "ouvrage":
        from apps.organization.models import Ouvrage
        qs = Ouvrage.objects.all()
        if org:
            scoped = qs.filter(modalites_gestion__gestionnaire=org).distinct()
            if scoped.exists():
                qs = scoped
        if q:
            qs = qs.filter(nom_ouvrage__icontains=q)
        for o in qs.order_by("nom_ouvrage")[:25]:
            items.append({"id": str(o.id), "label": o.nom_ouvrage})

    elif kind == "employe":
        from apps.employees.models import Employe
        qs = Employe.objects.filter(date_debauchage__actif=True).select_related("poste")
        if org:
            qs = qs.filter(base__organisation_id=org.id)
        fp = (request.GET.get("filtre_poste") or "").strip()
        if fp in {"compte_salaire", "compte_irsa", "compte_cnaps_fmfp_sante"} and compte:
            qs = qs.filter(**{f"poste__{fp}__compte__startswith": compte})
        if q:
            qs = qs.filter(Q(nom__icontains=q) | Q(prenom__icontains=q) | Q(surnom__icontains=q))
        for e in qs.order_by("nom", "prenom")[:25]:
            nom = (e.nom_affichage or "").strip()
            items.append({"id": str(e.id), "label": nom})

    elif kind == "vehicule":
        from apps.inventory.models_vehicles import Vehicule
        qs = Vehicule.objects.filter(actif=True)
        if (request.GET.get("filtre") or "") == "voiture":
            qs = qs.filter(type_vehicule="voiture")
        if q:
            qs = qs.filter(immatriculation__icontains=q)
        for v in qs.order_by("immatriculation")[:25]:
            libra = f"{v.immatriculation} - {v.marque} {v.modele}".strip(" -")
            items.append({"id": str(v.id), "label": libra,
                          "immat": (v.immatriculation or "").strip(),
                          "type": v.type_vehicule or ""})

    return JsonResponse({"success": True, "kind": kind, "items": items})


# --------------------------------------------------------------------------- #
# Libelles proposes par compte + identite fiscale du fournisseur
# --------------------------------------------------------------------------- #

@login_required
@require_http_methods(["GET"])
def api_libelles(request):
    """?compte=&q= -> libelles proposes pour le compte (recommandes puis deja
    utilises dans la compta de l'organisation, les plus frequents d'abord)."""
    from .models import BaseDiameX

    org = _org(request)
    compte = (request.GET.get("compte") or "").strip()
    q = (request.GET.get("q") or "").strip()
    if not compte:
        return JsonResponse({"success": True, "items": []})
    lignes = BaseDiameX.objects.filter(compte_code=compte).filter(
        Q(description__istartswith="NIF") | Q(description__istartswith="ISI")
    )
    progs = progs_organisation(org) if org else []
    if progs:
        lignes = lignes.filter(prog__in=progs)
    descriptions = lignes.order_by("-date_m").values_list("description", flat=True)[:3000]
    return JsonResponse({
        "success": True,
        "compte": compte,
        "items": suggestions_libelles(compte, descriptions, q=q),
    })


_IDENTITE_CHAMPS = {
    # champ: (libelle, nombre de chiffres)
    "numero_nif": ("NIF", 10),
    "numero_stat": ("STAT", 17),
    "cin": ("CIN", 12),
}


def _fournisseur_identite_json(f):
    return {
        "id": str(f.id),
        "idxls": f.idxls,
        "nom": f.nom_fournisseur,
        "nif_ou_isi": f.nif_ou_isi or "",
        "numero_nif": f.numero_nif or "",
        "numero_stat": f.numero_stat or "",
        "cin": f.cin or "",
        "date_cin": f.date_cin.isoformat() if f.date_cin else "",
        "adresse": _adresse_fournisseur(f),
        "prestation": bool(f.prestation),
        "telephone": f.telephone or "",
        "ouvrage_adresse": _ouvrage_de_adresse(f),
        **_fournisseur_usage(f),
    }


def _ouvrage_de_adresse(f):
    """Ouvrage dont le nom est exactement l'adresse du fournisseur (abonnes, agents
    d'un ouvrage) : propose comme ouvrage de destination. None sinon ou si ambigu."""
    from apps.organization.models import Ouvrage

    adresse = " ".join(str(_adresse_fournisseur(f) or "").split())
    if not adresse:
        return None
    trouves = list(
        Ouvrage.objects.filter(nom_ouvrage__iexact=adresse)
        # "Terrain" (Antananarivo, Toamasina...) et "Potentiel" ne sont pas des destinations
        .exclude(type_ouvrage__nom_type_ouvrage__in=OUVRAGES_HORS_DESTINATION)
        .values("id", "nom_ouvrage")[:2])
    if len(trouves) != 1:
        return None
    from apps.geography.models import Commune
    # adresse = nom de commune (Vavatenina, Fenerive Est...) : un commerce de la ville
    # n'achete pas forcement pour l'ouvrage du meme nom -> proposition faible
    commune = Commune.objects.filter(nom_commune__iexact=adresse).exists()
    return {"id": str(trouves[0]["id"]), "nom": trouves[0]["nom_ouvrage"], "faible": commune}


OUVRAGES_HORS_DESTINATION = ("Terrain", "Potentiel")


def _fournisseur_usage(f):
    """Nouveau ou existant : anciennete de la fiche et ecritures DiameX qui l'utilisent."""
    from django.db.models import Count, Max
    from django.utils import timezone

    from .models import BaseDiameX, DiameXTemporaire

    ecritures = {"n": 0, "derniere": None}
    if f.idxls is not None:
        ecritures = BaseDiameX.objects.filter(fournisseur=str(f.idxls)).aggregate(
            n=Count("id"), derniere=Max("date_m"))
    temporaires = DiameXTemporaire.objects.filter(fournisseur=f).count()
    cree_le = timezone.localtime(f.created_at).date() if f.created_at else None
    aujourd_hui = timezone.localdate()
    return {
        "cree_le": cree_le.isoformat() if cree_le else "",
        "ecritures": ecritures["n"] or 0,
        "derniere_ecriture": ecritures["derniere"].isoformat() if ecritures["derniere"] else "",
        "temporaires": temporaires,
        # cree aujourd'hui, ou jamais utilise en compta ni en attente d'export
        "nouveau": bool((cree_le and cree_le == aujourd_hui)
                        or (not ecritures["n"] and not temporaires)),
    }


def _normaliser_telephone(brut):
    """'034 12 345 67' / '+261 34 12 345 67' -> '0341234567' ; None si invalide, '' si vide."""
    texte = re.sub(r"[\s.\-/()]", "", str(brut or ""))
    if not texte:
        return ""
    if texte.startswith("+261"):
        texte = "0" + texte[4:]
    elif texte.startswith("261") and len(texte) == 12:
        texte = "0" + texte[3:]
    if not texte.isdigit() or not 9 <= len(texte) <= 13:
        return None
    return texte


def _point_eau_saisie(user, point_eau_id):
    """Point d'eau du panneau indemnites (perimetre de l'utilisateur), ou None."""
    if not str(point_eau_id or "").strip():
        return None
    from apps.billing.models import PointEau

    from .views_saisie_workflow import _get_scoped_points_eau_queryset

    ids = _get_scoped_points_eau_queryset(user).filter(id=point_eau_id).values("id")
    return PointEau.objects.filter(id__in=ids).only("id", "idxls", "nomabonne", "numeroteleph").first()


def _point_eau_json(p):
    return {"id": str(p.id), "idxls": p.idxls or "", "nom": p.nomabonne or "",
            "telephone": p.numeroteleph or ""}


def _resoudre_adresse(texte):
    """(AdresseFournisseur existante ou None, adresse normalisee)."""
    from apps.billing.models import AdresseFournisseur

    normalisee = " ".join(str(texte or "").split()).strip()
    if not normalisee:
        return None, ""
    obj = AdresseFournisseur.objects.filter(adresse__iexact=normalisee).first()
    if obj is None:
        # meme adresse sans les accents ("Fenerive Est" = "Fénérive Est")
        cle = _cle_adresse(normalisee)
        obj = next((a for a in AdresseFournisseur.objects.only("id", "adresse")
                    if _cle_adresse(a.adresse) == cle), None)
    return obj, normalisee


def _cle_adresse(texte):
    import unicodedata
    s = unicodedata.normalize("NFD", str(texte or "")).encode("ascii", "ignore").decode()
    return " ".join(s.replace("-", " ").replace("/", " ").split()).casefold()


def _adresse_ou_confirmation(texte, confirmee):
    """-> (AdresseFournisseur, None) ou (None, JsonResponse 409 a confirmer).

    Une adresse absente de la table des adresses fournisseurs n'est creee
    qu'apres confirmation, pour eviter les doublons par faute de frappe.
    """
    from apps.billing.models import AdresseFournisseur

    obj, normalisee = _resoudre_adresse(texte)
    if obj is not None:
        return obj, None
    if not confirmee:
        return None, JsonResponse({
            "success": False,
            "confirmation_adresse": True,
            "error": f"Adresse « {normalisee} » absente de la liste des adresses fournisseurs. "
                     "La creer quand meme ?",
        }, status=409)
    obj, _ = AdresseFournisseur.objects.get_or_create(adresse=normalisee)
    return obj, None


@login_required
@require_http_methods(["GET"])
def api_fournisseur_adresses(request):
    """?q= -> adresses fournisseurs existantes (les plus utilisees d'abord)."""
    from django.db.models import Count

    from apps.billing.models import AdresseFournisseur

    q = " ".join((request.GET.get("q") or "").split())
    rows = (AdresseFournisseur.objects.filter(actif=True)
            .annotate(n=Count("fournisseurs")).order_by("-n", "adresse"))
    if q:
        cle = _cle_adresse(q)   # recherche sans accents (~400 adresses)
        rows = [a for a in rows if cle in _cle_adresse(a.adresse)]
    return JsonResponse({"success": True, "items": [{"adresse": a.adresse, "n": a.n} for a in list(rows)[:20]]})


def _adresse_fournisseur(f):
    texte = (f.adresse or "").strip()
    if texte:
        return texte
    if f.adresse_fournisseur_id:
        return (getattr(f.adresse_fournisseur, "adresse", "") or "").strip()
    return ""


def _trouver_fournisseur(ref_id="", ref=""):
    if ref_id:
        try:
            return Fournisseur.objects.filter(pk=ref_id).first()
        except (ValueError, ValidationError):
            return None
    ref = (ref or "").strip()
    if not ref:
        return None
    idxls = idxls_depuis_texte(ref)
    if idxls is not None:
        return Fournisseur.objects.filter(idxls=idxls).first()
    return Fournisseur.objects.filter(nom_fournisseur__iexact=ref).first()


@login_required
@require_http_methods(["GET", "POST"])
def api_fournisseur_identite(request):
    """NIF / STAT / CIN d'un fournisseur, et mise a jour depuis la saisie.

    GET  ?id=<uuid> ou ?ref=<IDXLS | "IDXLS - Nom" | nom>
    POST {id, numero_nif?, numero_stat?, cin?, date_cin?, adresse?, remplacer?}
         Une valeur vide n'efface rien. Remplacer un numero deja renseigne
         demande remplacer=true (reponse 409 sinon). Un NIF renseigne fait
         passer le fournisseur en NIF (prefixe NIF de la description).
    """
    if request.method == "GET":
        f = _trouver_fournisseur(request.GET.get("id", ""), request.GET.get("ref", ""))
        if f is None:
            return JsonResponse({"success": False, "error": "Fournisseur introuvable"}, status=404)
        reponse = {"success": True, "fournisseur": _fournisseur_identite_json(f)}
        point = _point_eau_saisie(request.user, request.GET.get("point_eau_id"))
        if point is not None:
            reponse["point_eau"] = _point_eau_json(point)
        return JsonResponse(reponse)

    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"success": False, "error": "JSON invalide"}, status=400)
    f = _trouver_fournisseur(str(data.get("id") or ""), str(data.get("ref") or ""))
    if f is None:
        return JsonResponse({"success": False, "error": "Fournisseur introuvable"}, status=404)

    nouveaux = {}
    for champ, (libelle, nb) in _IDENTITE_CHAMPS.items():
        brut = str(data.get(champ) or "")
        valeur = re.sub(r"[\s.\-]", "", brut)
        if not valeur:
            continue
        if not valeur.isdigit() or len(valeur) != nb:
            return JsonResponse(
                {"success": False, "error": f"Le {libelle} doit contenir exactement {nb} chiffres"},
                status=400,
            )
        nouveaux[champ] = valeur

    date_cin_brute = str(data.get("date_cin") or "").strip()
    if date_cin_brute:
        try:
            nouveaux["date_cin"] = datetime.strptime(date_cin_brute, "%Y-%m-%d").date()
        except ValueError:
            return JsonResponse({"success": False, "error": "Date CIN invalide (AAAA-MM-JJ)"}, status=400)
    adresse_obj = None
    if str(data.get("adresse") or "").strip():
        adresse_obj, confirmation = _adresse_ou_confirmation(
            data.get("adresse"), bool(data.get("nouvelle_adresse")))
        if confirmation is not None:
            return confirmation
        nouveaux["adresse"] = adresse_obj.adresse

    # telephone (facture) : fiche fournisseur et, en 621102, point d'eau de l'abonne
    point = None
    telephone = None
    if "telephone" in data:
        telephone = _normaliser_telephone(data.get("telephone"))
        if telephone is None:
            return JsonResponse(
                {"success": False, "error": "Numéro de téléphone invalide (ex. 034 12 345 67)"}, status=400)
        if telephone:
            nouveaux["telephone"] = telephone
            point = _point_eau_saisie(request.user, data.get("point_eau_id"))
            if str(data.get("point_eau_id") or "").strip() and point is None:
                return JsonResponse({"success": False, "error": "Point d'eau introuvable"}, status=404)

    if not nouveaux:
        return JsonResponse({"success": False, "error": "Rien a enregistrer"}, status=400)

    libelles = {**{c: l for c, (l, _) in _IDENTITE_CHAMPS.items()},
                "date_cin": "date CIN", "adresse": "adresse", "telephone": "téléphone"}
    actuels = {c: getattr(f, c) for c in nouveaux}
    actuels["adresse"] = _adresse_fournisseur(f) if "adresse" in nouveaux else None
    if "telephone" in nouveaux:
        actuels["telephone"] = _normaliser_telephone(f.telephone) or f.telephone
    remplaces = [
        libelles[c] for c, v in nouveaux.items()
        if actuels[c] not in (None, "") and str(actuels[c]).strip() != str(v)
    ]
    if (point is not None and point.numeroteleph and _normaliser_telephone(point.numeroteleph) != telephone
            and "téléphone" not in remplaces):
        remplaces.append(f"téléphone du point d'eau {point.idxls}")
    if remplaces and not data.get("remplacer"):
        return JsonResponse({
            "success": False,
            "confirmation_requise": True,
            "error": "Numero deja renseigne dans la fiche : " + ", ".join(remplaces)
                     + ". Confirmer le remplacement.",
        }, status=409)

    # CIN deja porte par une autre fiche : meme personne, fiche en double. On ne
    # l'enregistre pas sans le dire : l'utilisateur bascule sur la fiche existante
    # (ou confirme qu'il s'agit d'une autre personne, erreur de saisie de l'autre fiche).
    if "cin" in nouveaux and not data.get("ignorer_doublon"):
        autre = (Fournisseur.objects.filter(cin=nouveaux["cin"]).exclude(pk=f.pk)
                 .order_by("idxls").first())
        if autre is not None:
            libelle_autre = f"{autre.idxls} - {autre.nom_fournisseur}" if autre.idxls is not None else autre.nom_fournisseur
            return JsonResponse({
                "success": False,
                "doublon": {"champ": "cin", "id": str(autre.id), "idxls": autre.idxls,
                            "nom": autre.nom_fournisseur, "label": libelle_autre},
                "error": (f"Ce CIN est déjà celui du fournisseur {libelle_autre}. "
                          "Choisissez ce fournisseur à la place de « " + f.nom_fournisseur + " »."),
            }, status=409)

    avertissements = []
    for champ, valeur in nouveaux.items():
        if champ not in _IDENTITE_CHAMPS:
            continue
        autres = (Fournisseur.objects.filter(**{champ: valeur}).exclude(pk=f.pk)
                  .values_list("idxls", "nom_fournisseur")[:3])
        for idxls, nom in autres:
            avertissements.append(
                f"{_IDENTITE_CHAMPS[champ][0]} deja porte par {idxls if idxls is not None else ''} {nom}".replace("  ", " ")
            )

    champs_maj = list(nouveaux)
    for champ, valeur in nouveaux.items():
        setattr(f, champ, valeur)
    if adresse_obj is not None and f.adresse_fournisseur_id != adresse_obj.pk:
        f.adresse_fournisseur = adresse_obj
        champs_maj.append("adresse_fournisseur")
    if "numero_nif" in nouveaux and f.nif_ou_isi != "NIF":
        f.nif_ou_isi = "NIF"
        champs_maj.append("nif_ou_isi")
    f.save(update_fields=champs_maj + ["updated_at"])
    if point is not None and point.numeroteleph != telephone:
        point.numeroteleph = telephone
        point.save(update_fields=["numeroteleph"])
        logger.info("[INFO] Point d'eau %s : telephone mis a jour depuis la saisie par %s",
                    point.idxls, request.user.username)
    logger.info("[INFO] Fournisseur %s (%s) : %s mis a jour depuis la saisie par %s",
                f.idxls, f.pk, ", ".join(sorted(nouveaux)), request.user.username)

    return JsonResponse({
        "success": True,
        "message": "Fiche fournisseur mise a jour.",
        "avertissements": avertissements,
        "fournisseur": _fournisseur_identite_json(f),
        **({"point_eau": _point_eau_json(point)} if point is not None else {}),
    })


@login_required
@require_http_methods(["GET"])
def api_fin_suggestion(request):
    """?compte=&journal_id=&base_id= -> valeur Fin la plus probable d'apres la compta."""
    from apps.organization.models import Base, Journal

    from .fin_suggestion import proposer_fin
    from .views_saisie_workflow import VALEURS_FIN

    org = _org(request)
    compte = (request.GET.get("compte") or "").strip()
    journal_code, prog = "", ""
    journal_id = (request.GET.get("journal_id") or "").strip()
    base_id = (request.GET.get("base_id") or "").strip()
    try:
        if journal_id:
            j = Journal.objects.select_related("base").filter(pk=journal_id).first()
            if j is not None:
                journal_code = (j.code or "").strip()
                prog = (getattr(j.base, "prog_diamex", "") or "").strip()
        if base_id and not prog:
            b = Base.objects.filter(pk=base_id).first()
            prog = (getattr(b, "prog_diamex", "") or "").strip() if b else ""
    except (ValueError, ValidationError):
        pass
    progs = progs_organisation(org) if org else []
    suggestion = proposer_fin(compte, journal_code=journal_code, prog=prog, progs=progs or None,
                              valeurs_permises=VALEURS_FIN)
    return JsonResponse({"success": True, "suggestion": suggestion})
