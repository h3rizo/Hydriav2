"""
Bilan annuel des paiements forfaitaires par point d'eau.

Regle : chaque point d'eau doit 4 tarifs forfaitaires par an, moins
- les decotes pour coupures (bloc complet de 3 mois coupes = 1 tarif) ;
- les trimestres anterieurs au debut de gestion, l'annee du debut seulement.

Chaque tranche due est comptee au prix unitaire de sa facture (dans l'ordre des
dates de facture) : les derogations de tarif et les changements de tarif en
cours d'annee sont ainsi pris en compte. Le tarif calcule du point ne sert que
pour les tranches dues pas encore facturees.

Le trop-paye d'une annee est reporte sur l'annee suivante (le manque, lui, ne
se reporte pas). Chaque point est classe dans l'une de trois categories :
- complet : paye (+ report) >= du ;
- prevu_complet : pas complet, mais les factures restant a collecter dans
  l'annee couvrent le reste ;
- incomplet : meme avec les factures prevues, le du n'est pas atteint.

"Paye" = facture forfaitaire pointee (numero + base DiameX), rattachee a
l'annee de sa date de facture.
"""
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

COMPLET = 'complet'
PREVU_COMPLET = 'prevu_complet'
INCOMPLET = 'incomplet'
CATEGORIES = (COMPLET, PREVU_COMPLET, INCOMPLET)


def lire_filtre_bilan(request):
    """Valeur du parametre GET `bilan` (une categorie) ou '' si absent/invalide."""
    valeur = str(request.GET.get('bilan', '') or '').strip()
    return valeur if valeur in CATEGORIES else ''


def ids_points_par_categorie(bilan, categorie):
    """Identifiants (str) des points d'eau classes dans `categorie`."""
    return {l['point_eau_id'] for l in bilan['lignes'] if l['categorie'] == categorie}


def ids_ouvrages_par_categorie(bilan, categorie):
    """Identifiants (str) des ouvrages ayant au moins un point dans `categorie`."""
    return {l['ouvrage_id'] for l in bilan['lignes'] if l['categorie'] == categorie}


def _quarter(d):
    return (d.month - 1) // 3 + 1


def _as_date(value):
    return value.date() if isinstance(value, datetime) else value


def tranches_planifiees(annee, date_debut_gestion):
    """4 par an ; l'annee du debut de gestion, les trimestres restants depuis ce debut."""
    if not date_debut_gestion:
        return 4
    if annee < date_debut_gestion.year:
        return 0
    if annee == date_debut_gestion.year:
        return 4 - _quarter(date_debut_gestion) + 1
    return 4


def periodes_coupure(evenements, debut, fin):
    """Periodes [debut, fin] coupees dans l'intervalle, a partir des evenements
    (date, type) tries par date ('coupure' / 'remise')."""
    coupe_depuis = None
    for date_evt, type_evt in evenements:
        if date_evt < debut:
            coupe_depuis = debut if type_evt == 'coupure' else None
    periodes = []
    for date_evt, type_evt in evenements:
        if date_evt < debut or date_evt > fin:
            continue
        if type_evt == 'remise':
            if coupe_depuis:
                periodes.append((coupe_depuis, date_evt))
                coupe_depuis = None
        elif type_evt == 'coupure' and not coupe_depuis:
            coupe_depuis = date_evt
    if coupe_depuis:
        periodes.append((coupe_depuis, fin))
    return periodes


def tranches_decote(evenements, debut, fin):
    """Meme regle que calculer_decote_coupures : mois arrondis (30,4 j), un tarif
    par bloc complet de 3 mois, par periode de coupure."""
    total = 0
    for p_debut, p_fin in periodes_coupure(evenements, debut, fin):
        jours = (p_fin - p_debut).days
        if jours <= 0:
            continue
        total += int(round(jours / 30.4)) // 3
    return total


