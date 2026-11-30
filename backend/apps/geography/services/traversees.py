"""Traversées manquantes du réseau routier (rivières, bas-fonds), repérées à partir des itinéraires aberrants.

Un itinéraire village-village fait une grande boucle quand le réseau ne contient pas le passage réel
(gué, passerelle, sentier, pirogue) : recalculer sur le même réseau redonne la même boucle. Ici, pour
chaque liaison suspecte, on cherche l'endroit où une route atteignable depuis le village de départ passe
à moins de `ecart_max_m` d'une route atteignable depuis le village d'arrivée, et on y crée un tronçon
« Traversée auto » si le trajet devient nettement plus court. Une traversée sert à toutes les liaisons
qui passent par là.

  * Une traversée refusée (tronçon décoché « praticable ») n'est jamais recréée au même endroit.
  * Les traversées sont des tronçons source='raccord', type_voie='traversee_auto' (vitesse de raccord,
    supprimés comme les autres raccords par un nouvel `importer_voies`).
"""
from bisect import bisect_left
from collections import defaultdict

import networkx as nx
from django.db import transaction
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from apps.geography.models import LiaisonVillage
from apps.geography.models_routes import NoeudRoute, TronconRoute

from . import itineraire as it
from .audit_itineraires import analyser_liaisons_suspectes
from .coupures import _decouper
from .liaisons_routes import hors_route
from .reseau_routier import haversine_m, longueur_geodesique_m

TYPE_VOIE = 'traversee_auto'
NOM = 'Traversée auto'
M_PAR_DEGRE = 111_000.0
INF = float('inf')
RAYON_REFUS_M = 150.0      # une traversée refusée bloque toute nouvelle traversée dont les deux bouts sont à moins de ça
SNAP_M = 3.0               # un bout à moins de 3 m d'un nœud existant s'y accroche (pas de découpe)

PARAMETRES_DEFAUT = {
    'ecart_max_m': 600.0,     # longueur maximale d'une traversée créée
    'facteur': 1.5,           # pénalité appliquée à la longueur de la traversée (passage à pied, ligne droite)
    'gain_min': 0.3,          # la liaison doit raccourcir d'au moins 30 %
    'detour_min_m': 1500.0,   # sans la traversée, relier ses deux bouts par le réseau doit coûter au moins ça
}


