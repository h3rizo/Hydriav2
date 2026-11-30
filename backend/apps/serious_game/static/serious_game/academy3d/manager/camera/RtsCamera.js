// Caméra de stratégie du mode Gestionnaire (spec Gestionnaire §5.4) : orbite amortie autour d'un point au sol.
import * as THREE from 'three';

const DEG = Math.PI / 180;
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

export const RTS_CAMERA = Object.freeze({
  pitchDeg: 55, pitchMin: 35, pitchMax: 75,
  distDefault: 140, distMin: 30, distMax: 400,
  fov: 40, smoothS: 0.15, focusS: 0.4, boundsMargin: 50,
});

export class RtsCamera {
  constructor(engine, bounds) {
    this.engine = engine;
    this.camera = engine.camera;
    this.bounds = bounds || { minX: -200, maxX: 200, minZ: -200, maxZ: 200 };
    this.target = new THREE.Vector3(0, 0, 0);
    this.goal = { x: 0, z: 0, yaw: 0, pitch: RTS_CAMERA.pitchDeg * DEG, dist: RTS_CAMERA.distDefault };
    this.cur = { ...this.goal };
    this._focus = null;
    this._look = new THREE.Vector3();
    this.camera.fov = RTS_CAMERA.fov;
    this.camera.near = 1.0;
    this.camera.updateProjectionMatrix();
  }

  setBounds(b) { this.bounds = b; }

  _clampGoal() {
    const m = RTS_CAMERA.boundsMargin, b = this.bounds;
    this.goal.x = clamp(this.goal.x, b.minX - m, b.maxX + m);
    this.goal.z = clamp(this.goal.z, b.minZ - m, b.maxZ + m);
    this.goal.dist = clamp(this.goal.dist, RTS_CAMERA.distMin, RTS_CAMERA.distMax);
    this.goal.pitch = clamp(this.goal.pitch, RTS_CAMERA.pitchMin * DEG, RTS_CAMERA.pitchMax * DEG);
  }

  /** Déplacement relatif à l'écran (dx vers la droite, dy vers le haut de l'écran), en mètres de jeu. */
  pan(dx, dy) {
    this._focus = null;
    const s = Math.sin(this.goal.yaw), c = Math.cos(this.goal.yaw);
    // yaw 0 = regarder vers le nord (-Z) : droite écran = +X, haut écran = -Z
    this.goal.x += dx * c - dy * s;
    this.goal.z += -dx * s - dy * c;
    this._clampGoal();
  }

  /** Déplacement en pixels écran (glisser) : la vitesse suit la distance. */
  panPixels(px, py) {
    const k = (this.cur.dist * Math.tan((RTS_CAMERA.fov * DEG) / 2) * 2) / Math.max(1, this.engine.height);
    this.pan(-px * k, py * k);
  }

  zoom(factor) { this.goal.dist *= factor; this._clampGoal(); }
  rotate(dyaw) { this.goal.yaw += dyaw; }
  tilt(dpitch) { this.goal.pitch += dpitch; this._clampGoal(); }

  focus(x, z, dist = null) {
    this._focus = { t: 0, from: { x: this.cur.x, z: this.cur.z, dist: this.cur.dist }, to: { x, z, dist: dist ?? this.goal.dist } };
    this.goal.x = x; this.goal.z = z;
    if (dist) this.goal.dist = dist;
    this._clampGoal();
  }

  /** Temps réel (non mis à l'échelle par la vitesse de simulation). */
  update(dt) {
    const g = this.goal, c = this.cur;
    if (this._focus) {
      const f = this._focus;
      f.t = Math.min(1, f.t + dt / RTS_CAMERA.focusS);
      const e = f.t < 0.5 ? 2 * f.t * f.t : 1 - (-2 * f.t + 2) ** 2 / 2;
      c.x = f.from.x + (f.to.x - f.from.x) * e;
      c.z = f.from.z + (f.to.z - f.from.z) * e;
      c.dist = f.from.dist + (g.dist - f.from.dist) * e;
      if (f.t >= 1) this._focus = null;
    } else {
      const k = 1 - Math.exp(-dt / (RTS_CAMERA.smoothS / 3));
      c.x += (g.x - c.x) * k;
      c.z += (g.z - c.z) * k;
      c.dist += (g.dist - c.dist) * k;
    }
    const k2 = 1 - Math.exp(-dt / (RTS_CAMERA.smoothS / 3));
    c.yaw += (g.yaw - c.yaw) * k2;
    c.pitch += (g.pitch - c.pitch) * k2;

    this.target.set(c.x, 0, c.z);
    const horiz = Math.cos(c.pitch) * c.dist;
    const cam = this.camera;
    cam.position.set(c.x + Math.sin(c.yaw) * horiz, Math.sin(c.pitch) * c.dist, c.z + Math.cos(c.yaw) * horiz);
    this._look.set(c.x, 0, c.z);
    cam.lookAt(this._look);
    const far = c.dist + 300;
    if (Math.abs(cam.far - far) > 5) { cam.far = far; cam.updateProjectionMatrix(); }
    if (this.engine.scene.fog) {
      const fog = this.engine.scene.fog;
      if (fog.isFog) { fog.near = c.dist * 1.2; fog.far = c.dist > 250 ? 1e6 : c.dist + 400; }
    }
    this.engine.setFocus(this.target);
  }
}
