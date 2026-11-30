"""Exporte une carte anonymisée du mode Gestionnaire (docs/HYDRIA_GESTIONNAIRE_SPEC.md §4.2).

Lecture seule. À lancer en local sur une base à jour (copie de la base du VPS) :
    python manage.py export_carte_gestionnaire --commune "Anjahambe" --code anjahambe
"""
import json
import math
import random
from collections import defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.serious_game import manager_export as mx
from apps.serious_game.game3d_manager import MAPS_DIR

CHECK_PAIRS = 20


class Command(BaseCommand):
    help = "Exporte une carte anonymisée (JSON statique) pour le mode Gestionnaire de Hydria Quest 3D."

    def add_arguments(self, parser):
        parser.add_argument("--commune", required=True, help="Nom exact de la commune")
        parser.add_argument("--code", required=True, help="Code de la carte (nom du fichier JSON)")
        parser.add_argument("--titre", default="", help="Titre affiché (défaut : nom de la commune)")
        parser.add_argument("--rayon-km", type=float, default=0.0)
        parser.add_argument("--max-ouvrages", type=int, default=0)
        parser.add_argument("--noms-villages", choices=("reels", "fictifs"), default="reels")
        parser.add_argument("--sortie", default="")
        parser.add_argument("--sans-controles", action="store_true", help="Ne pas calculer les temps de contrôle serveur")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        from apps.billing.models import ModaliteGestion, PointEau
        from apps.geography.models import Commune, Village
        from apps.geography.models_contours import ContourAdmin
        from apps.geography.models_routes import TronconRoute, VillageAccesRoute
        from apps.geography.services.voies_config import PROFILS
        from apps.organization.models import Ouvrage

        communes = list(Commune.objects.filter(nom_commune=opts["commune"]).values_list("id", flat=True))
        if len(communes) != 1:
            raise CommandError(f"[ERROR] {len(communes)} commune(s) nommée(s) {opts['commune']!r}")
        cid = communes[0]

        pes = PointEau.objects.filter(parcelle__village__fokontany__commune_id=cid, datearretbranchement__isnull=True)
        rows = list(pes.exclude(ouvrage=None).values(
            "ouvrage_id", "parcelle__village_id", "type_point_eau__nom_type", "typeabonne", "latitude", "longitude",
        ))
        ouvrage_ids = {r["ouvrage_id"] for r in rows}
        ouvrage_info = {
            o["id"]: o for o in Ouvrage.objects.filter(id__in=ouvrage_ids).values(
                "id", "nom_ouvrage", "type_ouvrage__nom_type_ouvrage", "annee_realisation", "saisonnier",
            )
        }
        modalites = dict(
            ModaliteGestion.objects.filter(ouvrage_id__in=ouvrage_ids, date_fin__isnull=True)
            .values_list("ouvrage_id", "modalitepaiement")
        )

        village_ids = {r["parcelle__village_id"] for r in rows}
        village_rows = {
            v["id"]: v for v in Village.objects.filter(id__in=village_ids).values("id", "nom_village", "latitude", "longitude")
        }
        acces = {
            a["village_id"]: a for a in VillageAccesRoute.objects.filter(village_id__in=village_ids).values(
                "village_id", "troncon_id", "fraction", "distance_m", "reseau_principal",
            )
        }

        # Ouvrages : type du jeu, village principal (le plus de points d'eau), position moyenne des points d'eau.
        per_ouvrage = defaultdict(list)
        for r in rows:
            per_ouvrage[r["ouvrage_id"]].append(r)
        bureau_village = None
        ouvrages = []
        pe_count_village = defaultdict(int)
        for oid, items in per_ouvrage.items():
            info = ouvrage_info.get(oid)
            if info is None:
                continue
            real_type = info["type_ouvrage__nom_type_ouvrage"] or ""
            counts = defaultdict(int)
            for r in items:
                counts[r["parcelle__village_id"]] += 1
                pe_count_village[r["parcelle__village_id"]] += 1
            main_village = max(counts, key=lambda k: (counts[k], str(k)))
            if real_type == "Bureau":
                bureau_village = main_village
                continue
            game_type = mx.OUVRAGE_TYPES.get(real_type)
            if game_type is None:
                continue
            coords = [(float(r["longitude"]), float(r["latitude"])) for r in items if r["latitude"] and r["longitude"]]
            groups = defaultdict(int)
            for r in items:
                kind = mx.group_kind(r["type_point_eau__nom_type"], r["typeabonne"])
                if kind is None:
                    continue
                groups[(kind, mx.group_billing(kind, modalites.get(oid)), r["parcelle__village_id"])] += 1
            ouvrages.append({
                "key": str(oid), "type": game_type, "village": str(main_village),
                "lon": sum(c[0] for c in coords) / len(coords) if coords else None,
                "lat": sum(c[1] for c in coords) / len(coords) if coords else None,
                "annee": info["annee_realisation"], "saisonnier": bool(info["saisonnier"]), "managed": True,
                "groupes": [{"kind": k, "billing": b, "village": str(v), "count": n} for (k, b, v), n in groups.items()],
            })

        villages = []
        for vid, v in village_rows.items():
            if v["latitude"] is None or v["longitude"] is None:
                continue
            a = acces.get(vid)
            villages.append({
                "key": str(vid), "nom": v["nom_village"], "lon": float(v["longitude"]), "lat": float(v["latitude"]),
                "acces": {
                    "troncon_id": a["troncon_id"], "fraction": a["fraction"], "distance_m": a["distance_m"],
                    "principal": a["reseau_principal"],
                } if a else None,
            })
        villages.sort(key=lambda v: (v["nom"].lower(), v["key"]))
        if opts["noms_villages"] == "fictifs":
            for i, v in enumerate(villages, 1):
                v["nom"] = f"Village {i}"

        commune_nom = opts["commune"]
        chef = next((v["key"] for v in villages if v["nom"].lower() == commune_nom.lower()), None)
        if chef is None and villages:
            chef = max(villages, key=lambda v: (pe_count_village.get(v["key"], 0), v["key"]))["key"]
        bureau = str(bureau_village) if bureau_village else chef

        self._filter(opts, villages, ouvrages, bureau)

        troncons = {}
        for t in TronconRoute.objects.filter(praticable=True).values(
            "id", "noeud_debut_id", "noeud_fin_id", "geometrie", "longueur_m", "categorie", "source", "vitesse_kmh",
        ).iterator():
            troncons[t["id"]] = {
                "debut": t["noeud_debut_id"], "fin": t["noeud_fin_id"], "coords": t["geometrie"],
                "longueur": t["longueur_m"], "categorie": t["categorie"], "raccord": t["source"] == "raccord",
                "kmh": t["vitesse_kmh"] or None,
            }

        contour = None
        ct = (ContourAdmin.objects.filter(niveau="commune", objet_id=cid).values("geometrie").first()
              or ContourAdmin.objects.filter(niveau="commune", nom__iexact=commune_nom).values("geometrie").first())
        if ct:
            contour = ct["geometrie"]

        checks = [] if opts["sans_controles"] else self._checks(opts["code"], villages, village_rows)

        source = {
            "code": opts["code"], "titre": opts["titre"] or commune_nom,
            "generated_at": timezone.localtime().replace(microsecond=0).isoformat(),
            "profils": {p: PROFILS[p] for p in ("moto", "pied")},
            "troncons": troncons, "villages": villages, "ouvrages": ouvrages,
            "bureau": bureau, "chef_lieu": chef, "contour": contour, "checks": checks,
        }
        data = mx.build_map(source)
        real_names = [o["nom_ouvrage"] for o in ouvrage_info.values() if o.get("nom_ouvrage")]
        try:
            mx.assert_anonymous(data, real_names)
        except mx.ExportError as exc:
            raise CommandError(f"[ERROR] Anonymisation : {exc}")

        deviations = mx.verify_checks(data)
        bad = [d for d in deviations if d[1] is None or d[2] is None or abs(d[1]) > 0.03 or abs(d[2]) > 0.03]
        if deviations:
            worst = max(max(abs(d[1] or 0), abs(d[2] or 0)) for d in deviations)
            self.stdout.write(f"[INFO] Controles : {len(deviations) - len(bad)}/{len(deviations)} a +/-3 %, pire ecart {worst * 100:.1f} %")
            for c, moto, pied in bad:
                self.stdout.write(f"[WARNING] {c['from']} -> {c['to']} moto {moto} pied {pied}")

        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        size_kb = len(text.encode("utf-8")) / 1024
        stats = data["stats"]
        self.stdout.write(
            f"[OK] {opts['code']} : {stats['villages']} villages, {stats['ouvrages']} ouvrages, "
            f"{len(data['nodes'])} noeuds, {stats['edges']} aretes, {len(data['checks'])} controles, {size_kb:.0f} Ko"
        )
        if opts["dry_run"]:
            return
        path = Path(opts["sortie"]) if opts["sortie"] else MAPS_DIR / f"{opts['code']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
        self.stdout.write(f"[OK] Ecrit : {path}")

    def _filter(self, opts, villages, ouvrages, bureau):
        by_key = {v["key"]: v for v in villages}
        center = by_key.get(bureau)
        if center is None:
            return

        def dist_km(v):
            dx = (v["lon"] - center["lon"]) * 111.32 * math.cos(math.radians(center["lat"]))
            dz = (v["lat"] - center["lat"]) * 110.54
            return math.hypot(dx, dz)

        if opts["rayon_km"] > 0:
            keep = {v["key"] for v in villages if dist_km(v) <= opts["rayon_km"]}
            villages[:] = [v for v in villages if v["key"] in keep]
            ouvrages[:] = [o for o in ouvrages if o["village"] in keep]
        if opts["max_ouvrages"] > 0:
            ouvrages.sort(key=lambda o: dist_km(by_key[o["village"]]) if o["village"] in by_key else 1e9)
            for i, o in enumerate(ouvrages):
                o["managed"] = i < opts["max_ouvrages"]
            del ouvrages[3 * opts["max_ouvrages"]:]

    def _checks(self, code, villages, village_rows):
        try:
            from apps.geography.services import itineraire as it
        except ImportError:
            self.stdout.write("[WARNING] networkx/shapely absents : pas de temps de controle")
            return []
        keys = [v["key"] for v in villages if v.get("acces")]
        rng = random.Random(code)
        pairs = set()
        attempts = 0
        while len(pairs) < CHECK_PAIRS and len(keys) >= 2 and attempts < 500:
            attempts += 1
            a, b = rng.sample(keys, 2)
            pairs.add(tuple(sorted((a, b))))
        from apps.geography.models_routes import VillageAccesRoute

        uuid_by_key = {str(k): k for k in village_rows}
        # values() plutôt que it.acces_villages() : la base locale peut être en retard de migrations
        # (select_related('village') échoue sur une colonne absente).
        acc = {
            r["village_id"]: {
                "troncon_id": r["troncon_id"], "fraction": r["fraction"], "distance_m": r["distance_m"],
                "lon": float(r["longitude"]), "lat": float(r["latitude"]),
                "village_lon": float(r["village__longitude"]), "village_lat": float(r["village__latitude"]),
            }
            for r in VillageAccesRoute.objects.filter(village_id__in=[uuid_by_key[k] for k in keys]).values(
                "village_id", "troncon_id", "fraction", "distance_m", "longitude", "latitude",
                "village__longitude", "village__latitude",
            )
        }
        reseau = it.reseau()
        graph = reseau.G.copy()
        checks = []
        for a, b in sorted(pairs):
            ua, ub = uuid_by_key[a], uuid_by_key[b]
            if ua not in acc or ub not in acc:
                continue
            result = {}
            for profil in ("moto", "pied"):
                r = reseau.itineraires_depuis(acc[ua], {0: acc[ub]}, H=graph, profil=profil)[0]
                result[profil] = None if isinstance(r, Exception) else r["duree_s"]
            if result["moto"] is not None and result["pied"] is not None:
                checks.append({"from": a, "to": b, "moto_s": result["moto"], "pied_s": result["pied"]})
        return checks
