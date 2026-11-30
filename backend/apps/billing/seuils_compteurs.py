"""Seuils par compteur de tete : proposition statistique et classement des periodes.

Module pur (aucun acces base de donnees, aucune dependance Django) pour rester
facile a tester. Les appelants convertissent leurs Decimal en float.

Principe : chaque compteur a un biais propre et stable. On mesure l'ecart signe
((tete - aval) / tete * 100) de chaque periode valide, on retient sa mediane comme
ecart de reference et on alerte seulement sur les RUPTURES par rapport a cette
reference (au-dela d'une tolerance fondee sur la dispersion du compteur).
"""
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median
from typing import List, Optional

# --- Categories -------------------------------------------------------------
STABLE = 'stable'
ECART_STRUCTUREL = 'ecart_structurel'
INSTABLE = 'instable'
A_REMPLACER = 'a_remplacer'
SAISIE_A_VERIFIER = 'saisie_a_verifier'
DONNEES_INSUFFISANTES = 'donnees_insuffisantes'
JAMAIS_RELEVE = 'jamais_releve'

CATEGORIES = [
    (STABLE, 'Stables'),
    (ECART_STRUCTUREL, 'Écart structurel'),
    (INSTABLE, 'Instables'),
    (DONNEES_INSUFFISANTES, 'Données insuffisantes'),
    (SAISIE_A_VERIFIER, 'Saisies à vérifier'),
    (A_REMPLACER, 'À remplacer ou réparer'),
    (JAMAIS_RELEVE, 'Jamais relevés'),
]
CATEGORIES_DESCRIPTIONS = {
    STABLE: "Écart régulier, proche de zéro",
    ECART_STRUCTUREL: "Écart de référence au-delà de ±15 % (ou de la valeur en L/point/j), mais régulier",
    INSTABLE: "Écart dispersé d'une période à l'autre",
    DONNEES_INSUFFISANTES: "Moins de 5 relevés valides",
    SAISIE_A_VERIFIER: "Saut aberrant ou volume aval négatif",
    A_REMPLACER: "Index figé ou compteur cassé",
    JAMAIS_RELEVE: "Aucun relevé enregistré",
}
# Categories pour lesquelles un seuil (reference + tolerance) a un sens.
CATEGORIES_AVEC_SEUIL = {STABLE, ECART_STRUCTUREL, INSTABLE, SAISIE_A_VERIFIER}
STATUTS_COMPTEUR_CASSE = ('en_panne', 'hors_service')

# --- Classements d'une periode ----------------------------------------------
NORME = 'norme'
RUPTURE_TETE = 'rupture_tete'
RUPTURE_AVAL = 'rupture_aval'
NON_EVALUABLE = 'non_evaluable'

CLASSEMENTS = [
    (NORME, 'Dans la norme du compteur'),
    (RUPTURE_TETE, 'Rupture – excès en tête (perte possible)'),
    (RUPTURE_AVAL, 'Rupture – excès en aval'),
    (NON_EVALUABLE, 'Non évaluable'),
]

# --- Parametres --------------------------------------------------------------
VOLUME_TETE_MIN = 0.1          # m3 : en dessous, l'index est considere fige
MIN_PERIODES_VALIDES = 4
TOLERANCE_MIN = 10.0           # points de %
DISPERSION_INSTABLE = 10.0     # au-dela : compteur instable
ECART_STRUCTUREL_MIN = 15.0    # |reference| au-dela : ecart structurel
FACTEUR_MAD = 1.4826           # MAD -> ecart-type equivalent
FACTEUR_VOLUME_JOUR_SUSPECT = 3.0
PLANCHER_M3_JOUR_DEFAUT = 0.3
AFFICHAGE_PLAFOND_POURCENT = 500.0


@dataclass
class Periode:
    """Une periode entre deux releves de compteur de tete."""
    date_fin: date
    jours: int
    volume_tete: float
    volume_aval: float
    a_verifier: bool = False   # marquee manuellement « saisie a verifier »
    nb_points: Optional[int] = None   # points d'eau en aval (pour les m3/point/jour)


@dataclass
class Seuil:
    categorie: str
    ecart_reference: Optional[float]
    tolerance: Optional[float]
    plancher_m3_jour: float = PLANCHER_M3_JOUR_DEFAUT
    valide: bool = False       # mode « valide » (sinon « propose »)


