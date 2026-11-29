"""
Export d'une demande de fonds au format du classeur « DDF Soakoja » : mêmes onglets, mêmes
tableaux nommés et mêmes formules (SUMIFS / INDEX-MATCH / SUBTOTAL), recalculés à l'ouverture.

Les montants viennent de ddf_calcul ; le classeur les retrouve par formules à partir des
onglets de données (Compta, Prévisions..., Soldes), comme s'il avait été tenu à la main.
"""
from io import BytesIO

from dateutil.relativedelta import relativedelta
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties
from openpyxl.worksheet.table import Table, TableStyleInfo

from apps.organization.models import ConfigDiame

from . import ddf_calcul
from .models_ddf import PrevisionManuelleDiame, SoldeCompteDate

FMT_AR = '#,##0'
FMT_EUR = '#,##0'
FMT_MOIS = 'mmm-yy'
FMT_DATE = 'dd/mm/yyyy'
GRAS = Font(bold=True)
TITRE = Font(bold=True, size=12)
FOND_TOTAL = PatternFill('solid', fgColor='DDEBF7')
FOND_RESULTAT = PatternFill('solid', fgColor='FCE4D6')
BORD = Border(top=Side(style='thin'), bottom=Side(style='thin'))
MOIS_COMPTA_EXPORTES = 12


def nom_fichier(demande):
    return f"DDF {demande.base.organisation.nom_organisation} {demande.mois_demande:%Y%m} {demande.base.nom_base}.xlsx"


def _table(ws, nom, entetes, lignes, style='TableStyleMedium2'):
    """Écrit un tableau Excel nommé à partir de A1 ; une ligne vide si aucune donnée."""
    ws.append(entetes)
    for c in ws[1]:
        c.font = GRAS
    if not lignes:
        lignes = [[None] * len(entetes)]
    for l in lignes:
        ws.append(l)
    ref = f"A1:{get_column_letter(len(entetes))}{len(lignes) + 1}"
    t = Table(displayName=nom, ref=ref)
    t.tableStyleInfo = TableStyleInfo(name=style, showRowStripes=True)
    ws.add_table(t)
    return len(lignes) + 1


def _largeurs(ws, largeurs):
    for col, w in largeurs.items():
        ws.column_dimensions[col].width = w


def _format_colonne(ws, col, fmt, debut=2):
    for (cell,) in ws.iter_rows(min_row=debut, min_col=col, max_col=col):
        cell.number_format = fmt


def _lookup(table_ref, colonne):
    return f"INDEX(T_DIAME[{colonne}],MATCH({table_ref},T_DIAME[Code DIAME],0))"


