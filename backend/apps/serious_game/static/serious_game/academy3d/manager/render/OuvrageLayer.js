// Ouvrages du mode Gestionnaire (spec Gestionnaire §5.3) : jetons instanciés par type + vues complètes près de la caméra.
import * as THREE from 'three';
import { createOuvrageView } from 'a3d/render/props/index.js';
import { tokenGeometry, TOKEN_COLORS, ouvrageVisualState } from 'a3d/manager/render/props_manager.js';

const NEAR_M = 120;
const NEAR_N = { low: 6, medium: 12, high: 20 };
const VIEW_KIND = { aepg: 'chateau', pmh: 'pompe', puits: 'pompe' };
const VIEW_STATE = { ok: 'healthy', broken: 'broken', repairing: 'repairing', off: 'repairing' };
const HIDDEN = new THREE.Matrix4().makeScale(0, 0, 0);

export class OuvrageLayer {
  constructor(engine, map, { tier = 'medium' } = {}) {
    this.engine = engine;
    this.tier = tier;
    this.group = new THREE.Group();
    this.group.name = 'manager-ouvrages';
    this.meshes = new Map();
    this.slot = [];          // index ouvrage -> {type, i}
    const byType = new Map();
    map.ouvrages.forEach((o, idx) => {
      if (!byType.has(o.type)) byType.set(o.type, []);
      this.slot[idx] = { type: o.type, i: byType.get(o.type).length };
      byType.get(o.type).push(idx);
    });
    const mat = engine.materials.get('worldSoft');
    const m4 = new THREE.Matrix4();
    const c = new THREE.Color();
    for (const [type, list] of byType) {
      const mesh = new THREE.InstancedMesh(tokenGeometry(type), mat, list.length);
      list.forEach((idx, i) => {
        const o = map.ouvrages[idx];
        mesh.setMatrixAt(i, m4.makeTranslation(o.x, 0, o.z));
        mesh.setColorAt(i, c.setHex(TOKEN_COLORS.unmanaged));
      });
      mesh.castShadow = true;
      mesh.name = `tokens:${type}`;
      this.meshes.set(type, mesh);
      this.group.add(mesh);
    }
    this.anchors = map.ouvrages.map((o) => {
      const a = new THREE.Object3D();
      a.position.set(o.x, 0, o.z);
      this.group.add(a);
      return a;
    });
    this.near = new Map();   // index ouvrage -> view
    this._version = -1;
    this._m4 = m4;
    this._c = c;
    this._nearTimer = 0;
    engine.scene.add(this.group);
  }

  /** Couleurs d'état (seulement quand la vue de simulation change) et vues proches (4 fois par seconde). */
  update(view, dt, cameraTarget) {
    if (view.version !== this._version) {
      this._version = view.version;
      view.ouvrages.forEach((o, idx) => {
        const s = this.slot[idx];
        const mesh = this.meshes.get(s.type);
        mesh.setColorAt(s.i, this._c.setHex(TOKEN_COLORS[ouvrageVisualState(o)] ?? TOKEN_COLORS.ok));
        const near = this.near.get(idx);
        if (near) near.setState(VIEW_STATE[ouvrageVisualState(o)] || 'healthy');
      });
      for (const mesh of this.meshes.values()) if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    }
    this._nearTimer -= dt;
    if (this._nearTimer <= 0) { this._nearTimer = 0.25; this._updateNear(view, cameraTarget); }
    for (const v of this.near.values()) v.update(dt, this.engine.time);
  }

  _updateNear(view, target) {
    const max = NEAR_N[this.tier] || NEAR_N.medium;
    const cand = [];
    view.ouvrages.forEach((o, idx) => {
      if (!o.managed || !VIEW_KIND[o.type]) return;
      const d = Math.hypot(o.x - target.x, o.z - target.z);
      if (d <= NEAR_M) cand.push([d, idx]);
    });
    cand.sort((a, b) => a[0] - b[0]);
    const want = new Set(cand.slice(0, max).map((c) => c[1]));
    for (const [idx, v] of this.near) {
      if (want.has(idx)) continue;
      this.group.remove(v.object3d); v.dispose(); this.near.delete(idx);
      this._showToken(idx, view.ouvrages[idx], true);
    }
    for (const idx of want) {
      if (this.near.has(idx)) continue;
      const o = view.ouvrages[idx];
      const v = createOuvrageView({ id: o.id, kind: VIEW_KIND[o.type], pos: [o.x, 0, o.z], params: { level: 0.7 },
        state: VIEW_STATE[ouvrageVisualState(o)] || 'healthy' });
      v.object3d.scale.setScalar(o.type === 'aepg' ? 1.6 : 2.2);
      this.group.add(v.object3d);
      this.near.set(idx, v);
      this._showToken(idx, o, false);
    }
    for (const mesh of this.meshes.values()) mesh.instanceMatrix.needsUpdate = true;
  }

  _showToken(idx, o, show) {
    const s = this.slot[idx];
    const mesh = this.meshes.get(s.type);
    mesh.setMatrixAt(s.i, show ? this._m4.makeTranslation(o.x, 0, o.z) : HIDDEN);
  }

  /** Point d'ancrage (Object3D) au sol d'un ouvrage, pour les icônes et anneaux. */
  anchor(idx) { return this.anchors[idx]; }

  dispose() {
    for (const v of this.near.values()) v.dispose();
    for (const m of this.meshes.values()) m.dispose();
    this.engine.scene.remove(this.group);
  }
}
