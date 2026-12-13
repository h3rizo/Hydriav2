"""Page « Analyse des dépenses et recettes » (analyses.hydria.mg)."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render

from apps.accounting.services import analyse_depenses_recettes as service
from apps.accounting.services.analyse_couts_ouvrages import _soakoja_org_ids
from apps.organization.scoping import get_user_accessible_gestionnaire_ids


def _acces_autorise(user):
    """Écritures DiameX de Soakoja : réservé aux utilisateurs qui voient Soakoja."""
    ids = get_user_accessible_gestionnaire_ids(user)
    if ids is None:
        return True
    soakoja = {str(i) for i in _soakoja_org_ids()}
    return bool(soakoja & {str(i) for i in ids})


@login_required
def analyse_depenses_recettes(request):
    base_template = (
        "analyses/base.html" if getattr(request, "is_analyses_subdomain", False) else "accounting/base.html"
    )
    if not _acces_autorise(request.user):
        return render(request, "accounting/analyse_depenses_recettes.html", {
            "base_template": base_template, "acces_refuse": True,
        }, status=403)

    params = service.ParamsAnalyseDepenses.from_request(request)
    analyse = service.construire_analyse(params)
    options = service.options_filtres(params.annee)
    mois = dict(options["mois"])
    periode = (
        f"{mois[params.mois_debut]} {params.annee}" if params.mois_debut == params.mois_fin
        else f"{mois[params.mois_debut]} à {mois[params.mois_fin]} {params.annee}"
    )
    return render(request, "accounting/analyse_depenses_recettes.html", {
        "base_template": base_template,
        "title": "Analyse des dépenses et recettes",
        "params": params,
        "analyse": analyse,
        "options": options,
        "periode_label": periode,
        "unite": "€" if params.devise == "EUR" else "Ar",
        "taux_affiche": int(params.taux) if params.taux == int(params.taux) else params.taux,
        "exclure_valeur": ",".join(sorted(params.recettes_exclues)),
    })


@login_required
def api_analyse_depenses_detail(request):
    try:
        if not _acces_autorise(request.user):
            return JsonResponse({"success": False, "error": "Accès refusé"}, status=403)
        compte = (request.GET.get("compte") or "").strip()
        if not compte:
            return JsonResponse({"success": False, "error": "Compte manquant"}, status=400)
        params = service.ParamsAnalyseDepenses.from_request(request)
        return JsonResponse(service.detail_compte(params, compte))
    except Exception as exc:  # toujours du JSON
        return JsonResponse({"success": False, "error": str(exc)}, status=500)


def _date_param(valeur):
    from datetime import date
    try:
        return date.fromisoformat((valeur or "").strip())
    except ValueError:
        return None


@login_required
def export_analyse_depenses_recettes_excel(request):
    """Export Excel des écritures de l'analyse (une ligne par écriture DiameX)."""
    from datetime import datetime
    from django.http import HttpResponse
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    try:
        if not _acces_autorise(request.user):
            return JsonResponse({"success": False, "error": "Accès refusé"}, status=403)
        params = service.ParamsAnalyseDepenses.from_request(request)
        du, au = _date_param(request.GET.get("du")), _date_param(request.GET.get("au"))
        if du or au:
            du = du or params.date_debut
            au = au or params.date_fin
            if du > au:
                du, au = au, du
            params.du, params.au = du, au
            params.annee = au.year  # périmètre des points d'eau (filtre géographique)
        export = service.lignes_export(params)
        lignes = export["lignes"]
    except Exception as exc:  # toujours du JSON
        return JsonResponse({"success": False, "error": str(exc)}, status=500)

    eur = params.devise == "EUR"
    unite = "€" if eur else "Ar"
    format_montant = '#,##0.00' if eur else '#,##0'
    avec_zone = params.filtre_geo

    wb = Workbook()
    ws = wb.active
    ws.title = "Ecritures"
    header = ["Date", "Activ", f"Montant ({unite})", "Niveau de dépense", "Rec", "Libellé",
              "Compte", "Nom du compte", "Nature", "Recette exclue", "Nature de déclaration"]
    if avec_zone:
        header += [f"Montant de la ligne ({unite})", "Part dans la zone", "Ouvrage(s) du libellé"]
    ws.append(header)
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    for col in range(1, len(header) + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for l in lignes:
        valeurs = [
            l["date"], l["activ"], float(l["montant"]), l["niveau"] or None, l["rec"], l["libelle"],
            l["compte"], l["nom_compte"], l["nature"], l["recette_exclue"] or None,
            l["nature_declaration"] or None,
        ]
        if avec_zone:
            valeurs += [float(l["montant_ligne"]), float(l["poids"]), l["localisation"] or None]
        ws.append(valeurs)

    for row_idx in range(2, ws.max_row + 1):
        ws.cell(row=row_idx, column=1).number_format = "DD/MM/YYYY"
        ws.cell(row=row_idx, column=3).number_format = format_montant
        if avec_zone:
            ws.cell(row=row_idx, column=12).number_format = format_montant
            ws.cell(row=row_idx, column=13).number_format = "0%"

    largeurs = [12, 14, 16, 26, 8, 60, 10, 34, 10, 10, 26, 18, 12, 30]
    for idx in range(1, len(header) + 1):
        ws.column_dimensions[get_column_letter(idx)].width = largeurs[idx - 1]
    ws.row_dimensions[1].height = 32
    ws.freeze_panes = "B2"
    ref = f"A1:{get_column_letter(len(header))}{max(ws.max_row, 2)}"
    if ws.max_row >= 2:
        table = Table(displayName="Ecritures", ref=ref)
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        ws.add_table(table)

    # Paramètres de l'export (pour savoir ce que contient le tableau)
    wp = wb.create_sheet("Parametres")
    zone = "Toutes"
    if params.filtre_geo:
        from apps.geography.models import Commune, District, Region
        if params.commune_id:
            zone = "Commune " + (Commune.objects.filter(id=params.commune_id).values_list("nom_commune", flat=True).first() or "?")
        elif params.district_id:
            zone = "District " + (District.objects.filter(id=params.district_id).values_list("nom_district", flat=True).first() or "?")
        else:
            zone = "Région " + (Region.objects.filter(id=params.region_id).values_list("nom_region", flat=True).first() or "?")
    infos = [
        ("Export du", datetime.now().strftime("%d/%m/%Y %H:%M")),
        ("Période", f"{params.date_debut:%d/%m/%Y} au {params.date_fin:%d/%m/%Y}"),
        ("Devise", "Euro (€)" if eur else "Ariary (Ar)"),
        ("Taux de change", f"{params.taux} Ar pour 1 €" if eur else "-"),
        ("Activ", params.volet or "Tous"),
        ("Zone", zone),
        ("Recettes exclues de l'analyse", ", ".join(sorted(params.recettes_exclues)) or "aucune"),
        ("Nombre d'écritures", len(lignes)),
        ("", ""),
        ("Règles", "Dépenses : comptes de classes 6 et 2, montant = sortie - entrée. "
                   "Recettes : classe 7, montant = entrée - sortie."),
        ("", "Total des dépenses de la page = somme des dépenses dont le niveau n'est pas « Non classé »."),
        ("", "Total des recettes de la page = somme des recettes dont « Recette exclue » = Non."),
        ("", "Activ : colonne Activ de DiameX, sinon déduit de la colonne Prog (nom de la base)."),
    ]
    if avec_zone:
        infos.append(("", "Zone filtrée : Montant = Montant de la ligne x Part dans la zone (ligne d'un ouvrage : "
                          "100 % ou 0 % ; autres lignes : quote-part au prorata des points d'eau publics)."))
    for cle, valeur in infos:
        wp.append([cle, valeur])
        wp.cell(row=wp.max_row, column=1).font = Font(bold=True)
    wp.column_dimensions["A"].width = 30
    wp.column_dimensions["B"].width = 110

    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    nom = f"analyse_depenses_recettes_{params.date_debut:%Y%m%d}_{params.date_fin:%Y%m%d}_{params.devise}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{nom}"'
    wb.save(response)
    return response
