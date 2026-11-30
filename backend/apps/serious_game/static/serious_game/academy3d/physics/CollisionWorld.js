// physics/CollisionWorld.js — authored-primitive collision world (spec §7.1).
// AABB boxes, vertical cylinders, axis-aligned ramps, movers and volumes, with a uniform 4 m grid broadphase.
// No mesh raycasts and no physics library. Pure math: this module does not import three, so it can be tested
// under Node. All queries are allocation-free (shared scratch arrays, per-query stamps for de-duplication).
import { TUNING } from 'a3d/core/tuning.js';

const CELL = 4;
const INV_CELL = 1 / CELL;
const KEY_OFF = 32768;
const MAX_QUERY_CELLS = 400;     // larger rectangles fall back to a linear scan
const EPS = 1e-6;
const PUSH_SLOP = 1e-4;

const clamp = (v, a, b) => (v < a ? a : (v > b ? b : v));
const cellKey = (ix, iz) => (ix + KEY_OFF) * 65536 + (iz + KEY_OFF);

let _uid = 0;

function num3(a) {
  return [Number(a[0]) || 0, Number(a[1]) || 0, Number(a[2]) || 0];
}

/**
 * Collider: {kind:'box'|'cyl'|'ramp'|'mover', id, min:[x,y,z], max:[x,y,z], solid, walkable, cameraIgnore, tag,
 * style, userData}. min/max are the AABB (a ramp's AABB includes its thickness).
 * Cylinder extras: cx, cz, r. Ramp extras: axis (0 = x, 2 = z), sign (+1/-1), lo, hi (surface heights at the low
 * and high sides), thickness, steep (slope above ground.maxSlopeDeg).
 */
function makeCollider(kind, min, max, opts) {
  return {
    kind,
    id: opts.id ?? null,
    min,
    max,
    solid: opts.solid !== false,
    walkable: opts.walkable !== false,
    cameraIgnore: !!opts.cameraIgnore,
    tag: opts.tag ?? null,
    style: opts.style ?? null,
    userData: opts.userData ?? null,
    cx: 0, cz: 0, r: 0,
    axis: 0, sign: 1, lo: 0, hi: 0, thickness: 0, steep: false,
    _uid: ++_uid, _stamp: 0, _alive: true, _cells: null,
  };
}

export class CollisionWorld {
  constructor() {
    /** Static colliders (grid-indexed), including toggled blocks and help bridges. */
    this.colliders = [];
    /** Mover colliders (never in the grid, always tested; ≤ 2 per level). */
    this.movers = [];
    /** Volumes: {kind:'water_deep'|'water_shallow', id, min, max}. */
    this.volumes = [];
    /** Hard x/z clamp of the player: {minX, minZ, maxX, maxZ} or null. */
    this.bounds = null;
    this.killY = -50;
    /** Bumped on every structural change (add, remove, setSolid); read by the debug view. */
    this.version = 0;
    this._grid = new Map();
    this._stamp = 0;
    this._cand = [];
    this._candN = 0;
    this._slab = { t0: 0, t1: 1 };
  }

  // -------------------------------------------------------------------------------------------
  // Construction
  // -------------------------------------------------------------------------------------------

  /** opts: {id?, walkable=true, solid=true, cameraIgnore=false, tag?, style?, userData?} */
  addBox(min, max, opts = {}) {
    const a = num3(min), b = num3(max);
    const mn = [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.min(a[2], b[2])];
    const mx = [Math.max(a[0], b[0]), Math.max(a[1], b[1]), Math.max(a[2], b[2])];
    const c = makeCollider('box', mn, mx, opts || {});
    this._addStatic(c);
    return c;
  }

  addCylinder(cx, cz, r, y0, y1, opts = {}) {
    const rr = Math.abs(Number(r) || 0);
    const lo = Math.min(y0, y1), hi = Math.max(y0, y1);
    const c = makeCollider('cyl', [cx - rr, lo, cz - rr], [cx + rr, hi, cz + rr], opts || {});
    c.cx = cx; c.cz = cz; c.r = rr;
    this._addStatic(c);
    return c;
  }

