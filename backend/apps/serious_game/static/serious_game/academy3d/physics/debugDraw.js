// physics/debugDraw.js — `?debug=1` wireframes of colliders, volumes and camera zones (spec §3).
// One LineSegments for everything static (rebuilt only when world.version changes) and one for movers (updated in
// place every frame). Colours: green = walkable top, red = wall (non-walkable), yellow = ramp, cyan = cylinder,
// grey = non-solid or camera-ignored, orange = mover, blue = deep water, light blue = shallow water, magenta = zone.
import * as THREE from 'three';

const COL = Object.freeze({
  walk: 0x22c55e, wall: 0xef4444, ramp: 0xfacc15, cyl: 0x22d3ee, off: 0x64748b, ignore: 0x94a3b8,
  mover: 0xf97316, deep: 0x1e6fd9, shallow: 0x38bdf8, zone: 0xd946ef,
});
const CYL_SEG = 16;
const _c = new THREE.Color();

function pushLine(pos, col, ax, ay, az, bx, by, bz, hex) {
  pos.push(ax, ay, az, bx, by, bz);
  _c.setHex(hex);
  col.push(_c.r, _c.g, _c.b, _c.r, _c.g, _c.b);
}

function pushBox(pos, col, mn, mx, hex) {
  const [x0, y0, z0] = mn, [x1, y1, z1] = mx;
  // bottom, top, verticals
  pushLine(pos, col, x0, y0, z0, x1, y0, z0, hex); pushLine(pos, col, x1, y0, z0, x1, y0, z1, hex);
  pushLine(pos, col, x1, y0, z1, x0, y0, z1, hex); pushLine(pos, col, x0, y0, z1, x0, y0, z0, hex);
  pushLine(pos, col, x0, y1, z0, x1, y1, z0, hex); pushLine(pos, col, x1, y1, z0, x1, y1, z1, hex);
  pushLine(pos, col, x1, y1, z1, x0, y1, z1, hex); pushLine(pos, col, x0, y1, z1, x0, y1, z0, hex);
  pushLine(pos, col, x0, y0, z0, x0, y1, z0, hex); pushLine(pos, col, x1, y0, z0, x1, y1, z0, hex);
  pushLine(pos, col, x1, y0, z1, x1, y1, z1, hex); pushLine(pos, col, x0, y0, z1, x0, y1, z1, hex);
}

function pushCyl(pos, col, c, hex) {
  const y0 = c.min[1], y1 = c.max[1];
  for (let i = 0; i < CYL_SEG; i++) {
    const a0 = (i / CYL_SEG) * Math.PI * 2, a1 = ((i + 1) / CYL_SEG) * Math.PI * 2;
    const x0 = c.cx + Math.cos(a0) * c.r, z0 = c.cz + Math.sin(a0) * c.r;
    const x1 = c.cx + Math.cos(a1) * c.r, z1 = c.cz + Math.sin(a1) * c.r;
    pushLine(pos, col, x0, y0, z0, x1, y0, z1, hex);
    pushLine(pos, col, x0, y1, z0, x1, y1, z1, hex);
    if (i % 4 === 0) pushLine(pos, col, x0, y0, z0, x0, y1, z0, hex);
  }
}

function pushRamp(pos, col, world, c, hex) {
  const yb = c.min[1];
  const x0 = c.min[0], x1 = c.max[0], z0 = c.min[2], z1 = c.max[2];
  const h = (x, z) => world.surfaceAt(c, x, z);
  const corners = [[x0, z0], [x1, z0], [x1, z1], [x0, z1]];
  for (let i = 0; i < 4; i++) {
    const [ax, az] = corners[i], [bx, bz] = corners[(i + 1) % 4];
    pushLine(pos, col, ax, yb, az, bx, yb, bz, hex);              // flat bottom
    pushLine(pos, col, ax, h(ax, az), az, bx, h(bx, bz), bz, hex); // sloped top
    pushLine(pos, col, ax, yb, az, ax, h(ax, az), az, hex);        // verticals
  }
}

