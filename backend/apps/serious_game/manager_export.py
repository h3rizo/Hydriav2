"""Construction d'une carte anonymisée du mode Gestionnaire (docs/HYDRIA_GESTIONNAIRE_SPEC.md §4).

Logique pure (sans base de données ni networkx) : la commande ``export_carte_gestionnaire`` lit la base
et passe ici des dictionnaires simples. Le JSON produit suit le schéma 1 (§4.6).
"""
import hashlib
import heapq
import math
import re
from collections import defaultdict

SCHEMA_VERSION = 1
WORLD_SCALE = 0.05  # 1 m de jeu = 20 m réels
SIMPLIFY_ROUTE_M = 12.0
SIMPLIFY_CONTOUR_M = 30.0
CONTOUR_MAX_POINTS = 400
DIJKSTRA_CUTOFF_S = 4 * 3600
OUVRAGE_ROUND_M = 50.0
WALK_KMH = 4.0

# Types d'ouvrage réels -> type du jeu (§3.1). Les autres types ne sont pas exportés.
OUVRAGE_TYPES = {
    "AEPG": "aepg", "AEPG extension": "aepg", "AEPG+AEPP": "aepg", "AEPP": "aepg",
    "PMH": "pmh", "FPMH": "pmh", "PPMH": "pmh",
    "Puits": "puits",
    "Potentiel": "site",
}
OUVRAGE_LABELS = {"aepg": "AEPG", "pmh": "PMH", "puits": "Puits", "site": "Site"}
GROUP_POPULATION = {"bp": 6, "bi": 30, "kiosque": 240, "bf": 150, "pmh": 180, "puits": 120}
GROUP_ORDER = ("bp", "bi", "kiosque", "bf", "pmh", "puits")

FORBIDDEN_KEYS = {
    "nomabonne", "numeroteleph", "contactabonne", "code_point_eau", "idxls", "idxlsx", "telephone",
    "montant", "montant_demande_bp", "montantdemandepaye", "montantdevispaye", "tarifforfaitaire",
    "nom_ouvrage", "uuid", "real_id", "pk",
}
GENERATED_OUVRAGE_NAME = re.compile(r"^(AEPG|PMH|Puits|Site) .+$")
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


class ExportError(Exception):
    pass


# ---------------------------------------------------------------------------
# Groupes d'usagers
# ---------------------------------------------------------------------------

def group_kind(type_point_eau, typeabonne):
    """Groupe du jeu pour un point d'eau réel, ou None s'il n'est pas facturé dans le jeu (§3.2)."""
    tpe = (type_point_eau or "").strip()
    if tpe == "Kiosque":
        return "kiosque"
    if tpe == "PMH":
        return "pmh"
    if tpe == "Puits":
        return "puits"
    if tpe == "Branchement":
        abonne = (typeabonne or "").strip().lower()
        if abonne == "public":
            return "bf"
        if abonne == "institutionnel":
            return "bi"
        return "bp"
    return None


def group_billing(kind, modalite):
    if kind == "bp":
        return "volume" if modalite in ("au_volume", "mixte") else "forfait"
    if kind in ("bi", "kiosque"):
        return "volume"
    return "forfait"


# ---------------------------------------------------------------------------
# Géométrie
# ---------------------------------------------------------------------------

class Projection:
    def __init__(self, lon0, lat0, scale=WORLD_SCALE):
        self.lon0, self.lat0, self.scale = lon0, lat0, scale
        self.kx = 111_320.0 * math.cos(math.radians(lat0))
        self.kz = 110_540.0

    def real(self, lon, lat):
        """Mètres réels (x vers l'est, z vers le sud : nord = -Z)."""
        return ((lon - self.lon0) * self.kx, -(lat - self.lat0) * self.kz)

    def game(self, xr, zr):
        return (round(xr * self.scale, 1), round(zr * self.scale, 1))

    def to_game(self, lon, lat):
        return self.game(*self.real(lon, lat))