def construire_classeur(demande):
    base, M = demande.base, demande.mois_demande
    n, n1 = ddf_calcul.mois_en_cours(M), ddf_calcul.mois_compta(M)
    s = ddf_calcul.synthese(demande)
    lignes = list(demande.lignes.select_related('code_diame'))

    wb = Workbook()
    wb.calculation = CalcProperties(fullCalcOnLoad=True)
    wb.properties.creator = demande.soumise_par or 'Comptabilité'
    wb.properties.lastModifiedBy = demande.soumise_par or 'Comptabilité'
    ddf = wb.active
    ddf.title = 'DDF'
    forf = wb.create_sheet('Forfaitaire')
    prev = wb.create_sheet('Prévisions à partir compta')
    man = wb.create_sheet('Prévisions manuel')
    compil = wb.create_sheet('CompilPrévision')
    compta = wb.create_sheet('Compta')
    soldes = wb.create_sheet('Soldes dans les comptes')
    tdiame = wb.create_sheet('T_DIAME')
    tcomptes = wb.create_sheet('T_Comptes')

    # --- T_DIAME / T_Comptes (référentiels) ---
    _table(tdiame, 'T_DIAME',
           ['Code DIAME', 'Libellé DIAME', 'Plan synthèse IA', 'Type', 'CODES GENERATE', 'Code siège', 'Rubrique EDF'],
           [[c.code_diame, c.libelle_diame, c.plan_synthese, c.type_diame, c.codes_generate, c.code_siege, c.rubrique_edf]
            for c in ConfigDiame.objects.order_by('code_diame')], style='TableStyleLight9')
    _largeurs(tdiame, {'A': 12, 'B': 45, 'C': 30, 'D': 16, 'E': 24, 'F': 12, 'G': 34})

    tous_soldes = list(SoldeCompteDate.objects.filter(base=base).order_by('date', 'numero_compte'))
    noms_comptes = {}
    for x in tous_soldes:
        noms_comptes[x.numero_compte] = x.nom_compte or noms_comptes.get(x.numero_compte, '')
    _table(tcomptes, 'T_Comptes', ['Numero', 'Nom'],
           [[_num(k), v] for k, v in sorted(noms_comptes.items())], style='TableStyleLight9')
    _largeurs(tcomptes, {'A': 12, 'B': 36})

    # --- Soldes dans les comptes ---
    nb = _table(soldes, 'Solde_dans_les_comptes', ['N°', 'Nom de la caisse', 'Date', 'Solde'],
                [[_num(x.numero_compte), None, x.date, float(x.solde)] for x in tous_soldes])
    for r in range(2, nb + 1):
        soldes.cell(r, 2).value = ('=IFERROR(INDEX(T_Comptes[Nom],MATCH(Solde_dans_les_comptes[[#This Row],[N°]],'
                                   'T_Comptes[Numero],0)),"")')
    _format_colonne(soldes, 3, FMT_DATE)
    _format_colonne(soldes, 4, '#,##0.00')
    _largeurs(soldes, {'A': 10, 'B': 30, 'C': 12, 'D': 16})

    # --- Compta (DATA) : 12 derniers mois complets de la base ---
    codes = ddf_calcul.codes_par_compte(base.organisation)
    debut = n1 - relativedelta(months=MOIS_COMPTA_EXPORTES - 1)
    rows = []
    for e in ddf_calcul.ecritures_compta(base, debut, n - relativedelta(days=1)).order_by('date_m', 'rec', 'id'):
        code = codes.get((e.compte_code or '').strip())
        rows.append([e.rec, e.date_m.replace(day=1), e.date_rec or e.date_m, e.description, _num(e.compte_code),
                     e.detail or '', code.libelle_diame if code else '', code.code_diame if code else '',
                     float(e.montant_out or 0) - float(e.montant_in or 0)])
    nb = _table(compta, 'DATA', ['N°', 'Mois dépenses', 'Date', 'Désignation', 'Numero de compte', 'Detail',
                                 'Libellé DIAME', 'Code DIAME', 'DEPENSES'], rows, style='TableStyleLight1')
    _format_colonne(compta, 2, FMT_MOIS)
    _format_colonne(compta, 3, FMT_DATE)
    _format_colonne(compta, 9, '#,##0.00')
    _largeurs(compta, {'A': 7, 'B': 10, 'C': 11, 'D': 60, 'E': 12, 'F': 18, 'G': 36, 'H': 11, 'I': 14})

    # --- Prévisions manuel (toutes les saisies de la base) ---
    manuelles = list(PrevisionManuelleDiame.objects.filter(base=base).select_related('code_diame').order_by('mois', 'created_at'))
    nb = _table(man, 'Prevision_manuel', ['Mois dépenses', 'Code DIAME', 'Libellé Diame', 'Libellé', 'DEPENSES'],
                [[p.mois, p.code_diame.code_diame, None, p.libelle, float(p.montant)] for p in manuelles])
    for r in range(2, nb + 1):
        man.cell(r, 3).value = '=' + _lookup('Prevision_manuel[[#This Row],[Code DIAME]]', 'Libellé DIAME')
    _format_colonne(man, 1, FMT_MOIS)
    _format_colonne(man, 5, FMT_AR)
    _largeurs(man, {'A': 13, 'B': 12, 'C': 42, 'D': 40, 'E': 14})

    # --- Forfaitaire ---
    forfaits = [l for l in lignes if l.source == 'forfaitaire']
    _table(forf, 'Forfaitaire', ['Mois dépenses', 'Client', 'DEPENSES'],
           [[M, l.detail, float(l.montant)] for l in forfaits])
    _format_colonne(forf, 1, FMT_MOIS)
    _format_colonne(forf, 3, FMT_AR)
    _largeurs(forf, {'A': 13, 'B': 36, 'C': 14})

    # --- Prévisions à partir compta : 3 tableaux ---
    compta_n1 = sorted((l for l in lignes if l.source == 'compta_n1'), key=lambda l: l.code_diame.code_diame)
    prev.append(['Code DIAME', 'Libellé Diame', 'DEPENSES'])
    for l in compta_n1:
        r = prev.max_row + 1
        prev.append([l.code_diame.code_diame,
                     '=' + _lookup('Base_sur_le_mois_precedent[[#This Row],[Code DIAME]]', 'Libellé DIAME'),
                     '=SUMIFS(DATA[DEPENSES],DATA[Code DIAME],Base_sur_le_mois_precedent[[#This Row],[Code DIAME]],'
                     'DATA[Mois dépenses],EDATE(DDF!$F$4,-1))'])
        prev.cell(r, 3).number_format = FMT_AR
    fin1 = max(prev.max_row, 2)
    _ajout_table(prev, 'Base_sur_le_mois_precedent', f"A1:C{fin1}")

    debut_rh = fin1 + 2
    rh = [l for l in lignes if l.source == 'salaires']
    charges = ddf_calcul.lignes_charges(base, M, forcer=True)[0]
    fin_rh = _bloc_rh(prev, debut_rh, 'Tableau_RH',
                      [(l.code_diame.code_diame, *_client(l.detail), l.commentaire, float(l.montant)) for l in rh],
                      lambda v: v)
    debut_ch = fin_rh + 3
    mois_trim = 'OR(MONTH(DDF!$F$3)=1,MONTH(DDF!$F$3)=4,MONTH(DDF!$F$3)=7,MONTH(DDF!$F$3)=10)'
    _bloc_rh(prev, debut_ch, 'Tableau_CNaPS',
             [(l['code'].code_diame, *_client(l['detail']), l['commentaire'], float(l['montant'])) for l in charges],
             lambda v: f"=IF({mois_trim},{v},0)")
    _largeurs(prev, {'A': 12, 'B': 42, 'C': 18, 'D': 26, 'E': 30, 'F': 14})

    # --- CompilPrévision : un code par ligne, montant par formules ---
    codes_m = sorted({l.code_diame.code_diame for l in lignes} |
                     {p.code_diame.code_diame for p in manuelles if p.mois == M} |
                     {c['code'].code_diame for c in charges})
    compil.append(['Code DIAME', 'DEPENSES'])
    for code in codes_m:
        r = compil.max_row + 1
        ref = "CompilPrévision[[#This Row],[Code DIAME]]"
        compil.append([code, (
            f"=SUMIF(Base_sur_le_mois_precedent[Code DIAME],{ref},Base_sur_le_mois_precedent[DEPENSES])"
            f"+SUMIF(Tableau_RH[Code DIAME],{ref},Tableau_RH[DEPENSES])"
            f"+SUMIF(Tableau_CNaPS[Code DIAME],{ref},Tableau_CNaPS[DEPENSES])"
            f"+SUMIFS(Prevision_manuel[DEPENSES],Prevision_manuel[Code DIAME],{ref},Prevision_manuel[Mois dépenses],DDF!$F$3)"
            f"+IF({ref}=\"{ddf_calcul.CODE_FORFAITAIRE}\",SUMIFS(Forfaitaire[DEPENSES],Forfaitaire[Mois dépenses],DDF!$F$3),0)")])
        compil.cell(r, 2).number_format = FMT_AR
    _ajout_table(compil, 'CompilPrévision', f"A1:B{max(compil.max_row, 2)}")
    _largeurs(compil, {'A': 12, 'B': 16})

    # --- DDF ---
    _feuille_ddf(ddf, demande, s, n, codes_m)
    wb.active = 0

    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _num(v):
    v = (v or '').strip() if isinstance(v, str) else v
    return int(v) if isinstance(v, str) and v.isdigit() else v


