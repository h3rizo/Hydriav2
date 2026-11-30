// player/Player.js — kinematic controller (spec §7.2, §7.4, §10).
// Fixed 60 Hz simulation with render interpolation; coyote + buffer windows, variable jump, glide, ledge magnet,
// safe edges, landing assist, mover carry, pad launch, auto-walk, fall / respawn on safe ground.
// Vertical motion is integrated with the trapezoid rule (exact for constant gravity), so jump arcs and pad arcs
// match the analytic formulas of §4.3 / §5.1 and are identical at any render frame rate.
import * as THREE from 'three';
import { EV } from 'a3d/core/events.js';
import { TUNING } from 'a3d/core/tuning.js';
import { createCharacter } from 'a3d/actors/characters.js';
import { SafeGround } from 'a3d/player/SafeGround.js';
import { predictLanding, findLedge, landingCorrection } from 'a3d/player/prediction.js';

const T = TUNING;
const DEG = Math.PI / 180;
const R = T.capsule.radius;
const H = T.capsule.height;
/** v0 = sqrt(2 · gravityUp · heightMax) = 10.10 m/s */
export const JUMP_VELOCITY = Math.sqrt(2 * T.jump.gravityUp * T.jump.heightMax);
const STRIDE_RUN_S = 0.32;
const STRIDE_WALK_S = 0.45;
const SAFE_SAMPLE_EDGE = 0.6;
const CEILING_INSET = 0.1;

const DEFAULT_ASSISTS = Object.freeze({
  profile: 'joueur', landingAssist: 'off', landingMarker: false, safeEdges: false, infiniteGlide: false,
});

function wrapAngle(a) {
  a = (a + Math.PI) % (2 * Math.PI);
  if (a < 0) a += 2 * Math.PI;
  return a - Math.PI;
}

function nowMs() {
  return (globalThis.performance && performance.now) ? performance.now() : Date.now();
}

export class Player {
  /**
   * @param {{engine:import('a3d/engine/Engine.js').Engine, world:import('a3d/physics/CollisionWorld.js').CollisionWorld,
   *          bus:import('a3d/core/EventBus.js').EventBus, assists?:object, abilities?:{glide:boolean}}} opts
   */
  constructor({ engine, world, bus, assists, abilities } = {}) {
    this.engine = engine || null;
    this.world = world;
    this.bus = bus || null;
    this.assists = { ...DEFAULT_ASSISTS, ...(assists || {}) };
    this.abilities = { glide: !!(abilities && abilities.glide) };

    /** Feet position (simulation state). */
    this.position = new THREE.Vector3();
    /** Feet position at the start of the last fixed step (interpolation source). */
    this.prevPosition = new THREE.Vector3();
    /** Interpolated feet position, for visuals and camera. */
    this.renderPosition = new THREE.Vector3();
    this.velocity = new THREE.Vector3();
    /** Facing yaw in radians (facing convention: 0 = +Z, π/2 = +X). */
    this.yaw = 0;
    this.grounded = false;
    /** y of the last ground touched (read by the camera). */
    this.groundRef = 0;
    /** Collider under the feet (null when airborne). */
    this.support = null;
    this.gliding = false;
    this.inShallowWater = false;
    this.stats = { falls: 0, jumps: 0 };
    /** When set, update() shows this pose instead of the locomotion pose (e.g. 'cheer', 'talk'). */
    this.poseOverride = null;

    this.character = createCharacter('technicien', { toolbox: true });
    if (this.engine && this.engine.scene) this.engine.scene.add(this.character.object3d);
    const fx = this.engine && this.engine.fx;
    this._blob = fx && fx.blobs ? fx.blobs.add() : null;

    this.safe = new SafeGround();
    this._checkpoint = { x: 0, y: 0, z: 0, yaw: 0, set: false };

    this._inputEnabled = true;
    this._actionLock = false;
    this._simTime = 0;
    this._invulnUntil = -1;
    this._visualYaw = 0;
    this._sinceGrounded = 0;
    this._jumpedSinceGround = false;
    this._jumpBufferT = 0;
    this._jumpCut = false;
    this._glideT = 0;
    this._peakY = 0;
    this._launching = false;
    this._launchLockT = 0;
    this._assistUsed = 0;
    this._edgeHoldT = 0;
    this._edgeReleased = false;
    this._groundedT = 0;
    this._sampleT = 0;
    this._strideT = 0;
    this._squashJump = 0;
    this._squashLand = 0;
    this._predValid = false;

    this._supportCenter = new THREE.Vector3();
    this._supportVel = new THREE.Vector3();
    this._hoist = { active: false, t: 0, fx: 0, fy: 0, fz: 0, tx: 0, ty: 0, tz: 0, collider: null, cx: 0, cy: 0, cz: 0 };
    this._autoWalk = { active: false, x: 0, y: 0, z: 0, t: 0, face: NaN, resolve: null };
    this._fall = { active: false, reason: 'void', t0: 0 };

    // scratch (no per-frame allocation)
    this._g = { y: -Infinity, collider: null };
    this._gv = { y: -Infinity, collider: null };
    this._res = { x: 0, z: 0, count: 0, normals: new Float64Array(16) };
    this._ceil = { y: Infinity, collider: null, pen: 0, nx: 0, nz: 0 };
    this._pred = { x: 0, y: 0, z: 0, mode: 'void', t: 0, collider: null };
    this._predOpts = { gravityUp: 0, gravityDown: 0, stepS: T.landingMarker.stepS, horizonS: T.landingMarker.horizonS,
      killY: -50, groundRef: 0, airDecel: 0, glideFall: 0 };
    this._ledge = { x: 0, y: 0, z: 0, collider: null, dist: 0 };
    this._corr = { ax: 0, az: 0, ok: false, tx: 0, tz: 0, dv: 0 };
    this._inDir = { x: 0, z: 0 };
    this._vols = [];
    this._cpt = { x: 0, z: 0 };
  }

