// camera/CameraRig.js — follow camera (spec §8): target height follows the last ground touched, diorama zones,
// auto-recentre that never turns while walking toward the camera, manual orbit, capped automatic angular speed,
// occlusion pull-in, optional shake. Drives engine.camera (Euler order 'YXZ', ψ = rotation.y, pitch = −rotation.x).
import { EV } from 'a3d/core/events.js';
import { TUNING } from 'a3d/core/tuning.js';

const C = TUNING.camera;
const DEG = Math.PI / 180;
const PI2 = Math.PI * 2;
const DIST_ORDER = ['proche', 'normal', 'loin'];
const RECENTER_SNAP_S = 0.4;
const DIST_HALF_LIFE = 0.25;
const ZONE_ORBIT_DEFAULT_DEG = 45;     // SPEC-QUESTION: orbitLimitDeg default when a zone omits it
const FRAME_EASE_DEG_PER_S = 180;

function wrapAngle(a) {
  a = (a + Math.PI) % PI2;
  if (a < 0) a += PI2;
  return a - Math.PI;
}
const clamp = (v, a, b) => (v < a ? a : (v > b ? b : v));
const smooth01 = (t) => { const k = clamp(t, 0, 1); return k * k * (3 - 2 * k); };
const halfLifeK = (dt, hl) => (hl > 0 ? 1 - Math.pow(2, -dt / hl) : 1);

function isCoarse() {
  try { return !!(globalThis.matchMedia && globalThis.matchMedia('(pointer: coarse)').matches); } catch (_) { return false; }
}

function distanceFor(v) {
  if (typeof v === 'number' && Number.isFinite(v) && v > 0) return v;
  return C.distance[v] ?? C.distance.normal;
}

export class CameraRig {
  /** settings: {reducedMotion, cameraDistance, invertY, shake} */
  constructor({ engine, world, bus, settings } = {}) {
    this.engine = engine || null;
    this.camera = engine ? engine.camera : null;
    this.world = world || null;
    this.bus = bus || null;
    this.settings = { reducedMotion: false, cameraDistance: 'normal', invertY: false, shake: false, ...(settings || {}) };
    this.player = null;
    this.zones = [];

    this._yaw = 0;
    this._moveYaw = 0;
    this._pitch = C.pitchDeg * DEG;
    this._followPitch = this._pitch;
    this._preset = DIST_ORDER.includes(this.settings.cameraDistance) ? this.settings.cameraDistance : 'normal';
    this._followDist = distanceFor(this._preset);
    this._dist = this._followDist;
    this._distSmooth = this._followDist;
    this._occDist = this._followDist;
    this._t = { x: 0, y: 0, z: 0 };
    this._la = { x: 0, z: 0 };
    this._refY = 0;

    this._zone = null;
    this._zoneOrbit = 0;
    this._zonePitchOff = 0;
    this._bT = 1;
    this._bDur = 1;
    this._yFrom = 0;
    this._pFrom = this._pitch;
    this._dFrom = this._dist;

    this._sinceManual = 1e9;
    this._hadManual = false;
    this._rc = { active: false, t: 0, from: 0, diff: 0, pFrom: 0, pTo: 0, inZone: false };
    this._frameHold = false;
    this._holdT = 0;
    this._shake = { amp: 0, t: 0, dur: 0 };
    this._snapPending = false;

    // FOV is chosen once for the session and never changes during play.
    const cam = this.camera;
    if (cam) {
      cam.rotation.order = 'YXZ';
      const fov = isCoarse() ? C.fovTouch : C.fovDesktop;
      if (cam.fov !== fov) { cam.fov = fov; cam.updateProjectionMatrix(); }
    }

    this._offs = [];
    if (this.bus) {
      this._offs.push(this.bus.on(EV.FX_SHAKE, (p) => this._onShake(p)));
      this._offs.push(this.bus.on(EV.PLAYER_RESPAWN, () => this.snapBehind()));
    }
  }

  setTarget(player) {
    this.player = player || null;
  }

