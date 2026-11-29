"""
Calcul d'une demande de fonds par code DIAME (voir models_ddf).

Sources automatiques du mois demandé M :
- compta_n1   : total (sorties - entrées) DiameX du mois M-2 pour les codes en mode « compta_n1 » ;
- salaires    : grille de salaire du mois M (sinon la dernière) : net payé + IRSA ;
- charges     : CNaPS + FMFP + mutuelle des 3 mois du trimestre écoulé, seulement si M est
                janvier, avril, juillet ou octobre ;
- forfaitaire : factures forfaitaires datées du mois M (recette, donc montant négatif, code Y6VFOR).
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.db import transaction
from django.db.models import Q

from apps.organization.models import Compte, ConfigDiame

from .models_ddf import LigneDemandeFondsDiame, PrevisionManuelleDiame, SoldeCompteDate

CODE_FORFAITAIRE = 'Y6VFOR'
MOIS_PAIEMENT_CHARGES = (1, 4, 7, 10)
ZERO = Decimal('0')


def premier_jour(d):
    return date(d.year, d.month, 1)


def mois_en_cours(mois_demande):
    return premier_jour(mois_demande) - relativedelta(months=1)


def mois_compta(mois_demande):
    return premier_jour(mois_demande) - relativedelta(months=2)


def _fin_mois(d):
    return premier_jour(d) + relativedelta(months=1) - relativedelta(days=1)


def _dec(v):
    return Decimal(str(v or 0))


def codes_par_compte(organisation):
    """{numéro de compte: ConfigDiame} pour les comptes de l'organisation rattachés à un code."""
    return {
        (c.compte or '').strip(): c.config_diame
        for c in Compte.objects.filter(organisation=organisation, config_diame__isnull=False).select_related('config_diame')
        if c.compte
    }


def ecritures_compta(base, debut, fin):
    from .models import BaseDiameX
    qs = BaseDiameX.objects.filter(date_m__gte=debut, date_m__lte=fin)
    if base.volet:
        qs = qs.filter(activ=base.volet)
    return qs


# --- Sources automatiques ---------------------------------------------------

def lignes_compta_n1(base, mois_demande):
    debut = mois_compta(mois_demande)
    codes = codes_par_compte(base.organisation)
    totaux = defaultdict(lambda: ZERO)
    for compte_code, sortie, entree in ecritures_compta(base, debut, _fin_mois(debut)).values_list(
            'compte_code', 'montant_out', 'montant_in'):
        code = codes.get((compte_code or '').strip())
        if code and code.mode_prevision == 'compta_n1':
            totaux[code] += _dec(sortie) - _dec(entree)
    # Un code « compta_n1 » sans écriture le mois n-1 apparaît quand même, à 0 (comme dans le classeur).
    for code in ConfigDiame.objects.filter(mode_prevision='compta_n1'):
        totaux.setdefault(code, ZERO)
    return [dict(code=c, source='compta_n1', detail='', montant=m,
                 commentaire=f"Total compta {debut:%m/%Y}") for c, m in totaux.items()]


def _contrats_actifs(base, debut, fin):
    from apps.employees.models import Contrat
    return (Contrat.objects
            .filter(employe__base=base, debut_contrat__lte=fin)
            .filter(Q(fin_contrat__isnull=True) | Q(fin_contrat__gte=debut))
            # Un employé débauché avant la période est ignoré, même si son contrat n'a pas de date de fin.
            .filter(Q(employe__date_debauchage__isnull=True) | Q(employe__date_debauchage__gte=debut))
            .select_related('employe__poste', 'poste__compte_salaire__config_diame', 'poste__compte_irsa__config_diame',
                            'poste__compte_cnaps_fmfp_sante__config_diame'))


def _poste(contrat):
    """Poste du contrat, sinon celui de l'employé (les comptes du poste donnent les codes DIAME)."""
    return contrat.poste or getattr(contrat.employe, 'poste', None)


def _code(compte):
    return compte.config_diame if compte is not None else None


def _nom(employe):
    return employe.surnom or employe.nom or ''