  // -------------------------------------------------------------------------------------------
  // Public API
  // -------------------------------------------------------------------------------------------

  /** Teleport, clear velocity, reset the safe ring, set the checkpoint. */
  spawn(pos, yawDeg = 0) {
    this._cancelFall();
    this.safe.clear();
    this.setCheckpoint(pos, yawDeg);
    this._teleport(pos[0], pos[1], pos[2], (Number(yawDeg) || 0) * DEG);
  }

  setCheckpoint(pos, yawDeg = 0) {
    const c = this._checkpoint;
    c.x = Number(pos[0]) || 0; c.y = Number(pos[1]) || 0; c.z = Number(pos[2]) || 0;
    c.yaw = (Number(yawDeg) || 0) * DEG;
    c.set = true;
  }

  setInputEnabled(enabled) {
    this._inputEnabled = !!enabled;
    if (!this._inputEnabled) this._jumpBufferT = 0;
  }

  /** No movement / jump, facing frozen, pose 'work'. */
  setActionLock(locked) {
    this._actionLock = !!locked;
    if (this._actionLock) {
      this.velocity.x = 0;
      this.velocity.z = 0;
      this._jumpBufferT = 0;
      this._setGliding(false);
    }
  }

  /** Replaces the resolved assists (normally fixed for a level run; see notes). */
  setAssists(assists) {
    this.assists = { ...DEFAULT_ASSISTS, ...(assists || {}) };
  }

  /** Forces a pose ('cheer', 'talk', 'wave', 'sad', …) or null to return to locomotion poses. */
  setPoseOverride(state) {
    this.poseOverride = state || null;
  }

  isInvulnerable() {
    return this._simTime < this._invulnUntil;
  }

  /** Starts the fall / respawn sequence (§7.4). */
  respawn(reason = 'void') {
    this._beginFall(reason);
  }

  /**
   * Jump-pad launch (§7.2 step 14), same formula as levels/helpers.padArc:
   * apexY = max(a.y, b.y) + apexAbove; vy0 = sqrt(2g(apexY − a.y)); T = vy0/g + sqrt(2(apexY − b.y)/g);
   * horizontal velocity = (target − start)_h / T; g = pad.gravity in both directions until landing.
   */
  launch(target, apexAbove, lockMs) {
    if (this._fall.active || !target) return;
    const g = T.pad.gravity;
    const above = Number.isFinite(apexAbove) ? apexAbove : T.pad.defaultApexAbove;
    const p = this.position;
    const bx = Number(target[0]) || 0, by = Number(target[1]) || 0, bz = Number(target[2]) || 0;
    const apexY = Math.max(p.y, by) + above;
    const vy0 = Math.sqrt(2 * g * Math.max(0, apexY - p.y));
    const dur = vy0 / g + Math.sqrt(2 * Math.max(0, apexY - by) / g);
    const inv = dur > 1e-3 ? 1 / dur : 0;
    this._finishAutoWalk(false, false);
    this._hoist.active = false;
    this.velocity.set((bx - p.x) * inv, vy0, (bz - p.z) * inv);
    this.grounded = false;
    this.support = null;
    this._sinceGrounded = 0;
    this._peakY = p.y;
    this._launching = true;
    this._launchLockT = (Number.isFinite(lockMs) ? lockMs : T.pad.defaultLockMs) / 1000;
    this._jumpBufferT = 0;
    this._jumpedSinceGround = true;
    this._jumpCut = false;
    this._assistUsed = 0;
    this._setGliding(false);
    if (Math.hypot(bx - p.x, bz - p.z) > 0.1) this.yaw = Math.atan2(bx - p.x, bz - p.z);
    this._squashJump = 1.2;
    this._emit(EV.PLAYER_JUMP, { x: p.x, y: p.y, z: p.z, kind: 'pad' });
  }