@dataclass
class Proposition:
    categorie: str
    ecart_reference: Optional[float] = None
    tolerance: Optional[float] = None
    dispersion: Optional[float] = None
    nb_periodes_valides: int = 0
    nb_periodes: int = 0
    alertes: List[str] = field(default_factory=list)
    ecart_reference_m3_point_jour: Optional[float] = None


def ecart_signe(volume_tete: float, volume_aval: float) -> Optional[float]:
    """Écart relatif signé (tête - aval) / tête, exprimé en pourcentage."""
    if volume_tete is None or volume_tete <= VOLUME_TETE_MIN:
        return None
    return (volume_tete - volume_aval) / volume_tete * 100.0


def calculer_ecart_l_point_jour(volume_tete: float, volume_aval: float, jours: int,
                                nb_points: Optional[int]) -> Optional[float]:
    """Écart tête moins aval en litres par point d'eau et par jour."""
    if not jours or jours <= 0 or not nb_points or nb_points <= 0:
        return None
    return (volume_tete - volume_aval) * 1000.0 / jours / nb_points


def rendement_brut(volume_tete: float, volume_aval: float) -> Optional[float]:
    """Rendement brut aval/tete en pourcentage ; None si la tete est inexploitable."""
    if volume_tete is None or volume_tete <= VOLUME_TETE_MIN:
        return None
    return volume_aval / volume_tete * 100.0


def calculer_rendement_cale(periode: Periode, categorie: str, borne_basse: Optional[float],
                            borne_haute: Optional[float]) -> dict:
    """Calcule le rendement relatif sans intervenir sur le classement officiel.

    La mesure et les bornes sont exprimees en L/point/jour.
    """
    if categorie not in (STABLE, ECART_STRUCTUREL) or borne_basse is None or borne_haute is None:
        return {
            'calable': False, 'offset_l_point_jour': None,
            'bande_basse_calee': None, 'bande_haute_calee': None,
            'ecart_l_point_jour_cale': None, 'volume_tete_cale': None,
            'rendement_cale': None,
        }

    nb_points = periode.nb_points or 0
    jours = max(periode.jours, 0)
    offset = max(0.0, -float(borne_basse))
    ecart_l_point_jour = calculer_ecart_l_point_jour(
        periode.volume_tete, periode.volume_aval, jours, nb_points,
    )
    tete_cale = periode.volume_tete + (offset * nb_points * jours / 1000.0)
    rendement_cale = rendement_brut(tete_cale, periode.volume_aval)
    return {
        'calable': True,
        'offset_l_point_jour': offset,
        'bande_basse_calee': float(borne_basse) + offset,
        'bande_haute_calee': float(borne_haute) + offset,
        'ecart_l_point_jour_cale': None if ecart_l_point_jour is None else ecart_l_point_jour + offset,
        'volume_tete_cale': tete_cale,
        'rendement_cale': rendement_cale,
    }


def dans_bande(mesure: Optional[float], borne_basse: Optional[float], borne_haute: Optional[float]) -> bool:
    """Teste l'inclusion dans une bande, avec ses bornes inclusives."""
    return (
        mesure is not None and borne_basse is not None and borne_haute is not None
        and float(borne_basse) <= float(mesure) <= float(borne_haute)
    )


def periode_valide(periode: Periode) -> bool:
    return (
        periode.volume_tete > VOLUME_TETE_MIN
        and periode.volume_aval >= 0
        and not periode.a_verifier
    )


def _dispersion(ecarts: List[float], mediane: float) -> float:
    return FACTEUR_MAD * median(abs(e - mediane) for e in ecarts)


def detecter_anomalies(periodes: List[Periode]) -> List[str]:
    """Signale (sans l'appliquer) un index fige ou des saisies suspectes."""
    alertes = []
    if any(p.volume_tete <= VOLUME_TETE_MIN and p.volume_aval > 0 for p in periodes):
        alertes.append(A_REMPLACER)

    par_jour = [p.volume_tete / p.jours for p in periodes if p.jours > 0 and p.volume_tete > VOLUME_TETE_MIN]
    mediane_jour = median(par_jour) if par_jour else None
    suspect = any(p.volume_aval < 0 for p in periodes)
    if mediane_jour:
        suspect = suspect or any(
            p.jours > 0 and p.volume_tete / p.jours > FACTEUR_VOLUME_JOUR_SUSPECT * mediane_jour
            for p in periodes
        )
    if suspect:
        alertes.append(SAISIE_A_VERIFIER)
    return alertes


