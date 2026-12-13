"""
Tableau kanban des comptes d'une organisation par niveau de dépenses.

Chaque colonne = un niveau (Compte.niveau_depense, vide = « Non classé »).
Chaque carte = un compte, avec le montant et le nombre de lignes DiameX de la
période (année + mois de début / fin) et du volet choisis. Glisser une carte
dans une autre colonne enregistre son nouveau niveau.

- Lignes d'une organisation : liées à un de ses comptes (FK), ou, faute de
  lien, de même code compte et dont le fichier source porte le nom de
  l'organisation (comme l'analyse dépenses / recettes pour Soakoja).
- Montant : classe 7 = entrée - sortie, autres classes = sortie - entrée.
- Volet d'une ligne : colonne Activ, sinon déduit de la colonne Prog (nom de
  base), même règle que l'analyse dépenses / recettes.
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max, Min, Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.accounting.models import BaseDiameX
from apps.accounting.services.analyse_couts_ouvrages import _normaliser_texte
from apps.accounting.services.analyse_depenses_recettes import (
    MOIS_FR,
    SANS_VOLET,
    _cles_prog,
    volet_de_ligne,
)

from .models import Base, Compte, Organisation
from .scoping import get_user_accessible_gestionnaire_ids, get_user_organisation

logger = logging.getLogger(__name__)

D0 = Decimal("0")
NON_CLASSE = ""
COLONNES = [(NON_CLASSE, "Non classé")] + [
    (str(valeur), libelle) for valeur, libelle in Compte.NIVEAU_DEPENSE_CHOICES
]
NB_LIGNES_DETAIL = 50


# --------------------------------------------------------------------------- #
# Droits et paramètres                                                        #
# --------------------------------------------------------------------------- #
def _est_directeur(user):
    from .views import user_is_director
    return user_is_director(user)


def _peut_acceder(user):
    return bool(user.is_superuser or hasattr(user, "employe"))


def organisations_autorisees(user):
    """Superuser / directeur : toutes ; sinon la sienne + gestionnaires affectés."""
    qs = Organisation.objects.order_by("nom_organisation")
    if user.is_superuser or _est_directeur(user):
        return qs
    ids = set()
    own = get_user_organisation(user)
    if own:
        ids.add(str(own.id))
    ids.update(str(i) for i in (get_user_accessible_gestionnaire_ids(user) or []))
    return qs.filter(id__in=ids)


def _int(valeur, defaut):
    try:
        return int(valeur)
    except (TypeError, ValueError):
        return defaut


def lire_params(get, user):
    """Paramètres de filtre (dict) ; organisation None si hors périmètre."""
    aujourd_hui = timezone.localdate()
    annee = _int(get.get("annee"), aujourd_hui.year)
    fin_defaut = aujourd_hui.month if annee == aujourd_hui.year else 12
    debut = min(max(_int(get.get("mois_debut"), 1), 1), 12)
    fin = min(max(_int(get.get("mois_fin"), fin_defaut), 1), 12)
    if debut > fin:
        debut, fin = fin, debut
    autorisees = organisations_autorisees(user)
    organisation = None
    demande = (get.get("organisation") or "").strip()
    if demande:
        organisation = autorisees.filter(id=demande).first() if _uuid_valide(demande) else None
    else:
        own = get_user_organisation(user)
        organisation = autorisees.filter(id=own.id).first() if own else None
        if organisation is None:
            organisation = autorisees.first()
    return {
        "organisation": organisation,
        "annee": annee,
        "mois_debut": debut,
        "mois_fin": fin,
        "volet": (get.get("volet") or "").strip().upper(),
        "depenses_seules": (get.get("comptes") or "depenses") != "tous",
    }


def _uuid_valide(valeur):
    import uuid
    try:
        uuid.UUID(str(valeur))
        return True
    except (TypeError, ValueError):
        return False


def _bornes(params):
    from datetime import date, timedelta
    debut = date(params["annee"], params["mois_debut"], 1)
    if params["mois_fin"] == 12:
        fin = date(params["annee"], 12, 31)
    else:
        fin = date(params["annee"], params["mois_fin"] + 1, 1) - timedelta(days=1)
    return debut, fin


def _bases_organisation(organisation):
    return list(
        Base.objects.filter(organisation=organisation)
        .exclude(volet__isnull=True).exclude(volet="")
        .order_by("nom_base")
        .values("nom_base", "volet")
    )


def _marqueur_fichier(organisation):
    mots = _normaliser_texte(organisation.nom_organisation).split()
    return mots[0] if mots and len(mots[0]) >= 3 else ""


def est_depense(code):
    return (code or "").strip()[:1] in ("6", "2")


def _signe_montant(code, entree, sortie):
    if (code or "").strip()[:1] == "7":
        return entree - sortie
    return sortie - entree


def lignes_organisation(organisation, params, codes):
    """Queryset BaseDiameX de l'organisation sur la période (sans filtre volet)."""
    debut, fin = _bornes(params)
    filtre = Q(compte__organisation=organisation)
    marqueur = _marqueur_fichier(organisation)
    if marqueur and codes:
        filtre |= Q(compte__isnull=True, compte_code__in=list(codes),
                    fichier_source__icontains=marqueur)
    return BaseDiameX.objects.filter(filtre, date_m__gte=debut, date_m__lte=fin)