  /**
   * Steers toward target at walkSpeed (input ignored) until within autoWalkStop (true) or after autoWalkMaxMs
   * (false), then faces faceYawDeg. A pending auto-walk is resolved with false when a new one starts.
   */
  autoWalkTo(target, faceYawDeg) {
    this._finishAutoWalk(false, false);
    return new Promise((resolve) => {
      const a = this._autoWalk;
      a.active = true;
      a.x = Number(target[0]) || 0; a.y = Number(target[1]) || 0; a.z = Number(target[2]) || 0;
      a.t = 0;
      a.face = Number(faceYawDeg);
      a.resolve = resolve;
      if (this._fall.active) { this._finishAutoWalk(false, false); return; }
      if (Math.hypot(a.x - this.position.x, a.z - this.position.z) <= T.interact.autoWalkStop) this._finishAutoWalk(true, true);
    });
  }

  // -------------------------------------------------------------------------------------------
  // Fixed step (§7.2)
  // -------------------------------------------------------------------------------------------

  fixedUpdate(dt, input, moveYaw = 0) {
    if (this._fall.active) { this._checkFallTimer(); return; }
    const w = this.world;
    const pos = this.position, vel = this.velocity;
    this._simTime += dt;
    this.prevPosition.copy(pos);
    if (this._launchLockT > 0) this._launchLockT = Math.max(0, this._launchLockT - dt);

    if (this._hoist.active) {
      this._stepHoist(dt);
      this._afterStep(dt);
      return;
    }

    const wasGrounded = this.grounded;

    // 1. Carry: follow the mover we stand on (difference of its recorded centre, robust to skipped setCenter calls).
    const sup = this.support;
    if (wasGrounded && sup && sup.kind === 'mover' && sup.center) {
      const c = sup.center, sc = this._supportCenter;
      const dx = c.x - sc.x, dy = c.y - sc.y, dz = c.z - sc.z;
      pos.x += dx; pos.y += dy; pos.z += dz;
      this._supportVel.set(dx / dt, dy / dt, dz / dt);
      sc.set(c.x, c.y, c.z);
    } else {
      this._supportVel.set(0, 0, 0);
    }

    // 2. Input to target velocity.
    const aw = this._autoWalk;
    const control = this._inputEnabled && !this._actionLock && this._launchLockT <= 0 && !aw.active && !!input;
    let dirX = 0, dirZ = 0, speed = 0;
    if (control) {
      let mx = Number(input.moveX) || 0, my = Number(input.moveY) || 0;
      let m = Math.hypot(mx, my);
      if (m >= T.move.stickDeadzone) {
        if (m > 1) { mx /= m; my /= m; m = 1; }
        const s = Math.sin(moveYaw), c = Math.cos(moveYaw);
        // move = right·mx + fwd·my, right = (cos ψ, 0, −sin ψ), fwd = (−sin ψ, 0, −cos ψ)
        const wx = c * mx - s * my, wz = -s * mx - c * my;
        const wl = Math.hypot(wx, wz) || 1;
        dirX = wx / wl; dirZ = wz / wl;
        const th = T.move.stickWalkThreshold;
        speed = m <= th
          ? T.move.walkSpeed * m / th
          : T.move.walkSpeed + (T.move.runSpeed - T.move.walkSpeed) * (m - th) / (1 - th);
        if (input.walk) speed = Math.min(speed, T.move.walkSpeed);
      }
    }
    if (aw.active) {
      aw.t += dt;
      const ax = aw.x - pos.x, az = aw.z - pos.z;
      const dist = Math.hypot(ax, az);
      if (dist <= T.interact.autoWalkStop) this._finishAutoWalk(true, true);
      else if (aw.t * 1000 >= T.interact.autoWalkMaxMs) this._finishAutoWalk(false, true);
      else {
        dirX = ax / dist; dirZ = az / dist;
        speed = Math.min(T.move.walkSpeed, dist * 10);
      }
    }
    if (this.inShallowWater) speed *= T.move.shallowWaterFactor;
    const hasInput = speed > 1e-4;

    // 3. Horizontal velocity.
    let vx = vel.x, vz = vel.z;
    if (this._actionLock) {
      vx = 0; vz = 0;
    } else if (wasGrounded) {
      const mag = Math.hypot(vx, vz);
      if (hasInput) {
        // approach(|vh|, target, groundAccel·dt); the direction changes instantly.
        const step = T.move.groundAccel * dt;
        const nm = mag < speed ? Math.min(speed, mag + step) : Math.max(speed, mag - step);
        vx = dirX * nm; vz = dirZ * nm;
      } else if (mag > 1e-6) {
        const k = Math.max(0, mag - T.move.groundDecel * dt) / mag;
        vx *= k; vz *= k;
      } else { vx = 0; vz = 0; }
    } else if (!(this._launching && !hasInput)) {
      // In the air (a hands-off pad launch keeps its exact arc).
      let ex = dirX * speed - vx, ez = dirZ * speed - vz;
      const el = Math.hypot(ex, ez);
      const lim = (hasInput ? T.move.airAccel : T.move.airDecel) * dt;
      if (el > lim) { ex *= lim / el; ez *= lim / el; }
      vx += ex; vz += ez;
    }

    // 4. Jump: buffer, coyote, mover momentum, variable height.
    const held = this._inputEnabled && !!(input && input.jumpHeld);
    if (control && input.jumpPressed) this._jumpBufferT = T.jump.bufferMs / 1000;
    const canJump = !this._actionLock && !this._launching && !aw.active &&
      (wasGrounded || (!this._jumpedSinceGround && this._sinceGrounded <= T.jump.coyoteMs / 1000));
    let jumped = false;
    if (this._jumpBufferT > 0 && canJump) {
      jumped = true;
      let vy = JUMP_VELOCITY;
      if (wasGrounded && sup && sup.kind === 'mover') {
        vx += this._supportVel.x; vz += this._supportVel.z; vy += this._supportVel.y;
      }
      vel.y = vy;
      this._jumpBufferT = 0;
      this._jumpedSinceGround = true;
      this._jumpCut = true;
      this._peakY = pos.y;
      this._assistUsed = 0;
      this.grounded = false;
      this.support = null;
      this.stats.jumps++;
      this._squashJump = 1;
      this._emit(EV.PLAYER_JUMP, { x: pos.x, y: pos.y, z: pos.z, kind: 'normal' });
      const fx = this.engine && this.engine.fx;
      if (fx && fx.particles && wasGrounded) fx.particles.emit('runDust', pos, { count: 3 });
    } else {
      this._jumpBufferT = Math.max(0, this._jumpBufferT - dt);
    }
    if (this._jumpCut) {
      if (!held && vel.y > T.jump.cutVelocity) { vel.y = T.jump.cutVelocity; this._jumpCut = false; } else if (vel.y <= T.jump.cutVelocity) this._jumpCut = false;
    }

    // 5. Glide.
    const glideOk = this.abilities.glide && !wasGrounded && !jumped && vel.y <= 0 && held &&
      this._launchLockT <= 0 && !this._actionLock &&
      (this.assists.infiniteGlide || this._glideT < T.glide.durationS);
    if (glideOk) this._glideT += dt;
    this._setGliding(glideOk);
    if (this.gliding) {
      const hs = Math.hypot(vx, vz);
      if (hs > T.glide.maxHSpeed) { const k = T.glide.maxHSpeed / hs; vx *= k; vz *= k; }
    }
    vel.x = vx; vel.z = vz;

    // 6. Gravity (trapezoid integration of the vertical move).
    const vy0 = vel.y;
    let vy = vy0;
    if (!wasGrounded || jumped || vy > 0) {
      const g = this._launching ? T.pad.gravity : (vy > 0 ? T.jump.gravityUp : T.jump.gravityDown);
      vy -= g * dt;
      if (vy < -T.jump.terminalVelocity) vy = -T.jump.terminalVelocity;
      if (this.gliding && vy < -T.glide.fallSpeed) vy = -T.glide.fallSpeed;
    } else {
      vy = 0;
    }
    vel.y = vy;
    const dy = (vy0 + vy) * 0.5 * dt;

    // Facing follows the horizontal velocity (auto-walk: its direction; action lock: frozen).
    if (!this._actionLock) {
      const hs = Math.hypot(vel.x, vel.z);
      if (aw.active && hasInput) this.yaw = Math.atan2(dirX, dirZ);
      else if (hs > 0.5) this.yaw = Math.atan2(vel.x, vel.z);
    }

    // 7. Horizontal move with substeps, safe edges and push-out.
    const feet0 = pos.y;
    this._moveHorizontal(dt, hasInput, wasGrounded && !jumped);

    // 8. Vertical.
    pos.y += dy;
    w.groundAt(pos.x, pos.z, feet0 + T.ground.stepUp, T.ground.supportExpand, this._g);
    const g = this._g;
    let landed = false;
    if (wasGrounded && !jumped && vel.y <= 0 && g.y >= pos.y - T.ground.snapDown) {
      // Still on the ground: snap down / step up (g.y ≤ feet + stepUp by construction).
      pos.y = g.y;
      vel.y = 0;
      this._setSupport(g.collider);
    } else if (!wasGrounded && vel.y <= 0 && pos.y <= g.y) {
      pos.y = g.y;
      vel.y = 0;
      this._setSupport(g.collider);
      this._onLanded(g.y);
      landed = true;
    } else if (wasGrounded) {
      this._leaveGround(jumped);
    }
    if (!this.grounded) {
      this._sinceGrounded += dt;
      if (pos.y > this._peakY) this._peakY = pos.y;
    }

    // 9. Ceiling.
    if (vel.y > 0) {
      const ce = w.ceilingAt(pos.x, pos.z, R - CEILING_INSET, feet0 + H, pos.y + H, this._ceil);
      if (ce.collider) {
        if (ce.pen <= T.ground.ceilingCornerNudge) {
          pos.x += ce.nx * (ce.pen + 0.01);
          pos.z += ce.nz * (ce.pen + 0.01);
        } else {
          pos.y = ce.y - H;
          vel.y = 0;
          this._jumpCut = false;
        }
      }
    }

    // 10. Ledge magnet.
    this._inDir.x = hasInput ? dirX : 0;
    this._inDir.z = hasInput ? dirZ : 0;
    if (!this.grounded && !landed && vel.y < 2 && !this._launching && !this._actionLock &&
        findLedge(w, pos, vel, this._inDir, this._ledge)) {
      this._startHoist(this._ledge);
      this._afterStep(dt);
      return;
    }

    // 11. Prediction (landing marker + landing assist).
    const assistMax = T.landingAssist[this.assists.landingAssist] || 0;
    this._predValid = false;
    if (!this.grounded && (this.assists.landingMarker || assistMax > 0)) {
      const o = this._predOpts;
      o.gravityUp = this._launching ? T.pad.gravity : T.jump.gravityUp;
      o.gravityDown = this._launching ? T.pad.gravity : T.jump.gravityDown;
      o.killY = w.killY;
      o.groundRef = this.groundRef;
      o.airDecel = this._launching ? 0 : T.move.airDecel;
      o.glideFall = this.gliding ? T.glide.fallSpeed : 0;
      predictLanding(w, pos, vel, o, this._pred);
      this._predValid = true;
      if (assistMax > 0 && vel.y < 0 && !this._launching && !this.gliding && this._assistUsed < assistMax &&
          this._pred.mode === 'void') {
        const co = landingCorrection(w, this._pred, pos, vel, assistMax - this._assistUsed, this._corr);
        if (co.ok) {
          const cl = Math.hypot(co.ax, co.az);
          const cancel = hasInput && cl > 1e-6 && (dirX * co.ax + dirZ * co.az) / cl < T.landingAssist.cancelDot;
          if (!cancel) {
            let dvx = co.ax * dt, dvz = co.az * dt;
            let dl = Math.hypot(dvx, dvz);
            const rem = assistMax - this._assistUsed;
            if (dl > rem) { dvx *= rem / dl; dvz *= rem / dl; dl = rem; }
            vel.x += dvx; vel.z += dvz;
            this._assistUsed += dl;
          }
        }
      }
    }

    // 12. Volumes and limits.
    w.volumesInSpan(pos.x, pos.z, pos.y, Math.max(feet0, pos.y), this._vols);
    let shallow = false, deep = false;
    for (let i = 0; i < this._vols.length; i++) {
      const v = this._vols[i];
      if (pos.y >= v.max[1]) continue;
      if (v.kind === 'water_deep') deep = true; else shallow = true;
    }
    this.inShallowWater = shallow;
    if (deep) { this._beginFall('water'); return; }
    if (pos.y < w.killY) { this._beginFall('void'); return; }
    const b = w.bounds;
    if (b) {
      if (pos.x < b.minX) { pos.x = b.minX; if (vel.x < 0) vel.x = 0; } else if (pos.x > b.maxX) { pos.x = b.maxX; if (vel.x > 0) vel.x = 0; }
      if (pos.z < b.minZ) { pos.z = b.minZ; if (vel.z < 0) vel.z = 0; } else if (pos.z > b.maxZ) { pos.z = b.maxZ; if (vel.z > 0) vel.z = 0; }
    }

    // 13. Safe-ground sampling.
    this._afterStep(dt);
  }

