"""Tests du mode Gestionnaire de Hydria Quest 3D (docs/HYDRIA_GESTIONNAIRE_SPEC.md §9.5).

python manage.py test apps.serious_game.tests_game3d_manager --testrunner django.test.runner.DiscoverRunner
"""
import json
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from hydria.test_academy_subdomain import PLANNING_SETTINGS

from . import game3d_manager as cfgmod
from . import game3d_manager_services as services
from . import manager_export as mx
from .models import (
    GameRun,
    ManagerCareer,
    ManagerCareerMonth,
    ManagerScenarioBest,
    ManagerScenarioRun,
    QuizUserBadge,
    QuizUserProgress,
)

START_URL = "/serious-game/jeu-3d/api/gestion/partie/"
RESULT_URL = "/serious-game/jeu-3d/api/gestion/resultat/"
CAREER_URL = "/serious-game/jeu-3d/api/gestion/carriere/"
SAVE_URL = "/serious-game/jeu-3d/api/gestion/carriere/sauver/"
MONTH_URL = "/serious-game/jeu-3d/api/gestion/carriere/mois/"
RESET_URL = "/serious-game/jeu-3d/api/gestion/carriere/reinitialiser/"
STARS_CASES = Path(__file__).resolve().parent / "js_tests" / "manager" / "fixtures" / "stars_cases.json"

S1_KPIS_3_STARS = {
    "recouvrement_pct": 82, "recouvrement_kiosque_j5_pct": 85, "recouvrement_volume_j15_pct": 75,
    "satisfaction_pct": 70, "disponibilite_pct": 95, "delai_reparation_h": 20,
    "tresorerie_debut": 1_500_000, "tresorerie_fin": 1_600_000, "recettes": 1_100_000, "charges": 1_000_000,
    "solde_mois": 100_000, "facture_total": 1_300_000, "impayes": 200_000,
}
S1_EVENTS = {"repairs": 2, "rebreaks": 0, "validated": 2, "preventive": 0, "restores": 1, "late_restores": 0,
             "cuts": 1, "acquired": 0, "deposits": 6}
MONTH_KPIS = {"recouvrement_pct": 85, "satisfaction_pct": 75, "solde_mois": 50_000, "tresorerie_fin": 2_050_000,
              "ouvrages_geres": 6}


def make_run(user, scenario="S1_premier_mois", minutes_ago=30):
    run = ManagerScenarioRun.objects.create(
        user=user, scenario=scenario, map_code=cfgmod.SCENARIOS[scenario]["map"], seed=12345,
    )
    ManagerScenarioRun.objects.filter(id=run.id).update(started_at=timezone.now() - timedelta(minutes=minutes_ago))
    run.refresh_from_db()
    return run


def result_payload(run, **overrides):
    cfg = cfgmod.SCENARIOS[run.scenario]
    data = {
        "run_id": str(run.id), "scenario": run.scenario, "completed": True,
        "duration_ms": cfgmod.scenario_min_duration_ms(cfg["days"]) + 60_000, "sim_days": cfg["days"],
        "advisor": "suggest", "player_commands": 37, "kpis": dict(S1_KPIS_3_STARS), "events": dict(S1_EVENTS),
        "commands": [[5400, "assign", "u1", "t3"]], "score_client": 742, "quality_tier": "low",
        "client_version": "a3dm-1.0.0",
    }
    data.update(overrides)
    return data


class BaseManagerTest(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="mpitantana", password="x-test-pass-1")
        self.client.force_login(self.user)
        patcher = mock.patch.object(cfgmod, "billing_ceiling", return_value=5_000_000)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post_json(self, url, data, client=None):
        return (client or self.client).post(url, data=json.dumps(data), content_type="application/json")


# ---------------------------------------------------------------------------
# Fonctions pures
# ---------------------------------------------------------------------------

