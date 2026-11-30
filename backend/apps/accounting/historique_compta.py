"""
Logique pure (sans base de données) de l'import de la compta historique.
Utilisée par la commande `importer_compta_historique`.
"""
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

DATE_LIMITE = date(2025, 1, 1)  # l'historique s'arrête avant cette date

SITES = {'01': 'Vavatenina', '02': 'Fénérive', '03': 'Tana', '04': 'Fanainga'}
COMPTES_BP = {'748201', '748202', '748203'}  # 748204 = vente d'eau comptée en subvention

# Colonnes du GrandJournal (par nom d'en-tête normalisé)
COLONNES = {
    'piece': 'n°',
    'date': 'date',
    'compte': 'compte',
    'nom_compte': 'nom du compte',
    'libelle': 'libellé',
    'reste_libelle': 'reste libellé',
    'debit': 'débit',
    'credit': 'crédit',
    'client': 'client',
    'ouvrage': 'n° ouvrage',
    'pdo': 'n° pdo',
    'pointe': 'pointé',
    'date_facture': 'date facture',
    'annee_paiement': 'année paiement usagers',
}


def normaliser(texte):
    """Minuscule, sans accents ni ponctuation : pour comparer des noms."""
    if texte is None:
        return ''
    t = unicodedata.normalize('NFKD', str(texte))
    t = ''.join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r'[^a-z0-9]+', ' ', t).strip()


def classer_compte(compte):
    """-> (famille, site) pour un code compte."""
    compte = str(compte or '').strip()
    if compte.startswith('7074') and len(compte) == 6:
        return 'volume', SITES.get(compte[4:], '')
    if compte in COMPTES_BP:
        return 'bp', SITES.get(compte[4:], '')
    return 'autre', ''


def en_decimal(valeur):
    if valeur in (None, ''):
        return Decimal('0')
    try:
        return Decimal(str(valeur)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return Decimal('0')


def en_entier(valeur):
    if valeur in (None, ''):
        return None
    try:
        return int(float(valeur))
    except (TypeError, ValueError):
        return None


def en_date(valeur):
    if isinstance(valeur, datetime):
        return valeur.date()
    if isinstance(valeur, date):
        return valeur
    return None


def est_report_a_nouveau(libelle, reste_libelle=''):
    texte = normaliser(f"{libelle} {reste_libelle}")
    return 'report a nouveau' in texte


def extraire_mois_facture(libelle, reste_libelle=''):
    """Mois de facture cité dans le libellé, en date du 1er du mois, ou None.

    Exemples réels du grand journal :
      "Paiement facture d'eau 46 abonnés Vohilengo 2019 09"  -> 2019-09-01
      "Vente eau Ambatoharanana I  2021 83% pour Soakoja"    -> None (année seule, pas de mois)
      "Paiement forfaitaire 2020 Baongalava (reste à payer 0 Ar)" -> None

    Retourner None est sûr : l'import se rabat alors sur la colonne « Date facture »
    du fichier, puis sur la date de l'écriture.
    """
    # TODO(human): implémenter l'extraction du mois (voir docstring).
    return None


def cle_ouvrage(nom):
    """Clé de comparaison d'un nom d'ouvrage (sans le préfixe « Gestion »)."""
    n = normaliser(nom)
    for prefixe in ('gestion ', 'chantier ', 'rehab '):
        if n.startswith(prefixe):
            n = n[len(prefixe):]
    return n


def lire_ligne(valeurs, indices, ligne_excel):
    """Transforme une ligne du GrandJournal en dict, ou (None, motif) si rejetée.

    `indices` : dict clé logique -> position de colonne.
    """
    def val(cle):
        i = indices.get(cle)
        return valeurs[i] if i is not None and i < len(valeurs) else None

    d = en_date(val('date'))
    if d is None:
        return None, 'sans_date'
    if d >= DATE_LIMITE:
        return None, 'apres_2024'
    compte = str(val('compte') or '').strip()
    if not compte:
        return None, 'sans_compte'
    libelle = str(val('libelle') or '').strip()
    reste = str(val('reste_libelle') or '').strip()
    if est_report_a_nouveau(libelle, reste):
        return None, 'report_a_nouveau'

    famille, site = classer_compte(compte)
    mois = extraire_mois_facture(libelle, reste)
    if mois is None:
        df = en_date(val('date_facture'))
        mois = df.replace(day=1) if df else None

    return {
        'ligne_source': ligne_excel,
        'exercice': d.year,
        'numero_piece': en_entier(val('piece')),
        'date_ecriture': d,
        'compte': compte,
        'nom_compte': str(val('nom_compte') or '').strip()[:255],
        'famille': famille,
        'site': site,
        'libelle': libelle[:500],
        'reste_libelle': reste[:500],
        'debit': en_decimal(val('debit')),
        'credit': en_decimal(val('credit')),
        'client': str(val('client') or '').strip()[:255],
        'ancien_numero_ouvrage': en_entier(val('ouvrage')),
        'ancien_numero_pdo': en_entier(val('pdo')),
        'mois_facture': mois,
        'annee_paiement_usagers': en_entier(val('annee_paiement')),
        'pointe': bool(val('pointe')),
    }, None


def indices_colonnes(entetes):
    """Position des colonnes pour le GrandJournal récent ou l'archive 2017-2019."""
    par_nom = {}
    for i, h in enumerate(entetes):
        par_nom.setdefault(normaliser(h), i)
    alias = {
        'piece': ('n', 'n 1'),
        'libelle': ('libelle',), 'reste_libelle': ('reste libelle',),
        'debit': ('debit',), 'credit': ('credit',), 'ouvrage': ('n ouvrage',),
        'pdo': ('n pdo',), 'pointe': ('pointe',), 'date_facture': ('date facture',),
        'annee_paiement': ('annee paiement usagers',),
    }
    indices = {}
    for cle, nom in COLONNES.items():
        candidats = (normaliser(nom),) + alias.get(cle, ())
        indices[cle] = next((par_nom[n] for n in candidats if n in par_nom), None)
    manquantes = [c for c in ('date', 'compte', 'debit', 'credit', 'libelle') if indices[c] is None]
    if manquantes:
        raise ValueError(f"Colonnes obligatoires introuvables : {manquantes}")
    return indices
