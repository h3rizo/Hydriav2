// gameplay/entities.js — runtime entity classes and collider helpers (spec §5.2 semantics, §11.2).
// Deliberately three-free: views are passed in (created by LevelBuilder from render/props), so the Node harness can
// build the same colliders and drive the same entities with stub views.
import { TUNING } from 'a3d/core/tuning.js';
import { FACILITY_STATE, CITIZEN_STATE, STATE_TINT, ACCENT_TINT, NEUTRAL_TINT } from 'a3d/gameplay/states.js';

const DEG = Math.PI / 180;
const I = TUNING.interact;
const ICON_HIDE_AFTER_S = 2;

const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);
const easeInOut = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

/** Facing direction for a yaw in degrees (yaw 0 = +Z, 90 = +X). */
export function facing(yawDeg, out = [0, 0]) {
  const a = (Number(yawDeg) || 0) * DEG;
  out[0] = Math.sin(a);
  out[1] = Math.cos(a);
  return out;
}

/** Point-in-AABB test on [x,y,z] arrays (inclusive). */
export function inBox(min, max, x, y, z) {
  return x >= min[0] && x <= max[0] && y >= min[1] && y <= max[1] && z >= min[2] && z <= max[2];
}

// ---------------------------------------------------------------------------------------------
// Colliders
// ---------------------------------------------------------------------------------------------

/** CollisionWorld options for a static entity (box | cyl | ramp), with the `invisible` defaults of §5.2. */
export function staticColliderOpts(entity) {
  const invisible = entity.style === 'invisible';
  return {
    id: entity.id || null,
    style: entity.style || null,
    walkable: entity.walkable !== undefined ? !!entity.walkable : !invisible,
    solid: entity.solid !== undefined ? !!entity.solid : true,
    cameraIgnore: entity.cameraIgnore !== undefined ? !!entity.cameraIgnore : invisible,
    tag: 'static',
  };
}

/** Adds one shape ({type:'box',min,max} | {type:'cyl',c,r,y0,y1} | {type:'ramp',min,max,up,thickness}). */
export function addShapeCollider(world, shape, opts) {
  if (!world || !shape) return null;
  switch (shape.type) {
    case 'box': return world.addBox(shape.min, shape.max, opts);
    case 'cyl': return world.addCylinder(shape.c[0], shape.c[1], shape.r, shape.y0, shape.y1, opts);
    case 'ramp': return world.addRamp(shape.min, shape.max, shape.up, shape.thickness ?? 0.4, opts);
    default: return null;
  }
}

const DECOR_SURFACE = { baobab: 'wood', tree: 'wood', ravinala: 'wood', cart: 'wood', crate: 'wood', barrel: 'metal', rock: 'rock' };

/** Collider shape for a decor entry with `collider` ({type:'cyl', r, h} | {type:'box', size:[sx,sy,sz]}), or null. */
export function decorColliderShape(d) {
  const c = d && d.collider;
  if (!c) return null;
  const p = d.pos || [0, 0, 0];
  const style = DECOR_SURFACE[d.kind] || 'rock';
  if (c.type === 'cyl') {
    return { type: 'cyl', c: [p[0], p[2]], r: c.r ?? 0.5, y0: p[1], y1: p[1] + (c.h ?? 1), style };
  }
  if (c.type === 'box') {
    const s = c.size || [1, 1, 1];
    // Axis-aligned footprint: an odd number of quarter turns swaps the x and z extents.
    // SPEC-QUESTION: decor box colliders are only defined for yaw multiples of 90°; other yaws use the nearest one.
    const quarter = Math.round((Number(d.yaw) || 0) / 90);
    const odd = Math.abs(quarter) % 2 === 1;
    const sx = odd ? s[2] : s[0], sz = odd ? s[0] : s[2];
    return { type: 'box', min: [p[0] - sx / 2, p[1], p[2] - sz / 2], max: [p[0] + sx / 2, p[1] + s[1], p[2] + sz / 2], style };
  }
  return null;
}

/**
 * LevelBuilder steps 1–4 (collision part): bounds, kill height, statics, water volumes and decor colliders.
 * The caller then calls world.build().
 */