  /** zones: level.cameraZones ({id, min, max, yaw, pitch, distance, blendS?, orbitLimitDeg?, targetLock?}). */
  setZones(zones) {
    this.zones = [];
    for (const z of zones || []) {
      if (!z || !z.min || !z.max) continue;
      const has3 = z.min.length >= 3 && z.max.length >= 3;
      this.zones.push({
        src: z,
        id: z.id ?? null,
        minX: Math.min(z.min[0], z.max[0]), maxX: Math.max(z.min[0], z.max[0]),
        minY: has3 ? Math.min(z.min[1], z.max[1]) : -Infinity, maxY: has3 ? Math.max(z.min[1], z.max[1]) : Infinity,
        minZ: has3 ? Math.min(z.min[2], z.max[2]) : Math.min(z.min[1], z.max[1]),
        maxZ: has3 ? Math.max(z.min[2], z.max[2]) : Math.max(z.min[1], z.max[1]),
        yaw: wrapAngle((Number(z.yaw) || 0) * DEG + Math.PI),
        pitch: clamp((Number.isFinite(z.pitch) ? z.pitch : C.pitchDeg) * DEG, C.pitchMinDeg * DEG, C.pitchMaxDeg * DEG),
        dist: distanceFor(z.distance),
        blendS: Number.isFinite(z.blendS) && z.blendS > 0 ? z.blendS : null,
        orbitLimit: (Number.isFinite(z.orbitLimitDeg) ? Math.max(0, z.orbitLimitDeg) : ZONE_ORBIT_DEFAULT_DEG) * DEG,
        lockX: z.targetLock && Number.isFinite(z.targetLock.x) ? z.targetLock.x : null,
        lockZ: z.targetLock && Number.isFinite(z.targetLock.z) ? z.targetLock.z : null,
      });
    }
    this._zone = null;
  }

  /** Instant: ψ = player.yaw + π, default pitch / distance, no blend (a zone at the spot is snapped to on the next update). */
  snapBehind() {
    const p = this.player;
    if (!p) return;
    this._yaw = wrapAngle(p.yaw + Math.PI);
    this._moveYaw = this._yaw;
    this._followPitch = C.pitchDeg * DEG;
    this._pitch = this._followPitch;
    this._dist = this._distSmooth = this._occDist = this._followDist;
    this._pFrom = this._pitch; this._dFrom = this._dist; this._yFrom = this._yaw;
    this._bT = this._bDur;
    this._zoneOrbit = 0;
    this._zonePitchOff = 0;
    this._rc.active = false;
    this._frameHold = false;
    this._hadManual = false;
    this._sinceManual = 1e9;
    const rp = p.renderPosition;
    this._refY = p.grounded ? p.groundRef : rp.y;
    this._t.x = rp.x; this._t.y = this._refY + C.targetHeight; this._t.z = rp.z;
    this._la.x = 0; this._la.z = 0;
    this._snapPending = true;
    this._place(0);
  }

  get yaw() { return this._yaw; }

  /** Stable movement reference yaw (§8 rule 6). */
  get moveYaw() { return this._moveYaw; }

  applySettings(settings) {
    this.settings = { ...this.settings, ...(settings || {}) };
    const preset = DIST_ORDER.includes(this.settings.cameraDistance) ? this.settings.cameraDistance : 'normal';
    this._preset = preset;
    this._followDist = distanceFor(preset);
    if (!this.settings.shake || this.settings.reducedMotion) this._shake.dur = 0;
  }

