// Routeur du mode Gestionnaire : plus courts chemins sur le graphe de la carte (spec §4.6, §2.3, amendement M2).
// Sans three. Les durées reproduisent apps.geography.services.itineraire (vitesses PROFILS + marche 4 km/h).
import { MCONST } from 'a3d/manager/sim/constants.js';
import { mudMultiplier } from 'a3d/manager/sim/calendar.js';

class MinHeap {
  constructor() { this.k = []; this.v = []; }
  get size() { return this.k.length; }
  push(key, val) {
    const k = this.k, v = this.v; let i = k.length; k.push(key); v.push(val);
    while (i > 0) { const p = (i - 1) >> 1; if (k[p] <= key) break; k[i] = k[p]; v[i] = v[p]; i = p; }
    k[i] = key; v[i] = val;
  }
  pop() {
    const k = this.k, v = this.v; const topV = v[0], topK = k[0];
    const lastK = k.pop(), lastV = v.pop();
    if (k.length) {
      let i = 0; const n = k.length;
      for (;;) {
        let c = 2 * i + 1; if (c >= n) break;
        if (c + 1 < n && k[c + 1] < k[c]) c++;
        if (k[c] >= lastK) break;
        k[i] = k[c]; v[i] = v[c]; i = c;
      }
      k[i] = lastK; v[i] = lastV;
    }
    this.lastKey = topK;
    return topV;
  }
}

export class Router {
  constructor(map) {
    this.map = map;
    this.nodeIndex = new Map();
    this.nodes = map.nodes.map((n, i) => { this.nodeIndex.set(n.id, i); return n; });
    this.edges = map.edges;
    this.edgeIndex = new Map(map.edges.map((e, i) => [e.id, i]));
    this.adj = this.nodes.map(() => []);
    this.edgeLen = new Float64Array(map.edges.length); // longueur géométrique (jeu) de chaque arête
    map.edges.forEach((e, i) => {
      const a = this.nodeIndex.get(e.a), b = this.nodeIndex.get(e.b);
      e._ai = a; e._bi = b;
      this.adj[a].push(i); this.adj[b].push(i);
      let L = 0;
      for (let k = 1; k < e.pts.length; k++) L += Math.hypot(e.pts[k][0] - e.pts[k - 1][0], e.pts[k][1] - e.pts[k - 1][1]);
      this.edgeLen[i] = L;
    });
    this.villages = new Map(map.villages.map((v) => [v.id, v]));
    this.cuts = new Set();
    this.cutsVersion = 0;
    this._cache = new Map();
  }

  setCuts(edgeIds) {
    this.cuts = new Set(edgeIds);
    this.cutsVersion++;
    this._cache.clear();
  }

  speedKmh(edge, profile) {
    if (profile === 'velo') return MCONST.VELO_KMH[edge.cat] ?? MCONST.VELO_KMH.autre;
    if (edge.kmh && profile === 'moto') return edge.kmh;
    const table = this.map.profils[profile] || this.map.profils.pied;
    return table[edge.cat] ?? table.autre;
  }

  edgeSeconds(i, profile, mud = 0, boots = false) {
    const e = this.edges[i];
    const kmh = this.speedKmh(e, profile) * mudMultiplier(profile, e.cat, mud, boots);
    return e.len_m / (kmh / 3.6);
  }

  _tree(srcIndex, profile, mud, boots) {
    const key = `${srcIndex}|${profile}|${mud}|${boots ? 1 : 0}`;
    let tree = this._cache.get(key);
    if (tree) return tree;
    const n = this.nodes.length;
    const dist = new Float64Array(n).fill(Infinity);
    const predEdge = new Int32Array(n).fill(-1);
    dist[srcIndex] = 0;
    const heap = new MinHeap();
    heap.push(0, srcIndex);
    while (heap.size) {
      const u = heap.pop(); const d = heap.lastKey;
      if (d > dist[u]) continue;
      for (const ei of this.adj[u]) {
        if (this.cuts.size && this.cuts.has(this.edges[ei].id)) continue;
        const e = this.edges[ei];
        const v = e._ai === u ? e._bi : e._ai;
        const nd = d + this.edgeSeconds(ei, profile, mud, boots);
        if (nd < dist[v]) { dist[v] = nd; predEdge[v] = ei; heap.push(nd, v); }
      }
    }
    tree = { dist, predEdge };
    if (this._cache.size > 400) this._cache.clear();
    this._cache.set(key, tree);
    return tree;
  }