def _client(detail):
    """'LYDIE - Salaire' -> ('LYDIE', 'Salaire')."""
    nom, _, designation = (detail or '').partition(' - ')
    return nom, designation


def _ajout_table(ws, nom, ref):
    t = Table(displayName=nom, ref=ref)
    t.tableStyleInfo = TableStyleInfo(name='TableStyleMedium2', showRowStripes=True)
    ws.add_table(t)


def _bloc_rh(ws, ligne, nom, donnees, formule_montant):
    entetes = ['Code DIAME', 'Libellé Diame', 'Client', 'Désignation', 'Dernier mois', 'DEPENSES']
    for i, h in enumerate(entetes, 1):
        ws.cell(ligne, i, h).font = GRAS
    if not donnees:
        donnees = [(None, None, None, None, 0)]
    r = ligne
    for code, client, designation, origine, montant in donnees:
        r += 1
        ws.cell(r, 1, code)
        ws.cell(r, 2, '=' + _lookup(f'{nom}[[#This Row],[Code DIAME]]', 'Libellé DIAME') if code else None)
        ws.cell(r, 3, client)
        ws.cell(r, 4, designation)
        ws.cell(r, 5, origine)
        ws.cell(r, 6, formule_montant(round(montant, 2))).number_format = FMT_AR
    _ajout_table(ws, nom, f"A{ligne}:F{r}")
    return r