  /**
   * Footprint min.xz..max.xz; surface height = min.y at the low side and max.y at the side named by `up`
   * ('+x'|'-x'|'+z'|'-z'). The solid wedge spans from (min.y - thickness) to the surface.
   * A ramp steeper than ground.maxSlopeDeg is not walkable unless opts.walkable is given explicitly.
   */
  addRamp(min, max, up = '+x', thickness = 0.4, opts = {}) {
    const o = opts || {};
    const a = num3(min), b = num3(max);
    const th = Number.isFinite(thickness) ? Math.max(0, thickness) : 0.4;
    const lo = a[1], hi = b[1];
    const mn = [Math.min(a[0], b[0]), Math.min(lo, hi) - th, Math.min(a[2], b[2])];
    const mx = [Math.max(a[0], b[0]), Math.max(lo, hi), Math.max(a[2], b[2])];
    const u = String(up || '+x').toLowerCase();
    const axis = u.endsWith('z') ? 2 : 0;
    const sign = u.startsWith('-') ? -1 : 1;
    const span = mx[axis] - mn[axis];
    const slopeDeg = Math.atan2(Math.abs(hi - lo), Math.max(span, EPS)) * 180 / Math.PI;
    const steep = slopeDeg > TUNING.ground.maxSlopeDeg;
    const c = makeCollider('ramp', mn, mx, { ...o, walkable: o.walkable ?? !steep });
    c.axis = axis; c.sign = sign; c.lo = lo; c.hi = hi; c.thickness = th; c.steep = steep;
    this._addStatic(c);
    return c;
  }

  /**
   * size: [sx, sy, sz]. The centre is set each fixed step with mover.setCenter(x, y, z).
   * MoverCollider adds: setCenter(x,y,z), center:{x,y,z}, delta:{x,y,z} (last step), velocity:{x,y,z} (m/s),
   * resetMotion() (zeroes delta/velocity; the next setCenter is treated as a teleport).
   */
  addMover(size, opts = {}) {
    const s = num3(size);
    const c = makeCollider('mover', [0, 0, 0], [0, 0, 0], opts || {});
    c.size = [Math.abs(s[0]), Math.abs(s[1]), Math.abs(s[2])];
    c.half = [c.size[0] / 2, c.size[1] / 2, c.size[2] / 2];
    c.center = { x: 0, y: 0, z: 0 };
    c.delta = { x: 0, y: 0, z: 0 };
    c.velocity = { x: 0, y: 0, z: 0 };
    c._placed = false;
    c.setCenter = (x, y, z) => this._setMoverCenter(c, x, y, z);
    c.resetMotion = () => {
      c._placed = false;
      c.delta.x = c.delta.y = c.delta.z = 0;
      c.velocity.x = c.velocity.y = c.velocity.z = 0;
    };
    this.movers.push(c);
    this.version++;
    return c;
  }

  addVolume(min, max, kind, id = null) {
    const a = num3(min), b = num3(max);
    const v = {
      kind: kind === 'water_shallow' ? 'water_shallow' : 'water_deep',
      id,
      min: [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.min(a[2], b[2])],
      max: [Math.max(a[0], b[0]), Math.max(a[1], b[1]), Math.max(a[2], b[2])],
      _alive: true,
      _volume: true,
    };
    this.volumes.push(v);
    this.version++;
    return v;
  }

  setSolid(collider, solid) {
    if (!collider) return;
    const s = !!solid;
    if (collider.solid === s) return;
    collider.solid = s;
    this.version++;
  }

  remove(colliderOrVolume) {
    const x = colliderOrVolume;
    if (!x || !x._alive) return;
    x._alive = false;
    if (x._volume) {
      const i = this.volumes.indexOf(x);
      if (i >= 0) this.volumes.splice(i, 1);
    } else if (x.kind === 'mover') {
      const i = this.movers.indexOf(x);
      if (i >= 0) this.movers.splice(i, 1);
    } else {
      this._unindex(x);
      const i = this.colliders.indexOf(x);
      if (i >= 0) this.colliders.splice(i, 1);
    }
    this.version++;
  }