  /** Called once per rendered frame, after player.update. */
  update(dt, input) {
    const p = this.player;
    if (!p || !this.camera) return;
    if (!(dt > 0)) dt = 0;
    if (dt > 0.1) dt = 0.1;
    const reduced = !!this.settings.reducedMotion;
    const rp = p.renderPosition;

    // --- zones
    const zone = this._findZone(rp.x, rp.y, rp.z);
    if (zone !== this._zone) {
      this._zone = zone;
      this._startBlend(zone, reduced);
      if (this.bus) this.bus.emit(EV.CAMERA_ZONE, { id: zone ? zone.id : null });
    }
    if (this._snapPending) {
      this._snapPending = false;
      if (zone) this._snapZone(zone);
    }

    // --- manual input
    let yawIn = 0, pitchIn = 0, zoom = 0, rc = false;
    if (input) {
      yawIn = Number(input.camYawDelta) || 0;
      pitchIn = Number(input.camPitchDelta) || 0;
      zoom = input.zoomStep | 0;
      rc = !!input.recenterPressed;
    }
    const manual = yawIn !== 0 || pitchIn !== 0;
    if (manual) { this._sinceManual = 0; this._hadManual = true; } else this._sinceManual += dt;
    if (zoom) this._zoom(zoom);
    if (rc) this._startRecenter(zone);

    // --- yaw
    const capAuto = C.maxAutoDegPerSec * DEG * dt;
    const kB = this._bDur > 0 ? smooth01(this._bT / this._bDur) : 1;
    let manualYaw = false, zoneAuto = false;
    if (this._rc.active) {
      const r = this._rc;
      r.t += dt;
      const k = clamp(r.t / RECENTER_SNAP_S, 0, 1);
      const e = k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2;
      this._yaw = wrapAngle(r.from + r.diff * e);
      if (r.inZone) this._zonePitchOff = r.pFrom + (r.pTo - r.pFrom) * e;
      else this._followPitch = r.pFrom + (r.pTo - r.pFrom) * e;
      manualYaw = true;
      if (k >= 1) r.active = false;
    } else if (zone) {
      if (yawIn !== 0) {
        const next = clamp(this._zoneOrbit + yawIn * DEG, -zone.orbitLimit, zone.orbitLimit);
        this._yaw = wrapAngle(this._yaw + (next - this._zoneOrbit));
        this._zoneOrbit = next;
        manualYaw = true;
      } else if (this._sinceManual >= C.recenterAfterManualS && this._zoneOrbit !== 0) {
        const st = C.recenterDegPerSec * DEG * dt;
        this._zoneOrbit = Math.abs(this._zoneOrbit) <= st ? 0 : this._zoneOrbit - Math.sign(this._zoneOrbit) * st;
      }
      const desired = wrapAngle(this._yFrom + wrapAngle(zone.yaw - this._yFrom) * kB + this._zoneOrbit);
      const d = wrapAngle(desired - this._yaw);
      if (Math.abs(d) > 1e-5) {
        this._yaw = wrapAngle(this._yaw + clamp(d, -capAuto, capAuto));
        if (Math.abs(d) > 1e-3) zoneAuto = true;
      }
    } else if (yawIn !== 0) {
      this._yaw = wrapAngle(this._yaw + yawIn * DEG);
      manualYaw = true;
    } else {
      this._autoRecenter(p, dt, capAuto);
    }

    // --- stable movement frame
    const stick = input ? Math.hypot(Number(input.moveX) || 0, Number(input.moveY) || 0) : 0;
    if (manualYaw) {
      this._moveYaw = this._yaw;
      this._frameHold = false;
    } else if (zoneAuto) {
      if (stick < 0.2) { this._moveYaw = this._yaw; this._frameHold = false; } else { this._frameHold = true; this._holdT = 0; }
    } else if (this._frameHold) {
      if (stick < 0.2) {
        this._moveYaw = this._yaw;
        this._frameHold = false;
      } else {
        this._holdT += dt;
        if (this._holdT >= C.moveFrameHoldS) {
          const d = wrapAngle(this._yaw - this._moveYaw);
          const st = FRAME_EASE_DEG_PER_S * DEG * dt;
          if (Math.abs(d) <= st) { this._moveYaw = this._yaw; this._frameHold = false; } else this._moveYaw = wrapAngle(this._moveYaw + Math.sign(d) * st);
        }
      }
    } else {
      this._moveYaw = this._yaw;
    }

    // --- pitch and distance
    const pMin = C.pitchMinDeg * DEG, pMax = C.pitchMaxDeg * DEG;
    let goalPitch, goalDist;
    if (zone) {
      if (pitchIn !== 0 && !this._rc.active) this._zonePitchOff = clamp(zone.pitch + this._zonePitchOff + pitchIn * DEG, pMin, pMax) - zone.pitch;
      else if (!manual && this._sinceManual >= C.recenterAfterManualS && this._zonePitchOff !== 0 && !this._rc.active) {
        const st = C.recenterDegPerSec * DEG * dt;
        this._zonePitchOff = Math.abs(this._zonePitchOff) <= st ? 0 : this._zonePitchOff - Math.sign(this._zonePitchOff) * st;
      }
      goalPitch = zone.pitch + this._zonePitchOff;
      goalDist = zone.dist;
    } else {
      if (pitchIn !== 0 && !this._rc.active) this._followPitch = clamp(this._followPitch + pitchIn * DEG, pMin, pMax);
      goalPitch = this._followPitch;
      goalDist = this._followDist;
    }
    this._pitch = clamp(this._pFrom + (goalPitch - this._pFrom) * kB, pMin, pMax);
    this._dist = this._dFrom + (goalDist - this._dFrom) * kB;
    this._bT += dt;
    this._distSmooth += (this._dist - this._distSmooth) * halfLifeK(dt, DIST_HALF_LIFE);

    // --- target point: look-ahead + height of the last ground touched
    const vx = p.velocity.x, vz = p.velocity.z;
    const sp = Math.hypot(vx, vz);
    let lax = 0, laz = 0;
    if (!reduced && sp > 0.05) {
      const l = C.lookAhead * Math.min(1, sp / 6) / sp;
      lax = vx * l; laz = vz * l;
    }
    const kLA = dt > 0 ? 1 - Math.exp(-dt / C.lookAheadTauS) : 0;
    this._la.x += (lax - this._la.x) * kLA;
    this._la.z += (laz - this._la.z) * kLA;
    let tx = rp.x + this._la.x, tz = rp.z + this._la.z;
    if (zone) {
      if (zone.lockX !== null) tx = zone.lockX;
      if (zone.lockZ !== null) tz = zone.lockZ;
    }
    if (p.grounded) {
      this._refY = p.groundRef;
    } else {
      const feet = rp.y;
      if (feet > this._refY + C.groundLockUp) this._refY = feet - C.groundLockUp;
      else if (feet < this._refY - C.groundLockDown) this._refY = feet + C.groundLockDown;
    }
    const ty = this._refY + C.targetHeight;
    const kH = halfLifeK(dt, C.halfLifeH), kV = halfLifeK(dt, C.halfLifeV);
    this._t.x += (tx - this._t.x) * kH;
    this._t.y += (ty - this._t.y) * kV;
    this._t.z += (tz - this._t.z) * kH;

    this._place(dt);
  }

