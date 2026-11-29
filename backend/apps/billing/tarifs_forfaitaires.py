"""Tarifs forfaitaires : tarif plein par type de point d'eau (ConfigTarifForfaitaire) x
pourcentage deduit du type d'abonne (institutionnel 50 %, sinon 100 %), pour les points
marques ``PointEau.est_forfaitaire``.

``PointEau.tarifforfaitaire`` et ``pourcentage_tarif`` restent des valeurs calculees (montant en
Ar lu par les nombreuses pages existantes) ; elles sont maintenues a jour ici.
"""
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone


def _config_model():
    from .models import ConfigTarifForfaitaire
    return ConfigTarifForfaitaire


def tarif_plein(type_point_eau_id, date=None):
    """Tarif plein (Decimal) du type à la date donnée, ou None si aucun tarif configuré."""
    if not type_point_eau_id:
        return None
    date = date or timezone.localdate()
    config = (
        _config_model().objects
        .filter(type_point_eau_id=type_point_eau_id, date_debut__lte=date)
        .filter(Q(date_fin__isnull=True) | Q(date_fin__gte=date))
        .order_by('-date_debut')
        .first()
    )
    return config.tarif if config else None


def calculer_tarif(plein, pourcentage):
    """Montant (float, arrondi à l'Ar) = tarif plein x pourcentage / 100."""
    if plein is None or pourcentage is None:
        return None
    return float(round(Decimal(str(plein)) * Decimal(str(pourcentage)) / Decimal('100')))


def calculer_pourcentage(plein, tarif):
    """Pourcentage (Decimal, 4 décimales) correspondant à un montant ; None si impossible."""
    if plein is None or tarif is None or not Decimal(str(plein)):
        return None
    return (Decimal(str(tarif)) * Decimal('100') / Decimal(str(plein))).quantize(Decimal('0.0001'))


POURCENTAGE_PLEIN = Decimal('100.0000')
POURCENTAGE_INSTITUTIONNEL = Decimal('50.0000')


def pourcentage_pour_abonne(typeabonne):
    """Pourcentage du tarif plein selon le type d'abonne : institutionnel 50 %, sinon 100 %
    (prive, public et autres)."""
    from .types_abonne import INSTITUTIONNEL, normaliser
    return POURCENTAGE_INSTITUTIONNEL if normaliser(typeabonne) == INSTITUTIONNEL else POURCENTAGE_PLEIN


def pourcentage_applique(typeabonne, derogatoire=None):
    """Pourcentage retenu : la derogation du point si elle existe, sinon la regle du type d'abonne."""
    if derogatoire is not None:
        return Decimal(str(derogatoire)).quantize(Decimal('0.0001'))
    return pourcentage_pour_abonne(typeabonne)


def synchroniser_tarif_point(point_eau):
    """Rend coherents ``est_forfaitaire``, pourcentage et montant avant sauvegarde.

    Source de verite : la case oui/non ``est_forfaitaire``. Si oui, le pourcentage vient du type
    d'abonne (institutionnel 50 %, sinon 100 %), sauf derogation (``pourcentage_derogatoire``) ;
    le montant = tarif plein du type x pourcentage (sans tarif plein configure, le montant
    existant est conserve). Si non, montant et pourcentage sont vides (la derogation est gardee).

    Compatibilite : un code qui ecrit directement le montant (imports, anciens formulaires) sans
    toucher a la case la deduit (montant renseigne = oui). Champs differes : rien n'est modifie.
    """
    donnees = point_eau.__dict__
    requis = {'est_forfaitaire', 'tarifforfaitaire', 'pourcentage_tarif', 'type_point_eau_id', 'typeabonne',
              'pourcentage_derogatoire'}
    if not requis <= donnees.keys():
        return

    est = bool(donnees['est_forfaitaire'])
    tarif = donnees['tarifforfaitaire']
    case_modifiee = est != bool(getattr(point_eau, '_forfait_initial', est))
    if not case_modifiee:
        if point_eau._state.adding:
            est = est or tarif is not None or donnees['pourcentage_tarif'] is not None
        elif tarif != getattr(point_eau, '_tarif_initial', tarif):
            est = tarif is not None and tarif > 0
    point_eau.est_forfaitaire = est

    if not est:
        point_eau.tarifforfaitaire = None
        point_eau.pourcentage_tarif = None
        return

    pourcentage = pourcentage_applique(donnees['typeabonne'], donnees['pourcentage_derogatoire'])
    point_eau.pourcentage_tarif = pourcentage
    plein = tarif_plein(point_eau.type_point_eau_id)
    if plein is not None:
        point_eau.tarifforfaitaire = calculer_tarif(plein, pourcentage)


