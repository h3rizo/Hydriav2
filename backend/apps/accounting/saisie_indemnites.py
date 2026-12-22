"""Services de saisie des indemnités 621102 (abonné, fournisseur et libellé)."""
import unicodedata

from django.db import transaction
from django.db.models import Max

from apps.billing.models import Fournisseur


TYPES_INDEMNITE = frozenset({'RBF', 'PMH'})
TYPES_OUVRAGE_RBF = frozenset({'AEPG'})
TYPES_OUVRAGE_PMH = frozenset({'PMH', 'PPMH', 'FPMH'})


def normaliser_type_ouvrage(value):
    """Normalise un libellé de type d'ouvrage pour les règles métier."""
    normalized = unicodedata.normalize('NFKD', str(value or ''))
    normalized = ''.join(char for char in normalized if not unicodedata.combining(char))
    return ' '.join(normalized.upper().split())


def type_indemnite_attendu_pour_ouvrage(ouvrage):
    """Retourne le type d'indemnité imposé par le type d'ouvrage, si connu.

    AEPG utilise les points BF et donc RBF. PMH, PPMH et FPMH utilisent
    les points PMH et donc l'indemnité PMH. Les autres types conservent
    le comportement historique jusqu'à une règle métier plus précise.
    """
    if isinstance(ouvrage, str):
        nom_type = ouvrage
    else:
        type_ouvrage = getattr(ouvrage, 'type_ouvrage', None)
        nom_type = getattr(type_ouvrage, 'nom_type_ouvrage', '') if type_ouvrage else ''
    nom_type = normaliser_type_ouvrage(nom_type)
    if nom_type in TYPES_OUVRAGE_RBF:
        return 'RBF'
    if nom_type in TYPES_OUVRAGE_PMH:
        return 'PMH'
    return None


def normaliser_nom_abonne(value):
    """Normalise un nom pour la recherche, sans modifier le nom affiché."""
    normalized = unicodedata.normalize('NFKD', str(value or ''))
    normalized = ''.join(char for char in normalized if not unicodedata.combining(char))
    return ' '.join(normalized.casefold().split())


def _nom_propre(value):
    return ' '.join(str(value or '').split()).strip()


def _adresse_fournisseur(fournisseur):
    if fournisseur.adresse_fournisseur_id and fournisseur.adresse_fournisseur:
        return fournisseur.adresse_fournisseur.adresse or ''
    return fournisseur.adresse or ''


def type_indemnite_par_defaut(point_eau):
    """Déduit le type depuis l'ouvrage, puis depuis le point d'eau."""
    if point_eau and getattr(point_eau, 'ouvrage', None):
        attendu = type_indemnite_attendu_pour_ouvrage(point_eau.ouvrage)
        if attendu:
            return attendu
    type_nom = ''
    if point_eau and point_eau.type_point_eau:
        type_nom = point_eau.type_point_eau.nom_type or ''
    return 'PMH' if type_nom.strip().upper() == 'PMH' else 'RBF'


def composer_libelle_indemnite(nom_abonne, type_indemnite, point_eau, ouvrage=None):
    """Compose ``[abonné]_Indemnité RBF/PMH[IDXLS]_[Ouvrage]``."""
    type_indemnite = str(type_indemnite or '').strip().upper()
    if type_indemnite not in TYPES_INDEMNITE:
        raise ValueError('Type d’indemnité invalide : RBF ou PMH attendu.')
    nom_abonne = _nom_propre(nom_abonne)
    if not nom_abonne:
        raise ValueError('Le nom de l’abonné est obligatoire.')
    ouvrage = ouvrage or (point_eau.ouvrage if point_eau else None)
    if not point_eau or not ouvrage:
        raise ValueError('Le point d’eau et l’ouvrage sont obligatoires.')
    attendu = type_indemnite_attendu_pour_ouvrage(ouvrage)
    if attendu and type_indemnite != attendu:
        raise ValueError(
            f"Type d’indemnité incompatible avec l’ouvrage {ouvrage.nom_ouvrage} : "
            f"{attendu} est obligatoire."
        )
    return f'{nom_abonne}_Indemnité {type_indemnite}{point_eau.idxls}_{ouvrage.nom_ouvrage}'


def trouver_fournisseur_abonne(nom_abonne, ouvrage=None):
    """Retrouve un fournisseur par nom normalisé, sans en créer un."""
    nom_propre = _nom_propre(nom_abonne)
    if not nom_propre:
        return None

    queryset = Fournisseur.objects.select_related('adresse_fournisseur')
    candidats = list(queryset.filter(nom_fournisseur__iexact=nom_propre))
    if not candidats:
        cle = normaliser_nom_abonne(nom_propre)
        candidats = [
            fournisseur for fournisseur in queryset
            if normaliser_nom_abonne(fournisseur.nom_fournisseur) == cle
        ]
    if not candidats:
        return None

    # En cas de homonymes, privilégier le fournisseur rattaché à l'ouvrage.
    if ouvrage:
        cle_ouvrage = normaliser_nom_abonne(ouvrage.nom_ouvrage)
        correspondants = [
            fournisseur for fournisseur in candidats
            if normaliser_nom_abonne(_adresse_fournisseur(fournisseur)) == cle_ouvrage
        ]
        if correspondants:
            candidats = correspondants
    return candidats[0]


def prochain_idxls_disponible():
    """Prochain identifiant fournisseur selon la règle existante : max + 1."""
    maximum = Fournisseur.objects.aggregate(maximum=Max('idxls'))['maximum'] or 0
    candidat = int(maximum) + 1
    while Fournisseur.objects.filter(idxls=candidat).exists():
        candidat += 1
    return candidat


def resoudre_ou_creer_fournisseur_abonne(nom_abonne, ouvrage):
    """Retrouve ou crée le fournisseur abonné et retourne ``(fournisseur, created)``.

    La création est réservée aux appels explicites de résolution/enregistrement ;
    la validation du formulaire ne doit pas produire de effet de bord.
    """
    nom_propre = _nom_propre(nom_abonne)
    if not nom_propre:
        raise ValueError('Le nom de l’abonné est obligatoire.')
    if not ouvrage:
        raise ValueError('L’ouvrage est obligatoire pour créer le fournisseur abonné.')

    with transaction.atomic():
        fournisseur = trouver_fournisseur_abonne(nom_propre, ouvrage)
        if fournisseur:
            if fournisseur.idxls is None:
                fournisseur.idxls = prochain_idxls_disponible()
                fournisseur.save(update_fields=['idxls', 'updated_at'])
            return fournisseur, False

        fournisseur = Fournisseur.objects.create(
            idxls=prochain_idxls_disponible(),
            nom_fournisseur=nom_propre,
            adresse=ouvrage.nom_ouvrage,
            type_fournisseur='autre',
            actif=True,
        )
        return fournisseur, True
