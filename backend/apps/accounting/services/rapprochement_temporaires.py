"""
Rapprochement des transactions temporaires avec les lignes déjà saisies directement dans DiameX.

Une transaction temporaire (DiameXTemporaire non exportée) est rapprochée d'une ligne BaseDiameX quand :
  - le mois est le même (DateM, ou DateRec si DateM est vide, de part et d'autre) ;
  - les montants In et Out sont égaux (à 1 Ar près) ;
  - les libellés se ressemblent au moins à `seuil` % (petites retouches tolérées).

Chaque ligne DiameX ne sert qu'une fois (affectation gloutonne par score décroissant) et une ligne déjà
reliée à une autre transaction temporaire (même numéro DiameX + Prog) est ignorée.

Appliquer un rapprochement fait comme un export : numéro Access + Prog reportés sur la transaction,
statut « exporte » (elle disparaît de la page) et pointage des objets Hydria d'origine.
"""
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from difflib import SequenceMatcher

from django.db.models import Q

SEUIL_DEFAUT = 80
TOLERANCE_MONTANT = 1.0
PREFIXE_LOT = 'RAPPROCHE_'


def normaliser_libelle(texte):
    """Minuscules, sans accents ni ponctuation ; « 36 000 » et « 36.000 » deviennent « 36000 »."""
    texte = unicodedata.normalize('NFKD', texte or '')
    texte = ''.join(c for c in texte if not unicodedata.combining(c)).lower()
    texte = re.sub(r'(?<=\d)[\s.,](?=\d{3}\b)', '', texte)  # \s couvre aussi les espaces insécables
    texte = re.sub(r'[^a-z0-9]+', ' ', texte)
    return ' '.join(texte.split())