def du_annuel(annee, tarif, date_debut_gestion, evenements, prix_factures=None):
    """(montant du, tranches planifiees, tranches de decote) pour une annee.

    prix_factures : prix unitaires des tranches facturees de l'annee, une entree
    par tranche (quantite deja depliee), dans l'ordre des dates de facture.
    """
    planifiees = tranches_planifiees(annee, date_debut_gestion)
    if planifiees <= 0:
        return Decimal('0'), planifiees, 0
    debut = date(annee, 1, 1)
    if date_debut_gestion and date_debut_gestion.year == annee:
        debut = max(debut, date_debut_gestion)
    decote = min(planifiees, tranches_decote(evenements, debut, date(annee, 12, 31)))
    nb_dues = planifiees - decote
    prix = [Decimal(str(p)) for p in (prix_factures or []) if p][:nb_dues]
    du = sum(prix, Decimal('0')) + Decimal(str(tarif or 0)) * (nb_dues - len(prix))
    return du, planifiees, decote


def classer_point(du, report, paye, prevu):
    """Categorie + reste a payer (apres report et paiements) + surplus a reporter."""
    disponible = report + paye
    reste = max(Decimal('0'), du - disponible)
    surplus = max(Decimal('0'), disponible - du)
    if reste <= 0:
        categorie = COMPLET
    elif prevu >= reste:
        categorie = PREVU_COMPLET
    else:
        categorie = INCOMPLET
    return categorie, reste, surplus


def bilan_point(annee, tarif_par_annee, date_debut_gestion, evenements, paye_par_annee, prevu,
                prix_par_annee=None):
    """Bilan d'un point pour `annee`, report des annees precedentes inclus.

    tarif_par_annee : callable annee -> Decimal
    paye_par_annee  : dict annee -> Decimal (factures pointees)
    prevu           : Decimal, factures non pointees de `annee`
    prix_par_annee  : dict annee -> [prix unitaire par tranche facturee] (cf. du_annuel)
    """
    prix_par_annee = prix_par_annee or {}
    annees_payees = [a for a in paye_par_annee if a < annee]
    premiere = min(annees_payees) if annees_payees else annee
    if date_debut_gestion:
        premiere = max(premiere, date_debut_gestion.year)
    report = Decimal('0')
    for a in range(premiere, annee):
        du_a, _, _ = du_annuel(a, tarif_par_annee(a), date_debut_gestion, evenements, prix_par_annee.get(a))
        report = max(Decimal('0'), report + paye_par_annee.get(a, Decimal('0')) - du_a)

    tarif = tarif_par_annee(annee)
    du, planifiees, decote = du_annuel(annee, tarif, date_debut_gestion, evenements, prix_par_annee.get(annee))
    paye = paye_par_annee.get(annee, Decimal('0'))
    categorie, reste, surplus = classer_point(du, report, paye, prevu)
    return {
        'tarif': tarif,
        'tranches_planifiees': planifiees,
        'tranches_decote': decote,
        'du': du,
        'report': report,
        'paye': paye,
        'prevu': prevu,
        'reste': reste,
        'surplus': surplus,
        'manque_apres_prevu': max(Decimal('0'), reste - prevu),
        'categorie': categorie,
    }


