// player/prediction.js — ballistic landing prediction, landing assist and ledge magnet helpers (spec §7.3).
// Pure math (no three import); every function writes into a caller-provided `out` object.
import { TUNING } from 'a3d/core/tuning.js';

const _g = { y: -Infinity, collider: null };
const _vols = [];
const _cands = [];

/**
 * Samples the no-input trajectory every stepS up to horizonS.
 * opts: {gravityUp, gravityDown, stepS, horizonS, killY} plus optional {terminalVelocity, airDecel (m/s² of
 * horizontal braking), glideFall (max fall speed while gliding), groundRef (y used for a 'void' result)}.
 * The first sample whose y ≤ groundAt(sample, prevSampleY, 0).y gives mode 'ground'. A sample under the surface of
 * deep water gives mode 'void' at the water surface. Otherwise mode 'void' at the last sample's x/z, y = groundRef.
 * @returns {{x:number, y:number, z:number, mode:'ground'|'void', t:number, collider:object|null}} out
 */
export function predictLanding(world, pos, vel, opts, out) {
  const o = opts || {};
  const J = TUNING.jump, M = TUNING.landingMarker;
  const gUp = o.gravityUp ?? J.gravityUp;
  const gDown = o.gravityDown ?? J.gravityDown;
  const step = o.stepS > 0 ? o.stepS : M.stepS;
  const horizon = o.horizonS > 0 ? o.horizonS : M.horizonS;
  const killY = Number.isFinite(o.killY) ? o.killY : (Number.isFinite(world.killY) ? world.killY : -Infinity);
  const term = o.terminalVelocity ?? J.terminalVelocity;
  const glide = o.glideFall > 0 ? o.glideFall : 0;
  const decel = o.airDecel > 0 ? o.airDecel : 0;
  const hasWater = world.volumes && world.volumes.length > 0;
  let x = pos.x, y = pos.y, z = pos.z;
  let vx = vel.x, vy = vel.y, vz = vel.z;
  let t = 0;
  const steps = Math.max(1, Math.round(horizon / step));
  for (let i = 0; i < steps; i++) {
    const py = y;
    const g = vy > 0 ? gUp : gDown;
    let nvy = vy - g * step;
    if (nvy < -term) nvy = -term;
    if (glide > 0 && nvy < -glide) nvy = -glide;
    y += (vy + nvy) * 0.5 * step;
    vy = nvy;
    if (decel > 0) {
      const sp = Math.hypot(vx, vz);
      if (sp > 1e-6) {
        const k = Math.max(0, sp - decel * step) / sp;
        vx *= k; vz *= k;
      }
    }
    x += vx * step;
    z += vz * step;
    t += step;
    world.groundAt(x, z, py, 0, _g);
    if (y <= _g.y) {
      out.x = x; out.y = _g.y; out.z = z; out.mode = 'ground'; out.t = t; out.collider = _g.collider;
      return out;
    }
    if (hasWater) {
      world.volumesInSpan(x, z, y, py, _vols);
      for (let k = 0; k < _vols.length; k++) {
        const v = _vols[k];
        if (v.kind === 'water_deep' && y < v.max[1]) {
          out.x = x; out.y = v.max[1]; out.z = z; out.mode = 'void'; out.t = t; out.collider = null;
          return out;
        }
      }
    }
    if (y < killY) break;
  }
  out.x = x; out.z = z;
  out.y = Number.isFinite(o.groundRef) ? o.groundRef : pos.y;
  out.mode = 'void'; out.t = t; out.collider = null;
  return out;
}

/**
 * Ledge magnet (§7.2 step 10). A walkable top T qualifies when T − maxBelow ≤ feet < T, the horizontal distance
 * from the player's centre to its footprint is ≤ maxDist, the velocity or input points toward it (dot > 0) and a
 * capsule fits on the hoist spot. The hoist spot is the closest footprint point moved inward by ledge.inset.
 * pos = feet {x,y,z}; vel {x,y,z}; inputDir {x,z} (unit or zero) or null.
 * @returns {boolean} true when out = {x, y, z, collider, dist} was filled.
 */