export function addLevelColliders(world, level) {
  const b = level.bounds;
  if (b && b.min && b.max) world.setBounds(b.min[0], b.min[1], b.max[0], b.max[1]);
  world.setKillY(Number.isFinite(level.killY) ? level.killY : -8);
  for (const s of level.statics || []) addShapeCollider(world, s, staticColliderOpts(s));
  for (const w of level.waters || []) world.addVolume(w.min, w.max, w.deep ? 'water_deep' : 'water_shallow', w.id || null);
  for (const d of level.decor || []) {
    const shape = decorColliderShape(d);
    if (shape) addShapeCollider(world, shape, { id: null, style: shape.style, walkable: true, solid: true, cameraIgnore: false, tag: 'decor' });
  }
}

/** Default collider shapes of an ouvrage (§11.2); explicit `colliders` win (absolute coordinates). */
export function ouvrageColliderShapes(def) {
  if (Array.isArray(def.colliders) && def.colliders.length) {
    return def.colliders.map((s) => ({ ...s, style: s.style || (def.kind === 'chateau' ? 'metal' : 'concrete') }));
  }
  const [x, y, z] = def.pos || [0, 0, 0];
  switch (def.kind) {
    case 'bf': return [{ type: 'cyl', c: [x, z], r: 0.45, y0: y, y1: y + 1.2, style: 'concrete' }];
    case 'pompe': return [{ type: 'cyl', c: [x, z], r: 0.6, y0: y, y1: y + 1.4, style: 'metal' }];
    case 'kiosque': return [{ type: 'box', min: [x - 1.5, y, z - 1.5], max: [x + 1.5, y + 2.6, z + 1.5], style: 'concrete' }];
    case 'station': return [{ type: 'box', min: [x - 2, y, z - 2], max: [x + 2, y + 3, z + 2], style: 'concrete' }];
    default: return [];
  }
}

/** Interaction footprint {kind:'circle', r} | {kind:'rect', hx, hz} and default height of an ouvrage. */
function ouvrageFootprint(def) {
  switch (def.kind) {
    case 'pompe': return { fp: { kind: 'circle', r: 0.6 }, h: 1.4 };
    case 'kiosque': return { fp: { kind: 'rect', hx: 1.5, hz: 1.5 }, h: 2.6 };
    case 'station': return { fp: { kind: 'rect', hx: 2, hz: 2 }, h: 3 };
    case 'chateau': {
      const p = def.params || {};
      return { fp: { kind: 'circle', r: Number(p.radius) || 6 }, h: Number(p.tankTop) || 15 };
    }
    default: return { fp: { kind: 'circle', r: 0.45 }, h: 1.2 };
  }
}

// ---------------------------------------------------------------------------------------------
// Mover path (pingpong with end pauses, phase = fraction of a full cycle)
// ---------------------------------------------------------------------------------------------

export class MoverPath {
  constructor(def) {
    this.points = (def.path && def.path.length ? def.path : [[0, 0, 0]]).map((p) => [Number(p[0]) || 0, Number(p[1]) || 0, Number(p[2]) || 0]);
    if (this.points.length === 1) this.points.push(this.points[0].slice());
    this.cum = [0];
    for (let i = 1; i < this.points.length; i++) {
      const a = this.points[i - 1], b = this.points[i];
      this.cum.push(this.cum[i - 1] + Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]));
    }
    this.length = this.cum[this.cum.length - 1];
    this.speed = Math.max(0.05, Number(def.speed) || 1);
    this.pause = Math.max(0, Number(def.pauseS) || 0);
    this.travel = this.length / this.speed;
    this.cycle = Math.max(1e-3, 2 * (this.travel + this.pause));
    this.phase = Number(def.phase) || 0;
  }

  /** Box centre at time t (s since level build). */
  positionAt(t, out = [0, 0, 0]) {
    let u = (((t / this.cycle) + this.phase) % 1 + 1) % 1 * this.cycle;
    let s;
    if (u < this.pause) s = 0;
    else {
      u -= this.pause;
      if (u < this.travel) s = u * this.speed;
      else {
        u -= this.travel;
        if (u < this.pause) s = this.length;
        else s = Math.max(0, this.length - (u - this.pause) * this.speed);
      }
    }
    return this.sample(s, out);
  }

  sample(s, out) {
    const pts = this.points, cum = this.cum;
    if (s <= 0) { out[0] = pts[0][0]; out[1] = pts[0][1]; out[2] = pts[0][2]; return out; }
    for (let i = 1; i < pts.length; i++) {
      if (s <= cum[i] || i === pts.length - 1) {
        const segLen = cum[i] - cum[i - 1];
        const k = segLen > 1e-9 ? clamp01((s - cum[i - 1]) / segLen) : 1;
        const a = pts[i - 1], b = pts[i];
        out[0] = a[0] + (b[0] - a[0]) * k; out[1] = a[1] + (b[1] - a[1]) * k; out[2] = a[2] + (b[2] - a[2]) * k;
        return out;
      }
    }
    return out;
  }
}

