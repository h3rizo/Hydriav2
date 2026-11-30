"""Types d'abonné d'un point d'eau et règles de compatibilité avec le type de point d'eau.

Particulier / Boutique : Kiosque uniquement.
Institutionnel         : BF, BP ou PMH (futur « Branchement » + PMH).
Privé / Public         : posés automatiquement à la migration (BP -> Privé, BF et PMH -> Public).

L'ancienne case ``estbranchementinstitutionnel`` est supprimée : Institutionnel est un type d'abonné.
"""
import unicodedata

PARTICULIER = 'particulier'
BOUTIQUE = 'boutique'
PRIVE = 'prive'
PUBLIC = 'public'
INSTITUTIONNEL = 'institutionnel'

CHOICES = [
    (PARTICULIER, 'Particulier'),
    (BOUTIQUE, 'Boutique'),
    (PRIVE, 'Privé'),
    (PUBLIC, 'Public'),
    (INSTITUTIONNEL, 'Institutionnel'),
]
VALEURS = tuple(code for code, _ in CHOICES)
LIBELLES = dict(CHOICES)


def libelle_abonne(code):
    """'prive' -> 'Privé' ; vide ou inconnu -> ''."""
    return LIBELLES.get(str(code or '').strip().lower(), '')

ABONNES_KIOSQUE = (PARTICULIER, BOUTIQUE)
# Noms normalisés : « BP » et « BF » seront fusionnés en « Branchement » en phase 2
TYPES_INSTITUTIONNELS = ('bp', 'bf', 'branchement', 'pmh')
ABONNES_BRANCHEMENT = (PRIVE, PUBLIC, INSTITUTIONNEL)
# Toujours Public
TYPES_PUBLICS = ('puits', 'potentiel')


def nom_normalise(nom_type):
    texte = unicodedata.normalize('NFKD', str(nom_type or '')).encode('ascii', 'ignore').decode('ascii')
    return texte.strip().lower()


def normaliser(valeur):
    """'Boutique ' -> 'boutique' ; valeur inconnue ou vide -> None."""
    code = nom_normalise(valeur)
    return code if code in VALEURS else None


def abonnes_autorises(nom_type):
    """Types d'abonné compatibles avec un type de point d'eau (tuple vide = aucun)."""
    nom = nom_normalise(nom_type)
    if nom == 'kiosque':
        return ABONNES_KIOSQUE
    if nom in ('bp', 'bf', 'branchement'):
        return ABONNES_BRANCHEMENT
    if nom == 'pmh':
        return (PUBLIC, INSTITUTIONNEL)
    if nom in TYPES_PUBLICS:
        return (PUBLIC,)
    return ()


# Valeur posée quand le type d'abonné est vide (ex-types : BP privé, BF et PMH publics).
# Pas de défaut pour « Branchement » (fusion BF/BP) : Privé ou Public doit être choisi.
PAR_DEFAUT = {'kiosque': PARTICULIER, 'bp': PRIVE, 'bf': PUBLIC, 'pmh': PUBLIC, 'puits': PUBLIC, 'potentiel': PUBLIC}


def abonne_par_defaut(nom_type):
    return PAR_DEFAUT.get(nom_normalise(nom_type))


def erreur_abonne(nom_type, typeabonne, obligatoire=False):
    """Message d'erreur si ``typeabonne`` est incompatible avec le type de point d'eau, sinon None.

    ``obligatoire`` : un type d'abonné vide est refusé pour les types qui en admettent un
    (Kiosque, Branchement, PMH). Sans type de point d'eau, aucune restriction."""
    code = normaliser(typeabonne)
    if not code and nom_type and obligatoire and abonnes_autorises(nom_type):
        return "Le type d'abonné est obligatoire pour ce type de point d'eau."
    if not code or not nom_type:
        return None
    if code in ABONNES_KIOSQUE:
        if nom_normalise(nom_type) != 'kiosque':
            return "Les types d'abonné Particulier et Boutique sont réservés aux kiosques."
    elif code == INSTITUTIONNEL:
        if nom_normalise(nom_type) not in TYPES_INSTITUTIONNELS:
            return "Le type d'abonné Institutionnel n'est autorisé que pour les types BF, BP ou PMH."
    elif code in (PRIVE, PUBLIC):
        nom = nom_normalise(nom_type)
        if code == PRIVE and nom not in ('bp', 'bf', 'branchement'):
            return "Le type d'abonné Privé n'est autorisé que pour les branchements."
        if code == PUBLIC and nom not in TYPES_INSTITUTIONNELS + TYPES_PUBLICS:
            return "Le type d'abonné Public n'est autorisé que pour les branchements, PMH, puits et potentiels."
    return None


def abonne_migration(nom_type, typeabonne, institutionnel):
    """Valeur de ``typeabonne`` à poser à la migration d'un point existant."""
    nom = nom_normalise(nom_type)
    ancien = normaliser(typeabonne)
    if nom == 'kiosque':
        return ancien if ancien in ABONNES_KIOSQUE else PARTICULIER
    if nom in ('bp', 'bf', 'branchement', 'pmh'):
        if institutionnel:
            return INSTITUTIONNEL
        return PRIVE if nom == 'bp' else PUBLIC
    if nom in TYPES_PUBLICS:
        return PUBLIC
    return None


