"""API JSON du mode Gestionnaire de Hydria Quest 3D (docs/HYDRIA_GESTIONNAIRE_SPEC.md §8.5)."""
import functools

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.templatetags.static import static
from django.views.decorators.http import require_GET, require_POST

from . import game3d_manager as cfgmod
from . import game3d_manager_services as services
from .game3d_services import Game3DError, popcount
from .models import ManagerCareer
from .views_game3d import _json_error, _read_json, _short_hash

URLS = {
    "start": "/serious-game/jeu-3d/api/gestion/partie/",
    "result": "/serious-game/jeu-3d/api/gestion/resultat/",
    "career": "/serious-game/jeu-3d/api/gestion/carriere/",
    "career_save": "/serious-game/jeu-3d/api/gestion/carriere/sauver/",
    "career_month": "/serious-game/jeu-3d/api/gestion/carriere/mois/",
    "career_reset": "/serious-game/jeu-3d/api/gestion/carriere/reinitialiser/",
}


def _build_map_urls():
    urls = {}
    for code in cfgmod.MAP_CODES:
        path = cfgmod.map_path(code)
        if path.is_file():
            urls[code] = f"{static('serious_game/academy3d/manager/data/maps/' + code + '.json')}?v={_short_hash(path)}"
    return urls


@functools.lru_cache(maxsize=1)
def _cached_map_urls():
    return _build_map_urls()


def map_urls():
    return _build_map_urls() if settings.DEBUG else _cached_map_urls()


def manager_bootstrap(user):
    """Clé ``manager`` de l'amorçage de la page du jeu."""
    bests = services.get_manager_bests(user)
    return {
        "version": cfgmod.MANAGER_VERSION,
        "urls": URLS,
        "maps": map_urls(),
        "scenarios": cfgmod.scenarios_public(),
        "best": bests,
        "total_stars": sum(popcount(best["stars_mask"]) for best in bests.values()),
        "max_stars": cfgmod.MAX_MANAGER_STARS,
        "career_exists": ManagerCareer.objects.filter(user=user).exists(),
    }


def _ok(payload, status=200):
    response = JsonResponse(payload, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _call(func, *args):
    try:
        return _ok(func(*args))
    except Http404:
        return _json_error("partie_introuvable", 404)
    except Game3DError as exc:
        return _json_error(exc.code, exc.status, **exc.extra)


@login_required
@require_POST
def api_start(request):
    data = _read_json(request)
    if data is None:
        return _json_error("json_invalide")
    try:
        run = services.start_scenario_run(request.user, data.get("scenario"))
    except Game3DError as exc:
        return _json_error(exc.code, exc.status, **exc.extra)
    return _ok({
        "ok": True,
        "run_id": str(run.id),
        "seed": run.seed,
        "scenario": run.scenario,
        "map": {"code": run.map_code, "url": map_urls().get(run.map_code)},
        "best": services.get_manager_bests(request.user).get(run.scenario),
    })


@login_required
@require_POST
def api_result(request):
    data = _read_json(request)
    if data is None:
        return _json_error("json_invalide")
    return _call(services.finalize_scenario_run, data.get("run_id"), request.user, data)


@login_required
@require_GET
def api_career(request):
    payload = services.load_career(request.user)
    from .game3d_services import _total_best_stars

    payload["terrain_stars"] = _total_best_stars(request.user)
    return _ok(payload)


@login_required
@require_POST
def api_career_save(request):
    data = _read_json(request)
    if data is None:
        return _json_error("json_invalide")
    return _call(services.save_career, request.user, data.get("state"), data.get("revision"), data.get("summary"))


@login_required
@require_POST
def api_career_month(request):
    data = _read_json(request)
    if data is None:
        return _json_error("json_invalide")
    return _call(
        services.close_career_month,
        request.user, data.get("month_index"), data.get("kpis"), data.get("state"), data.get("revision"),
        data.get("summary"),
    )


@login_required
@require_POST
def api_career_reset(request):
    data = _read_json(request)
    if data is None:
        return _json_error("json_invalide")
    if data.get("confirm") is not True:
        return _json_error("confirmation_requise")
    return _call(services.reset_career, request.user)