def proposer_seuil(
    periodes: List[Periode],
    depuis: Optional[date] = None,
    jusqu_a: Optional[date] = None,
    statut_compteur: Optional[str] = None,
    seuils: Optional['SeuilsM3Jour'] = None,
) -> Proposition:
    """Calcule la categorie, l'ecart de reference et la tolerance d'un compteur.

    `depuis` (debut de periode) / `jusqu_a` (fin de periode) bornent la fenetre, par
    exemple pour repartir apres une reparation.

    Priorite des categories : jamais releve > a remplacer (index fige ou compteur casse) >
    saisie a verifier (saut aberrant, aval negatif) > donnees insuffisantes (< 5 releves
    valides, soit 4 periodes) > instable > ecart structurel > stable. L'ecart de reference et
    la tolerance sont calcules des que les donnees le permettent, meme si la categorie est
    « a remplacer » ou « saisie a verifier ».
    """
    seuils = seuils or SeuilsM3Jour()
    # `depuis` s'applique au DEBUT de la periode (une periode a cheval sur la date,
    # souvent perturbee par la reparation, est exclue) ; `jusqu_a` a sa fin.
    fenetre = [
        p for p in periodes
        if (depuis is None or p.date_fin - timedelta(days=p.jours) >= depuis)
        and (jusqu_a is None or p.date_fin <= jusqu_a)
    ]
    proposition = Proposition(categorie=JAMAIS_RELEVE, nb_periodes=len(fenetre))
    if not fenetre:
        if statut_compteur in STATUTS_COMPTEUR_CASSE:
            proposition.categorie = A_REMPLACER
            proposition.alertes = [A_REMPLACER]
        return proposition

    proposition.alertes = detecter_anomalies(fenetre)
    if statut_compteur in STATUTS_COMPTEUR_CASSE and A_REMPLACER not in proposition.alertes:
        proposition.alertes.insert(0, A_REMPLACER)
    valides = [p for p in fenetre if periode_valide(p)]
    proposition.nb_periodes_valides = len(valides)

    if len(valides) >= MIN_PERIODES_VALIDES:
        ecarts = [ecart_signe(p.volume_tete, p.volume_aval) for p in valides]
        reference = median(ecarts)
        dispersion = _dispersion(ecarts, reference)
        proposition.ecart_reference = reference
        proposition.dispersion = dispersion
        proposition.tolerance = max(2 * dispersion, TOLERANCE_MIN)
        par_point = [
            (p.volume_tete - p.volume_aval) / max(p.jours, 1) / p.nb_points
            for p in valides if p.nb_points
        ]
        if par_point:
            proposition.ecart_reference_m3_point_jour = median(par_point)

    if A_REMPLACER in proposition.alertes:
        proposition.categorie = A_REMPLACER
    elif SAISIE_A_VERIFIER in proposition.alertes:
        proposition.categorie = SAISIE_A_VERIFIER
    elif proposition.ecart_reference is None:
        proposition.categorie = DONNEES_INSUFFISANTES
    elif proposition.dispersion > DISPERSION_INSTABLE:
        proposition.categorie = INSTABLE
    elif abs(proposition.ecart_reference) > ECART_STRUCTUREL_MIN or (
        seuils.ecart_structurel_m3_point_jour
        and proposition.ecart_reference_m3_point_jour is not None
        and abs(proposition.ecart_reference_m3_point_jour) > seuils.ecart_structurel_m3_point_jour
    ):
        proposition.categorie = ECART_STRUCTUREL
    else:
        proposition.categorie = STABLE
    return proposition


def classer_periode(periode: Periode, seuil: Optional[Seuil]) -> str:
    """Classe une periode par rapport au seuil valide de son compteur.

    Une periode a volume de tete nul n'est JAMAIS « dans la norme ».
    """
    if (
        seuil is None
        or not seuil.valide
        or seuil.categorie not in CATEGORIES_AVEC_SEUIL
        or seuil.ecart_reference is None
        or seuil.tolerance is None
        or not periode_valide(periode)
    ):
        return NON_EVALUABLE

    ecart = ecart_signe(periode.volume_tete, periode.volume_aval)
    jours = max(periode.jours, 1)
    excedent_m3_jour = (ecart - seuil.ecart_reference) / 100.0 * periode.volume_tete / jours

    if ecart > seuil.ecart_reference + seuil.tolerance and excedent_m3_jour > seuil.plancher_m3_jour:
        return RUPTURE_TETE
    if ecart < seuil.ecart_reference - seuil.tolerance and abs(excedent_m3_jour) > seuil.plancher_m3_jour:
        return RUPTURE_AVAL
    return NORME