# --------------------------------------------------------------------------- #
# Agrégats                                                                    #
# --------------------------------------------------------------------------- #
def construire_kanban(params):
    organisation = params["organisation"]
    comptes = list(
        Compte.objects.filter(organisation=organisation)
        .values("id", "compte", "nom_compte", "niveau_depense", "detail")
        .order_by("compte", "nom_compte")
    )
    id_par_code = {}
    for c in comptes:
        code = (c["compte"] or "").strip()
        if code:
            id_par_code.setdefault(code, c["id"])

    cles_prog = _cles_prog(_bases_organisation(organisation))
    stats = {}  # compte_id -> [montant, nb]
    lignes = (
        lignes_organisation(organisation, params, id_par_code.keys())
        .values("compte_id", "compte_code", "activ", "prog")
        .annotate(entree=Sum("montant_in"), sortie=Sum("montant_out"), nb=Count("id"))
    )
    for row in lignes:
        if params["volet"] and volet_de_ligne(row["activ"], row["prog"], cles_prog) != params["volet"]:
            continue
        compte_id = row["compte_id"] or id_par_code.get((row["compte_code"] or "").strip())
        if not compte_id:
            continue
        entree = Decimal(str(row["entree"] or 0))
        sortie = Decimal(str(row["sortie"] or 0))
        cumul = stats.setdefault(compte_id, [D0, 0])
        cumul[0] += _signe_montant(row["compte_code"], entree, sortie)
        cumul[1] += row["nb"]

    colonnes = {cle: {"cle": cle, "libelle": libelle, "comptes": [], "montant": D0, "nb_lignes": 0}
                for cle, libelle in COLONNES}
    for c in comptes:
        code = (c["compte"] or "").strip()
        if params["depenses_seules"] and not est_depense(code):
            continue
        montant, nb = stats.get(c["id"], (D0, 0))
        cle = NON_CLASSE if c["niveau_depense"] is None else str(c["niveau_depense"])
        colonne = colonnes.get(cle) or colonnes[NON_CLASSE]
        colonne["montant"] += montant
        colonne["nb_lignes"] += nb
        colonne["comptes"].append({
            "id": str(c["id"]),
            "code": code,
            "nom": c["nom_compte"],
            "detail": c["detail"] or "",
            "classe": code[:1],
            "montant": float(round(montant)),
            "nb_lignes": nb,
        })

    total_montant = sum((col["montant"] for col in colonnes.values()), D0)
    total_lignes = sum(col["nb_lignes"] for col in colonnes.values())
    resultat = []
    for cle, _libelle in COLONNES:
        col = colonnes[cle]
        col["comptes"].sort(key=lambda x: (-abs(x["montant"]), -x["nb_lignes"], x["code"]))
        col["montant"] = float(round(col["montant"]))
        col["nb_comptes"] = len(col["comptes"])
        resultat.append(col)
    return {
        "colonnes": resultat,
        "total_montant": float(round(total_montant)),
        "total_lignes": total_lignes,
        "nb_comptes": sum(c["nb_comptes"] for c in resultat),
    }