  // -------------------------------------------------------------------------------------------
  // Render-rate update (interpolation and visuals)
  // -------------------------------------------------------------------------------------------

  update(dt, alpha = 1) {
    if (!this.character) return;
    if (this._fall.active) this._checkFallTimer();
    const a = alpha < 0 ? 0 : (alpha > 1 ? 1 : alpha);
    const rp = this.renderPosition;
    rp.lerpVectors(this.prevPosition, this.position, a);

    // Visual facing turns toward the simulation facing at turnVisualDegPerSec.
    const maxTurn = T.move.turnVisualDegPerSec * DEG * Math.max(0, dt);
    const d = wrapAngle(this.yaw - this._visualYaw);
    this._visualYaw = wrapAngle(this._visualYaw + (d > maxTurn ? maxTurn : (d < -maxTurn ? -maxTurn : d)));

    const ch = this.character;
    const o = ch.object3d;
    o.position.copy(rp);
    o.rotation.y = this._visualYaw;
    if (this._squashJump > 0) { ch.squash('jump', this._squashJump); this._squashJump = 0; }
    if (this._squashLand > 0) { ch.squash('land', this._squashLand); this._squashLand = 0; }

    const vel = this.velocity;
    const sp = Math.hypot(vel.x, vel.z);
    let pose = 'idle', s01 = 0;
    if (this.poseOverride) pose = this.poseOverride;
    else if (this._fall.active) pose = 'fall';
    else if (this._actionLock) pose = 'work';
    else if (this._hoist.active) pose = 'jump';
    else if (!this.grounded) pose = this.gliding ? 'glide' : (vel.y > 0 ? 'jump' : 'fall');
    else if (sp < 0.25) pose = 'idle';
    else if (sp <= T.move.walkSpeed + 0.3) { pose = 'walk'; s01 = sp / T.move.walkSpeed; } else { pose = 'run'; s01 = sp / T.move.runSpeed; }
    ch.setPose(pose, s01);
    ch.update(dt);

    // Strides: one PLAYER_STEP per stride, plus a dust puff when running.
    if (this.grounded && !this._actionLock && !this._fall.active && sp >= 0.25 && dt > 0) {
      const iv = pose === 'run' ? STRIDE_RUN_S : STRIDE_WALK_S;
      this._strideT += dt;
      if (this._strideT >= iv) {
        this._strideT = Math.min(this._strideT - iv, iv);
        this._emit(EV.PLAYER_STEP, { x: this.position.x, z: this.position.z, surface: this._surface() });
        const fx = this.engine && this.engine.fx;
        if (sp > 3 && fx && fx.particles) fx.particles.emit('runDust', rp);
      }
    } else {
      this._strideT = 0;
    }

    // Blob shadow on the ground under the rendered position.
    if (this._blob) {
      this.world.groundAt(rp.x, rp.z, rp.y + 0.1, 0, this._gv);
      this._blob.set(rp.x, this._gv.y, rp.z, rp.y - this._gv.y);
    }

    // Landing marker (§7.3).
    const lm = this.engine && this.engine.fx ? this.engine.fx.landing : null;
    if (lm) {
      if (this.assists.landingMarker && !this.grounded && this._predValid && !this._fall.active && !this._hoist.active) {
        const p = this._pred;
        lm.set(p.x, p.y + 0.02, p.z, p.mode);
      } else {
        lm.set(null);
      }
    }
  }