def calculer_bilan_annuel(annee, points_par_ouvrage, modalite_map):
    """Bilan de tous les points d'eau (dict ouvrage_id -> [PointEau]).

    modalite_map : ouvrage_id -> ModaliteGestion active (ou sa date_debut).

    Trois requetes au total (factures, coupures) quel que soit le nombre de points.
    """
    from apps.billing.models import CoupureEau, PaiementForfaitaire
    from apps.billing.tarifs_forfaitaires import tarif_depuis_valeurs

    points = [(ouvrage_id, pe) for ouvrage_id, pes in points_par_ouvrage.items() for pe in pes]
    resultat = {
        'annee': annee,
        'lignes': [],
        'totaux': {c: {'nb': 0, 'du': Decimal('0'), 'paye': Decimal('0'), 'report': Decimal('0'),
                       'prevu': Decimal('0'), 'reste': Decimal('0'), 'manque_apres_prevu': Decimal('0')}
                   for c in CATEGORIES},
        'nb_points': 0,
        'total_du': Decimal('0'),
        'total_surplus': Decimal('0'),
    }
    if not points:
        return resultat
    point_ids = [pe.id for _, pe in points]

    paye = defaultdict(lambda: defaultdict(lambda: Decimal('0')))
    prevu = defaultdict(lambda: Decimal('0'))
    prix = defaultdict(lambda: defaultdict(list))
    factures = PaiementForfaitaire.objects.filter(
        point_eau_id__in=point_ids, date_facture__year__lte=annee,
    ).order_by('date_facture', 'created_at').values_list(
        'point_eau_id', 'date_facture', 'montant', 'numeroDiameX', 'baseDiameX', 'quantite', 'prix_unitaire',
    )
    for pe_id, date_facture, montant, numero, base, quantite, prix_unitaire in factures:
        if not date_facture:
            continue
        montant = Decimal(str(montant or 0))
        quantite = int(quantite or 0)
        if quantite > 0:
            pu = Decimal(str(prix_unitaire)) if prix_unitaire else montant / quantite
            prix[pe_id][date_facture.year].extend([pu] * quantite)
        if str(numero or '').strip() and str(base or '').strip():
            paye[pe_id][date_facture.year] += montant
        elif date_facture.year == annee:
            prevu[pe_id] += montant

    evenements = defaultdict(list)
    for pe_id, date_evt, type_evt in CoupureEau.objects.filter(
        point_eau_id__in=point_ids, date_evenement__lte=date(annee, 12, 31),
    ).order_by('date_evenement', 'created_at').values_list('point_eau_id', 'date_evenement', 'type_evenement'):
        evenements[pe_id].append((_as_date(date_evt), type_evt))

    cache_tarif = {}

    def _tarif(pe, a):
        cle = (pe.type_point_eau_id, pe.pourcentage_tarif, pe.tarifforfaitaire, a)
        if cle not in cache_tarif:
            cache_tarif[cle] = Decimal(str(tarif_depuis_valeurs(*cle) or 0))
        return cache_tarif[cle]

    for ouvrage_id, pe in points:
        modalite = modalite_map.get(ouvrage_id)
        # La map peut contenir des ModaliteGestion ou directement leur date de debut.
        date_debut = _as_date(modalite if isinstance(modalite, date) else getattr(modalite, 'date_debut', None))
        bilan = bilan_point(
            annee,
            lambda a, pe=pe: _tarif(pe, a),
            date_debut,
            evenements.get(pe.id, []),
            paye.get(pe.id, {}),
            prevu.get(pe.id, Decimal('0')),
            prix.get(pe.id, {}),
        )
        bilan.update({
            'point_eau_id': str(pe.id),
            'ouvrage_id': str(ouvrage_id),
            'point_eau_nom': pe.nomabonne or pe.code_point_eau or '-',
            'idxls': str(getattr(pe, 'idxls', '') or ''),
            'ouvrage_nom': pe.ouvrage.nom_ouvrage if pe.ouvrage_id and pe.ouvrage else '-',
            'date_debut_gestion': date_debut,
        })
        resultat['lignes'].append(bilan)
        tot = resultat['totaux'][bilan['categorie']]
        tot['nb'] += 1
        for cle in ('du', 'paye', 'report', 'prevu', 'reste', 'manque_apres_prevu'):
            tot[cle] += bilan[cle]
        resultat['nb_points'] += 1
        resultat['total_du'] += bilan['du']
        resultat['total_surplus'] += bilan['surplus']

    nb = resultat['nb_points']
    for tot in resultat['totaux'].values():
        tot['pct'] = (tot['nb'] * 200 + nb) // (2 * nb) if nb else 0
    resultat['lignes'].sort(key=lambda l: (CATEGORIES.index(l['categorie']), l['ouvrage_nom'], l['point_eau_nom']))
    return resultat