// ---------------------------------------------------------------------------------------------
// Entity classes
// ---------------------------------------------------------------------------------------------

/** Base class: a positioned entity with an optional view, interaction footprint and icon handle. */
export class Entity {
  constructor(type, def, view = null) {
    this.type = type;
    this.def = def;
    this.id = def.id;
    this.view = view;
    this.pos = def.pos || [0, 0, 0];
    this.yaw = Number(def.yaw) || 0;
    this.footprint = { kind: 'circle', r: 0.35 };
    this.height = 1.1;
    this.colliders = [];
    this.icon = null;            // IconLayer handle
    this._iconKey = null;
    this._iconTint = -1;
    this._iconHideT = 0;
  }

  /** Top of the prop / head (world y). Uses the view anchor when the view has one. */
  get topY() {
    const a = this.view && this.view.anchor;
    if (a && a.position && Number.isFinite(a.position.y) && this.type !== 'usager' && this.type !== 'npc') return this.pos[1] + a.position.y;
    return this.pos[1] + this.height;
  }

  /** Horizontal distance from (x, z) to the footprint (0 inside). */
  distanceTo(x, z) {
    const dx = x - this.pos[0], dz = z - this.pos[2];
    const f = this.footprint;
    if (f.kind === 'rect') {
      const ex = Math.max(0, Math.abs(dx) - f.hx), ez = Math.max(0, Math.abs(dz) - f.hz);
      return Math.hypot(ex, ez);
    }
    return Math.max(0, Math.hypot(dx, dz) - f.r);
  }

  /** In range for an interaction (§11.2): footprint distance ≤ interact.radius and |dy| ≤ maxDy. */
  inRange(x, y, z) {
    return Math.abs(y - this.pos[1]) <= I.maxDy && this.distanceTo(x, z) <= I.radius;
  }

  /** Half extent of the footprint along the facing direction. */
  halfExtent() {
    const f = this.footprint;
    if (f.kind === 'rect') {
      const [sx, sz] = facing(this.yaw);
      return Math.abs(sx) * f.hx + Math.abs(sz) * f.hz;
    }
    return f.r;
  }

  /** Work spot: pos + facing(yaw) · (footprintHalfExtent + workSpotOffset). */
  workSpot(out = [0, 0, 0]) {
    const [sx, sz] = facing(this.yaw);
    const d = this.halfExtent() + I.workSpotOffset;
    out[0] = this.pos[0] + sx * d;
    out[1] = this.pos[1];
    out[2] = this.pos[2] + sz * d;
    return out;
  }

  /** Display name used by labels and feed messages. */
  get name() { return this.def.name || this.def.label || this.id; }

  setIcon(key, tint) {
    if (!this.icon) return;
    this._iconHideT = 0;
    if (!key) {
      if (this._iconKey !== null) { this.icon.setVisible(false); this._iconKey = null; }
      return;
    }
    if (key !== this._iconKey || tint !== this._iconTint) {
      this.icon.set(key, tint);
      this._iconTint = tint;
    }
    if (this._iconKey === null) this.icon.setVisible(true);
    this._iconKey = key;
  }

  /** Shows a check that hides itself after 2 s. */
  flashCheck() {
    this.setIcon('check', STATE_TINT.healthy);
    this._iconHideT = ICON_HIDE_AFTER_S;
  }

  tick(dt) {
    if (this._iconHideT > 0) {
      this._iconHideT -= dt;
      if (this._iconHideT <= 0) { this._iconHideT = 0; this.setIcon(null); }
    }
  }

  dispose() {
    if (this.icon) { this.icon.remove(); this.icon = null; }
    if (this.view && this.view.dispose) this.view.dispose();
    this.view = null;
  }
}