def lignes_salaires(base, mois_demande):
    from apps.employees.models import GrilleSalaire
    debut, fin = premier_jour(mois_demande), _fin_mois(mois_demande)
    lignes, alertes = [], []
    for contrat in _contrats_actifs(base, debut, fin):
        grilles = GrilleSalaire.objects.filter(contrat=contrat).order_by('-date_salaire')
        grille = grilles.filter(date_salaire__gte=debut, date_salaire__lte=fin).first() or grilles.first()
        nom = _nom(contrat.employe)
        if grille is None:
            alertes.append(f"{nom} : aucune grille de salaire")
            continue
        poste = _poste(contrat)
        origine = 'grille du mois' if grille.date_salaire >= debut else f"grille de {grille.date_salaire:%m/%Y}"
        for compte, montant, libelle in (
                (getattr(poste, 'compte_salaire', None), grille.salaire_net, 'Salaire'),
                (getattr(poste, 'compte_irsa', None), grille.irsa, 'IRSA')):
            if not montant:
                continue
            code = _code(compte)
            if code is None:
                alertes.append(f"{nom} : compte {libelle} du poste sans code DIAME")
                continue
            lignes.append(dict(code=code, source='salaires', detail=f"{nom} - {libelle}",
                               montant=_dec(montant), commentaire=origine))
    return lignes, alertes


def lignes_charges(base, mois_demande, forcer=False):
    """CNaPS + FMFP + mutuelle du trimestre écoulé, payés les mois de trimestre seulement.

    `forcer` calcule quand même le trimestre (l'export l'affiche, multiplié par 0 hors mois de paiement).
    """
    from apps.employees.models import Salaire
    if mois_demande.month not in MOIS_PAIEMENT_CHARGES and not forcer:
        return [], []
    mois_trimestre = [premier_jour(mois_demande) - relativedelta(months=k) for k in (3, 2, 1)]
    lignes, alertes = [], []
    for contrat in _contrats_actifs(base, mois_trimestre[0], _fin_mois(mois_trimestre[-1])):
        employe, poste = contrat.employe, _poste(contrat)
        code = _code(getattr(poste, 'compte_cnaps_fmfp_sante', None)) or _code(getattr(poste, 'compte_salaire', None))
        if code is None:
            alertes.append(f"{_nom(employe)} : compte charges du poste sans code DIAME")
            continue
        salaires = list(Salaire.objects.filter(grille_salaire__contrat__employe=employe).order_by('-date_paiement'))
        if not salaires:
            continue
        total, estimes = ZERO, 0
        for m in mois_trimestre:
            du_mois = [s for s in salaires if premier_jour(s.date_paiement) == m]
            if not du_mois and employe.date_debauchage and employe.date_debauchage < m:
                continue  # parti avant ce mois : rien à estimer
            if not du_mois:
                # Mois pas encore payé : on reprend le dernier salaire connu.
                du_mois, estimes = salaires[:1], estimes + 1
            for s in du_mois:
                total += _dec(s.cnaps_paye) + _dec(s.fmfp_paye) + _dec(s.mutuelle_sante_paye)
        if total:
            commentaire = f"Trimestre {mois_trimestre[0]:%m}-{mois_trimestre[-1]:%m/%Y}"
            if estimes:
                commentaire += f" ({estimes} mois estimé(s) d'après le dernier salaire)"
            lignes.append(dict(code=code, source='charges', detail=f"{_nom(employe)} - CNaPS, FMFP, OSIEF",
                               montant=total, commentaire=commentaire))
    return lignes, alertes


def lignes_forfaitaire(base, mois_demande):
    from apps.billing.models import PaiementForfaitaire
    try:
        code = ConfigDiame.objects.get(code_diame=CODE_FORFAITAIRE)
    except ConfigDiame.DoesNotExist:
        return [], [f"Code DIAME {CODE_FORFAITAIRE} absent : recettes forfaitaires ignorées"]
    debut, fin = premier_jour(mois_demande), _fin_mois(mois_demande)
    par_ouvrage = defaultdict(lambda: ZERO)
    qs = (PaiementForfaitaire.objects
          .filter(date_facture__gte=debut, date_facture__lte=fin,
                  point_eau__ouvrage__modalites_gestion__date_fin__isnull=True,
                  point_eau__ouvrage__modalites_gestion__employe__base=base)
          .distinct().select_related('point_eau__ouvrage'))
    for p in qs:
        ouvrage = p.point_eau.ouvrage.nom_ouvrage if p.point_eau and p.point_eau.ouvrage else 'Sans ouvrage'
        par_ouvrage[ouvrage] -= _dec(p.montant)
    return [dict(code=code, source='forfaitaire', detail=o, montant=m, commentaire='Factures forfaitaires du mois')
            for o, m in sorted(par_ouvrage.items())], []


