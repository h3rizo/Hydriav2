// gameplay/LevelRuntime.js — per-frame gameplay of one level run (spec §11.1, §11.6): movers, blocks, triggers,
// gouttes, checkpoints, jump pads, goal, help bridges, interactions, mission clock, icons, objective ring, guide trail.
// Three-free: views, fx and the scene are reached through the instances handed over by LevelBuilder.
import { EV } from 'a3d/core/events.js';
import { TUNING } from 'a3d/core/tuning.js';
import { CITIZEN_STATE, ACCENT_TINT } from 'a3d/gameplay/states.js';
import { inBox, createBlockEntity } from 'a3d/gameplay/entities.js';
import { Mission } from 'a3d/gameplay/Mission.js';
import { Interactions } from 'a3d/gameplay/Interactions.js';

const PK = TUNING.pickup;
const SC = TUNING.score;
const SAT = TUNING.satisfaction;
const GOUTTE_R2 = PK.goutteRadius * PK.goutteRadius;
const CENTER_Y = TUNING.capsule.centerY;
const GUIDE_STEP = 1.5;
const GUIDE_MAX = 20;
const GUIDE_REFRESH_S = 0.2;
const GUIDE_HIDE_NEAR = 2.5;
const PAD_REARM_S = 0.5;
const RESPAWN_GRACE_S = 0.3;
const HELP_BLOCK = { offsetHidden: [0, -1.5, 0], animMs: 1000 };

export class LevelRuntime {
  /**
   * Built by LevelBuilder. `entities` comes from createLevelEntities(); `views`/`scene` are used for help bridges
   * created at run time; `staticWorld` is disposed with the runtime.
   */
  constructor({ level, bus, engine = null, world, assists = {}, player = null, entities, views = null, scene = null, staticWorld = null }) {
    this.level = level;
    this.bus = bus;
    this.engine = engine;
    this.fx = engine && engine.fx ? engine.fx : null;
    this.world = world;
    this.assists = assists || {};
    this.player = player;
    this.entities = entities;
    this.views = views;
    this.scene = scene;
    this.staticWorld = staticWorld;

    this.paused = false;
    this.started = false;
    this.completed = false;
    this.fallActive = false;
    this._resumeDelay = 0;
    this._disposed = false;
    this.playT = 0;
    this._time = 0;
    this._idleS = 0;

    this.triggers = (level.triggers || []).map((t) => ({ def: t, inside: false }));
    this._triggerById = new Map(this.triggers.map((t) => [t.def.id, t]));
    this.gouttes = (level.gouttes || []).map((p) => p);
    this._collected = new Uint8Array(this.gouttes.length);
    this.helpBridges = (level.helpBridges || []).map((h) => ({ def: h, falls: [], offered: false, accepted: false, entity: null }));
    this._pendingOffers = [];
    this._helpBlocks = [];

    this.mission = new Mission({ bus, level, assists: this.assists, runtime: this });
    this.interactions = new Interactions({ bus, level, runtime: this });

    // Valves that restore an usager stay locked until that usager has paid (out-of-order safety, see notes).
    for (const v of entities.valves) {
      v.restoreTargets = v.effects.filter((ef) => ef.op === 'restore').map((ef) => entities.byId.get(ef.id)).filter(Boolean);
    }

    // Objective ring, guide trail and label anchors
    this._ring = null;
    this._ringTarget = null;
    this._targetId = null;
    this._target = { x: 0, y: 0, z: 0 };
    this._guideT = 0;
    this._guidePts = [];
    for (let i = 0; i <= Math.ceil(GUIDE_MAX / GUIDE_STEP) + 1; i++) this._guidePts.push([0, 0, 0]);
    this._guideList = [];
    this._guideOn = false;
    this._labels = [];
    for (const e of [...entities.usagers, ...entities.npcs, ...entities.ouvrages, ...entities.valves]) {
      this._labels.push({ id: e.id, text: e.name, x: e.pos[0], y: e.topY + 0.4, z: e.pos[2], _e: e });
    }

    this._offs = [
      bus.on(EV.LEVEL_START, (p) => { if (!p || p.levelIndex === undefined || p.levelIndex === level.index) this.start(); }),
      bus.on(EV.PLAYER_FALL, (p) => this._onFall(p)),
      bus.on(EV.PLAYER_RESPAWN, () => this._onRespawn()),
      bus.on(EV.HELP_ACCEPTED, (p) => this._onHelpAccepted(p)),
      bus.on(EV.HELP_DECLINED, (p) => { const hb = p && this.helpBridges.find((h) => h.def.id === p.bridgeId); if (hb) hb.offered = true; }),
    ];
  }