  setBounds(minX, minZ, maxX, maxZ) {
    this.bounds = {
      minX: Math.min(minX, maxX), minZ: Math.min(minZ, maxZ),
      maxX: Math.max(minX, maxX), maxZ: Math.max(minZ, maxZ),
    };
  }

  setKillY(y) {
    this.killY = Number.isFinite(y) ? y : -50;
  }

  /**
   * (Re)builds the static broadphase (uniform grid, 4 m cells). Colliders are indexed as soon as they are added,
   * so colliders added after build() (help bridges) are queryable immediately; build() is idempotent.
   */
  build() {
    this._grid.clear();
    for (let i = 0; i < this.colliders.length; i++) {
      this.colliders[i]._cells = null;
      this._index(this.colliders[i]);
    }
    this.version++;
  }

  /** First collider (static or mover) with this id, or null. */
  byId(id) {
    for (let i = 0; i < this.colliders.length; i++) if (this.colliders[i].id === id) return this.colliders[i];
    for (let i = 0; i < this.movers.length; i++) if (this.movers[i].id === id) return this.movers[i];
    return null;
  }

  // -------------------------------------------------------------------------------------------
  // Public queries
  // -------------------------------------------------------------------------------------------

  /**
   * Highest walkable top ≤ maxY + 1e-3 covering (x, z), with every footprint grown by `expand` (negative = inset).
   * Only solid and walkable colliders count. Returns out = {y, collider}; y = -Infinity when nothing is found.
   */
  groundAt(x, z, maxY, expand = 0, out = { y: -Infinity, collider: null }) {
    const e = Number.isFinite(expand) ? expand : 0;
    const lim = maxY + 1e-3;
    const pad = Math.max(0, e) + EPS;
    const n = this._gather(x - pad, z - pad, x + pad, z + pad, true);
    const cand = this._cand;
    let best = -Infinity, bestC = null;
    for (let i = 0; i < n; i++) {
      const c = cand[i];
      if (!c.solid || !c.walkable) continue;
      let top;
      if (c.kind === 'cyl') {
        const dx = x - c.cx, dz = z - c.cz, rr = c.r + e;
        if (rr <= 0 || dx * dx + dz * dz > rr * rr) continue;
        top = c.max[1];
      } else {
        if (x < c.min[0] - e || x > c.max[0] + e || z < c.min[2] - e || z > c.max[2] + e) continue;
        top = c.kind === 'ramp' ? this.surfaceAt(c, x, z) : c.max[1];
      }
      if (top <= lim && top > best) { best = top; bestC = c; }
    }
    out.y = best;
    out.collider = bestC;
    return out;
  }

  /** Volumes whose AABB contains the point (min.y ≤ y < max.y). Clears and fills `out`. */
  overlapVolumes(x, y, z, out = []) {
    return this.volumesInSpan(x, z, y, y, out);
  }

  /** Volumes containing (x, z) whose vertical extent [min.y, max.y) intersects [y0, y1] (swept feet). */
  volumesInSpan(x, z, y0, y1, out = []) {
    out.length = 0;
    const lo = Math.min(y0, y1), hi = Math.max(y0, y1);
    for (let i = 0; i < this.volumes.length; i++) {
      const v = this.volumes[i];
      if (x < v.min[0] || x > v.max[0] || z < v.min[2] || z > v.max[2]) continue;
      if (hi < v.min[1] || lo >= v.max[1]) continue;
      out.push(v);
    }
    return out;
  }

  /**
   * First-hit fraction t in [0, 1] of the segment a→b against solid, non-cameraIgnore boxes, cylinders and ramps
   * (movers are ignored so a carrying platform never moves the camera). 1 = clear, 0 = starts inside.
   * Boxes are exact AABB slabs; cylinders and ramps use their exact primitive (tighter than an AABB).
   */
  segmentBlocked(ax, ay, az, bx, by, bz) {
    const dx = bx - ax, dy = by - ay, dz = bz - az;
    const n = this._gather(Math.min(ax, bx) - 0.01, Math.min(az, bz) - 0.01,
      Math.max(ax, bx) + 0.01, Math.max(az, bz) + 0.01, false);
    const cand = this._cand;
    let best = 1;
    for (let i = 0; i < n; i++) {
      const c = cand[i];
      if (!c.solid || c.cameraIgnore) continue;
      let t;
      if (c.kind === 'cyl') t = this._segCyl(c, ax, ay, az, dx, dy, dz);
      else if (c.kind === 'ramp') t = this._segRamp(c, ax, ay, az, dx, dy, dz);
      else t = this._segBox(c, ax, ay, az, dx, dy, dz);
      if (t < best) best = t;
    }
    return best < 0 ? 0 : best;
  }