class Donnees:
    """Réseau praticable en mémoire : graphe pondéré par la longueur + géométries indexées."""

    def __init__(self):
        self.G = nx.Graph()
        self.tids, self.lignes, self.debuts, self.fins, self.longueurs = [], [], [], [], []
        for tid, a, b, geom, longueur in TronconRoute.objects.filter(praticable=True).values_list(
                'id', 'noeud_debut_id', 'noeud_fin_id', 'geometrie', 'longueur_m'):
            if a == b:
                continue
            self.tids.append(tid)
            self.lignes.append(LineString(geom))
            self.debuts.append(a)
            self.fins.append(b)
            self.longueurs.append(longueur)
            if not self.G.has_edge(a, b) or self.G[a][b]['longueur'] > longueur:
                self.G.add_edge(a, b, longueur=longueur)
        self.idx_par_tid = {tid: i for i, tid in enumerate(self.tids)}
        self.coords = {n.id: (float(n.longitude), float(n.latitude))
                       for n in NoeudRoute.objects.filter(id__in=list(self.G.nodes))}
        self.arbre = STRtree(self.lignes) if self.lignes else None
        self.refus = []
        for geom in TronconRoute.objects.filter(type_voie=TYPE_VOIE, praticable=False).values_list('geometrie', flat=True):
            if isinstance(geom, list) and len(geom) >= 2:
                self.refus.append((tuple(geom[0][:2]), tuple(geom[-1][:2])))
        self._virtuels = 0
        self.sur_ligne = defaultdict(list)    # idx -> [(fraction, clé)] des traversées planifiées en mémoire

    # --- points d'attache : {'noeud': id} ou {'idx': indice de ligne, 'f': fraction} + 'xy' -----------------
    def point_ligne(self, idx, f):
        q = self.lignes[idx].interpolate(f, normalized=True)
        return {'idx': idx, 'f': f, 'xy': (q.x, q.y)}

    def _ajouter_virtuel(self, att, persistant=False):
        """Nœud du graphe pour un point d'attache situé au milieu d'une ligne, relié à ses voisins sur la ligne
        (extrémités ou points de traversées déjà planifiées). Temporaire sauf `persistant`."""
        if 'noeud' in att:
            return att['noeud'], False
        self._virtuels += 1
        cle = ('V', self._virtuels)
        i, f, L = att['idx'], att['f'], self.longueurs[att['idx']]
        points = [(0.0, self.debuts[i])] + self.sur_ligne[i] + [(1.0, self.fins[i])]
        k = bisect_left([p[0] for p in points], f)
        k = min(max(k, 1), len(points) - 1)
        (f0, avant), (f1, apres) = points[k - 1], points[k]
        self.G.add_edge(cle, avant, longueur=(f - f0) * L)
        self.G.add_edge(cle, apres, longueur=(f1 - f) * L)
        if persistant:
            self.sur_ligne[i].insert(k - 1, (f, cle))
        return cle, not persistant

    def distances(self, att, cutoff):
        cle, virtuel = self._ajouter_virtuel(att)
        try:
            d = nx.single_source_dijkstra_path_length(self.G, cle, cutoff=cutoff, weight='longueur')
        finally:
            if virtuel:
                self.G.remove_node(cle)
        d.pop(cle, None)
        return d

    def cout_vers(self, d, depart, att):
        """Coût du départ (distances `d` calculées depuis `depart`) jusqu'au point d'attache `att`."""
        if 'noeud' in att:
            return 0.0 if depart.get('noeud') == att['noeud'] else d.get(att['noeud'], INF)
        i, f, L = att['idx'], att['f'], self.longueurs[att['idx']]
        points = [(0.0, self.debuts[i])] + self.sur_ligne[i] + [(1.0, self.fins[i])]
        c = min(d.get(cle, INF) + abs(f - fp) * L for fp, cle in points)
        if depart.get('idx') == i:
            c = min(c, abs(f - depart['f']) * L)
        return c

    def distance_reseau(self, a, b, cutoff):
        return self.cout_vers(self.distances(a, cutoff), a, b)

    def ajouter_traversee(self, t):
        """Ajoute en mémoire une traversée planifiée, pour que les liaisons suivantes en profitent."""
        ca, _ = self._ajouter_virtuel(t['de'], persistant=True)
        cb, _ = self._ajouter_virtuel(t['vers'], persistant=True)
        self.G.add_edge(ca, cb, longueur=t['ecart_m'] * t['facteur'])

    def refusee(self, xy1, xy2):
        for r1, r2 in self.refus:
            for p, q in ((r1, r2), (r2, r1)):
                if haversine_m(*xy1, *p) <= RAYON_REFUS_M and haversine_m(*xy2, *q) <= RAYON_REFUS_M:
                    return True
        return False


def _attache_village(data, acces):
    i = data.idx_par_tid.get(acces['troncon_id'])
    return None if i is None else data.point_ligne(i, acces['fraction'])


def _candidats(data, depart, d_depart, arrivee_xy, arrivee, d_arrivee, objectif, p):
    """Traversées partant des points atteints depuis `depart` vers une ligne atteinte depuis `arrivee`."""
    rayon_deg = p['ecart_max_m'] / M_PAR_DEGRE * 1.1
    points = [(0.0, depart)] + [(c, {'noeud': n, 'xy': data.coords[n]})
                                for n, c in d_depart.items() if n in data.coords]
    sortie = []
    for cout_a, att in points:
        # minorant : la suite du trajet fait au moins la distance à vol d'oiseau jusqu'à l'arrivée
        if cout_a + haversine_m(*att['xy'], *arrivee_xy) >= objectif:
            continue
        pt = Point(att['xy'])
        for i in data.arbre.query(pt.buffer(rayon_deg)):
            i = int(i)
            if att.get('noeud') in (data.debuts[i], data.fins[i]) or att.get('idx') == i:
                continue
            q = nearest_points(data.lignes[i], pt)[0]
            ecart = haversine_m(pt.x, pt.y, q.x, q.y)
            if ecart > p['ecart_max_m']:
                continue
            vers = data.point_ligne(i, data.lignes[i].project(q, normalized=True))
            cout = cout_a + p['facteur'] * ecart + data.cout_vers(d_arrivee, arrivee, vers)
            if cout < objectif:
                sortie.append({'cout': cout, 'ecart_m': ecart, 'de': att, 'vers': vers})
    return sortie