  // -------------------------------------------------------------------------------------------
  // Lifecycle
  // -------------------------------------------------------------------------------------------

  /** Level start: trigger states (no enter event when spawning inside), initial HUD state, first objective. */
  start() {
    if (this.started || this._disposed) return;
    this.started = true;
    const p = this.player && this.player.position;
    if (p) for (const t of this.triggers) t.inside = inBox(t.def.min, t.def.max, p.x, p.y, p.z);
    this.refreshDependents();
    this.mission.start();
  }

  setPaused(paused) {
    this.paused = !!paused;
  }

  dispose() {
    if (this._disposed) return;
    this._disposed = true;
    for (const off of this._offs) off();
    this._offs.length = 0;
    this.interactions.dispose();
    this.mission.dispose();
    if (this._ring) { this._ring.remove(); this._ring = null; }
    if (this.fx && this.fx.guide) this.fx.guide.setPath(null);
    const ents = this.entities;
    for (const list of [ents.ouvrages, ents.usagers, ents.valves, ents.npcs, ents.movers, ents.blocks, ents.pads, ents.checkpoints]) {
      for (const e of list) e.dispose();
    }
    for (const b of this._helpBlocks) b.dispose();
    if (ents.goal) ents.goal.dispose();
    if (ents.field && ents.field.dispose) ents.field.dispose();
    if (this.staticWorld) this.staticWorld.dispose();
    this.staticWorld = null;
  }

  // -------------------------------------------------------------------------------------------
  // Frame hooks (§15.2 order)
  // -------------------------------------------------------------------------------------------

  /** Movers (setCenter every step, also during end pauses) and block animations. */
  preFixedUpdate(dt) {
    if (this._disposed) return;
    for (const m of this.entities.movers) m.step(dt);
    for (const b of this.entities.blocks) b.step(dt);
    for (const b of this._helpBlocks) b.step(dt);
  }

  /** Triggers, gouttes, checkpoints, pads, goal, interactions + act, mission clock and hints. */
  postFixedUpdate(dt, player, input) {
    if (this._disposed) return;
    if (player) this.player = player;
    player = this.player;
    if (!player) return;
    if (!this.started) this.start();
    if (this.paused) return;
    this.playT += dt;
    if (this._resumeDelay > 0) this._resumeDelay -= dt;
    const live = !this.completed && !this.fallActive;
    if (live) {
      const p = player.position;
      this._updateTriggers(p);
      this._updateGouttes(p);
      this._updateCheckpoints(p, player);
      this._updatePads(p, player, dt);
      this._updateGoal(p);
    }
    this.interactions.fixedUpdate(dt, player, input, live);
    const moving = input ? Math.hypot(input.moveX || 0, input.moveY || 0) > TUNING.move.stickDeadzone : false;
    if (moving || this.interactions.busy) this._idleS = 0; else this._idleS += dt;
    const fallPause = !!this.assists.pauseTimersOnFall && (this.fallActive || this._resumeDelay > 0);
    const clockRunning = this.started && !this.completed && !this.interactions.modal && !fallPause;
    this.mission.fixedUpdate(dt, clockRunning, { idleS: this._idleS, canShowHints: !this.interactions.modal && !this.completed });
  }