export class OuvrageEntity extends Entity {
  constructor(def, view) {
    super('ouvrage', def, view);
    const { fp, h } = ouvrageFootprint(def);
    this.footprint = fp;
    this.height = h;
    this.state = def.state === FACILITY_STATE.BROKEN ? FACILITY_STATE.BROKEN : FACILITY_STATE.HEALTHY;
    this.interactive = def.interactive !== false && def.kind !== 'chateau';
    this.requiresItem = def.requiresItem || null;
    this.quizSlot = def.quizSlot || null;
    this.failAtS = Number.isFinite(def.failAtS) ? def.failAtS : null;
    this.deadlineS = Number.isFinite(def.deadlineS) ? def.deadlineS : null;
    this.failed = false;          // scheduled failure already happened
    this.brokenAt = this.state === FACILITY_STATE.BROKEN ? 0 : null;
    this.deadline = null;         // absolute mission time (s) or null
    this.resolved = false;
  }

  get broken() { return this.state === FACILITY_STATE.BROKEN || this.state === FACILITY_STATE.REPAIRING; }

  /** Updates the view and the icon. Event emission is the caller's job. */
  applyState(state, { fromRepair = false } = {}) {
    this.state = state;
    if (this.view && this.view.setState) this.view.setState(state);
    if (!this.interactive) { this.setIcon(null); return; }
    if (state === FACILITY_STATE.BROKEN) this.setIcon('wrench', STATE_TINT.broken);
    else if (state === FACILITY_STATE.REPAIRING) this.setIcon('hourglass', STATE_TINT.repairing);
    else if (fromRepair) this.flashCheck();
    else this.setIcon(null);
  }
}

export class UsagerEntity extends Entity {
  constructor(def, view) {
    super('usager', def, view);
    this.footprint = { kind: 'circle', r: 0.35 };
    this.height = 1.1;
    this.state = def.state || CITIZEN_STATE.DUE;
    this.amount = Number(def.amount) || 0;
    this.restoreBy = def.restoreBy === 'valve' ? 'valve' : 'action';
    this.quizSlot = def.quizSlot || null;
    this.overdueAtS = Number.isFinite(def.overdueAtS) ? def.overdueAtS : null;
  }

  applyState(state, { flash = false } = {}) {
    this.state = state;
    if (this.view && this.view.setState) this.view.setState(state);
    switch (state) {
      case CITIZEN_STATE.DUE: this.setIcon('coins', STATE_TINT.due); break;
      case CITIZEN_STATE.OVERDUE: this.setIcon('coins', STATE_TINT.overdue); break;
      case CITIZEN_STATE.CUT_OFF: this.setIcon('faucet_off', STATE_TINT.cut_off); break;
      case CITIZEN_STATE.RESTORE_PENDING:
        this.setIcon(this.restoreBy === 'valve' ? 'valve' : 'droplet', STATE_TINT.restore_pending); break;
      case CITIZEN_STATE.PAID: if (flash) this.flashCheck(); else this.setIcon(null); break;
      default: this.setIcon(null);
    }
  }
}

export class ValveEntity extends Entity {
  constructor(def, view) {
    super('valve', def, view);
    this.footprint = { kind: 'circle', r: 0.3 };
    this.height = 1.0;
    this.open = false;
    this.quizSlot = def.quizSlot || null;
    this.effects = Array.isArray(def.effects) ? def.effects : [];
    this.blockedBy = null;        // usager entity that must be paid before this valve can restore it
  }

  get name() { return this.def.label || 'Vanne'; }

  refreshIcon() {
    if (this.open) return;
    if (this.blockedBy) this.setIcon('lock', NEUTRAL_TINT);
    else this.setIcon('valve', ACCENT_TINT);
  }

  markOpen() {
    this.open = true;
    if (this.view && this.view.setOpen) this.view.setOpen();
    this.flashCheck();
  }
}

export class NpcEntity extends Entity {
  constructor(def, view) {
    super('npc', def, view);
    this.footprint = { kind: 'circle', r: 0.35 };
    this.height = 1.1;
    this.script = Array.isArray(def.script) ? def.script : [];
    this.consumed = new Set();
    this.autoTalk = !!def.autoTalk;
    this.autoTalkDone = false;
    this.role = def.role || 'cheffe';
    this.baseYaw = this.yaw;
  }