def similarite(a, b):
    """Similarité 0..1 : le meilleur entre la comparaison directe et celle des mots triés (ordre libre)."""
    a, b = normaliser_libelle(a), normaliser_libelle(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    direct = SequenceMatcher(None, a, b).ratio()
    tries = SequenceMatcher(None, ' '.join(sorted(a.split())), ' '.join(sorted(b.split()))).ratio()
    return max(direct, tries)


def pourcentage(valeur):
    return int(Decimal(str(valeur * 100)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def _mois(obj):
    jour = obj.date_m or obj.date_rec
    return (jour.year, jour.month) if jour else None


def _montant(valeur):
    return int(round(float(valeur or 0)))


def _cle(obj):
    return (_mois(obj), _montant(obj.montant_in), _montant(obj.montant_out))


def _libelles_transaction(transaction):
    """Libellés possibles côté Hydria : la description, et pour une avance le libellé généré à l'export."""
    libelles = [transaction.description or '']
    if transaction.type_transaction == 'avance':
        montant = int(transaction.montant_out or transaction.montant_in or 0)
        montant_formate = f"{montant:,}".replace(',', ' ')
        surnom = (transaction.pers or '').strip()
        libelles.append(f"Avance_{surnom}_{montant_formate}Ar" if surnom else f"Avance_{montant_formate}Ar")
    return [lib for lib in libelles if lib.strip()]


def _bornes_mois(mois):
    debut = date(mois[0], mois[1], 1)
    fin = date(mois[0] + (mois[1] == 12), mois[1] % 12 + 1, 1)
    return debut, fin


def _lignes_deja_reliees():
    """(numéro Access, Prog) déjà portés par une transaction temporaire."""
    from apps.accounting.models import DiameXTemporaire
    return {
        (str(id_diamex).strip(), (prog or '').strip())
        for id_diamex, prog in DiameXTemporaire.objects.exclude(id_diamex__isnull=True)
        .exclude(id_diamex='').values_list('id_diamex', 'prog')
    }


def lignes_candidates(transactions, progs_autorises=None):
    """
    Lignes BaseDiameX de même mois et même montant, indexées par (mois, in, out).
    `progs_autorises` : None = toutes les bases, sinon liste des Prog visibles par l'utilisateur.
    """
    from apps.accounting.models import BaseDiameX

    cles = {_cle(t) for t in transactions}
    cles = {c for c in cles if c[0] and (c[1] or c[2])}
    if not cles:
        return {}

    filtre_mois = Q()
    for mois in {c[0] for c in cles}:
        debut, fin = _bornes_mois(mois)
        filtre_mois |= Q(date_m__gte=debut, date_m__lt=fin) | Q(
            date_m__isnull=True, date_rec__gte=debut, date_rec__lt=fin)

    montants = {c[1] for c in cles} | {c[2] for c in cles}
    montants.discard(0)
    filtre_montant = Q()
    for montant in montants:
        filtre_montant |= Q(montant_in__gte=montant - TOLERANCE_MONTANT, montant_in__lte=montant + TOLERANCE_MONTANT)
        filtre_montant |= Q(montant_out__gte=montant - TOLERANCE_MONTANT, montant_out__lte=montant + TOLERANCE_MONTANT)

    qs = BaseDiameX.objects.filter(filtre_mois & filtre_montant).only(
        'id', 'id_access', 'fichier_source', 'prog', 'date_m', 'date_rec', 'description',
        'montant_in', 'montant_out', 'compte_code', 'journal_code')
    if progs_autorises is not None:
        qs = qs.filter(prog__in=list(progs_autorises))

    deja_reliees = _lignes_deja_reliees()
    index = defaultdict(list)
    for ligne in qs:
        if (str(ligne.id_access), (ligne.prog or '').strip()) in deja_reliees:
            continue
        cle = _cle(ligne)
        if cle in cles:
            index[cle].append(ligne)
    return index


def proposer_rapprochements(transactions, seuil=SEUIL_DEFAUT, progs_autorises=None):
    """
    Liste de propositions {transaction, ligne, score (0..1), alternatives}, triée par score décroissant.
    Une transaction et une ligne DiameX n'apparaissent qu'une fois.
    """
    transactions = list(transactions)
    index = lignes_candidates(transactions, progs_autorises)
    seuil_ratio = seuil / 100

    paires = []
    nb_candidats = defaultdict(int)
    for transaction in transactions:
        libelles = _libelles_transaction(transaction)
        for ligne in index.get(_cle(transaction), []):
            score = max((similarite(lib, ligne.description) for lib in libelles), default=0.0)
            if score >= seuil_ratio:
                paires.append((score, transaction, ligne))
                nb_candidats[transaction.id] += 1

    paires.sort(key=lambda p: (-p[0], p[1].id, p[2].id))
    prises_t, prises_l, propositions = set(), set(), []
    for score, transaction, ligne in paires:
        if transaction.id in prises_t or ligne.id in prises_l:
            continue
        prises_t.add(transaction.id)
        prises_l.add(ligne.id)
        propositions.append({
            'transaction': transaction,
            'ligne': ligne,
            'score': score,
            'alternatives': nb_candidats[transaction.id] - 1,
        })
    return propositions


def verifier_paire(transaction, ligne, deja_reliees=None):
    """Contrôle serveur avant application : None si la paire est acceptable, sinon le motif du refus."""
    if transaction.statut == 'exporte':
        return 'transaction déjà exportée'
    if _mois(transaction) != _mois(ligne):
        return 'mois différent'
    if abs(float(transaction.montant_in or 0) - float(ligne.montant_in or 0)) > TOLERANCE_MONTANT or \
            abs(float(transaction.montant_out or 0) - float(ligne.montant_out or 0)) > TOLERANCE_MONTANT:
        return 'montant différent'
    if deja_reliees is None:
        deja_reliees = _lignes_deja_reliees()
    if (str(ligne.id_access), (ligne.prog or '').strip()) in deja_reliees:
        return 'ligne DiameX déjà reliée à une autre transaction'
    return None


def appliquer_rapprochement(transaction, ligne, lot=None):
    """Relie la transaction à la ligne DiameX (comme un export) et pointe les objets d'origine."""
    from apps.accounting.pointage_export import pointer_transaction

    lot = lot or f"{PREFIXE_LOT}{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    transaction.id_diamex = str(ligne.id_access)
    transaction.prog = ligne.prog or transaction.prog
    transaction.statut = 'exporte'
    transaction.export_batch = lot
    transaction.save(update_fields=['id_diamex', 'prog', 'statut', 'export_batch'])
    return pointer_transaction(transaction, ligne.id_access, transaction.prog)