  /** Interpolated mover views, entity views, icons, guide trail. */
  update(dt, alpha, player /* , cameraYaw */) {
    if (this._disposed) return;
    if (player) this.player = player;
    const fdt = this.paused ? 0 : dt;
    this._time = this.engine && Number.isFinite(this.engine.time) ? this.engine.time : this._time + fdt;
    const time = this._time;
    const ents = this.entities;
    for (const m of ents.movers) m.update(fdt, alpha, time);
    for (const b of ents.blocks) b.update(fdt, time);
    for (const b of this._helpBlocks) b.update(fdt, time);
    for (const list of [ents.ouvrages, ents.usagers, ents.valves]) {
      for (const e of list) {
        e.tick(fdt);
        if (e.view && e.view.update) e.view.update(fdt, time);
      }
    }
    for (const e of ents.npcs) {
      e.tick(fdt);
      if (e.view && e.view.update) e.view.update(dt, time);    // NPCs keep animating behind their dialogue
    }
    for (const list of [ents.pads, ents.checkpoints]) for (const e of list) if (e.view && e.view.update) e.view.update(fdt, time);
    if (ents.goal && ents.goal.view && ents.goal.view.update) ents.goal.view.update(fdt, time);
    if (ents.field && ents.field.update) ents.field.update(fdt, time);
    this._updateGuide(fdt);
  }

  // -------------------------------------------------------------------------------------------
  // Queries for GameSession / UI
  // -------------------------------------------------------------------------------------------

  getInteraction() { return this.interactions.current; }

  /** Base position of the current objective target, or null (reused object). */
  getObjectiveTarget() {
    if (this.completed) return null;
    const id = this.mission.resolveTargetId();
    if (!id) return null;
    return this._positionOf(id, this._target) ? this._target : null;
  }

  /** Name labels: [{id, text, x, y, z}] with y = top of head / prop + 0.4 (positions refreshed on each call). */
  getLabelAnchors() {
    for (const l of this._labels) {
      const e = l._e;
      l.x = e.pos[0]; l.y = e.topY + 0.4; l.z = e.pos[2];
    }
    return this._labels;
  }

  /** @returns {import('a3d/core/events.js').RunSummary} */
  getRunSummary() {
    return this.mission.summary || this.mission.getRunSummary();
  }

  // -------------------------------------------------------------------------------------------
  // Helpers used by Mission and Interactions
  // -------------------------------------------------------------------------------------------

  feed(text, tone = 'info') {
    this.bus.emit(EV.FEED, { text, tone });
  }

  particles(preset, pos, opts) {
    if (this.fx && this.fx.particles) this.fx.particles.emit(preset, pos, opts);
  }

  isInsideTrigger(id) {
    const t = this._triggerById.get(id);
    return !!(t && t.inside);
  }

  setOuvrageState(e, state, opts) {
    if (e.state === state && !(opts && opts.fromRepair)) return;
    e.applyState(state, opts);
    this.bus.emit(EV.OUVRAGE_STATE, { id: e.id, name: e.name, state });
  }

  setUsagerState(e, state, opts) {
    if (e.state === state) return;
    e.applyState(state, opts);
    this.bus.emit(EV.USAGER_STATE, { id: e.id, name: e.name, state });
    this.refreshDependents();
  }

  /** restore_pending → paid with the restore rewards (action or valve effect). */
  restoreUsager(e) {
    if (!e || e.type !== 'usager' || e.state !== CITIZEN_STATE.RESTORE_PENDING) return false;
    this.mission.addScore(SC.restore, 'restore', [e.pos[0], e.topY, e.pos[2]]);
    this.mission.addSatisfaction(SAT.restore);
    this.setUsagerState(e, CITIZEN_STATE.PAID, { flash: true });
    this.particles('jet', [e.pos[0], e.pos[1] + 0.6, e.pos[2]], { count: 20 });
    this.bus.emit(EV.USAGER_RESTORED, { id: e.id, name: e.name });
    return true;
  }

