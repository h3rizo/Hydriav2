"""Règles serveur du mode Gestionnaire (docs/HYDRIA_GESTIONNAIRE_SPEC.md §7.3, §8.3, §8.4).

- La graine d'un scénario est tirée par le serveur ; le client simule, le serveur valide la vraisemblance.
- Les étoiles et le score sont recalculés ici à partir des indicateurs envoyés.
- XP : étoiles nouvellement gagnées, pratique et clôtures de mois dans l'enveloppe quotidienne
  partagée avec le mode Terrain, jalons de rang uniques. Trésorerie et score ne donnent jamais d'XP.
"""
import json
import math
import random
from datetime import timedelta

from django.db import transaction
from django.db.models import Sum
from django.http import Http404
from django.utils import timezone

from . import game3d_manager as cfgmod
from .game3d_levels import PRACTICE_DAILY_CAP
from .game3d_services import Game3DError, Game3DRateLimited, _today_range, compute_practice_xp, popcount
from .models import (
    GameRun,
    ManagerCareer,
    ManagerCareerMonth,
    ManagerScenarioBest,
    ManagerScenarioRun,
    QuizBadge,
    QuizUserBadge,
    QuizUserProgress,
)
from .quiz_services import calculate_level, get_or_create_user_progress, get_progress_to_next_level

_rng = random.SystemRandom()


# ---------------------------------------------------------------------------
# Outils
# ---------------------------------------------------------------------------