def meilleure_traversee(data, acces_a, acces_b, actuel_estime_m, p):
    """Meilleure traversée pour une liaison, ou None. Retourne aussi la longueur actuelle sur le réseau."""
    a, b = _attache_village(data, acces_a), _attache_village(data, acces_b)
    if a is None or b is None:
        return None, None
    cutoff = actuel_estime_m + 1000
    d_a, d_b = data.distances(a, cutoff), data.distances(b, cutoff)
    actuel = data.cout_vers(d_a, a, b)
    reference = min(actuel, actuel_estime_m)
    objectif = reference * (1 - p['gain_min'])
    candidats = (_candidats(data, a, d_a, b['xy'], b, d_b, objectif, p)
                 + [{**c, 'de': c['vers'], 'vers': c['de']}            # sens arrivée -> départ, remis à l'endroit
                    for c in _candidats(data, b, d_b, a['xy'], a, d_a, objectif, p)])
    candidats.sort(key=lambda c: c['cout'])
    for c in candidats[:15]:
        if data.refusee(c['de']['xy'], c['vers']['xy']):
            continue
        seuil = max(p['detour_min_m'], 4 * c['ecart_m'])
        if data.distance_reseau(c['de'], c['vers'], seuil) <= seuil:
            continue     # les deux bouts sont déjà proches par le réseau : la traversée n'apporterait rien
        return {**c, 'facteur': p['facteur'], 'actuel_m': actuel}, actuel
    return None, actuel


def liaisons_a_traiter(limite=1000, inclure_introuvables=False):
    ids = [item['id'] for item in analyser_liaisons_suspectes(limite=limite)]
    q = LiaisonVillage.objects.filter(pk__in=ids)
    if inclure_introuvables:
        q = q | LiaisonVillage.objects.filter(actif=True, route_statut='introuvable')
    return [l for l in q.filter(route_manuel=False).select_related('village_source', 'village_cible')
            if not hors_route(l)]


def _estime_m(liaison):
    if liaison.distance_route_km:
        return liaison.distance_route_km * 1000
    s, c = liaison.village_source, liaison.village_cible
    if None in (s.longitude, s.latitude, c.longitude, c.latitude):
        return 80_000.0
    direct = haversine_m(float(s.longitude), float(s.latitude), float(c.longitude), float(c.latitude))
    return 4 * direct + 5000


def planifier(data, liaisons, acces, p):
    """Une passe : traversées choisies liaison par liaison, chacune ajoutée en mémoire aussitôt."""
    plan = []
    for l in liaisons:
        if l.village_source_id not in acces or l.village_cible_id not in acces:
            continue
        t, _ = meilleure_traversee(data, acces[l.village_source_id], acces[l.village_cible_id], _estime_m(l), p)
        if t is None:
            continue
        t['liaison'] = f"{l.village_source.nom_village} -> {l.village_cible.nom_village}"
        data.ajouter_traversee(t)
        plan.append(t)
    return plan


def _noeud_pour(data, att):
    if 'noeud' in att:
        return NoeudRoute.objects.get(id=att['noeud'])
    t = TronconRoute.objects.select_related('noeud_debut', 'noeud_fin').get(id=data.tids[att['idx']])
    x, y = att['xy']
    for n in (t.noeud_debut, t.noeud_fin):
        if haversine_m(float(n.longitude), float(n.latitude), x, y) <= SNAP_M:
            return n
    return _decouper(t, att['f'])