  give(kind, count, from) {
    const n = Math.max(1, Math.round(Number(count) || 1));
    const total = this.mission.addItem(kind, n);
    if (kind === 'caisse_materiel' && this.player && this.player.character && this.player.character.setCarry) this.player.character.setCarry('caisse');
    this.bus.emit(EV.ITEM_RECEIVED, { kind, count: n, total, from: from || null });
  }

  take(kind, count, to) {
    const n = this.mission.removeItem(kind, count);
    if (kind === 'caisse_materiel' && this.mission.itemCount(kind) === 0 && this.player && this.player.character && this.player.character.setCarry) {
      this.player.character.setCarry(null);
    }
    this.bus.emit(EV.ITEM_DELIVERED, { kind, count: n, to: to || null });
  }

  /** Effect ops (§11.4 step 7). */
  applyEffects(effects, sourceId) {
    if (!Array.isArray(effects)) return;
    const byId = this.entities.byId;
    for (const ef of effects) {
      switch (ef && ef.op) {
        case 'give': this.give(ef.kind, ef.count, sourceId); break;
        case 'take': this.take(ef.kind, ef.count, sourceId); break;
        case 'setSolid': {
          const b = byId.get(ef.id);
          if (b && b.type === 'block') b.setSolid(!!ef.solid);
          break;
        }
        case 'setLevel': {
          const o = byId.get(ef.id);
          if (o && o.view && o.view.setLevel) o.view.setLevel(Number(ef.value) || 0);
          if (o) o.level = Number(ef.value) || 0;
          break;
        }
        case 'restore': this.restoreUsager(byId.get(ef.id)); break;
        case 'feed': this.feed(ef.text, ef.tone || 'info'); break;
        default: break;
      }
    }
    this.refreshDependents();
  }

  /** Recomputes derived states after a business change: valve locks and NPC icons. */
  refreshDependents() {
    for (const v of this.entities.valves) {
      let blocker = null;
      for (const u of v.restoreTargets || []) {
        if (u.state === CITIZEN_STATE.DUE || u.state === CITIZEN_STATE.OVERDUE || u.state === CITIZEN_STATE.CUT_OFF) { blocker = u; break; }
      }
      v.blockedBy = blocker;
      v.refreshIcon();
    }
    const ctx = this.interactions.npcContext;
    for (const n of this.entities.npcs) n.refreshIcon(ctx);
  }

  /** Mission callback: the current objective target changed → move the ground ring. */
  onObjectiveTarget(targetId) {
    this._targetId = targetId;
    this.refreshDependents();
    const icons = this.fx && this.fx.icons;
    if (!icons) return;
    const e = targetId ? this.entities.byId.get(targetId) : null;
    const anchor = e && e.view && e.view.object3d;
    if (this._ring && this._ringTarget === anchor) return;
    if (this._ring) { this._ring.remove(); this._ring = null; }
    this._ringTarget = anchor || null;
    if (!anchor) return;
    let r = 1.0;
    if (e.type === 'goal') r = PK.goalRadius;
    else if (e.type === 'checkpoint') r = PK.checkpointRadius;
    else if (e.footprint) r = (e.footprint.kind === 'rect' ? Math.max(e.footprint.hx, e.footprint.hz) : e.footprint.r) + 0.55;
    this._ring = icons.addRing(anchor, r, ACCENT_TINT);
  }

  /** Mission callback, just before LEVEL_COMPLETE. */
  onLevelComplete() {
    this.completed = true;
    const p = this.player;
    if (p && p.setPoseOverride) p.setPoseOverride('cheer');
    if (p && p.position) this.particles('confetti', [p.position.x, p.position.y + 1.4, p.position.z], { count: 40 });
    const g = this.entities.goal;
    if (g && g.view && g.view.celebrate) g.view.celebrate();
    if (this._ring) { this._ring.remove(); this._ring = null; this._ringTarget = null; }
    if (this.fx && this.fx.guide) this.fx.guide.setPath(null);
    this._guideOn = false;
    this.interactions.fixedUpdate(0, p, null, false);   // emits INTERACTION_CHANGED {hint:null}
  }