  /** Copies the colliders (static + movers) whose cells / AABB touch the rectangle into `out` (cleared). */
  query(minX, minZ, maxX, maxZ, out = []) {
    const n = this._gather(minX, minZ, maxX, maxZ, true);
    out.length = 0;
    for (let i = 0; i < n; i++) out.push(this._cand[i]);
    return out;
  }

  // -------------------------------------------------------------------------------------------
  // Geometry helpers (also used by Player / prediction)
  // -------------------------------------------------------------------------------------------

  /** Walkable surface height of a collider at (x, z); ramps are evaluated at the point clamped into the footprint. */
  surfaceAt(c, x, z) {
    if (c.kind !== 'ramp') return c.max[1];
    const a = c.axis;
    const mn = c.min[a], mx = c.max[a];
    const span = mx - mn;
    const p = a === 0 ? x : z;
    let u = span > EPS ? (clamp(p, mn, mx) - mn) / span : 1;
    if (c.sign < 0) u = 1 - u;
    return c.lo + (c.hi - c.lo) * u;
  }

  /** Signed horizontal distance from (x, z) to the footprint edge (positive inside). */
  edgeDistance(c, x, z) {
    if (c.kind === 'cyl') return c.r - Math.hypot(x - c.cx, z - c.cz);
    return Math.min(x - c.min[0], c.max[0] - x, z - c.min[2], c.max[2] - z);
  }

  /** Half of the smallest footprint dimension (radius for a cylinder). */
  halfWidth(c) {
    if (c.kind === 'cyl') return c.r;
    return Math.min(c.max[0] - c.min[0], c.max[2] - c.min[2]) / 2;
  }

  /** Footprint centre into out {x, z}. */
  centerXZ(c, out = { x: 0, z: 0 }) {
    if (c.kind === 'cyl') { out.x = c.cx; out.z = c.cz; } else {
      out.x = (c.min[0] + c.max[0]) / 2;
      out.z = (c.min[2] + c.max[2]) / 2;
    }
    return out;
  }

  /**
   * Internal for Player (step 7). Pushes the circle (x, z, r) out of every solid collider overlapping the vertical
   * span (feetY + stepUp, feetY + height). Walkable tops at or below feet + stepUp are ignored (they are stepped
   * on); non-walkable solids block from the feet. A ramp is solid where its surface (highest point of the ramp
   * under the circle) is above feet + stepUp, which makes ramps up to ~45° walkable with stepUp 0.35.
   * out = {x, z, count, normals: Float64Array(16)} receives the resolved position and up to 8 push normals.
   */
  resolveHorizontal(x, z, r, feetY, height, stepUp, out) {
    const headY = feetY + height;
    const normals = out.normals;
    let cnt = 0;
    for (let iter = 0; iter < 3; iter++) {
      let moved = false;
      const n = this._gather(x - r, z - r, x + r, z + r, true);
      const cand = this._cand;
      for (let i = 0; i < n; i++) {
        const c = cand[i];
        if (!c.solid) continue;
        const lowLimit = c.walkable ? feetY + stepUp : feetY + 0.02;
        const top = c.kind === 'ramp' ? this._rampMaxSurface(c, x, z, r) : c.max[1];
        if (top <= lowLimit || c.min[1] >= headY) continue;
        let nx, nz, pen;
        if (c.kind === 'cyl') {
          const dx = x - c.cx, dz = z - c.cz;
          const rr = r + c.r;
          const d2 = dx * dx + dz * dz;
          if (d2 >= rr * rr) continue;
          const d = Math.sqrt(d2);
          if (d < EPS) { nx = 1; nz = 0; } else { nx = dx / d; nz = dz / d; }
          pen = rr - d;
        } else {
          const minX = c.min[0], maxX = c.max[0], minZ = c.min[2], maxZ = c.max[2];
          const qx = clamp(x, minX, maxX), qz = clamp(z, minZ, maxZ);
          const dx = x - qx, dz = z - qz;
          const d2 = dx * dx + dz * dz;
          if (d2 > EPS * EPS) {
            if (d2 >= r * r) continue;
            const d = Math.sqrt(d2);
            nx = dx / d; nz = dz / d;
            pen = r - d;
          } else {
            // Centre inside the footprint: leave through the nearest side.
            let m = x - minX; nx = -1; nz = 0;
            const rgt = maxX - x, bck = z - minZ, frt = maxZ - z;
            if (rgt < m) { m = rgt; nx = 1; nz = 0; }
            if (bck < m) { m = bck; nx = 0; nz = -1; }
            if (frt < m) { m = frt; nx = 0; nz = 1; }
            pen = m + r;
          }
        }
        x += nx * (pen + PUSH_SLOP);
        z += nz * (pen + PUSH_SLOP);
        if (cnt < 8) { normals[cnt * 2] = nx; normals[cnt * 2 + 1] = nz; cnt++; }
        moved = true;
      }
      if (!moved) break;
    }
    out.x = x;
    out.z = z;
    out.count = cnt;
    return out;
  }