  dispose() {
    this._finishAutoWalk(false, false);
    this._fall.active = false;
    if (this._blob) { this._blob.remove(); this._blob = null; }
    const fx = this.engine && this.engine.fx;
    if (fx && fx.landing) fx.landing.set(null);
    if (this.character) { this.character.dispose(); this.character = null; }
  }

  // -------------------------------------------------------------------------------------------
  // Internals
  // -------------------------------------------------------------------------------------------

  _emit(type, payload) {
    if (this.bus) this.bus.emit(type, payload);
  }

  _setGliding(active) {
    if (active === this.gliding) return;
    this.gliding = active;
    this._emit(EV.PLAYER_GLIDE, { active });
  }

  _setSupport(collider) {
    this.support = collider || null;
    this.grounded = true;
    this.groundRef = this.position.y;
    this._sinceGrounded = 0;
    if (collider && collider.kind === 'mover' && collider.center) {
      this._supportCenter.set(collider.center.x, collider.center.y, collider.center.z);
    }
  }

  _leaveGround(jumped) {
    const sup = this.support;
    if (!jumped && sup && sup.kind === 'mover') {
      // Walking off a mover keeps its momentum.
      this.velocity.add(this._supportVel);
    }
    this.grounded = false;
    this.support = null;
    this._sinceGrounded = 0;
    this._peakY = this.position.y;
    this._edgeReleased = false;
    this._edgeHoldT = 0;
  }