  /**
   * First available step of the script. `ctx` = {objectiveReached(id) => bool, itemCount(kind) => number}.
   * `{objective: id}` steps are available once that objective is the current one (or already passed, which only
   * matters for out-of-order play); `once` steps are skipped after they ran.
   */
  pickStep(ctx) {
    for (const st of this.script) {
      if (st.once && this.consumed.has(st.id)) continue;
      const w = st.when;
      if (w === 'always' || w === undefined || w === null) return st;
      if (w.objective !== undefined) { if (ctx.objectiveReached(w.objective)) return st; continue; }
      if (w.hasItem) { if (ctx.itemCount(w.hasItem.kind) >= (Number(w.hasItem.count) || 1)) return st; continue; }
    }
    return null;
  }

  /** True when the step is a special one (non-'always', or a once step not yet consumed). */
  static isSpecial(step) {
    return !!step && (step.when !== 'always' || !!step.once);
  }

  refreshIcon(ctx) {
    const st = this.pickStep(ctx);
    if (!NpcEntity.isSpecial(st)) { this.setIcon(null); return; }
    const receipts = this.role === 'caissiere' && st.effects && st.effects.some((e) => e.op === 'take' && e.kind === 'recu');
    this.setIcon(receipts ? 'receipt' : 'speech', ACCENT_TINT);
  }

  /** Turns the NPC view toward (x, z), or back to its authored yaw when x is null. */
  face(x, z) {
    if (!this.view || !this.view.object3d) return;
    this.view.object3d.rotation.y = x === null ? this.baseYaw * DEG : Math.atan2(x - this.pos[0], z - this.pos[2]);
  }
}

export class MoverEntity {
  constructor(def, view, collider) {
    this.type = 'mover';
    this.id = def.id;
    this.def = def;
    this.view = view;
    this.collider = collider;
    this.path = new MoverPath(def);
    this.size = def.size || [2, 0.4, 2];
    this.t = 0;
    this.prev = this.path.positionAt(0, [0, 0, 0]);
    this.cur = this.prev.slice();
    if (collider) collider.setCenter(this.cur[0], this.cur[1], this.cur[2]);
    this._place(1);
  }

  /** Fixed step: advance time and move the collider (every step, also during end pauses — P3 contract). */
  step(dt) {
    this.prev[0] = this.cur[0]; this.prev[1] = this.cur[1]; this.prev[2] = this.cur[2];
    this.t += dt;
    this.path.positionAt(this.t, this.cur);
    if (this.collider) this.collider.setCenter(this.cur[0], this.cur[1], this.cur[2]);
  }

  _place(alpha) {
    const o = this.view && this.view.object3d;
    if (!o) return;
    const a = clamp01(alpha);
    o.position.set(
      this.prev[0] + (this.cur[0] - this.prev[0]) * a,
      this.prev[1] + (this.cur[1] - this.prev[1]) * a,
      this.prev[2] + (this.cur[2] - this.prev[2]) * a,
    );
  }

  update(dt, alpha, time) {
    this._place(alpha);
    if (this.view && this.view.update) this.view.update(dt, time);
  }

  dispose() {
    if (this.view && this.view.dispose) this.view.dispose();
    this.view = null;
  }
}

/** Toggleable solid (blocks and help bridges, §5.2). */
export class BlockEntity {
  constructor(def, view, world, colliders) {
    this.type = 'block';
    this.id = def.id;
    this.def = def;
    this.view = view;
    this.world = world;
    this.colliders = colliders;
    this.animMs = Math.max(1, Number(def.animMs) || 1000);
    this.solid = !!def.solidAtStart;     // target state
    this.t = this.solid ? 1 : 0;         // view progress (1 = in place)
    this.anim = 0;                       // +1 showing, −1 hiding, 0 idle
    if (view && view.setVisible) view.setVisible(this.solid);
    if (view && view.setT) view.setT(this.t);
  }

  /** setSolid(true): animate in, then solid. setSolid(false): non-solid now, animate out, then hide. */
  setSolid(solid) {
    const s = !!solid;
    if (s === this.solid) return;
    this.solid = s;
    if (s) {
      if (this.view && this.view.setVisible) this.view.setVisible(true);
      this.anim = 1;
    } else {
      for (const c of this.colliders) this.world.setSolid(c, false);
      this.anim = -1;
    }
  }

  /** True while the collider state lags behind the target (animation running). */
  get animating() { return this.anim !== 0; }