  /**
   * Internal for Player (step 9) and prediction. Lowest bottom in [yFrom, yTo] of a solid collider whose footprint
   * overlaps the circle (x, z, r). out = {y, collider, pen, nx, nz}: pen = how deep the circle reaches into the
   * footprint, (nx, nz) = direction that moves the circle out of it. collider = null when nothing is found.
   */
  ceilingAt(x, z, r, yFrom, yTo, out) {
    out.y = Infinity; out.collider = null; out.pen = 0; out.nx = 0; out.nz = 0;
    const n = this._gather(x - r, z - r, x + r, z + r, true);
    const cand = this._cand;
    for (let i = 0; i < n; i++) {
      const c = cand[i];
      if (!c.solid) continue;
      const bottom = c.min[1];
      if (bottom < yFrom - 1e-4 || bottom > yTo || bottom >= out.y) continue;
      let nx, nz, pen;
      if (c.kind === 'cyl') {
        const dx = x - c.cx, dz = z - c.cz;
        const rr = r + c.r;
        const d2 = dx * dx + dz * dz;
        if (d2 >= rr * rr) continue;
        const d = Math.sqrt(d2);
        if (d < EPS) { nx = 1; nz = 0; } else { nx = dx / d; nz = dz / d; }
        pen = rr - d;
      } else {
        const qx = clamp(x, c.min[0], c.max[0]), qz = clamp(z, c.min[2], c.max[2]);
        const dx = x - qx, dz = z - qz;
        const d2 = dx * dx + dz * dz;
        if (d2 > EPS * EPS) {
          if (d2 >= r * r) continue;
          const d = Math.sqrt(d2);
          nx = dx / d; nz = dz / d;
          pen = r - d;
        } else {
          let m = x - c.min[0]; nx = -1; nz = 0;
          const rgt = c.max[0] - x, bck = z - c.min[2], frt = c.max[2] - z;
          if (rgt < m) { m = rgt; nx = 1; nz = 0; }
          if (bck < m) { m = bck; nx = 0; nz = -1; }
          if (frt < m) { m = frt; nx = 0; nz = 1; }
          pen = m + r;
        }
      }
      out.y = bottom; out.collider = c; out.pen = pen; out.nx = nx; out.nz = nz;
    }
    return out;
  }