  _onLanded(groundY) {
    const fall = Math.max(0, this._peakY - groundY);
    this._jumpedSinceGround = false;
    this._glideT = 0;
    this._launching = false;
    this._launchLockT = 0;
    this._jumpCut = false;
    this._assistUsed = 0;
    this._edgeHoldT = 0;
    this._edgeReleased = false;
    this._predValid = false;
    this._setGliding(false);
    const p = this.position;
    this._squashLand = Math.min(1.5, Math.max(0.35, fall / 3));
    this._emit(EV.PLAYER_LAND, { x: p.x, y: p.y, z: p.z, fallHeight: fall, heavy: fall > 3 });
    const fx = this.engine && this.engine.fx;
    if (fx && fx.particles && fall > 1.2) fx.particles.emit('dust', p, { count: fall > 3 ? 12 : 6 });
  }

  _surface() {
    if (this.inShallowWater) return 'water';
    const s = this.support;
    if (!s) return 'ground';
    return s.style || (s.userData && (s.userData.surface || s.userData.style)) || s.tag || 'ground';
  }

  /** Step 7: substeps of at most maxSubstep, safe edges (per axis), push-out and velocity clipping. */
  _moveHorizontal(dt, hasInput, groundedMove) {
    const w = this.world, pos = this.position, vel = this.velocity;
    const len = Math.hypot(vel.x, vel.z) * dt;
    const n = Math.max(1, Math.ceil(len / T.move.maxSubstep));
    const stepUp = T.ground.stepUp, drop = T.safety.safeEdgeDrop;
    let safe = groundedMove && !!this.assists.safeEdges && !this._launching && !this._edgeReleased;
    if (safe) {
      // Already standing past an edge (support expand): do not trap the player there.
      w.groundAt(pos.x, pos.z, pos.y + stepUp, 0, this._g);
      if (pos.y - this._g.y > drop) safe = false;
    }
    let rejected = false;
    const res = this._res;
    for (let i = 0; i < n; i++) {
      let cx = pos.x + vel.x * dt / n;
      let cz = pos.z + vel.z * dt / n;
      if (safe) {
        if (cx !== pos.x) {
          w.groundAt(cx, pos.z, pos.y + stepUp, 0, this._g);
          if (pos.y - this._g.y > drop) { cx = pos.x; vel.x = 0; rejected = true; }
        }
        if (cz !== pos.z) {
          w.groundAt(cx, cz, pos.y + stepUp, 0, this._g);
          if (pos.y - this._g.y > drop) { cz = pos.z; vel.z = 0; rejected = true; }
        }
      }
      w.resolveHorizontal(cx, cz, R, pos.y, H, stepUp, res);
      for (let k = 0; k < res.count; k++) {
        const nx = res.normals[k * 2], nz = res.normals[k * 2 + 1];
        const dot = vel.x * nx + vel.z * nz;
        if (dot < 0) { vel.x -= nx * dot; vel.z -= nz * dot; }
      }
      pos.x = res.x;
      pos.z = res.z;
    }
    // Pushing toward a held-back drop for safeEdgeHoldS releases the safety until the next landing or release.
    if (rejected && hasInput) {
      this._edgeHoldT += dt;
      if (this._edgeHoldT >= T.safety.safeEdgeHoldS) this._edgeReleased = true;
    } else if (!rejected) {
      this._edgeHoldT = 0;
      if (!hasInput) this._edgeReleased = false;
    }
  }