def douglas_peucker(points, tolerance):
    """Simplification itérative (pas de récursion profonde) ; garde les extrémités."""
    n = len(points)
    if n < 3:
        return list(points)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        first, last = stack.pop()
        (x1, y1), (x2, y2) = points[first], points[last]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        index, dmax = -1, -1.0
        for k in range(first + 1, last):
            x, y = points[k]
            if length < 1e-9:
                d = math.hypot(x - x1, y - y1)
            else:
                d = abs(dy * x - dx * y + x2 * y1 - y2 * x1) / length
            if d > dmax:
                index, dmax = k, d
        if dmax > tolerance and index > 0:
            keep[index] = True
            stack.append((first, index))
            stack.append((index, last))
    return [p for p, k in zip(points, keep) if k]


def _cumulative(points):
    out = [0.0]
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        out.append(out[-1] + math.hypot(x2 - x1, y2 - y1))
    return out


def _point_at(points, cumul, distance):
    if distance <= 0:
        return points[0]
    if distance >= cumul[-1]:
        return points[-1]
    for i in range(1, len(points)):
        if cumul[i] >= distance:
            seg = cumul[i] - cumul[i - 1] or 1e-9
            t = (distance - cumul[i - 1]) / seg
            (x1, y1), (x2, y2) = points[i - 1], points[i]
            return (x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
    return points[-1]


def split_polyline(points, fractions):
    """Coupe une polyligne (mètres) aux fractions données (triées, dans ]0,1[). Renvoie len(fractions)+1 morceaux."""
    cumul = _cumulative(points)
    total = cumul[-1]
    pieces = []
    start_d, start_pt, start_i = 0.0, points[0], 1
    for f in fractions:
        d = f * total
        piece = [start_pt]
        i = start_i
        while i < len(points) and cumul[i] < d:
            piece.append(points[i])
            i += 1
        cut = _point_at(points, cumul, d)
        piece.append(cut)
        pieces.append(piece)
        start_d, start_pt, start_i = d, cut, i
    piece = [start_pt] + list(points[start_i:])
    if len(piece) == 1:
        piece.append(points[-1])
    pieces.append(piece)
    return pieces


# ---------------------------------------------------------------------------
# Graphe routier
# ---------------------------------------------------------------------------

def edge_speed_kmh(troncon, profil, profils):
    """Même règle que apps.geography.services.itineraire.vitesse_kmh."""
    if troncon.get("kmh") and profil != "pied":
        return troncon["kmh"]
    table = profils[profil]
    key = "raccord" if troncon.get("raccord") else troncon.get("categorie")
    return table.get(key) or table["autre"]


def _adjacency(troncons, profil, profils):
    adj = defaultdict(list)
    for tid, t in troncons.items():
        if t["debut"] == t["fin"]:
            continue
        seconds = t["longueur"] / (edge_speed_kmh(t, profil, profils) * 1000 / 3600)
        adj[t["debut"]].append((t["fin"], seconds, tid))
        adj[t["fin"]].append((t["debut"], seconds, tid))
    return adj


def _dijkstra_pred(adj, source, targets, cutoff):
    dist = {source: 0.0}
    pred = {}
    remaining = set(targets) - {source}
    heap = [(0.0, source)]
    while heap and remaining:
        d, node = heapq.heappop(heap)
        if d > dist.get(node, math.inf):
            continue
        remaining.discard(node)
        for nxt, w, tid in adj.get(node, ()):
            nd = d + w
            if nd <= cutoff and nd < dist.get(nxt, math.inf):
                dist[nxt] = nd
                pred[nxt] = (node, tid)
                heapq.heappush(heap, (nd, nxt))
    return pred


def useful_troncons(troncons, access_tids, profils, profiles=("moto", "pied"), cutoff=DIJKSTRA_CUTOFF_S):
    """Union des tronçons des plus courts chemins entre extrémités des tronçons d'accès (+ tronçons d'accès)."""
    sources = set()
    for tid in access_tids:
        t = troncons.get(tid)
        if t:
            sources.update((t["debut"], t["fin"]))
    used = {tid for tid in access_tids if tid in troncons}
    for profil in profiles:
        adj = _adjacency(troncons, profil, profils)
        for s in sources:
            pred = _dijkstra_pred(adj, s, sources, cutoff)
            for target in sources:
                node = target
                while node != s and node in pred:
                    node, tid = pred[node]
                    used.add(tid)
    return used


def build_graph(troncons, used, villages, proj):
    """Nœuds et arêtes en mètres réels, tronçons d'accès coupés au point d'accès de chaque village.

    Renvoie (nodes {key: (xr, zr)}, edges [dict], access_node {village_key: node_key}).
    """
    cuts = defaultdict(list)  # tid -> [(fraction, village_key)]
    for v in villages:
        acc = v.get("acces")
        if acc and acc["troncon_id"] in used:
            cuts[acc["troncon_id"]].append((min(max(float(acc["fraction"]), 0.0), 1.0), v["key"]))

    nodes = {}
    edges = []
    access_node = {}

    def add_node(key, lonlat=None, xy=None):
        if key not in nodes:
            nodes[key] = xy if xy is not None else proj.real(*lonlat)
        return key

    for tid in sorted(used, key=str):
        t = troncons[tid]
        if t["debut"] == t["fin"]:
            continue
        pts = [proj.real(lon, lat) for lon, lat in t["coords"]]
        if len(pts) < 2:
            continue
        a = add_node(("n", t["debut"]), xy=pts[0])
        b = add_node(("n", t["fin"]), xy=pts[-1])
        base = {"cat": "raccord" if t.get("raccord") else t["categorie"], "kmh": t.get("kmh")}
        tcuts = sorted(cuts.get(tid, []))
        inner = [(f, vk) for f, vk in tcuts if 0.0 < f < 1.0]
        for f, vk in tcuts:
            if f <= 0.0:
                access_node[vk] = a
            elif f >= 1.0:
                access_node[vk] = b
        if not inner:
            edges.append({**base, "a": a, "b": b, "len_m": t["longueur"], "pts": pts})
            continue
        fractions = [f for f, _ in inner]
        pieces = split_polyline(pts, fractions)
        bounds = [0.0] + fractions + [1.0]
        chain = [a]
        for (f, vk), piece in zip(inner, pieces):
            key = ("acc", vk)
            add_node(key, xy=piece[-1])
            access_node[vk] = key
            chain.append(key)
        chain.append(b)
        for i, piece in enumerate(pieces):
            if chain[i] == chain[i + 1]:
                continue  # deux villages au même point
            edges.append({
                **base, "a": chain[i], "b": chain[i + 1],
                "len_m": (bounds[i + 1] - bounds[i]) * t["longueur"], "pts": piece,
            })
    return nodes, edges, access_node


def merge_chains(edges, protected):
    """Fusionne les chaînes de nœuds de degré 2 de même catégorie (et même vitesse forcée)."""
    edges = {i: dict(e) for i, e in enumerate(edges)}
    incident = defaultdict(set)
    for i, e in edges.items():
        incident[e["a"]].add(i)
        incident[e["b"]].add(i)
    next_id = len(edges)
    changed = True
    while changed:
        changed = False
        for node in list(incident.keys()):
            ids = incident.get(node)
            if not ids or len(ids) != 2 or node in protected:
                continue
            i, j = sorted(ids)
            e1, e2 = edges[i], edges[j]
            if e1["cat"] != e2["cat"] or e1.get("kmh") != e2.get("kmh"):
                continue
            o1 = e1["b"] if e1["a"] == node else e1["a"]
            o2 = e2["b"] if e2["a"] == node else e2["a"]
            if o1 == node or o2 == node or o1 == o2:
                continue  # boucle : on garde le nœud
            p1 = e1["pts"] if e1["b"] == node else e1["pts"][::-1]  # o1 -> node
            p2 = e2["pts"] if e2["a"] == node else e2["pts"][::-1]  # node -> o2
            merged = {"cat": e1["cat"], "kmh": e1.get("kmh"), "a": o1, "b": o2,
                      "len_m": e1["len_m"] + e2["len_m"], "pts": p1 + p2[1:]}
            del edges[i], edges[j]
            incident[o1].discard(i)
            incident[o2].discard(j)
            del incident[node]
            edges[next_id] = merged
            incident[o1].add(next_id)
            incident[o2].add(next_id)
            next_id += 1
            changed = True
    return list(edges.values())


def dijkstra_seconds(nodes_edges, profil, profils, source, target):
    """Durée de route (s) entre deux nœuds du graphe exporté (pour les tests et l'autocontrôle)."""
    adj = defaultdict(list)
    for e in nodes_edges:
        t = {"kmh": e.get("kmh"), "raccord": e["cat"] == "raccord", "categorie": e["cat"]}
        w = e["len_m"] / (edge_speed_kmh(t, profil, profils) * 1000 / 3600)
        adj[e["a"]].append((e["b"], w))
        adj[e["b"]].append((e["a"], w))
    dist = {source: 0.0}
    heap = [(0.0, source)]
    while heap:
        d, node = heapq.heappop(heap)
        if node == target:
            return d
        if d > dist.get(node, math.inf):
            continue
        for nxt, w in adj[node]:
            nd = d + w
            if nd < dist.get(nxt, math.inf):
                dist[nxt] = nd
                heapq.heappush(heap, (nd, nxt))
    return None


# ---------------------------------------------------------------------------
# Construction de la carte
# ---------------------------------------------------------------------------

def _stable_offset(key, radius_min=6.0, radius_max=10.0):
    digest = hashlib.sha1(str(key).encode("utf-8")).digest()
    angle = digest[0] / 255.0 * 2 * math.pi
    radius = radius_min + digest[1] / 255.0 * (radius_max - radius_min)
    return math.cos(angle) * radius, math.sin(angle) * radius


def _largest_ring(geometry):
    if not isinstance(geometry, dict):
        return []
    gtype, coords = geometry.get("type"), geometry.get("coordinates") or []
    rings = []
    if gtype == "Polygon" and coords:
        rings = [coords[0]]
    elif gtype == "MultiPolygon":
        rings = [poly[0] for poly in coords if poly]
    return max(rings, key=len) if rings else []


def build_map(source):
    """Carte schéma 1 à partir d'un dictionnaire préparé par la commande.

    ``source`` : code, titre, generated_at, profils, troncons {tid: {...}}, villages [{key, nom, lon, lat, acces}],
    ouvrages [{key, type, village, lon, lat, annee, saisonnier, managed, groupes [{kind, count, billing, village}]}],
    bureau (clé village), chef_lieu (clé village), contour (géométrie GeoJSON ou None), checks [{from, to, moto_s, pied_s}].
    """
    villages = [v for v in source["villages"] if v.get("lon") is not None and v.get("lat") is not None]
    if not villages:
        raise ExportError("Aucun village avec GPS.")
    lons = [v["lon"] for v in villages]
    lats = [v["lat"] for v in villages]
    lon0, lat0 = (min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2
    proj = Projection(lon0, lat0)

    troncons = source["troncons"]
    access_tids = {v["acces"]["troncon_id"] for v in villages if v.get("acces")}
    used = useful_troncons(troncons, access_tids, source["profils"])
    nodes_r, edges_r, access_node = build_graph(troncons, used, villages, proj)
    edges_r = merge_chains(edges_r, protected=set(access_node.values()))

    # Identifiants séquentiels
    village_ids = {v["key"]: f"v{i:02d}" for i, v in enumerate(villages, 1)}
    used_nodes = sorted({e["a"] for e in edges_r} | {e["b"] for e in edges_r}, key=str)
    node_ids = {key: f"n{i}" for i, key in enumerate(used_nodes, 1)}

    out_nodes = [{"id": node_ids[k], "x": proj.game(*nodes_r[k])[0], "z": proj.game(*nodes_r[k])[1]} for k in used_nodes]
    out_edges = []
    for i, e in enumerate(edges_r, 1):
        pts = douglas_peucker(e["pts"], SIMPLIFY_ROUTE_M)
        item = {
            "id": f"e{i}", "a": node_ids[e["a"]], "b": node_ids[e["b"]],
            "len_m": int(round(e["len_m"])), "cat": e["cat"],
            "pts": [list(proj.game(x, z)) for x, z in pts],
        }
        if e.get("kmh"):
            item["kmh"] = e["kmh"]
        out_edges.append(item)

    # Ouvrages
    ouvrages = [o for o in source["ouvrages"] if o.get("village") in village_ids]
    population = defaultdict(int)
    village_by_key = {v["key"]: v for v in villages}
    name_counts = defaultdict(int)
    out_ouvrages = []
    for i, o in enumerate(ouvrages, 1):
        vkey = o["village"]
        label = OUVRAGE_LABELS[o["type"]]
        base_name = f"{label} {village_by_key[vkey]['nom']}"
        name_counts[base_name] += 1
        name = base_name if name_counts[base_name] == 1 else f"{base_name} {name_counts[base_name]}"
        if o.get("lon") is not None and o.get("lat") is not None:
            xr, zr = proj.real(o["lon"], o["lat"])
            xr = round(xr / OUVRAGE_ROUND_M) * OUVRAGE_ROUND_M
            zr = round(zr / OUVRAGE_ROUND_M) * OUVRAGE_ROUND_M
            x, z = proj.game(xr, zr)
        else:
            vx, vz = proj.to_game(village_by_key[vkey]["lon"], village_by_key[vkey]["lat"])
            dx, dz = _stable_offset((source["code"], i))
            x, z = round(vx + dx, 1), round(vz + dz, 1)
        groupes = []
        for g in sorted(o.get("groupes") or [], key=lambda g: (GROUP_ORDER.index(g["kind"]), str(g["village"]))):
            gv = g["village"] if g["village"] in village_ids else vkey
            groupes.append({"kind": g["kind"], "count": int(g["count"]), "billing": g["billing"], "village": village_ids[gv]})
            population[gv] += GROUP_POPULATION[g["kind"]] * int(g["count"])
        out_ouvrages.append({
            "id": f"o{i:02d}", "type": o["type"], "nom": name, "village": village_ids[vkey], "x": x, "z": z,
            "annee": o.get("annee"), "saisonnier": bool(o.get("saisonnier")), "managed": bool(o.get("managed", True)),
            "groupes": groupes,
        })

    out_villages = []
    for v in villages:
        x, z = proj.to_game(v["lon"], v["lat"])
        item = {"id": village_ids[v["key"]], "nom": v["nom"], "x": x, "z": z,
                "chef_lieu": v["key"] == source.get("chef_lieu"), "habitants": population.get(v["key"], 0)}
        acc = v.get("acces")
        if acc and v["key"] in access_node and access_node[v["key"]] in node_ids:
            item["acces"] = {"node": node_ids[access_node[v["key"]]], "walk_m": int(round(acc["distance_m"] or 0)),
                             "principal": bool(acc.get("principal"))}
        out_villages.append(item)

    # Contour
    ring = _largest_ring(source.get("contour"))
    contour = []
    if ring:
        pts = douglas_peucker([proj.real(lon, lat) for lon, lat in ring], SIMPLIFY_CONTOUR_M)
        tol = SIMPLIFY_CONTOUR_M
        while len(pts) > CONTOUR_MAX_POINTS:
            tol *= 1.5
            pts = douglas_peucker(pts, tol)
        contour = [list(proj.game(x, z)) for x, z in pts]

    xs = [n["x"] for n in out_nodes] + [v["x"] for v in out_villages] + [o["x"] for o in out_ouvrages]
    zs = [n["z"] for n in out_nodes] + [v["z"] for v in out_villages] + [o["z"] for o in out_ouvrages]
    checks = [
        {"from": village_ids[c["from"]], "to": village_ids[c["to"]], "moto_s": int(round(c["moto_s"])),
         "pied_s": int(round(c["pied_s"]))}
        for c in source.get("checks") or [] if c["from"] in village_ids and c["to"] in village_ids
    ]
    bureau = source.get("bureau") if source.get("bureau") in village_ids else source.get("chef_lieu")
    data = {
        "schema": SCHEMA_VERSION,
        "code": source["code"],
        "titre": source["titre"],
        "generated_at": source.get("generated_at", ""),
        "source": source.get("source_label", "hydria-local"),
        "projection": {"lon0": round(lon0, 5), "lat0": round(lat0, 5), "scale": WORLD_SCALE},
        "bounds": {"minX": min(xs), "maxX": max(xs), "minZ": min(zs), "maxZ": max(zs)},
        "profils": source["profils"],
        "contour": contour,
        "bureau": {"village": village_ids.get(bureau, out_villages[0]["id"])},
        "villages": out_villages,
        "ouvrages": out_ouvrages,
        "nodes": out_nodes,
        "edges": out_edges,
        "checks": checks,
        "stats": {
            "villages": len(out_villages), "ouvrages": len(out_ouvrages),
            "points_eau": sum(g["count"] for o in out_ouvrages for g in o["groupes"]), "edges": len(out_edges),
        },
    }
    return data


def verify_checks(data):
    """Écart relatif (client / serveur - 1) de chaque contrôle, en recalculant sur le graphe exporté.

    Durée = marche village -> route aux deux bouts (4 km/h) + plus court chemin entre nœuds d'accès.
    """
    villages = {v["id"]: v for v in data["villages"]}
    out = []
    for c in data.get("checks", []):
        a, b = villages.get(c["from"]), villages.get(c["to"])
        if not a or not b or "acces" not in a or "acces" not in b:
            out.append((c, None, None))
            continue
        walk = (a["acces"]["walk_m"] + b["acces"]["walk_m"]) / (WALK_KMH * 1000 / 3600)
        row = []
        for profil in ("moto", "pied"):
            road = dijkstra_seconds(data["edges"], profil, data["profils"], a["acces"]["node"], b["acces"]["node"])
            server = c[f"{profil}_s"]
            row.append(None if road is None or not server else (road + walk) / server - 1)
        out.append((c, row[0], row[1]))
    return out


# ---------------------------------------------------------------------------
# Garde-fous d'anonymisation
# ---------------------------------------------------------------------------

def assert_anonymous(data, real_ouvrage_names=()):
    """Lève ExportError si la carte contient un champ interdit ou un nom réel d'ouvrage (§4.2 point 11)."""
    real_names = {n.strip().lower() for n in real_ouvrage_names if n and len(n.strip()) >= 4}

    def walk(value, path):
        if isinstance(value, dict):
            for key, item in value.items():
                if key.lower() in FORBIDDEN_KEYS or key.lower().startswith(("tel", "phone", "montant")):
                    raise ExportError(f"Champ interdit {path}.{key}")
                if key == "nom" and not (path.startswith("$.villages[") or path.startswith("$.ouvrages[")):
                    raise ExportError(f"Clé nom interdite en {path}")
                walk(item, f"{path}.{key}")
        elif isinstance(value, list):
            for i, item in enumerate(value):
                walk(item, f"{path}[{i}]")
        elif isinstance(value, str):
            if UUID_RE.search(value):
                raise ExportError(f"UUID réel en {path}")

    walk(data, "$")
    for o in data.get("ouvrages", []):
        if not GENERATED_OUVRAGE_NAME.match(o.get("nom", "")):
            raise ExportError(f"Nom d'ouvrage non généré : {o.get('id')}")
        if o["nom"].strip().lower() in real_names:
            raise ExportError(f"Nom réel d'ouvrage exporté : {o.get('id')}")
        for key in ("id",):
            if not re.fullmatch(r"o\d{2,}", o[key]):
                raise ExportError("Identifiant d'ouvrage non séquentiel")
    for v in data.get("villages", []):
        if not re.fullmatch(r"v\d{2,}", v["id"]):
            raise ExportError("Identifiant de village non séquentiel")
    return True