  /** True when a capsule standing at (x, feetY, z) would be pushed by any solid (same rules as resolveHorizontal). */
  capsuleBlocked(x, z, r, feetY, height, stepUp) {
    const headY = feetY + height;
    const n = this._gather(x - r, z - r, x + r, z + r, true);
    const cand = this._cand;
    for (let i = 0; i < n; i++) {
      const c = cand[i];
      if (!c.solid) continue;
      const lowLimit = c.walkable ? feetY + stepUp : feetY + 0.02;
      const top = c.kind === 'ramp' ? this._rampMaxSurface(c, x, z, r) : c.max[1];
      if (top <= lowLimit || c.min[1] >= headY) continue;
      if (c.kind === 'cyl') {
        const dx = x - c.cx, dz = z - c.cz, rr = r + c.r;
        if (dx * dx + dz * dz < rr * rr) return true;
      } else {
        const dx = x - clamp(x, c.min[0], c.max[0]), dz = z - clamp(z, c.min[2], c.max[2]);
        if (dx * dx + dz * dz < r * r) return true;
      }
    }
    return false;
  }

  // -------------------------------------------------------------------------------------------
  // Internals
  // -------------------------------------------------------------------------------------------

  _addStatic(c) {
    this.colliders.push(c);
    this._index(c);
    this.version++;
  }

  _index(c) {
    const ix0 = Math.floor(c.min[0] * INV_CELL), ix1 = Math.floor(c.max[0] * INV_CELL);
    const iz0 = Math.floor(c.min[2] * INV_CELL), iz1 = Math.floor(c.max[2] * INV_CELL);
    c._cells = [];
    for (let ix = ix0; ix <= ix1; ix++) {
      for (let iz = iz0; iz <= iz1; iz++) {
        const key = cellKey(ix, iz);
        let list = this._grid.get(key);
        if (!list) { list = []; this._grid.set(key, list); }
        list.push(c);
        c._cells.push(key);
      }
    }
  }

  _unindex(c) {
    if (!c._cells) return;
    for (let i = 0; i < c._cells.length; i++) {
      const list = this._grid.get(c._cells[i]);
      if (!list) continue;
      const j = list.indexOf(c);
      if (j >= 0) list.splice(j, 1);
    }
    c._cells = null;
  }

  /** Fills this._cand with de-duplicated candidates touching the rectangle; returns the count. */
  _gather(minX, minZ, maxX, maxZ, withMovers) {
    const cand = this._cand;
    let n = 0;
    const stamp = ++this._stamp;
    const ix0 = Math.floor(minX * INV_CELL), ix1 = Math.floor(maxX * INV_CELL);
    const iz0 = Math.floor(minZ * INV_CELL), iz1 = Math.floor(maxZ * INV_CELL);
    if ((ix1 - ix0 + 1) * (iz1 - iz0 + 1) > MAX_QUERY_CELLS) {
      const all = this.colliders;
      for (let i = 0; i < all.length; i++) {
        const c = all[i];
        if (c.max[0] < minX || c.min[0] > maxX || c.max[2] < minZ || c.min[2] > maxZ) continue;
        cand[n++] = c;
      }
    } else {
      for (let ix = ix0; ix <= ix1; ix++) {
        for (let iz = iz0; iz <= iz1; iz++) {
          const list = this._grid.get(cellKey(ix, iz));
          if (!list) continue;
          for (let i = 0; i < list.length; i++) {
            const c = list[i];
            if (c._stamp === stamp) continue;
            c._stamp = stamp;
            cand[n++] = c;
          }
        }
      }
    }
    if (withMovers) {
      const mv = this.movers;
      for (let i = 0; i < mv.length; i++) {
        const c = mv[i];
        if (!c._placed) continue;
        if (c.max[0] < minX || c.min[0] > maxX || c.max[2] < minZ || c.min[2] > maxZ) continue;
        cand[n++] = c;
      }
    }
    this._candN = n;
    return n;
  }

  _setMoverCenter(c, x, y, z) {
    const ce = c.center;
    if (c._placed) {
      const inv = 1 / (TUNING.fixedDt || 1 / 60);
      c.delta.x = x - ce.x; c.delta.y = y - ce.y; c.delta.z = z - ce.z;
      c.velocity.x = c.delta.x * inv; c.velocity.y = c.delta.y * inv; c.velocity.z = c.delta.z * inv;
    } else {
      c.delta.x = c.delta.y = c.delta.z = 0;
      c.velocity.x = c.velocity.y = c.velocity.z = 0;
      c._placed = true;
    }
    ce.x = x; ce.y = y; ce.z = z;
    const h = c.half;
    c.min[0] = x - h[0]; c.min[1] = y - h[1]; c.min[2] = z - h[2];
    c.max[0] = x + h[0]; c.max[1] = y + h[1]; c.max[2] = z + h[2];
  }