  _startHoist(ledge) {
    const h = this._hoist, p = this.position;
    h.active = true;
    h.t = 0;
    h.fx = p.x; h.fy = p.y; h.fz = p.z;
    h.tx = ledge.x; h.ty = ledge.y; h.tz = ledge.z;
    h.collider = ledge.collider;
    if (h.collider && h.collider.kind === 'mover' && h.collider.center) {
      h.cx = h.collider.center.x; h.cy = h.collider.center.y; h.cz = h.collider.center.z;
    }
    this.velocity.set(0, 0, 0);
    this._jumpCut = false;
    this._setGliding(false);
    this._predValid = false;
  }

  _stepHoist(dt) {
    const h = this._hoist, p = this.position;
    const c = h.collider;
    if (c && c.kind === 'mover' && c.center) {
      const dx = c.center.x - h.cx, dy = c.center.y - h.cy, dz = c.center.z - h.cz;
      h.fx += dx; h.fy += dy; h.fz += dz; h.tx += dx; h.ty += dy; h.tz += dz;
      h.cx = c.center.x; h.cy = c.center.y; h.cz = c.center.z;
    }
    h.t += dt;
    const k = Math.min(1, h.t / T.ledge.hoistS);
    const kh = k * k * (3 - 2 * k);
    const kv = 1 - (1 - k) * (1 - k);
    p.x = h.fx + (h.tx - h.fx) * kh;
    p.y = h.fy + (h.ty - h.fy) * kv;
    p.z = h.fz + (h.tz - h.fz) * kh;
    if (k >= 1) {
      h.active = false;
      p.set(h.tx, h.ty, h.tz);
      this.velocity.set(0, 0, 0);
      this._setSupport(c && c._alive !== false ? c : null);
      this._onLanded(h.ty);
    }
  }

  /** Step 13 (+ timers that run every step). */
  _afterStep(dt) {
    if (this.grounded) this._groundedT += dt; else this._groundedT = 0;
    this._sampleT += dt;
    if (this._sampleT >= T.safety.sampleS) {
      this._sampleT -= T.safety.sampleS;
      const s = this.support, p = this.position;
      if (this.grounded && this._groundedT >= T.safety.minGroundedS && s && s.kind !== 'mover' && !this.inShallowWater) {
        const e = this.world.edgeDistance(s, p.x, p.z);
        if (e >= SAFE_SAMPLE_EDGE) this.safe.push(p.x, p.y, p.z, this.yaw, s, e);
      }
    }
  }

  _finishAutoWalk(reached, applyFace) {
    const a = this._autoWalk;
    if (!a.active) return;
    a.active = false;
    const r = a.resolve;
    a.resolve = null;
    if (applyFace && Number.isFinite(a.face)) this.yaw = wrapAngle(a.face * DEG);
    this.velocity.x = 0;
    this.velocity.z = 0;
    if (r) r(!!reached);
  }

