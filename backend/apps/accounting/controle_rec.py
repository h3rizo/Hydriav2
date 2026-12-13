"""Contrôle des numéros Rec des lignes DiameX importées.

Règle : dans un même fichier (base Access) et un même mois (DateM), un numéro Rec
n'apparaît qu'une seule fois. Exceptions :
- la catégorie 00BOOK, dont le Rec apparaît exactement 2 fois (ni 1, ni 3), et seulement
  sur des lignes 00BOOK ;
- les lignes split (PERS = 00SPLIT, ou libellé contenant « split », ex. « [196300 split 1/2] »)
  ont un Rec à décimales (12.1, 12.2...) : on compare la valeur
  exacte (`rec_exact`, 2 décimales : 22.01, 22.02), pas seulement la partie entière (`rec`) ;
- l'en-tête d'un split (PERS = 00SPLIT, Cat = 00PERS, Rec N.00) partage son Rec avec la ligne
  d'avance qu'il ventile (Cat = 00PERS, PERS = une personne) : cette paire de 2 lignes est valide.
"""
import calendar
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import Case, Count, DecimalField, F, Q, When
from django.db.models.functions import Cast, ExtractMonth, ExtractYear

CAT_BOOK = '00BOOK'
CAT_PERS = '00PERS'
PERS_SPLIT = '00SPLIT'
MAX_GROUPES = 300
CHAMP_CLE = DecimalField(max_digits=14, decimal_places=2)
CENTIEME = Decimal('0.01')


def rec_exact_depuis_access(valeur):
    """Valeur Rec d'Access (float, Decimal, texte) en Decimal à 2 décimales (22.01), ou None."""
    if valeur is None or valeur == '':
        return None
    try:
        valeur = Decimal(str(valeur).strip().replace(',', '.'))
        if not valeur.is_finite():
            return None
        return valeur.quantize(CENTIEME)
    except (InvalidOperation, ValueError):
        return None


def format_rec(valeur):
    """22 -> '22', 22.01 -> '22.01', 22.1 -> '22.10' (toujours 2 décimales hors entier)."""
    if valeur is None:
        return ''
    valeur = Decimal(valeur)
    if valeur == valeur.to_integral_value():
        return str(int(valeur))
    return str(valeur.quantize(CENTIEME))


MOT_SPLIT = 'split'
Q_SPLIT = Q(pers__iexact=PERS_SPLIT) | Q(description__icontains=MOT_SPLIT)


def est_split(pers, description=None):
    """Ligne split : PERS = 00SPLIT, ou libellé contenant « split » (ex. « [196300 split 1/2] »)."""
    return ((pers or '').strip().upper() == PERS_SPLIT
            or MOT_SPLIT in (description or '').lower())


def annoter_cle_rec(qs):
    """rec_cle = Rec exact pour les lignes split (si connu), sinon Rec entier."""
    return qs.annotate(rec_cle=Case(
        When(Q_SPLIT & Q(rec_exact__isnull=False), then=F('rec_exact')),
        default=Cast('rec', CHAMP_CLE),
        output_field=CHAMP_CLE,
    ))


def _compteurs():
    """Agrégats d'un groupe de même Rec : total, 00BOOK, en-têtes de split, avances de personne."""
    pers_renseigne = Q(pers__isnull=False) & ~Q(pers='') & ~Q(pers__iexact=PERS_SPLIT)
    return {
        'nb': Count('id'),
        'nb_book': Count('id', filter=Q(compte_code__iexact=CAT_BOOK)),
        'nb_entete': Count('id', filter=Q(compte_code__iexact=CAT_PERS, pers__iexact=PERS_SPLIT)),
        'nb_avance': Count('id', filter=Q(compte_code__iexact=CAT_PERS) & pers_renseigne),
    }


def groupe_valide(nb, nb_book, nb_entete, nb_avance):
    return ((nb == 1 and nb_book == 0)
            or (nb == 2 and nb_book == 2)
            or (nb == 2 and nb_entete == 1 and nb_avance == 1))


def _motif(rec, nb, nb_book):
    rec = format_rec(rec)
    if nb_book == 0:
        return f"Rec {rec} utilisé {nb} fois dans le mois (1 seule fois attendue)"
    if nb_book == nb:
        return f"Rec {rec} en 00BOOK : {nb} ligne(s) au lieu de 2"
    return (f"Rec {rec} partagé entre {nb_book} ligne(s) 00BOOK et "
            f"{nb - nb_book} autre(s) ligne(s)")


def groupes_rec_invalides(qs):
    """Groupes (fichier, année, mois, rec) qui ne respectent pas la règle, calculés en SQL."""
    return (
        annoter_cle_rec(qs.filter(rec__isnull=False, date_m__isnull=False))
        .annotate(annee=ExtractYear('date_m'), mois=ExtractMonth('date_m'))
        .values('fichier_source', 'annee', 'mois', 'rec_cle')
        .annotate(**_compteurs())
        .exclude(Q(nb=1, nb_book=0) | Q(nb=2, nb_book=2) | Q(nb=2, nb_entete=1, nb_avance=1))
        .order_by('-annee', '-mois', 'fichier_source', 'rec_cle')
    )