  // -------------------------------------------------------------------------------------------
  // Internals
  // -------------------------------------------------------------------------------------------

  _positionOf(id, out) {
    const e = this.entities.byId.get(id);
    if (e && e.pos) { out.x = e.pos[0]; out.y = e.pos[1]; out.z = e.pos[2]; return true; }
    const t = this._triggerById.get(id);
    if (t) {
      out.x = (t.def.min[0] + t.def.max[0]) / 2; out.y = Math.max(t.def.min[1], 0); out.z = (t.def.min[2] + t.def.max[2]) / 2;
      return true;
    }
    return false;
  }

  _updateTriggers(p) {
    for (const t of this.triggers) {
      const inside = inBox(t.def.min, t.def.max, p.x, p.y, p.z);
      if (inside === t.inside) continue;
      t.inside = inside;
      this.bus.emit(inside ? EV.TRIGGER_ENTER : EV.TRIGGER_EXIT, { id: t.def.id });
    }
  }

  _updateGouttes(p) {
    const cy = p.y + CENTER_Y;
    const g = this.gouttes;
    const total = g.length;
    for (let i = 0; i < total; i++) {
      if (this._collected[i]) continue;
      const q = g[i];
      const dz = q[2] - p.z;
      if (dz > 1 || dz < -1) continue;
      const dx = q[0] - p.x, dy = q[1] - cy;
      if (dx * dx + dy * dy + dz * dz > GOUTTE_R2) continue;
      this._collected[i] = 1;
      this.mission.onGoutte();
      const field = this.entities.field;
      if (field && field.hide) field.hide(i);      // the field view emits the sparkle burst
      this.mission.addScore(SC.goutte, 'goutte', q);
      this.bus.emit(EV.GOUTTE_COLLECTED, { index: i, count: this.mission.gouttes, total, x: q[0], y: q[1], z: q[2] });
    }
  }

  _updateCheckpoints(p, player) {
    const rr = PK.checkpointRadius * PK.checkpointRadius;
    for (const c of this.entities.checkpoints) {
      if (c.reached) continue;
      const dx = p.x - c.pos[0], dz = p.z - c.pos[2];
      if (dx * dx + dz * dz > rr || Math.abs(p.y - c.pos[1]) > TUNING.interact.maxDy) continue;
      c.reached = true;
      if (player.setCheckpoint) player.setCheckpoint(c.pos, c.yaw);
      if (c.view && c.view.activate) c.view.activate();
      this.bus.emit(EV.CHECKPOINT_REACHED, { id: c.id, x: c.pos[0], y: c.pos[1], z: c.pos[2] });
      this.mission.pushSegment(c.id);
    }
  }

  _updatePads(p, player, dt) {
    for (const pad of this.entities.pads) {
      const armed = !pad.activeAfter || this.mission.isObjectiveDone(pad.activeAfter);
      if (pad.icon && armed) { pad.icon.remove(); pad.icon = null; }
      if (pad.cooldown > 0) { pad.cooldown -= dt; continue; }
      if (!armed || !player.grounded || this.interactions.busy) continue;
      const dx = p.x - pad.pos[0], dz = p.z - pad.pos[2];
      if (dx * dx + dz * dz > pad.r * pad.r || Math.abs(p.y - pad.pos[1]) >= 0.3) continue;
      pad.cooldown = PAD_REARM_S;
      if (pad.view && pad.view.fire) pad.view.fire();
      player.launch(pad.def.target, pad.def.apexAbove, pad.def.lockMs);
    }
  }