  _beginFall(reason) {
    if (this._fall.active) return;
    const p = this.position;
    const last = this.safe.newestValid();
    const cp = this._checkpoint;
    const lastSafe = last ? [last.x, last.y, last.z] : (cp.set ? [cp.x, cp.y, cp.z] : [p.x, p.y, p.z]);
    this._finishAutoWalk(false, false);
    this._fall.active = true;
    this._fall.reason = reason || 'void';
    this._fall.t0 = nowMs();
    this.velocity.set(0, 0, 0);
    this._hoist.active = false;
    this._launching = false;
    this._launchLockT = 0;
    this._jumpBufferT = 0;
    this._predValid = false;
    this._setGliding(false);
    const fx = this.engine && this.engine.fx;
    if (fx) {
      if (fx.landing) fx.landing.set(null);
      if (reason === 'water' && fx.particles) fx.particles.emit('splash', p);
    }
    this._emit(EV.PLAYER_FALL, { reason: this._fall.reason, x: p.x, y: p.y, z: p.z, lastSafe });
  }

  _cancelFall() {
    this._fall.active = false;
  }

  _checkFallTimer() {
    if (this._fall.active && nowMs() - this._fall.t0 >= T.safety.fallFadeMs) this._completeRespawn();
  }

  /** §7.4 step 2: choose the respawn point, move it away from the edge, teleport, emit PLAYER_RESPAWN. */
  _completeRespawn() {
    const w = this.world;
    const reason = this._fall.reason;
    this._fall.active = false;
    let x, y, z, yaw, col = null;
    const e = this.safe.pickRespawn();
    if (e) {
      x = e.x; y = e.y; z = e.z; yaw = e.yaw; col = e.collider;
    } else {
      const cp = this._checkpoint;
      x = cp.x; y = cp.y; z = cp.z; yaw = cp.yaw;
      w.groundAt(x, z, y + T.ground.stepUp, T.ground.supportExpand, this._g);
      col = this._g.collider;
      if (col && Number.isFinite(this._g.y)) y = this._g.y;
    }
    if (col) {
      const want = Math.min(T.safety.respawnEdgeMargin, w.halfWidth(col) - 0.1);
      if (want > 0 && w.edgeDistance(col, x, z) < want) {
        if (col.kind === 'cyl') {
          const dx = x - col.cx, dz = z - col.cz;
          const d = Math.hypot(dx, dz), maxD = Math.max(0, col.r - want);
          if (d > maxD && d > 1e-6) { x = col.cx + dx / d * maxD; z = col.cz + dz / d * maxD; }
        } else {
          const ctr = w.centerXZ(col, this._cpt);
          x = (col.max[0] - col.min[0] >= 2 * want) ? Math.min(col.max[0] - want, Math.max(col.min[0] + want, x)) : ctr.x;
          z = (col.max[2] - col.min[2] >= 2 * want) ? Math.min(col.max[2] - want, Math.max(col.min[2] + want, z)) : ctr.z;
        }
        w.groundAt(x, z, y + T.ground.stepUp, 0, this._g);
        if (Number.isFinite(this._g.y)) y = this._g.y;
      }
    }
    this._teleport(x, y, z, yaw);
    this.stats.falls++;
    this._invulnUntil = this._simTime + T.safety.respawnInvulnMs / 1000;
    this._emit(EV.PLAYER_RESPAWN, { x, y, z, reason });
  }

  _teleport(x, y, z, yaw) {
    const p = this.position;
    p.set(x, y, z);
    this.velocity.set(0, 0, 0);
    this.yaw = wrapAngle(yaw || 0);
    this._visualYaw = this.yaw;
    this._hoist.active = false;
    this._launching = false;
    this._launchLockT = 0;
    this._jumpBufferT = 0;
    this._jumpCut = false;
    this._glideT = 0;
    this._assistUsed = 0;
    this._edgeHoldT = 0;
    this._edgeReleased = false;
    this._groundedT = 0;
    this._sampleT = 0;
    this._strideT = 0;
    this._predValid = false;
    this._setGliding(false);
    const g = this.world.groundAt(x, z, y + T.ground.stepUp, T.ground.supportExpand, this._g);
    if (Number.isFinite(g.y) && y - g.y <= 0.5) {
      p.y = g.y;
      this._setSupport(g.collider);
      this._jumpedSinceGround = false;
    } else {
      this.grounded = false;
      this.support = null;
      this._sinceGrounded = 1;
      this._jumpedSinceGround = true;
    }
    this.groundRef = p.y;
    this._peakY = p.y;
    this.prevPosition.copy(p);
    this.renderPosition.copy(p);
    if (this.character) {
      this.character.object3d.position.copy(p);
      this.character.object3d.rotation.y = this._visualYaw;
    }
  }
}