def _int_or_none(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(round(value))
    return None


def _clamp_int(value, low, high):
    number = _int_or_none(value)
    if number is None:
        number = low
    return max(low, min(high, number))


def _state_size(state):
    return len(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def practice_done_today(user):
    """XP de pratique gagnée aujourd'hui sur les deux modes, et clés déjà pratiquées.

    Clés : ("terrain", niveau), ("gestion", scénario), ("carriere", None).
    """
    day_start, day_end = _today_range()
    total = 0
    keys = set()
    terrain = GameRun.objects.filter(user=user, finished_at__gte=day_start, finished_at__lt=day_end)
    total += terrain.aggregate(total=Sum("xp_pratique"))["total"] or 0
    keys.update(("terrain", level) for level in terrain.filter(xp_pratique__gt=0).values_list("level", flat=True))
    scenarios = ManagerScenarioRun.objects.filter(user=user, finished_at__gte=day_start, finished_at__lt=day_end)
    total += scenarios.aggregate(total=Sum("xp_pratique"))["total"] or 0
    keys.update(("gestion", code) for code in scenarios.filter(xp_pratique__gt=0).values_list("scenario", flat=True))
    months = ManagerCareerMonth.objects.filter(career__user=user, closed_at__gte=day_start, closed_at__lt=day_end)
    month_xp = months.aggregate(total=Sum("xp_pratique"))["total"] or 0
    total += month_xp
    if month_xp:
        keys.add(("carriere", None))
    return total, keys


def _apply_xp(progress, xp):
    progress = QuizUserProgress.objects.select_for_update().get(pk=progress.pk)
    progress.total_xp += xp
    progress.level = calculate_level(progress.total_xp)
    progress.last_activity_date = timezone.localdate()
    progress.save(update_fields=["total_xp", "level", "last_activity_date", "updated_at"])
    return progress


def _award_badges(user, codes):
    earned = []
    if not codes:
        return earned
    for badge in QuizBadge.objects.filter(code__in=codes, actif=True):
        _, created = QuizUserBadge.objects.get_or_create(user=user, badge=badge)
        if created:
            earned.append(badge)
    return earned


def _badges_json(badges):
    return [{"code": b.code, "nom": b.nom, "icon": b.icon} for b in badges]


# ---------------------------------------------------------------------------
# Étoiles et score (fonctions pures)
# ---------------------------------------------------------------------------

def _rule_ok(rule, kpis, events):
    k = kpis or {}
    e = events or {}

    def num(source, key, default=0):
        value = source.get(key)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default

    if rule == "s1_echeances":
        return num(k, "recouvrement_kiosque_j5_pct") >= 80 and num(k, "recouvrement_volume_j15_pct") >= 70
    if rule == "s1_remises_tresorerie":
        return num(e, "late_restores", 1) == 0 and num(k, "tresorerie_fin") >= num(k, "tresorerie_debut")
    if rule == "s2_delai":
        return num(e, "repairs") >= 1 and num(k, "delai_reparation_h", 10_000) <= 36
    if rule == "s2_preventif":
        repairs = num(e, "repairs")
        return (
            num(e, "preventive") >= 3 and num(e, "rebreaks", 1) == 0
            and repairs >= 1 and num(e, "validated") >= repairs
        )
    if rule == "s3_satisfaction":
        return num(k, "satisfaction_pct") >= 65
    if rule == "s3_solde":
        return num(k, "solde_mois", -1) >= 0
    if rule == "s4_croissance":
        return num(e, "acquired") >= 3 and num(k, "satisfaction_pct") >= 60
    if rule == "s4_resultat":
        return num(k, "solde_mois", -1) >= 300_000 and num(k, "recouvrement_pct") >= 75
    return False


def compute_manager_stars(scenario_cfg, kpis, events, player_commands, completed):
    """Masque d'étoiles : bit0 terminé ; bit1 et bit2 règles du scénario (+ au moins 10 ordres du joueur)."""
    if not completed:
        return 0
    mask = 0b001
    if (player_commands or 0) < cfgmod.MIN_PLAYER_COMMANDS:
        return mask
    rule2, rule3 = scenario_cfg["rules"]
    if _rule_ok(rule2, kpis, events):
        mask |= 0b010
    if _rule_ok(rule3, kpis, events):
        mask |= 0b100
    return mask


def compute_manager_score(kpis, advisor):
    """Score 0 à 1 000 : recouvrement 35 %, satisfaction 30 %, disponibilité 20 %, finances 15 % ; x0,9 en auto."""
    k = kpis or {}

    def pct(key):
        value = k.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return 0.0
        return max(0.0, min(100.0, float(value))) / 100.0

    facture = k.get("facture_total") if isinstance(k.get("facture_total"), (int, float)) else 0
    solde = k.get("solde_mois") if isinstance(k.get("solde_mois"), (int, float)) else 0
    finances = max(0.0, min(1.0, float(solde) / float(facture))) if facture and facture > 0 else 0.0
    raw = 0.35 * pct("recouvrement_pct") + 0.30 * pct("satisfaction_pct") + 0.20 * pct("disponibilite_pct") + 0.15 * finances
    score = raw * 1000 * (0.9 if advisor == "auto" else 1.0)
    return max(0, min(1000, int(math.floor(score + 0.5))))


# ---------------------------------------------------------------------------
# Validation des indicateurs
# ---------------------------------------------------------------------------

def clean_kpis(raw):
    """Indicateurs normalisés (entiers) ou None si un champ est hors bornes ou d'un mauvais type."""
    if not isinstance(raw, dict):
        return None
    kpis = {}
    for key in cfgmod.PCT_KPIS:
        if key not in raw:
            continue
        value = _int_or_none(raw.get(key))
        if value is None or not 0 <= value <= 100:
            return None
        kpis[key] = value
    for key in cfgmod.AMOUNT_KPIS:
        if key not in raw:
            continue
        value = _int_or_none(raw.get(key))
        if value is None or abs(value) > cfgmod.KPI_AMOUNT_MAX:
            return None
        if value < 0 and not key.startswith("tresorerie"):
            return None
        kpis[key] = value
    for key in cfgmod.SIGNED_KPIS:
        if key not in raw:
            continue
        value = _int_or_none(raw.get(key))
        if value is None or abs(value) > cfgmod.KPI_AMOUNT_MAX:
            return None
        kpis[key] = value
    for key in cfgmod.COUNT_KPIS:
        if key not in raw:
            continue
        value = _int_or_none(raw.get(key))
        if value is None or not 0 <= value <= 1000:
            return None
        kpis[key] = value
    delay = raw.get("delai_reparation_h")
    if delay is not None:
        value = _int_or_none(delay)
        if value is None or not 0 <= value <= 24 * 60:
            return None
        kpis["delai_reparation_h"] = value
    return kpis


def clean_events(raw):
    raw = raw if isinstance(raw, dict) else {}
    return {key: _clamp_int(raw.get(key), 0, cfgmod.EVENT_MAX) for key in cfgmod.EVENT_KEYS}


def scenario_kpis_reason(scenario_cfg, kpis):
    """Raison de rejet des indicateurs d'un scénario, ou "" s'ils sont plausibles."""
    if kpis is None:
        return "kpis_invalides"
    ceiling = cfgmod.billing_ceiling(scenario_cfg["map"], scenario_cfg["days"])
    facture = kpis.get("facture_total", 0)
    recettes = kpis.get("recettes", 0)
    debut = kpis.get("tresorerie_debut")
    fin = kpis.get("tresorerie_fin")
    if facture > ceiling:
        return "kpis_invalides"
    if recettes > facture + ceiling:  # factures du scénario + impayés initiaux (bornés par le potentiel)
        return "kpis_invalides"
    if debut is not None and debut != scenario_cfg["start_cash"]:
        return "kpis_invalides"
    if debut is not None and fin is not None and fin > debut + recettes + cfgmod.EVENT_SUBSIDY_MARGIN:
        return "kpis_invalides"
    return ""


# ---------------------------------------------------------------------------
# Scénarios
# ---------------------------------------------------------------------------

def _total_manager_stars(user):
    masks = ManagerScenarioBest.objects.filter(
        user=user, scenario__in=list(cfgmod.SCENARIOS.keys()),
    ).values_list("best_stars_mask", flat=True)
    return sum(popcount(mask) for mask in masks)


def get_manager_bests(user):
    return {
        best.scenario: {
            "stars_mask": best.best_stars_mask,
            "best_score": best.best_score,
            "completed": bool(best.runs_completed or best.best_stars_mask & 1),
        }
        for best in ManagerScenarioBest.objects.filter(user=user, scenario__in=list(cfgmod.SCENARIOS.keys()))
    }


def start_scenario_run(user, scenario):
    cfg = cfgmod.SCENARIOS.get(scenario)
    if cfg is None:
        raise Game3DError("scenario_inconnu")
    last = ManagerScenarioRun.objects.filter(user=user).order_by("-started_at").only("started_at").first()
    if last:
        elapsed = (timezone.now() - last.started_at).total_seconds()
        if elapsed < cfgmod.START_RATE_LIMIT_S:
            raise Game3DRateLimited(math.ceil(cfgmod.START_RATE_LIMIT_S - elapsed))
    return ManagerScenarioRun.objects.create(
        user=user,
        scenario=scenario,
        scenario_version=cfgmod.MANAGER_VERSION,
        map_code=cfg["map"],
        seed=_rng.randint(1, 2**31 - 1),
    )


def award_manager_badges(user, scenario, stars_mask, total_stars):
    codes = []
    if scenario == "S1_premier_mois" and stars_mask & 0b001:
        codes.append("gestion_premier_mois")
    if scenario == "S1_premier_mois" and stars_mask & 0b010:
        codes.append("gestion_recouvrement")
    if total_stars >= cfgmod.MAX_MANAGER_STARS:
        codes.append("gestion_12_etoiles")
    return _award_badges(user, codes)


def _scenario_response(run, best, total_stars, progress, badges, already=False):
    return {
        "ok": True,
        "run_id": str(run.id),
        "scenario": run.scenario,
        "statut": run.statut,
        "already_processed": already,
        "rejected_reason": run.rejected_reason,
        "stars_mask": run.stars_mask,
        "new_stars_mask": run.new_stars_mask,
        "stars": [bool(run.stars_mask & (1 << bit)) for bit in range(3)],
        "score": run.score,
        "xp_gagne": run.xp_gagne,
        "xp_detail": {"etoiles": run.xp_etoiles, "pratique": run.xp_pratique, "bonus": run.xp_bonus},
        "total_xp": progress.total_xp,
        "level": progress.level,
        "level_progress": get_progress_to_next_level(progress.total_xp),
        "best": {
            "stars_mask": best.best_stars_mask if best else 0,
            "best_score": best.best_score if best else 0,
        },
        "total_stars": total_stars,
        "badges": _badges_json(badges),
    }


def _close_without_reward(run, statut, reason=""):
    run.statut = statut
    run.rejected_reason = reason
    run.stars_mask = run.new_stars_mask = 0
    run.xp_etoiles = run.xp_pratique = run.xp_bonus = run.xp_gagne = 0
    run.finished_at = timezone.now()
    run.rewards_processed = True
    run.save()


@transaction.atomic
def finalize_scenario_run(run_id, user, payload):
    try:
        run = ManagerScenarioRun.objects.select_for_update().get(id=run_id, user=user)
    except (ManagerScenarioRun.DoesNotExist, ValueError, TypeError):
        raise Http404("Partie introuvable")

    best = ManagerScenarioBest.objects.filter(user=user, scenario=run.scenario).first()
    progress = get_or_create_user_progress(user)
    if run.rewards_processed:
        return _scenario_response(run, best, _total_manager_stars(user), progress, [], already=True)

    if payload.get("scenario") != run.scenario:
        raise Game3DError("scenario_invalide")
    cfg = cfgmod.SCENARIOS[run.scenario]

    now = timezone.now()
    duration_ms = _clamp_int(payload.get("duration_ms"), 0, 7 * 24 * 3600 * 1000)
    run.client_duration_ms = duration_ms
    run.sim_days = _clamp_int(payload.get("sim_days"), 0, 1000)
    advisor = payload.get("advisor")
    run.advisor = advisor if advisor in cfgmod.ADVISORS else ""
    run.quality_tier = str(payload.get("quality_tier") or "")[:12]
    run.client_version = str(payload.get("client_version") or "")[:20]
    commands = payload.get("commands")
    run.commands = [c for c in commands if isinstance(c, list)][: cfgmod.MAX_COMMANDS_STORED] if isinstance(commands, list) else []
    events = clean_events(payload.get("events"))
    run.events = events
    kpis = clean_kpis(payload.get("kpis"))
    run.kpis = kpis or {}
    raw_commands = _int_or_none(payload.get("player_commands"))

    if now - run.started_at > timedelta(hours=cfgmod.RUN_MAX_AGE_H):
        _close_without_reward(run, "rejete", "partie_expiree")
        return _scenario_response(run, best, _total_manager_stars(user), progress, [])
    if not payload.get("completed"):
        _close_without_reward(run, "abandonne")
        return _scenario_response(run, best, _total_manager_stars(user), progress, [])

    elapsed_ms = (now - run.started_at).total_seconds() * 1000
    reason = ""
    if run.sim_days != cfg["days"]:
        reason = "jours_invalides"
    elif duration_ms < cfgmod.scenario_min_duration_ms(cfg["days"]):
        reason = "duree_trop_courte"
    elif duration_ms > elapsed_ms + 5000:
        reason = "duree_incoherente"
    elif raw_commands is None or not 0 <= raw_commands <= cfgmod.MAX_PLAYER_COMMANDS:
        reason = "commandes_invalides"
    else:
        reason = scenario_kpis_reason(cfg, kpis)
    if reason:
        _close_without_reward(run, "rejete", reason)
        return _scenario_response(run, best, _total_manager_stars(user), progress, [])

    run.player_commands = raw_commands
    mask = compute_manager_stars(cfg, kpis, events, raw_commands, True)
    run.score = compute_manager_score(kpis, run.advisor)

    best, _ = ManagerScenarioBest.objects.select_for_update().get_or_create(user=user, scenario=run.scenario)
    stars_before = _total_manager_stars(user)
    new_mask = mask & ~best.best_stars_mask & 0b111
    run.stars_mask, run.new_stars_mask = mask, new_mask
    run.xp_etoiles = popcount(new_mask) * cfg["star_xp"]

    done_today, practiced = practice_done_today(user)
    run.xp_pratique = compute_practice_xp(0, done_today, ("gestion", run.scenario) in practiced)

    best.best_stars_mask |= mask
    if run.score >= best.best_score:
        best.best_score = run.score
        best.best_kpis = kpis
    best.runs_completed += 1
    if best.first_completed_at is None:
        best.first_completed_at = now
    best.save()

    total_stars = _total_manager_stars(user)
    run.xp_bonus = cfgmod.ALL_MANAGER_STARS_BONUS_XP if stars_before < cfgmod.MAX_MANAGER_STARS <= total_stars else 0
    run.xp_gagne = run.xp_etoiles + run.xp_pratique + run.xp_bonus
    progress = _apply_xp(progress, run.xp_gagne)
    badges = award_manager_badges(user, run.scenario, best.best_stars_mask, total_stars)

    run.statut = "termine"
    run.finished_at = now
    run.rewards_processed = True
    run.save()
    return _scenario_response(run, best, total_stars, progress, badges)


# ---------------------------------------------------------------------------
# Carrière
# ---------------------------------------------------------------------------

def _career_json(career, include_state=True):
    data = {
        "map_code": career.map_code,
        "rank": career.rank,
        "rank_title": cfgmod.CAREER_RANK_TITLES.get(career.rank, ""),
        "month_index": career.month_index,
        "cash": career.cash,
        "revision": career.revision,
        "kpi_history": career.kpi_history or [],
        "last_saved_at": career.last_saved_at.isoformat() if career.last_saved_at else None,
    }
    if include_state:
        data["state"] = career.state or {}
        data["state_version"] = career.state_version
    return data


def load_career(user):
    career = ManagerCareer.objects.filter(user=user).first()
    if career is None:
        return {"ok": True, "exists": False, "career": None}
    return {"ok": True, "exists": True, "career": _career_json(career)}


def _check_state(state):
    if not isinstance(state, dict):
        raise Game3DError("etat_invalide")
    if _state_size(state) > cfgmod.CAREER_STATE_MAX_BYTES:
        raise Game3DError("etat_trop_gros", status=413)


def _summary_values(summary, career):
    summary = summary if isinstance(summary, dict) else {}
    cash = _int_or_none(summary.get("cash"))
    if cash is not None and abs(cash) <= cfgmod.KPI_AMOUNT_MAX:
        career.cash = cash
    map_code = summary.get("map_code")
    if map_code in cfgmod.MAP_CODES:
        career.map_code = map_code


@transaction.atomic
def save_career(user, state, revision, summary):
    _check_state(state)
    revision = _int_or_none(revision)
    if revision is None:
        raise Game3DError("revision_invalide")
    career = ManagerCareer.objects.select_for_update().filter(user=user).first()
    if career is None:
        if revision != 0:
            raise Game3DError("conflit", status=409, revision=0)
        career = ManagerCareer(user=user, cash=cfgmod.CAREER_START_CASH)
    elif revision != career.revision:
        raise Game3DError("conflit", status=409, revision=career.revision)
    career.state = state
    _summary_values(summary, career)
    career.revision += 1
    career.last_saved_at = timezone.now()
    career.save()
    return {"ok": True, "revision": career.revision}


def compute_career_rank(current_rank, history, ouvrages_geres):
    """Rang atteint d'après l'historique des mois de la carrière en cours (§7.2), sans jamais redescendre."""
    rank = current_rank
    months = len(history)

    def avg(key):
        values = [m.get(key) for m in history if isinstance(m.get(key), (int, float))]
        return sum(values) / len(values) if values else 0

    solde_cumule = sum(m.get("solde", 0) for m in history if isinstance(m.get("solde"), (int, float)))
    for target, min_months, min_recouvrement, min_satisfaction, min_ouvrages, need_positive in cfgmod.CAREER_RANKS:
        if rank >= target:
            continue
        if rank != target - 1:
            break
        if months < min_months:
            break
        if min_recouvrement is not None and avg("recouvrement") < min_recouvrement:
            break
        if min_satisfaction is not None and avg("satisfaction") < min_satisfaction:
            break
        if ouvrages_geres < min_ouvrages:
            break
        if need_positive and solde_cumule <= 0:
            break
        rank = target
    return min(rank, cfgmod.CAREER_MAX_RANK)


def is_exemplary_month(kpis):
    return (
        kpis.get("recouvrement_pct", 0) >= 80
        and kpis.get("satisfaction_pct", 0) >= 70
        and kpis.get("solde_mois", -1) >= 0
    )


def _month_response(career, month, progress, badges, new_rank=False, already=False):
    xp = month.xp_pratique + month.xp_rang
    return {
        "ok": True,
        "already_processed": already,
        "revision": career.revision,
        "month_index": month.month_index,
        "rank": career.rank,
        "rank_title": cfgmod.CAREER_RANK_TITLES.get(career.rank, ""),
        "new_rank": new_rank,
        "exemplary": month.exemplary,
        "xp_gagne": 0 if already else xp,
        "xp_detail": {"mois": month.xp_pratique, "rang": month.xp_rang},
        "total_xp": progress.total_xp,
        "level": progress.level,
        "level_progress": get_progress_to_next_level(progress.total_xp),
        "badges": _badges_json(badges),
    }


@transaction.atomic
def close_career_month(user, month_index, kpis, state, revision, summary=None):
    month_index = _int_or_none(month_index)
    revision = _int_or_none(revision)
    if month_index is None or revision is None:
        raise Game3DError("parametres_invalides")
    career = ManagerCareer.objects.select_for_update().filter(user=user).first()
    if career is None:
        raise Game3DError("carriere_absente", status=404)
    progress = get_or_create_user_progress(user)

    existing = ManagerCareerMonth.objects.filter(career=career, month_index=month_index).first()
    if existing is not None:
        return _month_response(career, existing, progress, [], already=True)
    if month_index != career.month_index + 1:
        raise Game3DError("mois_invalide", status=409, month_index=career.month_index)
    now = timezone.now()
    if career.last_month_closed_at is not None:
        elapsed = (now - career.last_month_closed_at).total_seconds()
        if elapsed < cfgmod.CAREER_MIN_MONTH_INTERVAL_S:
            raise Game3DRateLimited(math.ceil(cfgmod.CAREER_MIN_MONTH_INTERVAL_S - elapsed))
    if revision != career.revision:
        raise Game3DError("conflit", status=409, revision=career.revision)
    cleaned = clean_kpis(kpis)
    if cleaned is None:
        raise Game3DError("kpis_invalides")
    _check_state(state)

    exemplary = is_exemplary_month(cleaned)
    done_today, _ = practice_done_today(user)
    month_xp = cfgmod.MONTH_EXEMPLARY_XP if exemplary else cfgmod.MONTH_XP
    month_xp = max(0, min(month_xp, PRACTICE_DAILY_CAP - done_today))

    history = list(career.kpi_history or [])
    ouvrages = cleaned.get("ouvrages_geres", 0)
    history.append({
        "m": month_index,
        "recouvrement": cleaned.get("recouvrement_pct", 0),
        "satisfaction": cleaned.get("satisfaction_pct", 0),
        "solde": cleaned.get("solde_mois", 0),
        "ouvrages": ouvrages,
    })
    history = history[-cfgmod.CAREER_HISTORY_MAX:]
    old_rank = career.rank
    career.rank = compute_career_rank(career.rank, history, ouvrages)
    xp_rang = 0
    if career.rank > career.ranks_rewarded:
        xp_rang = cfgmod.RANK_XP * (career.rank - career.ranks_rewarded)
        career.ranks_rewarded = career.rank

    month = ManagerCareerMonth.objects.create(
        career=career,
        month_index=month_index,
        map_code=career.map_code,
        kpis=cleaned,
        exemplary=exemplary,
        xp_pratique=month_xp,
        xp_rang=xp_rang,
    )
    career.kpi_history = history
    career.month_index = month_index
    career.state = state
    if "tresorerie_fin" in cleaned:
        career.cash = cleaned["tresorerie_fin"]
    _summary_values(summary, career)
    career.revision += 1
    career.last_saved_at = now
    career.last_month_closed_at = now
    career.save()

    progress = _apply_xp(progress, month_xp + xp_rang)
    badges = _award_badges(user, ["gestion_bon_gestionnaire"] if career.rank >= 2 else [])
    return _month_response(career, month, progress, badges, new_rank=career.rank > old_rank)


@transaction.atomic
def reset_career(user):
    """Nouvelle carrière : état, rang et historique courant remis à zéro.

    Conservés : l'XP gagnée, les mois déjà clôturés (le compteur month_index continue, ce qui garde
    l'unicité des clôtures) et ranks_rewarded (pas de nouvelle XP de rang pour un rang déjà payé).
    """
    career = ManagerCareer.objects.select_for_update().filter(user=user).first()
    if career is None:
        career = ManagerCareer(user=user)
    career.map_code = "anjahambe"
    career.rank = 1
    career.cash = cfgmod.CAREER_START_CASH
    career.state = {}
    career.kpi_history = []
    career.revision += 1
    career.last_saved_at = timezone.now()
    career.save()
    return {"ok": True, "career": _career_json(career)}