@transaction.atomic
def recalculer(demande):
    """Remplace les lignes automatiques de la demande ; renvoie la liste des alertes."""
    base, mois = demande.base, demande.mois_demande
    lignes = lignes_compta_n1(base, mois)
    alertes = []
    for fn in (lignes_salaires, lignes_charges, lignes_forfaitaire):
        l, a = fn(base, mois)
        lignes += l
        alertes += a
    demande.lignes.all().delete()
    LigneDemandeFondsDiame.objects.bulk_create([
        LigneDemandeFondsDiame(demande=demande, code_diame=l['code'], source=l['source'], detail=l['detail'][:255],
                               montant=l['montant'], commentaire=l['commentaire'][:500])
        for l in lignes])
    demande.montant_demande = synthese(demande)['fonds_necessaires']
    demande.save(update_fields=['montant_demande', 'updated_at'])
    return alertes


# --- Synthèse (onglet DDF) --------------------------------------------------

def soldes_a_date(demande):
    qs = SoldeCompteDate.objects.filter(base=demande.base)
    date_soldes = demande.date_soldes or qs.filter(date__lte=date.today()).order_by('-date').values_list('date', flat=True).first()
    return date_soldes, list(qs.filter(date=date_soldes)) if date_soldes else []


def synthese(demande):
    """Reprend l'onglet DDF : soldes, reste du mois en cours, dépenses du mois demandé, fonds à demander."""
    n = mois_en_cours(demande.mois_demande)
    date_soldes, soldes = soldes_a_date(demande)
    total_soldes = sum((s.solde for s in soldes), ZERO)

    reste = list(PrevisionManuelleDiame.objects.filter(base=demande.base, mois=n).select_related('code_diame'))
    depenses_reste = sum((p.montant for p in reste if p.montant > ZERO), ZERO)
    recettes_reste = sum((p.montant for p in reste if p.montant < ZERO), ZERO)
    total_reste = depenses_reste + recettes_reste
    solde_previsionnel = total_soldes - depenses_reste - recettes_reste

    par_code = defaultdict(lambda: ZERO)
    for l in demande.lignes.select_related('code_diame'):
        par_code[l.code_diame] += l.montant
    for p in PrevisionManuelleDiame.objects.filter(base=demande.base, mois=demande.mois_demande).select_related('code_diame'):
        par_code[p.code_diame] += p.montant

    precedente = (type(demande).objects
                  .filter(base=demande.base, mois_demande=demande.mois_demande - relativedelta(months=1)).first())
    avant = defaultdict(lambda: ZERO)
    if precedente:
        for l in precedente.lignes.all():
            avant[l.code_diame_id] += l.montant
        for p in PrevisionManuelleDiame.objects.filter(base=demande.base, mois=precedente.mois_demande):
            avant[p.code_diame_id] += p.montant

    depenses = [dict(code=c, montant=m, mois_dernier=avant.get(c.id, ZERO))
                for c, m in sorted(par_code.items(), key=lambda kv: kv[0].code_diame)]
    total_depenses = sum((d['montant'] for d in depenses if d['montant'] > ZERO), ZERO)
    total_recettes = sum((d['montant'] for d in depenses if d['montant'] < ZERO), ZERO)
    net_previsions = total_depenses + total_recettes
    securite = (total_depenses * demande.taux_securite / Decimal('100')).quantize(Decimal('0.01'))
    fonds = max(ZERO, net_previsions + securite - solde_previsionnel)
    return dict(
        mois_en_cours=n, mois_compta=mois_compta(demande.mois_demande), date_soldes=date_soldes,
        soldes=soldes, total_soldes=total_soldes, reste=reste, total_reste=total_reste,
        depenses_reste=depenses_reste, recettes_reste=recettes_reste,
        solde_previsionnel=solde_previsionnel, depenses=depenses, total_depenses=total_depenses,
        total_recettes=total_recettes, net_previsions=net_previsions,
        precedente=precedente, avant=dict(avant),
        total_mois_dernier=sum((d['mois_dernier'] for d in depenses), ZERO),
        securite=securite, fonds_necessaires=fonds.quantize(Decimal('0.01')),
    )