def construire_detail(compte, params):
    organisation = compte.organisation
    code = (compte.compte or "").strip()
    id_par_code = {code: compte.id} if code else {}
    qs = lignes_organisation(organisation, dict(params, organisation=organisation), id_par_code.keys())
    qs = qs.filter(Q(compte=compte) | Q(compte__isnull=True, compte_code=code) if code else Q(compte=compte))
    cles_prog = _cles_prog(_bases_organisation(organisation))
    libelles_volets = {b["volet"].strip().upper(): b["nom_base"] for b in _bases_organisation(organisation)}
    libelles_volets[SANS_VOLET] = "Sans volet"

    par_mois = {m: [D0, 0] for m in range(params["mois_debut"], params["mois_fin"] + 1)}
    par_volet = {}
    for row in qs.values("date_m__month", "activ", "prog").annotate(
        entree=Sum("montant_in"), sortie=Sum("montant_out"), nb=Count("id"),
    ):
        volet = volet_de_ligne(row["activ"], row["prog"], cles_prog)
        if params["volet"] and volet != params["volet"]:
            continue
        montant = _signe_montant(code, Decimal(str(row["entree"] or 0)), Decimal(str(row["sortie"] or 0)))
        mois = par_mois.setdefault(row["date_m__month"], [D0, 0])
        mois[0] += montant
        mois[1] += row["nb"]
        cumul = par_volet.setdefault(volet, [D0, 0])
        cumul[0] += montant
        cumul[1] += row["nb"]

    dernieres = []
    for row in qs.order_by("-date_m", "-id").values(
        "id", "date_m", "description", "montant_in", "montant_out", "activ", "prog", "rec",
    ).iterator(chunk_size=500):
        volet = volet_de_ligne(row["activ"], row["prog"], cles_prog)
        if params["volet"] and volet != params["volet"]:
            continue
        dernieres.append({
            "date": row["date_m"].strftime("%d/%m/%Y") if row["date_m"] else "",
            "description": row["description"] or "",
            "entree": float(row["montant_in"] or 0),
            "sortie": float(row["montant_out"] or 0),
            "volet": libelles_volets.get(volet, volet),
            "rec": row["rec"],
        })
        if len(dernieres) >= NB_LIGNES_DETAIL:
            break

    total = sum((m[0] for m in par_mois.values()), D0)
    return {
        "compte": {
            "id": str(compte.id),
            "code": code,
            "nom": compte.nom_compte,
            "detail": compte.detail or "",
            "organisation": organisation.nom_organisation,
            "niveau": "" if compte.niveau_depense is None else str(compte.niveau_depense),
            "niveau_libelle": compte.get_niveau_depense_display() if compte.niveau_depense is not None else "Non classé",
            "financement": compte.financement or "",
            "charte": compte.get_charte_verification_display() if compte.charte_verification else "",
            "nature_declaration": str(compte.nature_declaration) if compte.nature_declaration_id else "",
            "proprietes": [
                libelle for champ, libelle in (
                    ("achat", "Compte d'achat"),
                    ("fournisseur_obligatoire", "Fournisseur obligatoire"),
                    ("employe_obligatoire", "Compte employé"),
                    ("compte_vehicule", "Compte véhicule"),
                    ("compte_ouvrage_analyse", "Réparti sur un ouvrage (analyse des coûts)"),
                    ("necessite_ouvrage", "Nécessite ouvrage"),
                    ("a_recouper_hydria_diamex", "À recouper Hydria / DiameX"),
                ) if getattr(compte, champ, False)
            ],
        },
        "total_montant": float(round(total)),
        "total_lignes": sum(m[1] for m in par_mois.values()),
        "par_mois": [
            {"mois": MOIS_FR[m - 1].capitalize(), "montant": float(round(v[0])), "nb_lignes": v[1]}
            for m, v in sorted(par_mois.items())
        ],
        "par_volet": sorted(
            [{"volet": libelles_volets.get(k, k), "montant": float(round(v[0])), "nb_lignes": v[1]}
             for k, v in par_volet.items()],
            key=lambda x: -abs(x["montant"]),
        ),
        "dernieres_lignes": dernieres,
        "nb_lignes_affichees": len(dernieres),
    }