  /** Surface height at the point of the circle that reaches furthest up the ramp (inside the footprint). */
  _rampMaxSurface(c, x, z, r) {
    const a = c.axis;
    const mn = c.min[a], mx = c.max[a];
    const p = a === 0 ? x : z;
    const q = c.sign > 0 ? clamp(p + r, mn, mx) : clamp(p - r, mn, mx);
    const span = mx - mn;
    let u = span > EPS ? (q - mn) / span : 1;
    if (c.sign < 0) u = 1 - u;
    return c.lo + (c.hi - c.lo) * u;
  }

  _clip(a, d, mn, mx) {
    const s = this._slab;
    if (Math.abs(d) < 1e-12) return a >= mn && a <= mx;
    let t0 = (mn - a) / d, t1 = (mx - a) / d;
    if (t0 > t1) { const tmp = t0; t0 = t1; t1 = tmp; }
    if (t0 > s.t0) s.t0 = t0;
    if (t1 < s.t1) s.t1 = t1;
    return s.t0 <= s.t1;
  }

  _segBox(c, ax, ay, az, dx, dy, dz) {
    const s = this._slab;
    s.t0 = 0; s.t1 = 1;
    if (!this._clip(ax, dx, c.min[0], c.max[0])) return 2;
    if (!this._clip(ay, dy, c.min[1], c.max[1])) return 2;
    if (!this._clip(az, dz, c.min[2], c.max[2])) return 2;
    return s.t0;
  }

  _segCyl(c, ax, ay, az, dx, dy, dz) {
    const s = this._slab;
    s.t0 = 0; s.t1 = 1;
    if (!this._clip(ay, dy, c.min[1], c.max[1])) return 2;
    const fx = ax - c.cx, fz = az - c.cz;
    const A = dx * dx + dz * dz;
    const C = fx * fx + fz * fz - c.r * c.r;
    if (A < 1e-12) return C <= 0 ? s.t0 : 2;
    const B = 2 * (fx * dx + fz * dz);
    const disc = B * B - 4 * A * C;
    if (disc < 0) return 2;
    const sq = Math.sqrt(disc);
    const ta = (-B - sq) / (2 * A), tb = (-B + sq) / (2 * A);
    if (ta > s.t0) s.t0 = ta;
    if (tb < s.t1) s.t1 = tb;
    return s.t0 <= s.t1 ? s.t0 : 2;
  }

  _segRamp(c, ax, ay, az, dx, dy, dz) {
    const s = this._slab;
    s.t0 = 0; s.t1 = 1;
    if (!this._clip(ax, dx, c.min[0], c.max[0])) return 2;
    if (!this._clip(az, dz, c.min[2], c.max[2])) return 2;
    // Flat bottom: y(t) >= min.y
    if (!this._half(ay - c.min[1], dy, false)) return 2;
    // Sloped top: y(t) - S(t) <= 0, linear in t inside the footprint
    const a = c.axis;
    const mn = c.min[a], span = Math.max(c.max[a] - mn, EPS);
    let u0 = ((a === 0 ? ax : az) - mn) / span;
    let u1 = (a === 0 ? dx : dz) / span;
    if (c.sign < 0) { u0 = 1 - u0; u1 = -u1; }
    const rise = c.hi - c.lo;
    const f0 = ay - c.lo - rise * u0;
    const f1 = dy - rise * u1;
    if (!this._half(-f0, -f1, false)) return 2;
    return s.t0;
  }

  /** Clips the slab to { t : g0 + g1·t >= 0 }. */
  _half(g0, g1) {
    const s = this._slab;
    if (Math.abs(g1) < 1e-12) return g0 >= 0 && s.t0 <= s.t1;
    const t = -g0 / g1;
    if (g1 > 0) { if (t > s.t0) s.t0 = t; } else if (t < s.t1) s.t1 = t;
    return s.t0 <= s.t1;
  }
}