def _feuille_ddf(ws, demande, s, n, codes_m):
    taux = float(demande.taux_change or 1)
    ws['B1'], ws['E1'] = 'Demande de fonds pour le programme :', demande.base.organisation.nom_organisation.upper()
    ws['B2'], ws['E2'] = 'Demande soumise par :', demande.soumise_par
    ws['B4'], ws['C4'] = 'Taux de change utilisé :', taux
    ws['E4'], ws['F4'] = 'Mois en cours (n):', n
    ws['E3'], ws['F3'] = 'Mois demandé (n+1) :', '=EOMONTH(F4,0)+1'
    ws['F3'].number_format = 'mmmm yyyy'
    ws['G4'], ws['H4'] = 'Date des soldes :', s['date_soldes']
    ws['C4'].number_format = '#,##0.00'
    ws['F4'].number_format = 'mmmm yyyy'
    ws['H4'].number_format = FMT_DATE
    for c in ('B1', 'B2', 'B4', 'E3', 'E4', 'G4'):
        ws[c].font = GRAS
    ws['E1'].font = TITRE
    ws['E5'], ws['F5'] = 'Ar', 'Eur'

    # Soldes à date
    r = 6
    comptes = sorted({x.numero_compte for x in s['soldes']}) or ['']
    ws.cell(r, 3, 'Solde tréso à la date de la demande')
    premier, dernier = r + 1, r + len(comptes)
    ws.cell(r, 5, f'=SUBTOTAL(9,E{premier}:E{dernier})')
    ws.cell(r, 6, f'=SUBTOTAL(9,F{premier}:F{dernier})')
    _style_total(ws, r)
    for numero in comptes:
        r += 1
        ws.cell(r, 2, _num(numero))
        ws.cell(r, 4, f'=IFERROR(INDEX(T_Comptes[Nom],MATCH(DDF!$B{r},T_Comptes[Numero],0)),"")')
        ws.cell(r, 5, f'=SUMIFS(Solde_dans_les_comptes[Solde],Solde_dans_les_comptes[N°],DDF!$B{r},'
                      f'Solde_dans_les_comptes[Date],DDF!$H$4)')
        ws.cell(r, 6, f'=+E{r}/$C$4')
    ligne_soldes = 6

    # Reste du mois en cours
    r += 2
    ligne_reste = r
    codes_reste = sorted({p.code_diame.code_diame for p in s['reste']}) or ['']
    ws.cell(r, 1, 'Rubrique siège')
    ws.cell(r, 3, 'Dépenses du reste du mois en cours (positif)')
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
    ws.cell(r, 5, f'=SUMIFS(Prevision_manuel[DEPENSES],Prevision_manuel[Mois dépenses],DDF!$F$4,Prevision_manuel[DEPENSES],">0")')
    ws.cell(r, 6, f'=SUBTOTAL(9,F{r + 1}:F{r + len(codes_reste)})')
    _style_total(ws, r)
    for code in codes_reste:
        r += 1
        if code:
            ws.cell(r, 1, f'={_lookup(f"DDF!B{r}", "Code siège")}')
            ws.cell(r, 2, code)
            ws.cell(r, 4, f'={_lookup(f"DDF!B{r}", "Libellé DIAME")}')
            ws.cell(r, 5, f'=SUMIFS(Prevision_manuel[DEPENSES],Prevision_manuel[Mois dépenses],DDF!$F$4,'
                          f'Prevision_manuel[Code DIAME],DDF!B{r},Prevision_manuel[DEPENSES],">0")')
        ws.cell(r, 6, f'=+E{r}/$C$4')

    # Recettes du reste du mois (montants négatifs)
    ligne_recette_reste = r + 1
    ws.cell(ligne_recette_reste, 3, 'Recettes du reste du mois en cours (négatif)')
    ws.merge_cells(start_row=ligne_recette_reste, start_column=3, end_row=ligne_recette_reste, end_column=4)
    ws.cell(ligne_recette_reste, 5, f'=SUMIFS(Prevision_manuel[DEPENSES],Prevision_manuel[Mois dépenses],DDF!$F$4,Prevision_manuel[DEPENSES],"<0")')
    ws.cell(ligne_recette_reste, 6, f'=E{ligne_recette_reste}/$C$4')

    # Solde prévisionnel
    r += 2
    ligne_prev = r
    ws.cell(r, 3, 'Solde prévisionnel trésorerie fin de mois\n(Solde - Dépenses - Recettes)')
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
    ws.cell(r, 3).alignment = Alignment(wrap_text=True, vertical='center')
    ws.row_dimensions[r].height = 30
    ws.cell(r, 5, f'=E{ligne_soldes}-E{ligne_reste}-E{ligne_recette_reste}')
    ws.cell(r, 6, f'=+E{r}/$C$4')
    _style_total(ws, r, FOND_RESULTAT)

    # Mois demandé
    r += 2
    ws.cell(r, 5, 'Mois prochain (n+1) :').font = GRAS
    ws.cell(r, 6, '=F3').number_format = 'mmmm yyyy'
    ws.cell(r, 7, 'Demande mois dernier pour comparaison').alignment = Alignment(wrap_text=True)
    r += 1
    ligne_dep = r
    premier, dernier = r + 1, r + max(len(codes_m), 1)
    ws.cell(r, 4, 'Dépenses prévues (positif)')
    for col, lettre in ((5, 'E'), (6, 'F'), (7, 'G'), (8, 'H')):
        ws.cell(r, col, f'=SUBTOTAL(9,{lettre}{premier}:{lettre}{dernier})')
    ws.cell(r, 9, 'Commentaires (pour expliquer la logique de calcul...) :')
    _style_total(ws, r)
    precedent = {d['code'].code_diame: float(d['mois_dernier']) for d in s['depenses']}
    commentaires = _commentaires(demande)
    for i, code in enumerate(codes_m or [''], start=2):
        r += 1
        ws.cell(r, 1, f'={_lookup(f"DDF!B{r}", "CODES GENERATE")}')
        ws.cell(r, 2, f"='CompilPrévision'!A{i}")
        ws.cell(r, 3, f'={_lookup(f"DDF!B{r}", "Libellé DIAME")}')
        ref = f'DDF!B{r}'
        positif = (
            f'SUMIFS(Base_sur_le_mois_precedent[DEPENSES],Base_sur_le_mois_precedent[Code DIAME],{ref},Base_sur_le_mois_precedent[DEPENSES],">0")'
            f'+SUMIFS(Tableau_RH[DEPENSES],Tableau_RH[Code DIAME],{ref},Tableau_RH[DEPENSES],">0")'
            f'+SUMIFS(Tableau_CNaPS[DEPENSES],Tableau_CNaPS[Code DIAME],{ref},Tableau_CNaPS[DEPENSES],">0")'
            f'+SUMIFS(Prevision_manuel[DEPENSES],Prevision_manuel[Code DIAME],{ref},Prevision_manuel[Mois dépenses],DDF!$F$3,Prevision_manuel[DEPENSES],">0")'
            f'+IF({ref}="{ddf_calcul.CODE_FORFAITAIRE}",SUMIFS(Forfaitaire[DEPENSES],Forfaitaire[DEPENSES],">0"),0)')
        ws.cell(r, 5, f'={positif}')
        ws.cell(r, 6, f'=+E{r}/$C$4')
        ws.cell(r, 7, precedent.get(code, 0))
        ws.cell(r, 8, f'=+G{r}/$C$4')
        ws.cell(r, 9, commentaires.get(code, ''))

    r += 1
    ligne_secu = r
    ligne_recettes = r
    ws.cell(r, 4, 'Recettes prévues (négatif)')
    negatif = (
        'SUMIFS(Base_sur_le_mois_precedent[DEPENSES],Base_sur_le_mois_precedent[DEPENSES],"<0")'
        '+SUMIFS(Tableau_RH[DEPENSES],Tableau_RH[DEPENSES],"<0")'
        '+SUMIFS(Tableau_CNaPS[DEPENSES],Tableau_CNaPS[DEPENSES],"<0")'
        '+SUMIFS(Prevision_manuel[DEPENSES],Prevision_manuel[Mois dépenses],DDF!$F$3,Prevision_manuel[DEPENSES],"<0")'
        f'+SUMIFS(Forfaitaire[DEPENSES],Forfaitaire[DEPENSES],"<0")')
    ws.cell(r, 5, f'={negatif}')
    ws.cell(r, 6, f'=E{r}/$C$4')
    _style_total(ws, r)
    r += 1
    ligne_secu = r
    ws.cell(r, 4, f'Sécurité (max 5% des dépenses prévisionnelles)')
    taux_secu = float(demande.taux_securite) / 100
    ws.cell(r, 5, f'=SUBTOTAL(9,E{premier}:E{dernier})*{taux_secu:g}')
    ws.cell(r, 6, f'=SUBTOTAL(9,F{premier}:F{dernier})*{taux_secu:g}')
    r += 1
    ws.cell(r, 4, 'Fonds nécessaires pour le mois \n(Dépenses + Imprévus - Solde prévisionnel fin du mois précédent)')
    ws.cell(r, 4).alignment = Alignment(wrap_text=True, vertical='center')
    ws.row_dimensions[r].height = 30
    for lettre, col in (('E', 5), ('F', 6)):
        expr = f'{lettre}{ligne_dep}+{lettre}{ligne_recettes}+{lettre}{ligne_secu}-{lettre}{ligne_prev}'
        ws.cell(r, col, f'=IF({expr}<0,0,{expr})')
    _style_total(ws, r, FOND_RESULTAT)
    if demande.commentaire:
        ws.cell(r + 2, 2, demande.commentaire).alignment = Alignment(wrap_text=True, vertical='top')

    for row in ws.iter_rows(min_row=6, max_row=r, min_col=5, max_col=8):
        for c in row:
            if c.number_format == 'General':
                c.number_format = FMT_EUR if c.column in (6, 8) else FMT_AR
    _largeurs(ws, {'A': 23.7, 'B': 18.4, 'C': 17, 'D': 20.4, 'E': 20.9, 'F': 20.4, 'G': 16.9, 'H': 14.1, 'I': 45})
    ws.page_setup.orientation = 'portrait'
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_area = f'A1:I{r + 2}'
    ws.sheet_view.showGridLines = False


def _style_total(ws, r, fond=FOND_TOTAL):
    for col in range(3, 9):
        c = ws.cell(r, col)
        c.font = GRAS
        c.fill = fond
        c.border = BORD


def _commentaires(demande):
    """Commentaires par code (sans les mentions automatiques « Total compta ... »)."""
    out = {}
    for l in demande.lignes.select_related('code_diame').exclude(commentaire=''):
        if l.commentaire.startswith('Total compta'):
            continue
        deja = out.setdefault(l.code_diame.code_diame, [])
        if l.commentaire not in deja:
            deja.append(l.commentaire)
    return {k: ' ; '.join(v) for k, v in out.items()}
