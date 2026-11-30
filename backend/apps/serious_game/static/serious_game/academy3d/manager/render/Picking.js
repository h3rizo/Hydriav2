// Choix d'une cible à l'écran sans lancer de rayon sur les maillages (spec Gestionnaire §5.5) :
// projection des unités, ouvrages et villages ; sinon intersection rayon / plan y = 0.
import * as THREE from 'three';

const RADIUS_PX = 28, RADIUS_TOUCH_PX = 44;
const _p = { x: 0, y: 0, visible: false };
const _v = new THREE.Vector3();

export class Picking {
  constructor(engine) {
    this.engine = engine;
    this.ray = new THREE.Raycaster();
    this.plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
    this._ndc = new THREE.Vector2();
    this._hit = new THREE.Vector3();
  }

  _screen(x, y, z) {
    _v.set(x, y, z);
    return this.engine.project(_v, _p);
  }

  /** {kind:'unit'|'ouvrage'|'village', id, index} ou {kind:'ground', x, z} ou null. */
  pick(sx, sy, view, { touch = false } = {}) {
    const R = touch ? RADIUS_TOUCH_PX : RADIUS_PX;
    let best = null, bd = R * R;
    const consider = (kind, id, index, x, y, z, bias = 0) => {
      const p = this._screen(x, y, z);
      if (!p.visible) return;
      const d = (p.x - sx) ** 2 + (p.y - sy) ** 2 - bias;
      if (d < bd) { bd = d; best = { kind, id, index }; }
    };
    view.units.forEach((u, i) => { if (!u.removed && u.available) consider('unit', u.id, i, u.x, 2.5, u.z, 200); });
    view.ouvrages.forEach((o, i) => consider('ouvrage', o.id, i, o.x, 3, o.z, 100));
    view.villages.forEach((v, i) => consider('village', v.id, i, v.x, 0, v.z));
    if (best) return best;
    const g = this.ground(sx, sy);
    return g ? { kind: 'ground', x: g.x, z: g.z } : null;
  }

  ground(sx, sy) {
    const e = this.engine;
    this._ndc.set((sx / e.width) * 2 - 1, -(sy / e.height) * 2 + 1);
    this.ray.setFromCamera(this._ndc, e.camera);
    return this.ray.ray.intersectPlane(this.plane, this._hit) ? { x: this._hit.x, z: this._hit.z } : null;
  }

  /** Unités dont la projection tombe dans un rectangle écran. */
  unitsInRect(x0, y0, x1, y1, view) {
    const minX = Math.min(x0, x1), maxX = Math.max(x0, x1), minY = Math.min(y0, y1), maxY = Math.max(y0, y1);
    const out = [];
    for (const u of view.units) {
      if (u.removed || !u.available) continue;
      const p = this._screen(u.x, 1.5, u.z);
      if (p.visible && p.x >= minX && p.x <= maxX && p.y >= minY && p.y <= maxY) out.push(u.id);
    }
    return out;
  }

  nearestVillage(x, z, view) {
    let best = null, bd = Infinity;
    for (const v of view.villages) { const d = (v.x - x) ** 2 + (v.z - z) ** 2; if (d < bd) { bd = d; best = v; } }
    return best;
  }
}