@transaction.atomic
def creer(data, t):
    n1, n2 = _noeud_pour(data, t['de']), _noeud_pour(data, t['vers'])
    if n1.id == n2.id:
        return None
    trace = [[float(n1.longitude), float(n1.latitude)], [float(n2.longitude), float(n2.latitude)]]
    return TronconRoute.objects.create(
        nom=NOM, type_voie=TYPE_VOIE, categorie='sentier', source='raccord',
        noeud_debut=n1, noeud_fin=n2, geometrie=trace, longueur_m=longueur_geodesique_m(trace))


def _bilan(data, liaisons, acces, avant):
    lignes = []
    for l in liaisons:
        if l.pk not in avant:
            continue
        a = _attache_village(data, acces.get(l.village_source_id) or {'troncon_id': None, 'fraction': 0})
        b = _attache_village(data, acces.get(l.village_cible_id) or {'troncon_id': None, 'fraction': 0})
        apres = data.distance_reseau(a, b, avant[l.pk] + 1000) if a and b else INF
        lignes.append({
            'liaison_id': str(l.pk), 'source': l.village_source.nom_village, 'cible': l.village_cible.nom_village,
            'avant_km': round(avant[l.pk] / 1000, 2) if avant[l.pk] < INF else None,
            'apres_km': round(apres / 1000, 2) if apres < INF else None,
        })
    return lignes


def combler(params=None, passes=5, dry_run=False, limite=1000, inclure_introuvables=False, log=None):
    """Repère (et crée sauf en simulation) les traversées. Retourne {'traversees': [...], 'liaisons': [...]}.

    Les distances avant/après sont mesurées sur le réseau, en longueur, de route à route (sans la marche
    village-route) ; le recalcul des liaisons se fait ensuite par `calculer_liaisons_routieres`.
    """
    p = {**PARAMETRES_DEFAUT, **(params or {})}
    log = log or (lambda m: None)
    liaisons = liaisons_a_traiter(limite, inclure_introuvables)
    acces = it.acces_villages({v for l in liaisons for v in (l.village_source_id, l.village_cible_id)})
    log(f"[INFO] {len(liaisons)} liaison(s) suspecte(s) à examiner.")
    data = Donnees()
    if data.arbre is None:
        log("[WARNING] Aucun tronçon praticable.")
        return {'traversees': [], 'liaisons': []}

    avant = {}
    for l in liaisons:
        a = _attache_village(data, acces[l.village_source_id]) if l.village_source_id in acces else None
        b = _attache_village(data, acces[l.village_cible_id]) if l.village_cible_id in acces else None
        if a and b:
            avant[l.pk] = data.distance_reseau(a, b, _estime_m(l) + 1000)

    traversees = []
    for numero in range(1, passes + 1):
        plan = planifier(data, liaisons, acces, p)
        faites = 0
        if dry_run:
            faites = len(plan)
            traversees += plan
        else:
            touchees = set()
            for t in plan:
                lignes = {att['idx'] for att in (t['de'], t['vers']) if 'idx' in att}
                if lignes & touchees:
                    continue          # ligne déjà découpée dans cette passe : la traversée sera reprise à la suivante
                if creer(data, t) is not None:
                    touchees |= lignes
                    traversees.append(t)
                    faites += 1
            data = Donnees()       # réseau rechargé avec les vrais tronçons créés
            # les découpes ont déplacé les accès des villages sur les nouveaux tronçons
            acces = it.acces_villages({v for l in liaisons for v in (l.village_source_id, l.village_cible_id)})
        log(f"[INFO] Passe {numero} : {faites} traversée(s){' (simulation)' if dry_run else ''}")
        if not plan:
            break

    for t in traversees:
        t['de_xy'], t['vers_xy'] = t['de']['xy'], t['vers']['xy']
    return {'traversees': traversees, 'liaisons': _bilan(data, liaisons, acces, avant)}


def annuler():
    """Supprime les traversées automatiques encore actives (les refusées restent, pour ne pas être recréées)."""
    n, _ = TronconRoute.objects.filter(type_voie=TYPE_VOIE, praticable=True).delete()
    return n