  dispose() {
    for (const off of this._offs) off();
    this._offs.length = 0;
    this.player = null;
  }

  // -------------------------------------------------------------------------------------------
  // Internals
  // -------------------------------------------------------------------------------------------

  /** Places the camera from target, yaw, pitch and the occlusion-limited distance (+ shake). */
  _place(dt) {
    const cam = this.camera;
    if (!cam) return;
    const t = this._t;
    const yaw = this._yaw, pitch = this._pitch;
    const cp = Math.cos(pitch);
    const ox = Math.sin(yaw) * cp, oy = Math.sin(pitch), oz = Math.cos(yaw) * cp;
    const d = this._distSmooth;
    const hit = this.world ? this.world.segmentBlocked(t.x, t.y, t.z, t.x + ox * d, t.y + oy * d, t.z + oz * d) : 1;
    const want = hit < 1 ? Math.max(C.occlusionMin, hit * d - 0.3) : d;
    if (dt <= 0) this._occDist = want;
    else this._occDist += (want - this._occDist) * halfLifeK(dt, want < this._occDist ? C.pullInHalfLife : C.pushOutHalfLife);
    if (this._occDist > d) this._occDist = d;
    const dd = this._occDist;
    let px = t.x + ox * dd, py = t.y + oy * dd, pz = t.z + oz * dd;
    const sh = this._shake;
    if (sh.dur > 0 && dt > 0) {
      sh.t += dt;
      const k = 1 - sh.t / sh.dur;
      if (k <= 0) sh.dur = 0;
      else {
        const a = sh.amp * k;
        px += (Math.random() * 2 - 1) * a;
        py += (Math.random() * 2 - 1) * a;
        pz += (Math.random() * 2 - 1) * a;
      }
    }
    cam.position.set(px, py, pz);
    cam.rotation.set(-pitch, yaw, 0);
    cam.updateMatrixWorld();
  }