# --------------------------------------------------------------------------- #
# Vues                                                                        #
# --------------------------------------------------------------------------- #
@login_required
def comptes_kanban(request):
    if not _peut_acceder(request.user):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden("Accès réservé aux employés.")
    params = lire_params(request.GET, request.user)
    organisations = list(organisations_autorisees(request.user))
    volets = {
        str(o.id): [{"code": b["volet"].strip().upper(), "nom": b["nom_base"]} for b in _bases_organisation(o)]
        for o in organisations
    }
    bornes = BaseDiameX.objects.aggregate(mini=Min("date_m"), maxi=Max("date_m"))
    annee_courante = timezone.localdate().year
    premiere = bornes["mini"].year if bornes["mini"] else annee_courante
    derniere = max(bornes["maxi"].year if bornes["maxi"] else annee_courante, annee_courante)
    return render(request, "organization/comptes_kanban.html", {
        "title": "Comptes par niveau de dépenses",
        "organisations": organisations,
        "organisation_id": str(params["organisation"].id) if params["organisation"] else "",
        "annee": params["annee"],
        "annees": list(range(derniere, premiere - 1, -1)),
        "mois_debut": params["mois_debut"],
        "mois_fin": params["mois_fin"],
        "mois": [(i + 1, nom.capitalize()) for i, nom in enumerate(MOIS_FR)],
        "volet": params["volet"],
        "comptes_filtre": "depenses" if params["depenses_seules"] else "tous",
        "volets_json": json.dumps(volets),
        "colonnes_json": json.dumps([{"cle": c, "libelle": l} for c, l in COLONNES]),
    })


@login_required
@require_GET
def api_comptes_kanban(request):
    try:
        if not _peut_acceder(request.user):
            return JsonResponse({"success": False, "message": "Accès réservé aux employés."}, status=403)
        params = lire_params(request.GET, request.user)
        if params["organisation"] is None:
            return JsonResponse({"success": False, "message": "Organisation introuvable ou non autorisée."}, status=404)
        data = construire_kanban(params)
        data.update(success=True, organisation=params["organisation"].nom_organisation)
        return JsonResponse(data)
    except Exception as exc:  # toujours du JSON
        logger.exception("[ERROR] api_comptes_kanban")
        return JsonResponse({"success": False, "message": str(exc)}, status=500)


@login_required
@require_GET
def api_compte_kanban_detail(request, compte_id):
    try:
        if not _peut_acceder(request.user):
            return JsonResponse({"success": False, "message": "Accès réservé aux employés."}, status=403)
        compte = Compte.objects.select_related("organisation", "nature_declaration").filter(
            id=compte_id, organisation__in=organisations_autorisees(request.user),
        ).first()
        if compte is None:
            return JsonResponse({"success": False, "message": "Compte introuvable ou non autorisé."}, status=404)
        params = lire_params(request.GET, request.user)
        data = construire_detail(compte, params)
        data["success"] = True
        return JsonResponse(data)
    except Exception as exc:
        logger.exception("[ERROR] api_compte_kanban_detail")
        return JsonResponse({"success": False, "message": str(exc)}, status=500)


@login_required
@require_POST
def api_compte_kanban_niveau(request, compte_id):
    try:
        if not _peut_acceder(request.user):
            return JsonResponse({"success": False, "message": "Accès réservé aux employés."}, status=403)
        compte = Compte.objects.filter(
            id=compte_id, organisation__in=organisations_autorisees(request.user),
        ).first()
        if compte is None:
            return JsonResponse({"success": False, "message": "Compte introuvable ou non autorisé."}, status=404)
        brut = request.POST.get("niveau")
        if brut is None and request.content_type == "application/json":
            brut = (json.loads(request.body or b"{}") or {}).get("niveau")
        brut = "" if brut is None else str(brut).strip()
        valides = {str(v) for v, _ in Compte.NIVEAU_DEPENSE_CHOICES}
        if brut and brut not in valides:
            return JsonResponse({"success": False, "message": "Niveau de dépenses invalide."}, status=400)
        ancien = compte.niveau_depense
        compte.niveau_depense = int(brut) if brut else None
        compte.save(update_fields=["niveau_depense"])
        logger.info("[INFO] Niveau de depenses du compte %s : %s -> %s (%s)",
                    compte.compte, ancien, compte.niveau_depense, request.user.username)
        return JsonResponse({
            "success": True,
            "niveau": brut,
            "niveau_libelle": compte.get_niveau_depense_display() if compte.niveau_depense is not None else "Non classé",
        })
    except Exception as exc:
        logger.exception("[ERROR] api_compte_kanban_niveau")
        return JsonResponse({"success": False, "message": str(exc)}, status=500)