class ManagerStarsTests(SimpleTestCase):
    def test_shared_star_cases(self):
        cases = json.loads(STARS_CASES.read_text(encoding="utf-8"))["cases"]
        self.assertGreaterEqual(len(cases), 25)
        for case in cases:
            with self.subTest(case=case["name"]):
                mask = services.compute_manager_stars(
                    cfgmod.SCENARIOS[case["scenario"]], case["kpis"], case["events"],
                    case["player_commands"], case["completed"],
                )
                self.assertEqual(mask, case["expected"])

    def test_score_bounds_and_advisor_penalty(self):
        perfect = {"recouvrement_pct": 100, "satisfaction_pct": 100, "disponibilite_pct": 100,
                   "solde_mois": 2_000_000, "facture_total": 1_000_000}
        self.assertEqual(services.compute_manager_score(perfect, "suggest"), 1000)
        self.assertEqual(services.compute_manager_score(perfect, "auto"), 900)
        self.assertEqual(services.compute_manager_score({}, "off"), 0)
        self.assertEqual(services.compute_manager_score({"solde_mois": -5, "facture_total": 10}, "off"), 0)

    def test_clean_kpis_rejects_out_of_bounds(self):
        self.assertIsNone(services.clean_kpis({"satisfaction_pct": 101}))
        self.assertIsNone(services.clean_kpis({"recettes": -1}))
        self.assertIsNone(services.clean_kpis({"recettes": "beaucoup"}))
        self.assertIsNone(services.clean_kpis({"satisfaction_pct": True}))
        self.assertEqual(services.clean_kpis({"tresorerie_fin": -20_000, "solde_mois": -5})["tresorerie_fin"], -20_000)

    def test_career_rank_progression(self):
        good = [{"recouvrement": 75, "satisfaction": 70, "solde": 10_000}] * 3
        self.assertEqual(services.compute_career_rank(1, good[:2], 6), 1)
        self.assertEqual(services.compute_career_rank(1, good, 6), 2)
        self.assertEqual(services.compute_career_rank(1, [{"recouvrement": 60, "satisfaction": 70, "solde": 0}] * 3, 6), 1)
        six = [{"recouvrement": 75, "satisfaction": 66, "solde": 1}] * 6
        self.assertEqual(services.compute_career_rank(2, six, 14), 2)
        self.assertEqual(services.compute_career_rank(2, six, 15), 3)
        self.assertEqual(services.compute_career_rank(1, six, 15), 3)  # rattrapage de deux rangs d'un coup
        twelve = [{"recouvrement": 75, "satisfaction": 66, "solde": -1}] * 12
        self.assertEqual(services.compute_career_rank(3, twelve, 40), 3)  # solde cumulé négatif

    def test_min_duration(self):
        self.assertEqual(cfgmod.scenario_min_duration_ms(16), 244_800)


# ---------------------------------------------------------------------------
# Démarrage et résultat d'un scénario
# ---------------------------------------------------------------------------