  step(dt) {
    if (this.anim === 0) return;
    this.t = clamp01(this.t + this.anim * (dt * 1000) / this.animMs);
    if (this.view && this.view.setT) this.view.setT(easeInOut(this.t));
    if (this.anim > 0 && this.t >= 1) {
      this.anim = 0;
      for (const c of this.colliders) this.world.setSolid(c, true);
    } else if (this.anim < 0 && this.t <= 0) {
      this.anim = 0;
      if (this.view && this.view.setVisible) this.view.setVisible(false);
    }
  }

  update(dt, time) {
    if (this.view && this.view.update) this.view.update(dt, time);
  }

  dispose() {
    if (this.view && this.view.dispose) this.view.dispose();
    this.view = null;
  }
}

export class JumpPadEntity {
  constructor(def, view) {
    this.type = 'pad';
    this.id = def.id;
    this.def = def;
    this.view = view;
    this.pos = def.pos || [0, 0, 0];
    this.r = Number(def.r) || TUNING.pickup.padRadiusDefault;
    this.cooldown = 0;
    this.activeAfter = def.activeAfter || null;    // P4 extension: objective id that arms the pad
    this.icon = null;
  }

  dispose() {
    if (this.icon) { this.icon.remove(); this.icon = null; }
    if (this.view && this.view.dispose) this.view.dispose();
    this.view = null;
  }
}

export class CheckpointEntity {
  constructor(def, view) {
    this.type = 'checkpoint';
    this.id = def.id;
    this.def = def;
    this.view = view;
    this.pos = def.pos || [0, 0, 0];
    this.yaw = Number(def.yaw) || 0;
    this.reached = false;
  }

  dispose() {
    if (this.view && this.view.dispose) this.view.dispose();
    this.view = null;
  }
}

export class GoalEntity {
  constructor(def, view) {
    this.type = 'goal';
    this.id = def.id || 'goal';
    this.def = def;
    this.view = view;
    this.pos = def.pos || [0, 0, 0];
    this.active = false;
    this.reached = false;
    this.icon = null;
  }

  setActive(b) {
    const a = !!b;
    if (a === this.active) return;
    this.active = a;
    if (this.view && this.view.setActive) this.view.setActive(a);
    if (this.icon) this.icon.setVisible(a);
  }

  dispose() {
    if (this.icon) { this.icon.remove(); this.icon = null; }
    if (this.view && this.view.dispose) this.view.dispose();
    this.view = null;
  }
}

// ---------------------------------------------------------------------------------------------
// Construction (LevelBuilder step 7 + 8 + 9)
// ---------------------------------------------------------------------------------------------

function makeView(views, name, def, scene) {
  const f = views && views[name];
  if (typeof f !== 'function') return null;
  const v = f(def);
  if (v && v.object3d && scene) scene.add(v.object3d);
  return v;
}

/** Creates a block entity (level block or accepted help bridge) with its colliders and view. */
export function createBlockEntity(def, { world, views = null, scene = null }) {
  const solid = !!def.solidAtStart;
  const colliders = [];
  for (const s of def.shapes || []) {
    const c = addShapeCollider(world, s, { id: def.id, style: def.style || 'wood', walkable: true, solid, cameraIgnore: false, tag: 'block' });
    if (c) colliders.push(c);
  }
  const view = makeView(views, 'createBlockView', def, scene);
  return new BlockEntity(def, view, world, colliders);
}

/**
 * Builds every dynamic entity of a level: views (via `views.create*View`, optional), default colliders,
 * collectible field and state icons (via `fx.icons`, optional).
 * @returns {{ouvrages, usagers, valves, npcs, movers, blocks, pads, checkpoints, goal, field, byId:Map}}
 */