export function findLedge(world, pos, vel, inputDir, out) {
  const L = TUNING.ledge, G = TUNING.ground, C = TUNING.capsule;
  const reach = L.maxDist;
  world.query(pos.x - reach - 0.01, pos.z - reach - 0.01, pos.x + reach + 0.01, pos.z + reach + 0.01, _cands);
  let bestD = Infinity;
  const ix = inputDir ? inputDir.x : 0, iz = inputDir ? inputDir.z : 0;
  for (let i = 0; i < _cands.length; i++) {
    const c = _cands[i];
    if (!c.solid || !c.walkable) continue;
    let qx, qz, d;
    if (c.kind === 'cyl') {
      const ux = pos.x - c.cx, uz = pos.z - c.cz;
      const len = Math.hypot(ux, uz);
      d = Math.max(0, len - c.r);
      if (len > 1e-6 && len > c.r) { qx = c.cx + ux / len * c.r; qz = c.cz + uz / len * c.r; } else { qx = pos.x; qz = pos.z; }
    } else {
      qx = Math.min(c.max[0], Math.max(c.min[0], pos.x));
      qz = Math.min(c.max[2], Math.max(c.min[2], pos.z));
      d = Math.hypot(qx - pos.x, qz - pos.z);
    }
    if (d > reach || d >= bestD) continue;
    const top = world.surfaceAt(c, qx, qz);
    if (!(pos.y >= top - L.maxBelow && pos.y < top)) continue;
    let nx = 0, nz = 0;
    if (d > 1e-4) {
      nx = (qx - pos.x) / d; nz = (qz - pos.z) / d;
      if (vel.x * nx + vel.z * nz <= 0 && ix * nx + iz * nz <= 0) continue;
    }
    // Hoist spot: inset toward the interior of the footprint.
    let tx, tz;
    if (c.kind === 'cyl') {
      const ux = pos.x - c.cx, uz = pos.z - c.cz;
      const len = Math.hypot(ux, uz);
      const inner = Math.max(0, c.r - L.inset);
      if (len < 1e-6) { tx = c.cx; tz = c.cz; } else {
        const k = Math.min(inner, len) / len;
        tx = c.cx + ux * k; tz = c.cz + uz * k;
      }
    } else {
      const ex = Math.min(L.inset, (c.max[0] - c.min[0]) / 2);
      const ez = Math.min(L.inset, (c.max[2] - c.min[2]) / 2);
      tx = Math.min(c.max[0] - ex, Math.max(c.min[0] + ex, qx + nx * L.inset));
      tz = Math.min(c.max[2] - ez, Math.max(c.min[2] + ez, qz + nz * L.inset));
    }
    const ty = world.surfaceAt(c, tx, tz);
    if (world.capsuleBlocked(tx, tz, C.radius * 0.9, ty, C.height, G.stepUp)) continue;
    bestD = d;
    out.x = tx; out.y = ty; out.z = tz; out.collider = c; out.dist = d;
  }
  return bestD < Infinity;
}

/**
 * Landing assist (§7.2 step 11). `predicted` comes from predictLanding (no input) and must be over void.
 * Looks for a walkable top within landingAssist.coneRadius of P, at a height ≥ P.y − 0.5 and not above the feet,
 * and computes the horizontal acceleration that steers the fall onto its nearest footprint point (inset 0.3 m),
 * with the total velocity change capped at maxLateral (m/s).
 * @returns {{ax:number, az:number, ok:boolean, tx:number, tz:number, dv:number}} out
 */
export function landingCorrection(world, predicted, pos, vel, maxLateral, out) {
  out.ax = 0; out.az = 0; out.ok = false; out.dv = 0;
  if (!(maxLateral > 0) || !predicted) return out;
  const A = TUNING.landingAssist, J = TUNING.jump, inset = TUNING.ledge.inset;
  const px = predicted.x, pz = predicted.z, py = predicted.y;
  const R = A.coneRadius;
  world.query(px - R, pz - R, px + R, pz + R, _cands);
  let bestD = Infinity, bx = 0, bz = 0, bt = 0;
  for (let i = 0; i < _cands.length; i++) {
    const c = _cands[i];
    if (!c.solid || !c.walkable || c.kind === 'mover') continue;
    let qx, qz, d;
    if (c.kind === 'cyl') {
      const ux = px - c.cx, uz = pz - c.cz;
      const len = Math.hypot(ux, uz);
      const inner = Math.max(0, c.r - inset);
      d = Math.max(0, len - c.r);
      if (len < 1e-6) { qx = c.cx; qz = c.cz; } else {
        const k = Math.min(inner, len) / len;
        qx = c.cx + ux * k; qz = c.cz + uz * k;
      }
    } else {
      const ex = Math.min(inset, (c.max[0] - c.min[0]) / 2);
      const ez = Math.min(inset, (c.max[2] - c.min[2]) / 2);
      d = Math.hypot(px - Math.min(c.max[0], Math.max(c.min[0], px)), pz - Math.min(c.max[2], Math.max(c.min[2], pz)));
      qx = Math.min(c.max[0] - ex, Math.max(c.min[0] + ex, px));
      qz = Math.min(c.max[2] - ez, Math.max(c.min[2] + ez, pz));
    }
    if (d > R || d >= bestD) continue;
    const top = world.surfaceAt(c, qx, qz);
    if (top < py - 0.5 || top > pos.y) continue;
    bestD = d; bx = qx; bz = qz; bt = top;
  }
  if (bestD === Infinity) return out;
  // Time until the feet reach that top (descending, gravityDown).
  const g = J.gravityDown;
  const disc = vel.y * vel.y + 2 * g * (pos.y - bt);
  if (disc < 0) return out;
  const t = (vel.y + Math.sqrt(disc)) / g;
  if (!(t > 0.05)) return out;
  const fx = pos.x + vel.x * t, fz = pos.z + vel.z * t;
  let dvx = (bx - fx) / t, dvz = (bz - fz) / t;
  let dv = Math.hypot(dvx, dvz);
  if (dv < 1e-3) return out;
  if (dv > maxLateral) { const k = maxLateral / dv; dvx *= k; dvz *= k; dv = maxLateral; }
  // Spread the change over a short window so it reads as a gentle drift, not a snap.
  const tau = Math.min(0.25, Math.max(0.08, t * 0.5));
  out.ax = dvx / tau; out.az = dvz / tau; out.ok = true; out.tx = bx; out.tz = bz; out.dv = dv;
  return out;
}