def appliquer_tarifs_forfaitaires(date=None, dry_run=False):
    """Recalcule pourcentage et ``tarifforfaitaire`` de tous les points a tarif forfaitaire.

    A lancer apres tout changement de ``ConfigTarifForfaitaire`` et chaque jour (un tarif peut
    entrer en vigueur a une date future). Idempotent. Retourne le nombre de points modifies.
    """
    from .models import PointEau

    date = date or timezone.localdate()
    modifies = 0
    couples = (
        PointEau.objects.filter(est_forfaitaire=True, type_point_eau__isnull=False)
        .values_list('type_point_eau_id', 'typeabonne', 'pourcentage_derogatoire').distinct()
    )
    plein_par_type = {}
    for type_id, typeabonne, derogatoire in couples:
        if type_id not in plein_par_type:
            plein_par_type[type_id] = tarif_plein(type_id, date)
        plein = plein_par_type[type_id]
        pourcentage = pourcentage_applique(typeabonne, derogatoire)
        groupe = PointEau.objects.filter(est_forfaitaire=True, type_point_eau_id=type_id)
        groupe = groupe.filter(typeabonne=typeabonne) if typeabonne else groupe.filter(typeabonne__isnull=True)
        groupe = (groupe.filter(pourcentage_derogatoire=derogatoire) if derogatoire is not None
                  else groupe.filter(pourcentage_derogatoire__isnull=True))
        a_corriger = groupe.exclude(pourcentage_tarif=pourcentage)
        modifies += a_corriger.count() if dry_run else a_corriger.update(pourcentage_tarif=pourcentage)
        if plein is None:
            continue
        nouveau = calculer_tarif(plein, pourcentage)
        a_modifier = groupe.exclude(tarifforfaitaire=nouveau)
        modifies += a_modifier.count() if dry_run else a_modifier.update(tarifforfaitaire=nouveau)
    return modifies


def derogation_depuis_post(post):
    """{'pourcentage_derogatoire': Decimal|None} si le formulaire l'envoie (vide = pas de derogation),
    {} s'il est absent ou invalide (valeur existante conservee)."""
    if 'pourcentage_derogatoire' not in post:
        return {}
    brut = str(post.get('pourcentage_derogatoire') or '').strip().replace(',', '.')
    if not brut:
        return {'pourcentage_derogatoire': None}
    try:
        valeur = Decimal(brut)
    except ArithmeticError:
        return {}
    if valeur < 0 or valeur > 1000:
        return {}
    return {'pourcentage_derogatoire': valeur.quantize(Decimal('0.0001'))}


def champs_tarif_depuis_post(post):
    """Champs de tarif a appliquer depuis un formulaire.

    Le formulaire envoie ``est_forfaitaire`` (oui/non). L'ancien champ ``tarifforfaitaire``
    (montant) reste accepte pour les formulaires non migres : la case en est deduite.
    Renvoie un dict utilisable en kwargs (creation) ou avec setattr (modification)."""
    if 'est_forfaitaire' in post:
        valeur = str(post.get('est_forfaitaire') or '').strip().lower()
        champs = {'est_forfaitaire': valeur in ('1', 'true', 'on', 'oui', 'yes')}
        champs.update(derogation_depuis_post(post))
        return champs
    brut = (post.get('tarifforfaitaire') or '').strip()
    try:
        return {'tarifforfaitaire': float(brut) if brut else None}
    except ValueError:
        return {}


# --- Historique : tarif d'un point d'eau pour une année donnée -----------------------------
import datetime as _dt
import time as _time

_CACHE_PLEIN = {}
_CACHE_TTL = 60  # secondes : un changement de ConfigTarifForfaitaire est vu partout en 1 min


def _tarif_plein_en_cache(type_point_eau_id, date):
    cle = (type_point_eau_id, date)
    entree = _CACHE_PLEIN.get(cle)
    maintenant = _time.monotonic()
    if entree and maintenant - entree[0] < _CACHE_TTL:
        return entree[1]
    plein = tarif_plein(type_point_eau_id, date)
    _CACHE_PLEIN[cle] = (maintenant, plein)
    return plein


def date_reference_annee(annee):
    """Date à laquelle on lit le tarif d'une année : fin d'année, bornée à aujourd'hui.

    Année en cours (ou future) = aujourd'hui ; année passée = 31 décembre, ce qui fige les
    montants prévus des années closes quand le tarif plein change ensuite."""
    aujourdhui = timezone.localdate()
    try:
        fin = _dt.date(int(annee), 12, 31)
    except (TypeError, ValueError):
        return aujourdhui
    return min(fin, aujourdhui)


def tarif_depuis_valeurs(type_point_eau_id, pourcentage, montant_actuel, annee=None):
    """Version de ``tarif_pour_annee`` pour des lignes ``values()`` (sans instance PointEau)."""
    if pourcentage is not None and type_point_eau_id:
        plein = _tarif_plein_en_cache(type_point_eau_id, date_reference_annee(annee))
        if plein is not None:
            return Decimal(str(calculer_tarif(plein, pourcentage)))
    return Decimal(str(montant_actuel)) if montant_actuel else Decimal('0.00')


def tarif_pour_annee(point_eau, annee=None):
    """Tarif forfaitaire (Decimal) d'un point d'eau pour l'année donnée.

    = tarif plein du type à la date de référence de l'année x pourcentage du point.
    Repli sur le montant stocké (``tarifforfaitaire``) si le point n'a pas de pourcentage ou si
    aucun tarif plein n'est configuré à cette date (aucun changement de comportement alors).
    Le pourcentage actuel est appliqué à toutes les années (son historique n'est pas suivi).
    """
    return tarif_depuis_valeurs(
        point_eau.type_point_eau_id, point_eau.pourcentage_tarif, point_eau.tarifforfaitaire, annee
    )