export class CollisionDebugView {
  /** opts: {cameraZones?: level.cameraZones, scene?: THREE.Scene (added immediately when given)} */
  constructor(world, { cameraZones = [], scene = null } = {}) {
    this.world = world;
    this.zones = cameraZones || [];
    this.object3d = new THREE.Group();
    this.object3d.name = 'collision-debug';
    this.material = new THREE.LineBasicMaterial({
      vertexColors: true, transparent: true, opacity: 0.85, depthTest: true, depthWrite: false, fog: false, toneMapped: false,
    });
    this._static = new THREE.LineSegments(new THREE.BufferGeometry(), this.material);
    this._static.frustumCulled = false;
    this._static.renderOrder = 10;
    this._movers = new THREE.LineSegments(new THREE.BufferGeometry(), this.material);
    this._movers.frustumCulled = false;
    this._movers.renderOrder = 10;
    this.object3d.add(this._static, this._movers);
    this._version = -1;
    this._moverCount = -1;
    this._mpos = null;
    if (scene) scene.add(this.object3d);
    this.rebuild();
  }

  setZones(zones) {
    this.zones = zones || [];
    this._version = -1;
  }

  /** Rebuilds the static wireframe (colliders, volumes, zones). */
  rebuild() {
    const w = this.world;
    const pos = [], col = [];
    for (const c of w.colliders) {
      let hex;
      if (!c.solid) hex = COL.off;
      else if (c.cameraIgnore && !c.walkable) hex = COL.ignore;
      else if (c.kind === 'ramp') hex = c.walkable ? COL.ramp : COL.wall;
      else if (c.kind === 'cyl') hex = c.walkable ? COL.cyl : COL.wall;
      else hex = c.walkable ? COL.walk : COL.wall;
      if (c.kind === 'cyl') pushCyl(pos, col, c, hex);
      else if (c.kind === 'ramp') pushRamp(pos, col, w, c, hex);
      else pushBox(pos, col, c.min, c.max, hex);
    }
    for (const v of w.volumes) pushBox(pos, col, v.min, v.max, v.kind === 'water_deep' ? COL.deep : COL.shallow);
    for (const z of this.zones) {
      if (!z || !z.min || !z.max) continue;
      const mn = z.min.length >= 3 ? z.min : [z.min[0], -1, z.min[1]];
      const mx = z.max.length >= 3 ? z.max : [z.max[0], 30, z.max[1]];
      pushBox(pos, col, mn, mx, COL.zone);
    }
    const g = this._static.geometry;
    g.dispose();
    const ng = new THREE.BufferGeometry();
    ng.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    ng.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    this._static.geometry = ng;
    this._version = w.version;
  }

  /** Call once per frame while debugging. */
  update() {
    const w = this.world;
    if (w.version !== this._version) this.rebuild();
    const movers = w.movers;
    if (movers.length !== this._moverCount) {
      this._moverCount = movers.length;
      const n = movers.length * 24;
      this._mpos = new Float32Array(n * 3);
      const colors = new Float32Array(n * 3);
      _c.setHex(COL.mover);
      for (let i = 0; i < n; i++) { colors[i * 3] = _c.r; colors[i * 3 + 1] = _c.g; colors[i * 3 + 2] = _c.b; }
      this._movers.geometry.dispose();
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(this._mpos, 3));
      g.setAttribute('color', new THREE.BufferAttribute(colors, 3));
      this._movers.geometry = g;
    }
    if (!movers.length) return;
    const a = this._mpos;
    let o = 0;
    const put = (x, y, z) => { a[o++] = x; a[o++] = y; a[o++] = z; };
    for (const m of movers) {
      const [x0, y0, z0] = m.min, [x1, y1, z1] = m.max;
      put(x0, y0, z0); put(x1, y0, z0); put(x1, y0, z0); put(x1, y0, z1); put(x1, y0, z1); put(x0, y0, z1); put(x0, y0, z1); put(x0, y0, z0);
      put(x0, y1, z0); put(x1, y1, z0); put(x1, y1, z0); put(x1, y1, z1); put(x1, y1, z1); put(x0, y1, z1); put(x0, y1, z1); put(x0, y1, z0);
      put(x0, y0, z0); put(x0, y1, z0); put(x1, y0, z0); put(x1, y1, z0); put(x1, y0, z1); put(x1, y1, z1); put(x0, y0, z1); put(x0, y1, z1);
    }
    this._movers.geometry.attributes.position.needsUpdate = true;
  }

  setVisible(b) {
    this.object3d.visible = !!b;
  }

  dispose() {
    if (this.object3d.parent) this.object3d.parent.remove(this.object3d);
    this._static.geometry.dispose();
    this._movers.geometry.dispose();
    this.material.dispose();
  }
}

/** Debug wireframes (P5 imports this name). Returns a CollisionDebugView; call view.update() every frame. */
export function createCollisionDebugView(world, opts = {}) {
  return new CollisionDebugView(world, opts || {});
}
