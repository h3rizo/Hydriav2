// Unités du mode Gestionnaire (spec Gestionnaire §5.3) : pions instanciés + personnages complets près de la caméra.
import * as THREE from 'three';
import { createCharacter } from 'a3d/render/props/index.js';
import { pawnGeometry, ROLE_COLORS } from 'a3d/manager/render/props_manager.js';

const CAPACITY = 32;
const NEAR_M = 120;
const NEAR_N = { low: 4, medium: 8, high: 12 };
const HIDDEN = new THREE.Matrix4().makeScale(0, 0, 0);

export class UnitLayer {
  constructor(engine, { tier = 'medium' } = {}) {
    this.engine = engine;
    this.tier = tier;
    this.group = new THREE.Group();
    this.group.name = 'manager-units';
    this.mesh = new THREE.InstancedMesh(pawnGeometry(), engine.materials.get('worldSoft'), CAPACITY);
    this.mesh.castShadow = true;
    this.mesh.count = 0;
    this.group.add(this.mesh);
    this.anchors = [];
    this.near = new Map();   // index unité -> personnage
    this._m4 = new THREE.Matrix4(); this._q = new THREE.Quaternion(); this._p = new THREE.Vector3(); this._s = new THREE.Vector3(1, 1, 1);
    this._up = new THREE.Vector3(0, 1, 0);
    this._c = new THREE.Color();
    this._nearTimer = 0;
    engine.scene.add(this.group);
  }

  anchor(i) {
    while (this.anchors.length <= i) { const a = new THREE.Object3D(); this.group.add(a); this.anchors.push(a); }
    return this.anchors[i];
  }

  update(view, dt, target) {
    const units = view.units;
    const n = Math.min(CAPACITY, units.length);
    this.mesh.count = n;
    for (let i = 0; i < n; i++) {
      const u = units[i];
      const a = this.anchor(i);
      a.position.set(u.x, 0, u.z);
      a.visible = !u.removed && u.available;
      const hidden = u.removed || !u.available || this.near.has(i);
      if (hidden) { this.mesh.setMatrixAt(i, HIDDEN); continue; }
      this._q.setFromAxisAngle(this._up, u.heading || 0);
      this._p.set(u.x, 0, u.z);
      this.mesh.setMatrixAt(i, this._m4.compose(this._p, this._q, this._s));
      this.mesh.setColorAt(i, this._c.setHex(ROLE_COLORS[u.role] || 0xffffff));
    }
    this.mesh.instanceMatrix.needsUpdate = true;
    if (this.mesh.instanceColor) this.mesh.instanceColor.needsUpdate = true;

    this._nearTimer -= dt;
    if (this._nearTimer <= 0) { this._nearTimer = 0.25; this._updateNear(units, target); }
    for (const [i, ch] of this.near) {
      const u = units[i];
      ch.object3d.position.set(u.x, 0, u.z);
      ch.object3d.rotation.y = u.heading || 0;
      ch.setPose(u.moving ? 'walk' : (u.state === 'working' ? 'work' : 'idle'), u.moving ? 1 : 0);
      ch.update(dt);
    }
  }

  _updateNear(units, target) {
    const max = NEAR_N[this.tier] || NEAR_N.medium;
    const cand = [];
    units.forEach((u, i) => {
      if (u.removed || !u.available) return;
      const d = Math.hypot(u.x - target.x, u.z - target.z);
      if (d <= NEAR_M) cand.push([d, i]);
    });
    cand.sort((a, b) => a[0] - b[0]);
    const want = new Set(cand.slice(0, max).map((c) => c[1]));
    for (const [i, ch] of this.near) {
      if (!want.has(i)) { this.group.remove(ch.object3d); ch.dispose(); this.near.delete(i); }
    }
    for (const i of want) {
      if (this.near.has(i)) continue;
      const ch = createCharacter('technicien', { tier: this.tier });
      ch.object3d.scale.setScalar(2.2);
      this.group.add(ch.object3d);
      this.near.set(i, ch);
    }
  }

  dispose() {
    for (const ch of this.near.values()) ch.dispose();
    this.mesh.dispose();
    this.engine.scene.remove(this.group);
  }
}