# --- Ventilation des Branchements et PMH par type d'abonné (export ouvrages, stats par commune) -------
# (clé, libellé, types de point d'eau normalisés, type d'abonné), dans l'ordre d'affichage.
VENTILATION_ABONNE = [
    ('branchement_prive', 'Branchement privé', ('bp', 'bf', 'branchement'), PRIVE),
    ('branchement_public', 'Branchement public', ('bp', 'bf', 'branchement'), PUBLIC),
    ('branchement_institutionnel', 'Branchement institutionnel', ('bp', 'bf', 'branchement'), INSTITUTIONNEL),
    ('pmh_public', 'PMH public', ('pmh',), PUBLIC),
    ('pmh_institutionnel', 'PMH institutionnel', ('pmh',), INSTITUTIONNEL),
]
_REGEX_TYPES_VENTILATION = {
    ('bp', 'bf', 'branchement'): r'^\s*(BP|BF|Branchement)\s*$',
    ('pmh',): r'^\s*PMH\s*$',
}


def categorie_ventilation(nom_type, typeabonne):
    """Clé de VENTILATION_ABONNE d'un point (Branchement/PMH + type d'abonné), sinon None."""
    nom = nom_normalise(nom_type)
    abonne = normaliser(typeabonne)
    for cle, _libelle, types, code in VENTILATION_ABONNE:
        if nom in types and abonne == code:
            return cle
    return None


def q_ventilation(cle, prefixe=''):
    """Filtre ORM des points d'une catégorie de VENTILATION_ABONNE."""
    from django.db.models import Q
    for c, _libelle, types, code in VENTILATION_ABONNE:
        if c == cle:
            return Q(**{
                f'{prefixe}type_point_eau__nom_type__iregex': _REGEX_TYPES_VENTILATION[types],
                f'{prefixe}typeabonne': code,
            })
    raise ValueError(cle)


# --- Fusion BF + BP en « Branchement » : reclassement vers les anciennes catégories -----------------
# Les tableaux de bord, analyses et règles métier raisonnaient sur BF (public, forfait) et BP (privé,
# volume). Un « Branchement » est reclassé d'après son type d'abonné ; un institutionnel d'après sa
# modalité (tarif forfaitaire renseigné = ex-BF, sinon ex-BP, comme la règle du dashboard).
NOM_BRANCHEMENT = 'Branchement'


def est_branchement(nom_type):
    return nom_normalise(nom_type) == 'branchement'


def nom_legacy(nom_type, typeabonne=None, tarifforfaitaire=None):
    """'BF' ou 'BP' pour un Branchement (ou un BF/BP non encore fusionné) ; autres types inchangés."""
    nom = nom_normalise(nom_type)
    if nom not in ('branchement', 'bf', 'bp'):
        return (nom_type or '').strip()
    if nom != 'branchement':
        return nom.upper()
    abonne = normaliser(typeabonne)
    if abonne == PRIVE:
        return 'BP'
    if abonne == INSTITUTIONNEL:
        return 'BF' if (tarifforfaitaire or 0) > 0 else 'BP'
    return 'BF'


def q_legacy(categorie):
    """Filtre ORM sur les points dont l'ancienne catégorie est 'BP' ou 'BF' (types fusionnés ou non)."""
    from django.db.models import Q
    nom = 'type_point_eau__nom_type__iregex'
    branchement = Q(**{nom: r'^\s*Branchement\s*$'})
    forfait = Q(tarifforfaitaire__gt=0)
    if categorie == 'BP':
        return (Q(**{nom: r'^\s*BP\s*$'})
                | (branchement & (Q(typeabonne=PRIVE) | (Q(typeabonne=INSTITUTIONNEL) & ~forfait))))
    if categorie == 'BF':
        return (Q(**{nom: r'^\s*BF\s*$'})
                | (branchement & ~Q(typeabonne=PRIVE) & ~(Q(typeabonne=INSTITUTIONNEL) & ~forfait)))
    raise ValueError(categorie)


def case_nom_legacy(prefixe=''):
    """Expression ORM (Case) donnant le nom de type reclassé : 'BF'/'BP' pour un Branchement, sinon le nom."""
    from django.db.models import Case, CharField, F, Q, Value, When
    nom = f'{prefixe}type_point_eau__nom_type'
    return Case(
        When(Q(**{f'{nom}__iregex': r'^\s*Branchement\s*$', f'{prefixe}typeabonne': PRIVE}), then=Value('BP')),
        When(Q(**{f'{nom}__iregex': r'^\s*Branchement\s*$', f'{prefixe}typeabonne': INSTITUTIONNEL,
                  f'{prefixe}tarifforfaitaire__gt': 0}), then=Value('BF')),
        When(Q(**{f'{nom}__iregex': r'^\s*Branchement\s*$', f'{prefixe}typeabonne': INSTITUTIONNEL}), then=Value('BP')),
        When(Q(**{f'{nom}__iregex': r'^\s*Branchement\s*$'}), then=Value('BF')),
        default=F(nom), output_field=CharField(),
    )
