"""Configuration serveur du mode Gestionnaire de Hydria Quest 3D (docs/HYDRIA_GESTIONNAIRE_SPEC.md §8.2).

Les constantes de jeu détaillées vivent côté client (manager/sim/constants.js) ; ce module ne garde que
ce dont le serveur a besoin pour valider un résultat et calculer étoiles, score et XP.
"""
import functools
import json
import math
from pathlib import Path

MANAGER_VERSION = "1.0.0"

MAPS_DIR = Path(__file__).resolve().parent / "static" / "serious_game" / "academy3d" / "manager" / "data" / "maps"
MAP_CODES = ("anjahambe", "ampasina", "vavatenina", "mahambo")

SCENARIOS = {
    "S1_premier_mois": dict(
        map="anjahambe", days=16, star_xp=15, rules=("s1_echeances", "s1_remises_tresorerie"), score_max=1000,
        titre="Premier mois de facturation", start_cash=1_500_000,
    ),
    "S2_saison_pannes": dict(
        map="ampasina", days=15, star_xp=20, rules=("s2_delai", "s2_preventif"), score_max=1000,
        titre="La saison des pannes", start_cash=1_200_000,
    ),
    "S3_pluies_pistes": dict(
        map="vavatenina", days=30, star_xp=25, rules=("s3_satisfaction", "s3_solde"), score_max=1000,
        titre="Pluies sur les pistes", start_cash=2_000_000,
    ),
    "S4_secteur_grandit": dict(
        map="mahambo", days=30, star_xp=30, rules=("s4_croissance", "s4_resultat"), score_max=1000,
        titre="Le secteur grandit", start_cash=2_500_000,
    ),
}
MAX_MANAGER_STARS = 3 * len(SCENARIOS)

DAY_REAL_S_X1 = 72
MAX_SPEED = 4
DURATION_TOLERANCE = 0.85
MIN_PLAYER_COMMANDS = 10

ALL_MANAGER_STARS_BONUS_XP = 50
MONTH_XP, MONTH_EXEMPLARY_XP, RANK_XP = 5, 10, 40
START_RATE_LIMIT_S, RUN_MAX_AGE_H = 8, 48
CAREER_STATE_MAX_BYTES = 262_144
CAREER_MIN_MONTH_INTERVAL_S = 450  # 30 j x 72 s / 4 x 0,85 = 459 s
CAREER_START_CASH = 2_000_000
CAREER_HISTORY_MAX = 120
MAX_COMMANDS_STORED = 2000
MAX_PLAYER_COMMANDS = 5000
EVENT_MAX = 500

ADVISORS = ("auto", "suggest", "off")

EVENT_KEYS = (
    "repairs", "rebreaks", "validated", "preventive", "restores", "late_restores",
    "cuts", "acquired", "deposits",
)
PCT_KPIS = (
    "recouvrement_pct", "recouvrement_kiosque_j5_pct", "recouvrement_volume_j15_pct",
    "satisfaction_pct", "disponibilite_pct",
)
AMOUNT_KPIS = ("tresorerie_debut", "tresorerie_fin", "recettes", "charges", "facture_total", "impayes")
SIGNED_KPIS = ("solde_mois",)
COUNT_KPIS = ("ouvrages_geres",)
KPI_AMOUNT_MAX = 10_000_000_000  # garde-fou : 10 milliards Ar
EVENT_SUBSIDY_MARGIN = 1_000_000  # subventions d'événement possibles (§3.7)

# Rangs de carrière (§7.2) : (rang, mois clôturés min, recouvrement moyen min, satisfaction moyenne min,
# ouvrages min, solde cumulé > 0 exigé)
CAREER_RANKS = (
    (2, 3, 70, None, 0, False),
    (3, 6, None, 65, 15, False),
    (4, 12, None, None, 30, True),
)
CAREER_RANK_TITLES = {
    1: "Responsable stagiaire",
    2: "Responsable de secteur",
    3: "Responsable de commune",
    4: "Chef de zone",
}
CAREER_MAX_RANK = 4

# Montant mensuel maximal par point (Ar) pour le potentiel facturable (§3.2) : borne haute du tirage.
BILLING_MAX_AR = {
    ("bp", "volume"): 80_000,
    ("bp", "forfait"): 6_300,
    ("bi", "volume"): 35_000,
    ("kiosque", "volume"): 60_000,
    ("bf", "forfait"): 25_000,
    ("pmh", "forfait"): 25_000,
    ("puits", "forfait"): 25_000,
}
BILLING_DEFAULT_MAX_AR = 80_000


def scenario_min_duration_ms(days):
    """Durée réelle minimale d'un scénario : jours x 72 s / vitesse max x tolérance."""
    return int(days * DAY_REAL_S_X1 * 1000 / MAX_SPEED * DURATION_TOLERANCE)


def map_path(code):
    return MAPS_DIR / f"{code}.json"


@functools.lru_cache(maxsize=8)
def map_limits(code):
    """Potentiel facturable mensuel maximal d'une carte (somme des groupes x montant maximal).

    Renvoie {"potentiel_mensuel": int, "ouvrages": int} ; potentiel 0 si la carte est absente
    (aucun contrôle de plafond n'est alors possible : le résultat est rejeté par prudence).
    """
    path = map_path(code)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"potentiel_mensuel": 0, "ouvrages": 0}
    total = 0
    ouvrages = data.get("ouvrages") or []
    for ouvrage in ouvrages:
        for group in ouvrage.get("groupes") or []:
            key = (str(group.get("kind")), str(group.get("billing")))
            count = max(0, int(group.get("count") or 0))
            total += count * BILLING_MAX_AR.get(key, BILLING_DEFAULT_MAX_AR)
    return {"potentiel_mensuel": total, "ouvrages": len(ouvrages)}


def billing_ceiling(code, days):
    """Plafond de facturation d'un scénario : potentiel mensuel x nombre de mois entamés."""
    return map_limits(code)["potentiel_mensuel"] * max(1, math.ceil(days / 30))


def scenarios_public():
    return {
        code: {"days": cfg["days"], "map": cfg["map"], "titre": cfg["titre"], "star_xp": cfg["star_xp"]}
        for code, cfg in SCENARIOS.items()
    }