  _updateGoal(p) {
    const g = this.entities.goal;
    if (!g) return;
    g.setActive(this.mission.allButLastDone());
    if (!g.active || g.reached) return;
    const dx = p.x - g.pos[0], dz = p.z - g.pos[2];
    if (dx * dx + dz * dz > PK.goalRadius * PK.goalRadius || Math.abs(p.y - g.pos[1]) > TUNING.interact.maxDy) return;
    g.reached = true;
    this.bus.emit(EV.GOAL_REACHED, { id: g.id });
  }

  _onFall(p) {
    this.fallActive = true;
    if (!p) return;
    const ls = Array.isArray(p.lastSafe) ? p.lastSafe : null;
    for (const hb of this.helpBridges) {
      if (hb.offered || hb.accepted) continue;
      const z = hb.def.zone;
      const hit = (ls && inBox(z.min, z.max, ls[0], ls[1], ls[2])) || inBox(z.min, z.max, p.x, p.y, p.z);
      if (!hit) continue;
      hb.falls.push(this.playT);
      const windowS = TUNING.help.windowS;
      while (hb.falls.length && this.playT - hb.falls[0] > windowS) hb.falls.shift();
      if (hb.falls.length >= TUNING.help.falls && this.assists.offerHelpBridge) {
        hb.offered = true;
        this._pendingOffers.push(hb.def.id);
      }
    }
  }

  _onRespawn() {
    this.fallActive = false;
    this._resumeDelay = RESPAWN_GRACE_S;
    // HELP_OFFER is emitted once the player is back on the ground (after the respawn fade), one at a time.
    if (this._pendingOffers.length && !this.completed) this.bus.emit(EV.HELP_OFFER, { bridgeId: this._pendingOffers.shift() });
  }

  _onHelpAccepted(p) {
    const hb = p && this.helpBridges.find((h) => h.def.id === p.bridgeId);
    if (!hb || hb.accepted || this._disposed) return;
    hb.accepted = true;
    hb.offered = true;
    const def = { id: hb.def.id, shapes: hb.def.block.shapes, style: hb.def.block.style || 'pipe', solidAtStart: false,
      offsetHidden: HELP_BLOCK.offsetHidden, animMs: HELP_BLOCK.animMs };
    const block = createBlockEntity(def, { world: this.world, views: this.views, scene: this.scene });
    block.setSolid(true);
    hb.entity = block;
    this._helpBlocks.push(block);
    this.mission.onHelpBridge(hb.def.id);
  }

  _updateGuide(dt) {
    const guide = this.fx && this.fx.guide;
    if (!guide) return;
    if (!this.assists.guidePath || !this.started || this.completed || !this.player) {
      if (this._guideOn) { guide.setPath(null); this._guideOn = false; }
      return;
    }
    this._guideT -= dt;
    if (this._guideT > 0) return;
    this._guideT = GUIDE_REFRESH_S;
    const target = this.getObjectiveTarget();
    const p = this.player.renderPosition || this.player.position;
    if (!target || !p) {
      if (this._guideOn) { guide.setPath(null); this._guideOn = false; }
      return;
    }
    const dx = target.x - p.x, dz = target.z - p.z;
    const dist = Math.hypot(dx, dz);
    if (dist < GUIDE_HIDE_NEAR || this.interactions.busy) {
      if (this._guideOn) { guide.setPath(null); this._guideOn = false; }
      return;
    }
    const len = Math.min(GUIDE_MAX, dist);
    const ux = dx / dist, uz = dz / dist;
    const y = (Number.isFinite(this.player.groundRef) ? this.player.groundRef : p.y) + 0.3;
    const list = this._guideList;
    list.length = 0;
    const n = Math.max(1, Math.ceil(len / GUIDE_STEP));
    for (let i = 0; i <= n; i++) {
      const s = Math.min(len, i * GUIDE_STEP);
      const pt = this._guidePts[i];
      pt[0] = p.x + ux * s; pt[1] = y; pt[2] = p.z + uz * s;
      list.push(pt);
    }
    guide.setPath(list);
    this._guideOn = true;
  }
}