  _findZone(x, y, z) {
    const zs = this.zones;
    for (let i = 0; i < zs.length; i++) {
      const q = zs[i];
      if (x >= q.minX && x <= q.maxX && z >= q.minZ && z <= q.maxZ && y >= q.minY && y <= q.maxY) return q;
    }
    return null;
  }

  _startBlend(zone, reduced) {
    this._bT = 0;
    this._bDur = (zone && zone.blendS) || (reduced ? C.zoneBlendReducedS : C.zoneBlendS);
    this._yFrom = this._yaw;
    this._pFrom = this._pitch;
    this._dFrom = this._dist;
    this._zoneOrbit = 0;
    this._zonePitchOff = 0;
    this._rc.active = false;
  }

  _snapZone(zone) {
    this._yaw = zone.yaw;
    this._moveYaw = zone.yaw;
    this._yFrom = zone.yaw;
    this._pitch = this._pFrom = zone.pitch;
    this._dist = this._dFrom = this._distSmooth = this._occDist = zone.dist;
    this._bT = this._bDur;
    this._zoneOrbit = 0;
    this._zonePitchOff = 0;
    this._frameHold = false;
  }

  _startRecenter(zone) {
    const p = this.player;
    if (!p) return;
    const r = this._rc;
    let to;
    if (zone) {
      const kB = this._bDur > 0 ? smooth01(this._bT / this._bDur) : 1;
      to = wrapAngle(this._yFrom + wrapAngle(zone.yaw - this._yFrom) * kB);
      r.inZone = true;
      r.pFrom = this._zonePitchOff;
      r.pTo = 0;
      this._zoneOrbit = 0;
    } else {
      to = wrapAngle(p.yaw + Math.PI);
      r.inZone = false;
      r.pFrom = this._followPitch;
      r.pTo = C.pitchDeg * DEG;
    }
    r.active = true;
    r.t = 0;
    r.from = this._yaw;
    r.diff = wrapAngle(to - this._yaw);
    this._hadManual = false;
    this._sinceManual = 1e9;
  }

  /** Rule 3: rotate ψ toward player.yaw + π, never while walking toward the camera. */
  _autoRecenter(p, dt, capAuto) {
    const delay = this._hadManual ? C.recenterAfterManualS : C.recenterDelayS;
    if (this._sinceManual < delay) return;
    const vx = p.velocity.x, vz = p.velocity.z;
    const sp = Math.hypot(vx, vz);
    if (sp < 0.5) return;
    const fx = -Math.sin(this._yaw), fz = -Math.cos(this._yaw);
    const dot = (vx * fx + vz * fz) / sp;
    if (dot <= C.recenterForwardDot) return;   // includes dot < towardCameraDot: never turn toward the camera
    const d = wrapAngle(p.yaw + Math.PI - this._yaw);
    const ad = Math.abs(d);
    if (ad < 1e-4) { this._hadManual = false; return; }
    const rate = Math.min(C.recenterDegPerSec * DEG, ad * 3);   // ease-out near the target
    const st = Math.min(ad, rate * dt, capAuto);
    this._yaw = wrapAngle(this._yaw + Math.sign(d) * st);
    if (ad < 0.02) this._hadManual = false;
  }

  /** zoomStep: steps through proche / normal / loin (clamped). SPEC-QUESTION: "cycles" read as stepping. */
  _zoom(step) {
    let i = DIST_ORDER.indexOf(this._preset);
    if (i < 0) i = 1;
    i = clamp(i + (step > 0 ? 1 : -1), 0, DIST_ORDER.length - 1);
    this._preset = DIST_ORDER[i];
    this._followDist = distanceFor(this._preset);
  }

  _onShake(payload) {
    const s = this.settings;
    if (!s.shake || s.reducedMotion || !payload) return;
    const amp = Math.min(Math.max(0, Number(payload.amp) || 0), C.shakeMaxAmp);
    const dur = Math.max(0, Number(payload.ms) || 0) / 1000;
    if (amp <= 0 || dur <= 0) return;
    const sh = this._shake;
    const remaining = sh.dur > 0 ? sh.amp * (1 - sh.t / sh.dur) : 0;
    if (amp >= remaining) { sh.amp = amp; sh.t = 0; sh.dur = dur; }
  }
}