  /** Point d'accroche d'un lieu : {village} ou {node}. */
  _anchor(place) {
    if (place.village) {
      const v = this.villages.get(place.village);
      if (!v || !v.acces) return null;
      return { node: this.nodeIndex.get(v.acces.node), walkS: v.acces.walk_m / (MCONST.WALK_KMH / 3.6), xy: [v.x, v.z] };
    }
    if (place.node !== undefined) {
      const ni = typeof place.node === 'number' ? place.node : this.nodeIndex.get(place.node);
      if (ni === undefined) return null;
      return { node: ni, walkS: 0, xy: [this.nodes[ni].x, this.nodes[ni].z] };
    }
    return null;
  }

  /** Durée seule (s) entre deux lieux, ou Infinity. */
  seconds(from, to, opts = {}) {
    const a = this._anchor(from), b = this._anchor(to);
    if (!a || !b) return Infinity;
    if (from.village && from.village === to.village) return 0;
    const tree = this._tree(a.node, opts.profile || 'pied', opts.mud || 0, !!opts.boots);
    return a.walkS + tree.dist[b.node] + b.walkS;
  }

  /**
   * Itinéraire détaillé : { seconds, roadM, pts: [[x,z]...], times: [s cumulées], nodes: [index de nœud | -1] }.
   * Les temps sont répartis le long des polylignes proportionnellement à la longueur géométrique.
   */
  route(from, to, opts = {}) {
    const a = this._anchor(from), b = this._anchor(to);
    if (!a || !b) return null;
    const profile = opts.profile || 'pied', mud = opts.mud || 0, boots = !!opts.boots;
    if (from.village && from.village === to.village) {
      return { seconds: 0, roadM: 0, pts: [a.xy.slice()], times: [0], nodes: [-1] };
    }
    const tree = this._tree(a.node, profile, mud, boots);
    if (!Number.isFinite(tree.dist[b.node])) return null;
    const edgeSeq = [];
    for (let v = b.node; v !== a.node;) {
      const ei = tree.predEdge[v];
      if (ei < 0) return null;
      edgeSeq.push(ei);
      const e = this.edges[ei];
      v = e._ai === v ? e._bi : e._ai;
    }
    edgeSeq.reverse();
    const pts = [], times = [], nodes = [];
    let t = 0, roadM = 0;
    const push = (xy, time, node) => { pts.push([xy[0], xy[1]]); times.push(time); nodes.push(node); };
    if (from.village) push(a.xy, 0, -1);
    t += a.walkS;
    const startNode = this.nodes[a.node];
    push([startNode.x, startNode.z], t, a.node);
    let cur = a.node;
    for (const ei of edgeSeq) {
      const e = this.edges[ei];
      const forward = e._ai === cur;
      const ptsE = forward ? e.pts : e.pts.slice().reverse();
      const secs = this.edgeSeconds(ei, profile, mud, boots);
      const L = this.edgeLen[ei] || 1;
      let acc = 0;
      for (let k = 1; k < ptsE.length; k++) {
        acc += Math.hypot(ptsE[k][0] - ptsE[k - 1][0], ptsE[k][1] - ptsE[k - 1][1]);
        const last = k === ptsE.length - 1;
        push(ptsE[k], t + secs * Math.min(1, acc / L), last ? (forward ? e._bi : e._ai) : -1);
      }
      t += secs;
      times[times.length - 1] = t;
      roadM += e.len_m;
      cur = forward ? e._bi : e._ai;
    }
    if (to.village) { t += b.walkS; push(b.xy, t, -1); }
    return { seconds: t, roadM, pts, times, nodes };
  }

  /** Nœud le plus proche d'un point (x, z) du jeu. */
  nearestNode(x, z) {
    let best = -1, bd = Infinity;
    for (let i = 0; i < this.nodes.length; i++) {
      const d = (this.nodes[i].x - x) ** 2 + (this.nodes[i].z - z) ** 2;
      if (d < bd) { bd = d; best = i; }
    }
    return best;
  }
}