export function createLevelEntities(level, { world, views = null, scene = null, fx = null, onProgress = null }) {
  const out = { ouvrages: [], usagers: [], valves: [], npcs: [], movers: [], blocks: [], pads: [], checkpoints: [], goal: null, field: null, byId: new Map() };
  const icons = fx && fx.icons ? fx.icons : null;
  const total = 9;
  let step = 0;
  const progress = () => { step++; if (onProgress) onProgress(Math.min(1, step / total)); };
  const register = (e) => { if (e && e.id) out.byId.set(e.id, e); return e; };

  for (const def of level.ouvrages || []) {
    const e = register(new OuvrageEntity(def, makeView(views, 'createOuvrageView', def, scene)));
    for (const s of ouvrageColliderShapes(def)) {
      const small = s.type === 'cyl' && s.r < 1;
      const c = addShapeCollider(world, s, { id: def.id, style: s.style, walkable: true, solid: true, cameraIgnore: small, tag: 'ouvrage', userData: { entityId: def.id } });
      if (c) e.colliders.push(c);
    }
    out.ouvrages.push(e);
  }
  progress();
  for (const def of level.usagers || []) {
    const e = register(new UsagerEntity(def, makeView(views, 'createUsagerView', def, scene)));
    const c = world.addCylinder(e.pos[0], e.pos[2], 0.35, e.pos[1], e.pos[1] + 1.1, { id: def.id, walkable: false, solid: true, cameraIgnore: true, tag: 'usager', userData: { entityId: def.id } });
    if (c) e.colliders.push(c);
    out.usagers.push(e);
  }
  progress();
  for (const def of level.valves || []) {
    const e = register(new ValveEntity(def, makeView(views, 'createValveView', def, scene)));
    const c = world.addCylinder(e.pos[0], e.pos[2], 0.3, e.pos[1], e.pos[1] + 1.0, { id: def.id, walkable: false, solid: true, cameraIgnore: true, tag: 'valve', userData: { entityId: def.id } });
    if (c) e.colliders.push(c);
    out.valves.push(e);
  }
  progress();
  for (const def of level.npcs || []) {
    const e = register(new NpcEntity(def, makeView(views, 'createNpcView', def, scene)));
    const c = world.addCylinder(e.pos[0], e.pos[2], 0.35, e.pos[1], e.pos[1] + 1.1, { id: def.id, walkable: false, solid: true, cameraIgnore: true, tag: 'npc', userData: { entityId: def.id } });
    if (c) e.colliders.push(c);
    out.npcs.push(e);
  }
  progress();
  for (const def of level.movers || []) {
    const collider = world.addMover(def.size || [2, 0.4, 2], { id: def.id, style: def.style || 'wood', walkable: true, solid: true, tag: 'mover' });
    out.movers.push(register(new MoverEntity(def, makeView(views, 'createMoverView', def, scene), collider)));
  }
  for (const def of level.blocks || []) out.blocks.push(register(createBlockEntity(def, { world, views, scene })));
  progress();
  for (const def of level.jumpPads || []) out.pads.push(register(new JumpPadEntity(def, makeView(views, 'createJumpPadView', def, scene))));
  for (const def of level.checkpoints || []) out.checkpoints.push(register(new CheckpointEntity(def, makeView(views, 'createCheckpointView', def, scene))));
  if (level.goal) out.goal = register(new GoalEntity(level.goal, makeView(views, 'createGoalView', level.goal, scene)));
  progress();
  // Collectible field (step 8)
  if (views && typeof views.createCollectibleField === 'function') {
    out.field = views.createCollectibleField(level.gouttes || []);
    if (out.field && out.field.object3d && scene) scene.add(out.field.object3d);
  }
  progress();
  // Icons (step 9): one handle per business entity, set from the initial states.
  if (icons) {
    const add = (e, offsetY) => {
      const anchor = e.view && (e.view.anchor || e.view.object3d);
      if (!anchor) return;
      e.icon = icons.add(anchor, offsetY, 'question', 0xffffff);
      e.icon.setVisible(false);
    };
    for (const e of out.ouvrages) if (e.interactive) add(e, 0.7);
    for (const e of out.usagers) add(e, 0.45);
    for (const e of out.valves) add(e, 0.45);
    for (const e of out.npcs) add(e, 0.45);
    if (out.goal && out.goal.view && out.goal.view.object3d) {
      out.goal.icon = icons.add(out.goal.view.object3d, 3.4, 'flag', STATE_TINT.healthy);
      out.goal.icon.setVisible(false);
    }
    for (const p of out.pads) {
      if (p.activeAfter && p.view && p.view.object3d) p.icon = icons.add(p.view.object3d, 1.0, 'lock', NEUTRAL_TINT);
    }
  }
  for (const e of out.ouvrages) e.applyState(e.state);
  for (const e of out.usagers) e.applyState(e.state);
  for (const e of out.valves) e.refreshIcon();
  progress();
  return out;
}