# --- Conclusions en m3/jour (4 niveaux) --------------------------------------
BON = 'bon'
ACCEPTABLE = 'acceptable'
INVESTIGUER = 'investiguer'
ANORMAL = 'anormal'

NIVEAUX = [
    (BON, 'Réseau bon'),
    (ACCEPTABLE, 'Écart acceptable'),
    (INVESTIGUER, 'À investiguer'),
    (ANORMAL, 'Écart anormal'),
    (NON_EVALUABLE, 'Non évaluable'),
]


@dataclass
class SeuilsM3Jour:
    """Seuils des conclusions, fixes d'apres les donnees de production (modifiables dans settings)."""
    plancher_m3_jour: float = 0.3          # en dessous : reseau bon
    acceptable_max_m3_jour: float = 1.0
    investiguer_max_m3_jour: float = 3.0
    acceptable_max_m3_point_jour: float = 0.10
    investiguer_max_m3_point_jour: float = 0.20
    ecart_structurel_m3_point_jour: float = 0.10   # « ou bien la valeur en m3/point/jour » (0 = ignore)


@dataclass
class Conclusion:
    niveau: str
    sens: str = ''                          # 'tete' (perte possible) ou 'aval'
    exces_m3_jour: Optional[float] = None   # ecart par rapport a la norme du compteur
    exces_m3_point_jour: Optional[float] = None


def m3_par_jour(volume: float, jours: int) -> Optional[float]:
    if volume is None or not jours or jours <= 0:
        return None
    return volume / jours


def m3_par_point_jour(volume: float, jours: int, nb_points: Optional[int]) -> Optional[float]:
    par_jour = m3_par_jour(volume, jours)
    if par_jour is None or not nb_points or nb_points <= 0:
        return None
    return par_jour / nb_points


def conclure_periode(periode: Periode, seuil: Optional[Seuil], nb_points: Optional[int] = None,
                     seuils: Optional[SeuilsM3Jour] = None) -> Conclusion:
    """Conclusion en 4 niveaux d'apres l'exces par rapport a la norme du compteur, en m3/jour.

    Reseau bon : dans la bande tolerée du compteur, ou exces <= plancher. Sinon le niveau
    depend de l'exces en m3/jour ET en m3/point d'eau/jour (le plus severe l'emporte).
    Sans seuil valide ou periode invalide : « non evaluable », jamais « bon ».
    """
    seuils = seuils or SeuilsM3Jour()
    if classer_periode(periode, seuil) == NON_EVALUABLE:
        return Conclusion(NON_EVALUABLE)

    ecart = ecart_signe(periode.volume_tete, periode.volume_aval)
    jours = max(periode.jours, 1)
    exces = (ecart - seuil.ecart_reference) / 100.0 * periode.volume_tete / jours
    exces_point = exces / nb_points if nb_points else None
    sens = 'tete' if exces > 0 else 'aval'
    hors_bande = abs(ecart - seuil.ecart_reference) > seuil.tolerance
    absolu = abs(exces)
    absolu_point = abs(exces_point) if exces_point is not None else 0.0

    if not hors_bande or absolu <= seuils.plancher_m3_jour:
        return Conclusion(BON, sens, exces, exces_point)
    if absolu <= seuils.acceptable_max_m3_jour and absolu_point < seuils.acceptable_max_m3_point_jour:
        niveau = ACCEPTABLE
    elif absolu <= seuils.investiguer_max_m3_jour and absolu_point < seuils.investiguer_max_m3_point_jour:
        niveau = INVESTIGUER
    else:
        niveau = ANORMAL
    return Conclusion(niveau, sens, exces, exces_point)


def explication_requise(classement: str) -> bool:
    """Seules les ruptures demandent une explication."""
    return classement in (RUPTURE_TETE, RUPTURE_AVAL)


def formater_pourcentage(valeur: Optional[float]) -> str:
    """Affichage plafonne : « > 500 % » au lieu de valeurs absurdes."""
    if valeur is None:
        return '-'
    if abs(valeur) > AFFICHAGE_PLAFOND_POURCENT:
        return ('> 500 %' if valeur > 0 else '< -500 %')
    return f"{valeur:.1f} %".replace('.', ',')