def anomalies_rec(qs, max_groupes=MAX_GROUPES):
    """Anomalies de numérotation Rec, avec les lignes concernées (limité à max_groupes groupes)."""
    groupes = list(groupes_rec_invalides(qs))
    total_groupes = len(groupes)
    groupes = groupes[:max_groupes]
    if not groupes:
        return {'groupes': [], 'total_groupes': 0, 'total_lignes': 0, 'tronque': False}

    # Lignes concernées : un filtre par (fichier, mois) sur le Rec entier (colonnes simples,
    # peu de conditions), puis tri exact par clé en Python.
    recs_par_mois = {}
    for g in groupes:
        recs_par_mois.setdefault((g['fichier_source'], g['annee'], g['mois']), set()).add(int(g['rec_cle']))
    filtre = Q()
    for (fichier, annee, mois), recs in recs_par_mois.items():
        dernier_jour = calendar.monthrange(annee, mois)[1]
        filtre |= Q(fichier_source=fichier, rec__in=sorted(recs),
                    date_m__range=(date(annee, mois, 1), date(annee, mois, dernier_jour)))

    lignes_par_cle = {}
    lignes = (annoter_cle_rec(qs.filter(rec__isnull=False))
              .filter(filtre)
              .only('id', 'fichier_source', 'rec', 'rec_exact', 'pers', 'date_m', 'description',
                    'compte_code', 'montant_in', 'montant_out', 'id_access', 'info', 'detail')
              .order_by('date_m', 'id'))
    for ligne in lignes:
        ligne.rec_affiche = format_rec(ligne.rec_cle)
        ligne.est_split = est_split(ligne.pers, ligne.description)
        cle = (ligne.fichier_source, ligne.date_m.year, ligne.date_m.month, Decimal(ligne.rec_cle))
        lignes_par_cle.setdefault(cle, []).append(ligne)

    resultat = []
    total_lignes = 0
    for g in groupes:
        cle = (g['fichier_source'], g['annee'], g['mois'], Decimal(g['rec_cle']))
        lignes_groupe = lignes_par_cle.get(cle, [])
        total_lignes += len(lignes_groupe)
        resultat.append({
            'fichier_source': g['fichier_source'],
            'mois': date(g['annee'], g['mois'], 1),
            'rec': format_rec(g['rec_cle']),
            'nb': g['nb'],
            'nb_book': g['nb_book'],
            'motif': _motif(g['rec_cle'], g['nb'], g['nb_book']),
            'lignes': lignes_groupe,
        })
    return {
        'groupes': resultat,
        'total_groupes': total_groupes,
        'total_lignes': total_lignes,
        'tronque': total_groupes > len(groupes),
    }


def rec_disponibles(entry, nb_trous=10):
    """Numéros Rec proposables pour une ligne : même fichier, même mois (DateM), la ligne exclue.

    - suivant : plus grand Rec (entier) du mois + 1 ;
    - trous : numéros entiers libres entre 1 et le maximum (les premiers) ;
    - book_seuls : pour une ligne 00BOOK, Rec portés par une seule ligne 00BOOK (à compléter en paire).
    Un Rec 00SPLIT (22.01, 22.02) occupe son numéro entier (22) pour les suggestions.
    """
    if not entry.date_m:
        return {'erreur': 'DateM manquante : impossible de déterminer le mois'}
    debut = entry.date_m.replace(day=1)
    fin = entry.date_m.replace(day=calendar.monthrange(entry.date_m.year, entry.date_m.month)[1])
    autres_qs = (type(entry).objects
                 .filter(fichier_source=entry.fichier_source, date_m__range=(debut, fin), rec__isnull=False)
                 .exclude(pk=entry.pk))
    usages = {row['rec']: row for row in autres_qs.values('rec').annotate(
        nb=Count('id'), nb_book=Count('id', filter=Q(compte_code__iexact=CAT_BOOK)))}
    maximum = max(usages) if usages else 0
    trous = [n for n in range(1, maximum) if n not in usages][:nb_trous]
    est_book = (entry.compte_code or '').strip().upper() == CAT_BOOK
    book_seuls = sorted(rec for rec, row in usages.items() if row['nb'] == 1 and row['nb_book'] == 1) if est_book else []

    split = est_split(entry.pers, entry.description)
    if entry.rec is None:
        actuel_valide = None
    else:
        cle = entry.rec_exact if (split and entry.rec_exact is not None) else Decimal(entry.rec)
        # Groupe de la ligne = les autres lignes de même Rec + la ligne elle-même
        meme_cle = annoter_cle_rec(autres_qs).filter(rec_cle=cle).aggregate(**_compteurs())
        cat_pers = (entry.compte_code or '').strip().upper() == CAT_PERS
        pers = (entry.pers or '').strip()
        actuel_valide = groupe_valide(
            meme_cle['nb'] + 1,
            meme_cle['nb_book'] + (1 if est_book else 0),
            meme_cle['nb_entete'] + (1 if cat_pers and split else 0),
            meme_cle['nb_avance'] + (1 if cat_pers and pers and not split else 0),
        )
    return {
        'fichier_source': entry.fichier_source,
        'mois': debut.strftime('%m/%Y'),
        'est_book': est_book,
        'est_split': split,
        'maximum': maximum,
        'suivant': maximum + 1,
        'trous': trous,
        'nb_trous_total': sum(1 for n in range(1, maximum) if n not in usages),
        'book_seuls': book_seuls[:nb_trous],
        'actuel_valide': actuel_valide,
    }