@login_required
@require_GET
def export_comptes_kanban_excel(request):
    """Export Excel des comptes avec leur niveau de dépenses (mêmes filtres que la page)."""
    from datetime import datetime
    from django.http import HttpResponse
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    try:
        if not _peut_acceder(request.user):
            return JsonResponse({"success": False, "message": "Accès réservé aux employés."}, status=403)
        params = lire_params(request.GET, request.user)
        organisation = params["organisation"]
        if organisation is None:
            return JsonResponse({"success": False, "message": "Organisation introuvable ou non autorisée."}, status=404)
        data = construire_kanban(params)
    except Exception as exc:  # toujours du JSON
        logger.exception("[ERROR] export_comptes_kanban_excel")
        return JsonResponse({"success": False, "message": str(exc)}, status=500)

    wb = Workbook()
    ws = wb.active
    ws.title = "Comptes"
    header = ["Compte", "Nom du compte", "Détail", "Classe", "Niveau", "Niveau de dépense",
              "Montant (Ar)", "Nombre de lignes"]
    ws.append(header)
    for col in range(1, len(header) + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    lignes = []
    for colonne in data["colonnes"]:
        for c in colonne["comptes"]:
            lignes.append((
                c["code"], c["nom"], c["detail"] or None, c["classe"] or None,
                int(colonne["cle"]) if colonne["cle"] != NON_CLASSE else None,
                colonne["libelle"], c["montant"], c["nb_lignes"],
            ))
    lignes.sort(key=lambda r: (r[0], r[1] or ""))
    for ligne in lignes:
        ws.append(list(ligne))
    for row_idx in range(2, ws.max_row + 1):
        ws.cell(row=row_idx, column=7).number_format = "#,##0"
        ws.cell(row=row_idx, column=8).number_format = "#,##0"
    for idx, largeur in enumerate([12, 40, 30, 8, 8, 36, 16, 12], start=1):
        ws.column_dimensions[get_column_letter(idx)].width = largeur
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "C2"
    if ws.max_row >= 2:
        table = Table(displayName="Comptes", ref=f"A1:{get_column_letter(len(header))}{ws.max_row}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        ws.add_table(table)

    debut, fin = _bornes(params)
    wp = wb.create_sheet("Parametres")
    for cle, valeur in [
        ("Export du", datetime.now().strftime("%d/%m/%Y %H:%M")),
        ("Organisation", organisation.nom_organisation),
        ("Période", f"{debut:%d/%m/%Y} au {fin:%d/%m/%Y}"),
        ("Volet", params["volet"] or "Tous les volets"),
        ("Comptes", "Dépenses (classes 6 et 2)" if params["depenses_seules"] else "Tous les comptes"),
        ("Nombre de comptes", len(lignes)),
        ("", ""),
        ("Montant", "Classe 7 : entrée - sortie ; autres classes : sortie - entrée (lignes DiameX de la période)."),
        ("Niveaux", " ; ".join(libelle for _cle, libelle in COLONNES)),
    ]:
        wp.append([cle, valeur])
        wp.cell(row=wp.max_row, column=1).font = Font(bold=True)
    wp.column_dimensions["A"].width = 22
    wp.column_dimensions["B"].width = 100

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    nom_org = "".join(ch for ch in organisation.nom_organisation if ch.isalnum()) or "organisation"
    response["Content-Disposition"] = (
        f'attachment; filename="comptes_niveaux_{nom_org}_{debut:%Y%m%d}_{fin:%Y%m%d}.xlsx"'
    )
    wb.save(response)
    return response