class ManagerStartTests(BaseManagerTest):
    def test_start_creates_run_with_server_seed(self):
        response = self.post_json(START_URL, {"scenario": "S1_premier_mois"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        run = ManagerScenarioRun.objects.get(id=data["run_id"])
        self.assertEqual(data["seed"], run.seed)
        self.assertGreater(run.seed, 0)
        self.assertEqual(data["map"]["code"], "anjahambe")
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_start_rate_limited(self):
        self.post_json(START_URL, {"scenario": "S1_premier_mois"})
        response = self.post_json(START_URL, {"scenario": "S2_saison_pannes"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"], "trop_rapide")

    def test_unknown_scenario(self):
        response = self.post_json(START_URL, {"scenario": "S9"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "scenario_inconnu"})

    def test_csrf_enforced(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = self.post_json(START_URL, {"scenario": "S1_premier_mois"}, client=client)
        self.assertEqual(response.status_code, 403)


class ManagerResultTests(BaseManagerTest):
    def test_first_success_gives_star_xp_then_replay_gives_none(self):
        run = make_run(self.user)
        data = self.post_json(RESULT_URL, result_payload(run)).json()
        self.assertEqual(data["statut"], "termine")
        self.assertEqual(data["stars_mask"], 7)
        self.assertEqual(data["xp_detail"]["etoiles"], 45)
        self.assertEqual(data["xp_detail"]["pratique"], 5)
        self.assertEqual(data["xp_gagne"], 50)
        codes = set(QuizUserBadge.objects.filter(user=self.user).values_list("badge__code", flat=True))
        self.assertTrue({"gestion_premier_mois", "gestion_recouvrement"} <= codes)
        progress = QuizUserProgress.objects.get(user=self.user)
        self.assertEqual(progress.total_xp, 50)
        self.assertEqual(progress.quizzes_completed, 0)

        run2 = make_run(self.user)
        data2 = self.post_json(RESULT_URL, result_payload(run2)).json()
        self.assertEqual(data2["xp_detail"]["etoiles"], 0)
        self.assertEqual(data2["xp_detail"]["pratique"], 0)  # même scénario déjà pratiqué aujourd'hui
        self.assertEqual(ManagerScenarioBest.objects.get(user=self.user, scenario="S1_premier_mois").runs_completed, 2)

    def test_second_post_is_idempotent(self):
        run = make_run(self.user)
        self.post_json(RESULT_URL, result_payload(run))
        data = self.post_json(RESULT_URL, result_payload(run)).json()
        self.assertTrue(data["already_processed"])
        self.assertEqual(QuizUserProgress.objects.get(user=self.user).total_xp, 50)

    def test_too_short_duration_is_rejected(self):
        run = make_run(self.user)
        data = self.post_json(RESULT_URL, result_payload(run, duration_ms=100_000)).json()
        self.assertEqual(data["statut"], "rejete")
        self.assertEqual(data["rejected_reason"], "duree_trop_courte")
        self.assertEqual(data["xp_gagne"], 0)

    def test_duration_longer_than_wall_clock_is_rejected(self):
        run = make_run(self.user, minutes_ago=2)
        data = self.post_json(RESULT_URL, result_payload(run)).json()
        self.assertEqual(data["rejected_reason"], "duree_incoherente")

    def test_wrong_sim_days_is_rejected(self):
        run = make_run(self.user)
        data = self.post_json(RESULT_URL, result_payload(run, sim_days=3)).json()
        self.assertEqual(data["rejected_reason"], "jours_invalides")

    def test_invalid_kpis_are_rejected(self):
        for kpis, label in (
            ({**S1_KPIS_3_STARS, "satisfaction_pct": 140}, "pourcentage"),
            ({**S1_KPIS_3_STARS, "facture_total": 9_000_000}, "plafond de facturation"),
            ({**S1_KPIS_3_STARS, "tresorerie_debut": 9_000_000, "tresorerie_fin": 9_000_000}, "tresorerie de depart"),
            ({**S1_KPIS_3_STARS, "tresorerie_fin": 4_000_000}, "tresorerie finale"),
        ):
            with self.subTest(label):
                run = make_run(self.user)
                data = self.post_json(RESULT_URL, result_payload(run, kpis=kpis)).json()
                self.assertEqual(data["rejected_reason"], "kpis_invalides")

    def test_abandon(self):
        run = make_run(self.user)
        data = self.post_json(RESULT_URL, result_payload(run, completed=False)).json()
        self.assertEqual(data["statut"], "abandonne")

    def test_other_user_cannot_finish_run(self):
        other = get_user_model().objects.create_user(username="intrus", password="x-test-pass-2")
        run = make_run(other)
        response = self.post_json(RESULT_URL, result_payload(run))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"], "partie_introuvable")

    def test_practice_cap_is_shared_with_terrain(self):
        GameRun.objects.create(user=self.user, level=0, statut="termine", xp_pratique=28, finished_at=timezone.now())
        run = make_run(self.user)
        data = self.post_json(RESULT_URL, result_payload(run)).json()
        self.assertEqual(data["xp_detail"]["pratique"], 2)

    def test_twelve_stars_bonus_once(self):
        for code in ("S2_saison_pannes", "S3_pluies_pistes", "S4_secteur_grandit"):
            ManagerScenarioBest.objects.create(user=self.user, scenario=code, best_stars_mask=7, runs_completed=1)
        ManagerScenarioBest.objects.create(user=self.user, scenario="S1_premier_mois", best_stars_mask=1, runs_completed=1)
        data = self.post_json(RESULT_URL, result_payload(make_run(self.user))).json()
        self.assertEqual(data["xp_detail"]["bonus"], 50)
        self.assertEqual(data["total_stars"], 12)
        self.assertIn("gestion_12_etoiles", [b["code"] for b in data["badges"]])
        data2 = self.post_json(RESULT_URL, result_payload(make_run(self.user))).json()
        self.assertEqual(data2["xp_detail"]["bonus"], 0)

    def test_server_recomputes_stars_and_score(self):
        run = make_run(self.user)
        kpis = {**S1_KPIS_3_STARS, "recouvrement_kiosque_j5_pct": 10}
        data = self.post_json(RESULT_URL, result_payload(run, kpis=kpis, score_client=1000)).json()
        self.assertEqual(data["stars_mask"], 5)
        self.assertLess(data["score"], 1000)


# ---------------------------------------------------------------------------
# Carrière
# ---------------------------------------------------------------------------

class ManagerCareerTests(BaseManagerTest):
    def create_career(self):
        response = self.post_json(SAVE_URL, {"state": {"day": 1}, "revision": 0, "summary": {"cash": 2_000_000}})
        self.assertEqual(response.status_code, 200)
        return response.json()["revision"]

    def close(self, month_index, revision, kpis=None):
        return self.post_json(MONTH_URL, {
            "month_index": month_index, "kpis": kpis or MONTH_KPIS, "state": {"m": month_index}, "revision": revision,
        })

    def allow_next_month(self):
        ManagerCareer.objects.filter(user=self.user).update(
            last_month_closed_at=timezone.now() - timedelta(seconds=cfgmod.CAREER_MIN_MONTH_INTERVAL_S + 1),
        )

    def test_load_without_career(self):
        data = self.client.get(CAREER_URL).json()
        self.assertFalse(data["exists"])
        self.assertIn("terrain_stars", data)

    def test_save_with_wrong_revision_conflicts(self):
        revision = self.create_career()
        response = self.post_json(SAVE_URL, {"state": {}, "revision": revision + 3})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["revision"], revision)

    def test_state_too_large(self):
        big = {"blob": "x" * (cfgmod.CAREER_STATE_MAX_BYTES + 10)}
        response = self.post_json(SAVE_URL, {"state": big, "revision": 0})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json()["error"], "etat_trop_gros")

    def test_month_close_idempotent_and_ordered(self):
        revision = self.create_career()
        data = self.close(1, revision).json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["exemplary"])
        self.assertEqual(data["xp_gagne"], cfgmod.MONTH_EXEMPLARY_XP)
        replay = self.close(1, revision).json()
        self.assertTrue(replay["already_processed"])
        self.assertEqual(replay["xp_gagne"], 0)
        skipped = self.close(3, data["revision"])
        self.assertEqual(skipped.status_code, 409)
        self.assertEqual(skipped.json()["error"], "mois_invalide")
        too_fast = self.close(2, data["revision"])
        self.assertEqual(too_fast.status_code, 429)
        self.assertEqual(QuizUserProgress.objects.get(user=self.user).total_xp, cfgmod.MONTH_EXEMPLARY_XP)

    def test_rank_xp_only_once_even_after_reset(self):
        revision = self.create_career()
        for month in (1, 2, 3):
            data = self.close(month, revision).json()
            revision = data["revision"]
            self.allow_next_month()
        self.assertEqual(data["rank"], 2)
        self.assertTrue(data["new_rank"])
        self.assertEqual(data["xp_detail"]["rang"], cfgmod.RANK_XP)
        self.assertIn("gestion_bon_gestionnaire", [b["code"] for b in data["badges"]])

        reset = self.post_json(RESET_URL, {"confirm": True}).json()
        self.assertEqual(reset["career"]["rank"], 1)
        revision = reset["career"]["revision"]
        career = ManagerCareer.objects.get(user=self.user)
        for month in (4, 5, 6):
            self.allow_next_month()
            data = self.close(month, revision).json()
            revision = data["revision"]
        self.assertEqual(data["rank"], 2)
        self.assertEqual(data["xp_detail"]["rang"], 0)
        self.assertEqual(ManagerCareerMonth.objects.filter(career=career).count(), 6)

    def test_month_xp_inside_daily_envelope(self):
        GameRun.objects.create(user=self.user, level=1, statut="termine", xp_pratique=27, finished_at=timezone.now())
        revision = self.create_career()
        data = self.close(1, revision).json()
        self.assertEqual(data["xp_detail"]["mois"], 3)

    def test_reset_requires_confirmation(self):
        response = self.post_json(RESET_URL, {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "confirmation_requise")

    def test_month_without_career(self):
        response = self.close(1, 0)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"], "carriere_absente")


@override_settings(**PLANNING_SETTINGS)
class ManagerBootstrapTests(BaseManagerTest):
    def test_page_bootstrap_contains_manager_key(self):
        response = self.client.get("/serious-game/jeu-3d/", HTTP_HOST="planning.hydria.mg")
        self.assertEqual(response.status_code, 200)
        manager = response.context["a3d_bootstrap"]["manager"]
        self.assertEqual(manager["urls"]["start"], START_URL)
        self.assertEqual(manager["scenarios"]["S1_premier_mois"]["days"], 16)
        self.assertFalse(manager["career_exists"])
        self.assertEqual(manager["max_stars"], 12)


# ---------------------------------------------------------------------------
# Export de carte
# ---------------------------------------------------------------------------

PROFILS = {"moto": {"nationale": 45, "provinciale": 35, "communale": 25, "route": 30, "piste": 18, "sentier": 6,
                    "autre": 14, "raccord": 5},
           "pied": {"nationale": 4.5, "provinciale": 4.5, "communale": 4.5, "route": 4.5, "piste": 4.5,
                    "sentier": 4.0, "autre": 4.0, "raccord": 4.0}}


def tiny_source():
    """3 villages, 2 ouvrages, 5 tronçons (dont une chaîne fusionnable et une impasse)."""
    lon0, lat0 = 49.0, -17.0
    d = 0.01  # environ 1 km

    def seg(a, b, pa, pb, cat="piste", length=1060.0):
        return {"debut": a, "fin": b, "coords": [pa, pb], "longueur": length, "categorie": cat,
                "raccord": False, "kmh": None}

    p = {1: [lon0, lat0], 2: [lon0 + d, lat0], 3: [lon0 + 2 * d, lat0], 4: [lon0 + 3 * d, lat0], 5: [lon0 + d, lat0 + d],
         6: [lon0 + 3 * d, lat0 + d]}
    troncons = {
        "t1": seg(1, 2, p[1], p[2]),
        "t2": seg(2, 3, p[2], p[3]),
        "t3": seg(3, 4, p[3], p[4]),
        "t4": seg(2, 5, p[2], p[5], cat="sentier"),
        "t5": seg(4, 6, p[4], p[6], cat="route"),
    }
    villages = [
        {"key": "VA", "nom": "Alpha", "lon": lon0, "lat": lat0 + 0.0005,
         "acces": {"troncon_id": "t1", "fraction": 0.0, "distance_m": 55, "principal": True}},
        {"key": "VB", "nom": "Beta", "lon": lon0 + 2.5 * d, "lat": lat0 + 0.0005,
         "acces": {"troncon_id": "t3", "fraction": 0.5, "distance_m": 40, "principal": True}},
        {"key": "VC", "nom": "Gamma", "lon": lon0 + d, "lat": lat0 + d,
         "acces": {"troncon_id": "t4", "fraction": 1.0, "distance_m": 0, "principal": False}},
    ]
    ouvrages = [
        {"key": "real-uuid-1", "type": "aepg", "village": "VA", "lon": lon0 + 0.0003, "lat": lat0, "annee": 2010,
         "saisonnier": False, "managed": True,
         "groupes": [{"kind": "bp", "count": 12, "billing": "volume", "village": "VA"},
                     {"kind": "kiosque", "count": 1, "billing": "volume", "village": "VB"}]},
        {"key": "real-uuid-2", "type": "pmh", "village": "VC", "lon": None, "lat": None, "annee": None,
         "saisonnier": True, "managed": False, "groupes": [{"kind": "pmh", "count": 1, "billing": "forfait", "village": "VC"}]},
    ]
    return {"code": "mini", "titre": "Mini", "generated_at": "2026-11-22T10:00:00+03:00", "profils": PROFILS,
            "troncons": troncons, "villages": villages, "ouvrages": ouvrages, "bureau": "VA", "chef_lieu": "VA",
            "contour": {"type": "Polygon", "coordinates": [[[lon0 - d, lat0 - d], [lon0 + 4 * d, lat0 - d],
                                                            [lon0 + 4 * d, lat0 + 2 * d], [lon0 - d, lat0 - d]]]},
            "checks": []}


class ManagerExportTests(SimpleTestCase):
    def test_tiny_map_schema_ids_and_anonymity(self):
        data = mx.build_map(tiny_source())
        self.assertEqual(data["schema"], 1)
        self.assertEqual([v["id"] for v in data["villages"]], ["v01", "v02", "v03"])
        self.assertEqual([o["id"] for o in data["ouvrages"]], ["o01", "o02"])
        self.assertEqual(data["ouvrages"][0]["nom"], "AEPG Alpha")
        self.assertTrue(all(v.get("acces") for v in data["villages"]))
        self.assertEqual(data["stats"]["points_eau"], 14)
        self.assertEqual(data["villages"][0]["habitants"], 12 * 6)
        text = json.dumps(data)
        for forbidden in ("real-uuid", "nomabonne", "numeroteleph", "code_point_eau", "montant"):
            self.assertNotIn(forbidden, text)
        self.assertTrue(mx.assert_anonymous(data, ["Robinet de Rakoto"]))
        # Beta coupe t3 en deux ; t2 + première moitié de t3 ne fusionnent pas (nœud d'accès protégé).
        node_ids = {n["id"] for n in data["nodes"]}
        for e in data["edges"]:
            self.assertIn(e["a"], node_ids)
            self.assertIn(e["b"], node_ids)
            self.assertGreaterEqual(len(e["pts"]), 2)
        total = sum(e["len_m"] for e in data["edges"])
        self.assertAlmostEqual(total, 4 * 1060, delta=3)  # l'impasse t5 (route vers 6) n'est pas utile

    def test_travel_time_matches_manual_computation(self):
        data = mx.build_map(tiny_source())
        a = data["villages"][0]["acces"]["node"]
        b = data["villages"][1]["acces"]["node"]
        seconds = mx.dijkstra_seconds(data["edges"], "moto", PROFILS, a, b)
        self.assertAlmostEqual(seconds, 2.5 * 1060 / (18 / 3.6), delta=2)

    def test_assert_anonymous_rejects_real_names_and_fields(self):
        data = mx.build_map(tiny_source())
        with self.assertRaises(mx.ExportError):
            mx.assert_anonymous(data, ["AEPG Alpha"])
        data["ouvrages"][0]["numeroteleph"] = "034"
        with self.assertRaises(mx.ExportError):
            mx.assert_anonymous(data)

    def test_group_mapping(self):
        self.assertEqual(mx.group_kind("Branchement", "public"), "bf")
        self.assertEqual(mx.group_kind("Branchement", "institutionnel"), "bi")
        self.assertEqual(mx.group_kind("Branchement", None), "bp")
        self.assertEqual(mx.group_kind("Kiosque", "prive"), "kiosque")
        self.assertIsNone(mx.group_kind("Potentiel", "prive"))
        self.assertEqual(mx.group_billing("bp", "mixte"), "volume")
        self.assertEqual(mx.group_billing("bp", "forfaitaire"), "forfait")

    def test_committed_maps_are_valid_and_anonymous(self):
        for code in cfgmod.MAP_CODES:
            with self.subTest(code):
                path = cfgmod.map_path(code)
                self.assertTrue(path.is_file(), path)
                raw = path.read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
                self.assertLess(len(raw), 100 * 1024)
                data = json.loads(raw.decode("utf-8"))
                self.assertEqual(data["code"], code)
                self.assertTrue(mx.assert_anonymous(data))
                self.assertEqual(len(data["checks"]), 20)
                for check, moto, pied in mx.verify_checks(data):
                    self.assertLess(abs(moto), 0.03)
                    self.assertLess(abs(pied), 0.03)
                self.assertGreater(cfgmod.map_limits.__wrapped__(code)["potentiel_mensuel"], 0)
