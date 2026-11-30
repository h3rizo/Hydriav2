// gameplay/Interactions.js — nearby-interaction selection, act flow, action progress, quiz gating and NPC scripts
// (spec §11.3, §11.4). Three-free. Never soft-locks: a quiz always continues after QUIZ_DONE (right, wrong or
// skipped), a cancelled action can be restarted, and every wait is released on dispose.
import { EV } from 'a3d/core/events.js';
import { TUNING } from 'a3d/core/tuning.js';
import { FACILITY_STATE, CITIZEN_STATE } from 'a3d/gameplay/states.js';
import { NpcEntity } from 'a3d/gameplay/entities.js';

const I = TUNING.interact;
const SC = TUNING.score;
const SAT = TUNING.satisfaction;
const PROGRESS_STEP_S = 1 / 30;
const ACT_BUFFER_S = 0.25;
const RAD2DEG = 180 / Math.PI;

const ITEM_LABEL = { caisse_materiel: 'la caisse de matériel', recu: 'les reçus' };
const ITEM_WHERE = { caisse_materiel: 'magasin' };
const COLLECT_ORDER = { cut_off: 0, overdue: 1, due: 2 };

const fmtAr = (n) => `${Number(n || 0).toLocaleString('fr-FR')} Ar`;
const capitalize = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : s);

export class Interactions {
  /** @param {{bus, level, runtime}} opts  runtime = the owning LevelRuntime (entities, mission, effects). */
  constructor({ bus, level, runtime }) {
    this.bus = bus;
    this.level = level;
    this.rt = runtime;
    this.current = null;          // InteractionHint | null (last emitted)
    this._curEntity = null;
    this.busy = false;            // an act flow is running (talk, quiz, auto-walk, action)
    this.modal = null;            // 'quiz' | 'dialogue' | null — the mission clock pauses
    this.action = null;           // running timed action
    this._actBufferT = 0;
    this._waiters = new Set();
    this._disposed = false;
    this._player = null;
    this._spot = [0, 0, 0];
    this._quizIntro = new Map((level.quizSlots || []).map((q) => [q.slot, q.intro || '']));
    this._npcCtx = {
      objectiveReached: (id) => this.rt.mission.objectiveReached(id),
      itemCount: (kind) => this.rt.mission.itemCount(kind),
    };
  }

  get npcContext() { return this._npcCtx; }

  /** True while the player is locked in a timed action. */
  get acting() { return !!this.action; }

  dispose() {
    this._disposed = true;
    if (this.action) { const a = this.action; this.action = null; a.resolve(false); }
    for (const w of [...this._waiters]) w.resolve(null);
    this._waiters.clear();
  }

  // -------------------------------------------------------------------------------------------
  // Fixed step
  // -------------------------------------------------------------------------------------------

  /**
   * @param {number} dt
   * @param {object} player
   * @param {object|null} input  InputState
   * @param {boolean} enabled  false when paused, completed or during a fall
   */
  fixedUpdate(dt, player, input, enabled) {
    this._player = player;
    if (this.action) this._stepAction(dt, input);
    if (!enabled || this.busy) {
      this._actBufferT = 0;
      this._setHint(null, null);
      return;
    }
    const best = this._select(player);
    this._setHint(best ? best.hint : null, best ? best.entity : null);
    // AutoTalk NPCs start their special step the first time the player comes in range.
    for (const n of this.rt.entities.npcs) {
      if (!n.autoTalk || n.autoTalkDone || !player.grounded) continue;
      if (!n.inRange(player.position.x, player.position.y, player.position.z)) continue;
      n.autoTalkDone = true;
      const st = n.pickStep(this._npcCtx);
      if (NpcEntity.isSpecial(st)) { this._start(n, 'talk'); return; }
    }
    if (input && input.actPressed) this._actBufferT = ACT_BUFFER_S;
    if (this._actBufferT > 0) {
      this._actBufferT -= dt;
      if (player.grounded && this.current) {
        this._actBufferT = 0;
        this.act();
      }
    }
  }

  /** Starts the act flow for the current interaction (also callable by the UI). */
  act() {
    if (this.busy || this._disposed || !this._curEntity || !this.current) return false;
    this._start(this._curEntity, this.current.kind);
    return true;
  }

  // -------------------------------------------------------------------------------------------
  // Selection (§11.3)
  // -------------------------------------------------------------------------------------------

  /** Interaction kind + class for an entity, or null. `cls` follows the priority table of §11.3. */
  classify(e) {
    const m = this.rt.mission;
    switch (e.type) {
      case 'ouvrage':
        if (!e.interactive || e.state !== FACILITY_STATE.BROKEN) return null;
        if (e.requiresItem && m.itemCount(e.requiresItem) < 1) return { kind: 'blocked', cls: 7, sub: 0 };
        return { kind: 'repair', cls: 1, sub: 0 };
      case 'usager':
        if (e.state === CITIZEN_STATE.RESTORE_PENDING) return e.restoreBy === 'action' ? { kind: 'restore', cls: 2, sub: 0 } : null;
        if (COLLECT_ORDER[e.state] !== undefined) return { kind: 'collect', cls: 3, sub: COLLECT_ORDER[e.state] };
        return null;
      case 'valve':
        if (e.open) return null;
        if (e.blockedBy) return { kind: 'blocked', cls: 7, sub: 1 };
        return { kind: 'valve', cls: 4, sub: 0 };
      case 'npc': {
        const st = e.pickStep(this._npcCtx);
        if (!st) return null;
        return NpcEntity.isSpecial(st) ? { kind: 'talk', cls: 5, sub: 0, step: st } : { kind: 'talk', cls: 6, sub: 0, step: st };
      }
      default: return null;
    }
  }

  _select(player) {
    const px = player.position.x, py = player.position.y, pz = player.position.z;
    const ents = this.rt.entities;
    let best = null;
    const consider = (e) => {
      if (!e.inRange(px, py, pz)) return;
      const c = this.classify(e);
      if (!c) return;
      const d = e.distanceTo(px, pz);
      if (!best || c.cls < best.c.cls || (c.cls === best.c.cls && (c.sub < best.c.sub || (c.sub === best.c.sub && d < best.d)))) {
        best = { entity: e, c, d };
      }
    };
    for (const e of ents.ouvrages) consider(e);
    for (const e of ents.usagers) consider(e);
    for (const e of ents.valves) consider(e);
    for (const e of ents.npcs) consider(e);
    if (!best) return null;
    return { entity: best.entity, hint: this._hintFor(best.entity, best.c) };
  }

  _hintFor(e, c) {
    const anchor = { x: e.pos[0], y: e.topY + 0.6, z: e.pos[2] };
    switch (c.kind) {
      case 'repair': return { targetId: e.id, kind: 'repair', label: 'Réparer', icon: 'wrench', anchor, enabled: true };
      case 'restore': return { targetId: e.id, kind: 'restore', label: "Remettre l'eau", icon: 'droplet', anchor, enabled: true };
      case 'collect': return { targetId: e.id, kind: 'collect', label: `Encaisser ${fmtAr(e.amount)}`, icon: 'coins', anchor, enabled: true };
      case 'valve': return { targetId: e.id, kind: 'valve', label: e.def.label || 'Ouvrir la vanne', icon: 'valve', anchor, enabled: true };
      case 'talk': {
        const receipts = e.role === 'caissiere' && c.step && c.step.effects && c.step.effects.some((ef) => ef.op === 'take' && ef.kind === 'recu');
        return { targetId: e.id, kind: 'talk', label: receipts ? 'Remettre les reçus' : 'Parler', icon: 'speech', anchor, enabled: true };
      }
      case 'blocked': {
        const label = this._blockedLabel(e);
        return { targetId: e.id, kind: 'blocked', label, icon: 'lock', anchor, enabled: false, reason: label };
      }
      default: return null;
    }
  }

  _blockedLabel(e) {
    if (e.type === 'valve' && e.blockedBy) return `Encaissez d'abord ${e.blockedBy.name}`;
    const item = e.requiresItem || '';
    return `Il faut ${ITEM_LABEL[item] || item}`;
  }

  _blockedFeed(e) {
    if (e.type === 'valve' && e.blockedBy) return `Encaissez d'abord ${e.blockedBy.name} avant de remettre l'eau.`;
    const item = e.requiresItem || '';
    const where = ITEM_WHERE[item] ? ` (${ITEM_WHERE[item]})` : '';
    return `Il vous faut ${ITEM_LABEL[item] || item}${where}.`;
  }

  /** Emits INTERACTION_CHANGED only when targetId, kind or enabled changes (§11.3). */
  _setHint(hint, entity) {
    const cur = this.current;
    this._curEntity = hint ? entity : null;
    const same = (!cur && !hint) || (cur && hint && cur.targetId === hint.targetId && cur.kind === hint.kind && cur.enabled === hint.enabled);
    if (same) {
      if (cur && hint && cur.label !== hint.label) this.current = hint;
      return;
    }
    this.current = hint;
    this.bus.emit(EV.INTERACTION_CHANGED, { hint });
  }

  // -------------------------------------------------------------------------------------------
  // Act flow (§11.4)
  // -------------------------------------------------------------------------------------------

  _start(entity, kind) {
    if (this.busy) return;
    this.busy = true;
    this._setHint(null, null);
    this._run(entity, kind).catch((e) => {
      console.error('[a3d] interaction', e);
    }).finally(() => {
      this.busy = false;
      this.modal = null;
    });
  }

  async _run(entity, kind) {
    const rt = this.rt;
    const player = this._player;
    if (kind === 'blocked') {
      rt.feed(this._blockedFeed(entity), 'warn');
      return;
    }
    if (kind === 'talk') {
      await this._talk(entity, player);
      return;
    }
    // Quiz gate (before the gesture, never blocking)
    const slot = entity.quizSlot;
    if (slot && !rt.mission.quizAsked(slot)) {
      await this._quiz(slot);
      if (this._disposed || rt.completed) return;
    }
    if (!this._stillValid(entity, kind)) return;
    const spot = entity.workSpot(this._spot);
    await player.autoWalkTo([spot[0], spot[1], spot[2]], entity.yaw + 180);
    if (this._disposed || rt.completed || rt.fallActive) return;
    if (!this._stillValid(entity, kind)) return;

    const durationMs = this._durationFor(entity, kind);
    const label = this._actionLabel(entity, kind);
    player.setActionLock(true);
    if (kind === 'repair') rt.setOuvrageState(entity, FACILITY_STATE.REPAIRING);
    if (entity.view && entity.view.setProgress) entity.view.setProgress(0);
    const done = await new Promise((resolve) => {
      this.action = { entity, kind, durationMs, t: 0, hold: 0, sinceEmit: 0, resolve };
      this.bus.emit(EV.ACTION_START, { id: entity.id, kind, durationMs, label });
    });
    this.action = null;
    player.setActionLock(false);
    if (entity.view && entity.view.setProgress) entity.view.setProgress(null);
    if (!done || this._disposed) return;
    this.bus.emit(EV.ACTION_DONE, { id: entity.id, kind });
    this._complete(entity, kind);
  }

  _stillValid(entity, kind) {
    const c = this.classify(entity);
    return !!c && c.kind === kind;
  }

  _durationFor(entity, kind) {
    if (kind === 'repair' && Number.isFinite(entity.def.repairMs)) return entity.def.repairMs;
    return TUNING.actionMs[kind] || 1500;
  }

  _actionLabel(entity, kind) {
    switch (kind) {
      case 'repair': return `Réparation : ${entity.name}`;
      case 'collect': return `Encaissement : ${fmtAr(entity.amount)}`;
      case 'restore': return `Remise en eau : ${entity.name}`;
      case 'valve': return entity.def.label || 'Ouverture de la vanne';
      default: return capitalize(kind);
    }
  }

  _stepAction(dt, input) {
    const a = this.action;
    a.t += (dt * 1000) / a.durationMs;
    a.sinceEmit += dt;
    const stick = input ? Math.hypot(input.moveX || 0, input.moveY || 0) : 0;
    if (stick > I.cancelStick) {
      a.hold += dt;
      if (a.hold >= I.cancelHoldS) { this._cancel(true); return; }
    } else a.hold = 0;
    const t = Math.min(1, a.t);
    if (a.sinceEmit >= PROGRESS_STEP_S || t >= 1) {
      a.sinceEmit = 0;
      this.bus.emit(EV.ACTION_PROGRESS, { id: a.entity.id, t });
      if (a.entity.view && a.entity.view.setProgress) a.entity.view.setProgress(t);
    }
    if (t >= 1) {
      this.action = null;
      a.resolve(true);
    }
  }

  /** Cancels the running action (stick hold, or a missed deadline on that ouvrage). */
  _cancel(revert) {
    const a = this.action;
    if (!a) return;
    this.action = null;
    this.bus.emit(EV.ACTION_CANCEL, { id: a.entity.id });
    if (revert && a.kind === 'repair' && a.entity.state === FACILITY_STATE.REPAIRING) {
      this.rt.setOuvrageState(a.entity, FACILITY_STATE.BROKEN);
    }
    a.resolve(false);
  }

  /** Called by the mission when an ouvrage's deadline passes while the player repairs it. */
  cancelFor(entityId) {
    if (this.action && this.action.entity.id === entityId) this._cancel(false);
  }

  _complete(e, kind) {
    const rt = this.rt;
    const m = rt.mission;
    const top = [e.pos[0], e.topY, e.pos[2]];
    switch (kind) {
      case 'repair': {
        e.resolved = true;
        const onTime = e.deadline === null || m.elapsedS <= e.deadline;
        m.addScore(SC.repair, 'repair', top);
        m.addSatisfaction(SAT.repair);
        rt.setOuvrageState(e, FACILITY_STATE.HEALTHY, { fromRepair: true });
        rt.particles('confetti', top, { count: 24 });
        rt.particles('jet', [e.pos[0], e.pos[1] + 0.8, e.pos[2]], { count: 18 });
        rt.feed(`${e.name} réparé.`, 'success');
        this.bus.emit(EV.OUVRAGE_REPAIRED, { id: e.id, name: e.name, onTime });
        this.bus.emit(EV.OUVRAGE_RESOLVED, { id: e.id, name: e.name, how: 'repaired' });
        break;
      }
      case 'collect': {
        const before = e.state;
        let next = CITIZEN_STATE.PAID;
        if (before === CITIZEN_STATE.DUE) { m.addScore(SC.payDue, 'payDue', top); m.addSatisfaction(SAT.payDue); }
        else if (before === CITIZEN_STATE.OVERDUE) { m.addScore(SC.payOverdue, 'payOverdue', top); m.addSatisfaction(SAT.payOverdue); }
        else next = CITIZEN_STATE.RESTORE_PENDING;
        rt.setUsagerState(e, next, { flash: next === CITIZEN_STATE.PAID });
        if (next === CITIZEN_STATE.RESTORE_PENDING) rt.feed(`Paiement reçu chez ${e.name}, remise en eau requise.`, 'info');
        rt.particles('coins', [e.pos[0], e.pos[1] + 1.2, e.pos[2]], { count: 12 });
        this.bus.emit(EV.USAGER_PAID, { id: e.id, name: e.name, stateBefore: before, amount: e.amount, onTime: before === CITIZEN_STATE.DUE });
        if (this.level.hud && this.level.hud.receipts) rt.give('recu', 1, e.id);
        break;
      }
      case 'restore':
        rt.restoreUsager(e);
        break;
      case 'valve':
        e.markOpen();
        rt.applyEffects(e.effects, e.id);
        this.bus.emit(EV.VALVE_OPENED, { id: e.id });
        break;
      default: break;
    }
    rt.refreshDependents();
  }

  // -------------------------------------------------------------------------------------------
  // Quiz gate and NPC dialogue
  // -------------------------------------------------------------------------------------------

  _waitFor(type, pred) {
    return new Promise((resolve) => {
      const w = { resolve: null, off: null };
      w.resolve = (v) => {
        if (w.off) w.off();
        this._waiters.delete(w);
        resolve(v);
      };
      w.off = this.bus.on(type, (p) => { if (pred(p)) w.resolve(p); });
      this._waiters.add(w);
    });
  }

  /** Emits QUIZ_REQUEST and waits for QUIZ_DONE of the same slot (the mission records the result). */
  async _quiz(slot) {
    this.modal = 'quiz';
    const wait = this._waitFor(EV.QUIZ_DONE, (p) => p && p.slot === slot);
    this.bus.emit(EV.QUIZ_REQUEST, { slot, title: this._quizIntro.get(slot) || '' });
    await wait;
    this.modal = null;
  }

  async _talk(npc, player) {
    const rt = this.rt;
    const step = npc.pickStep(this._npcCtx);
    if (!step) return;
    // Face each other (an auto-walk to the current position only turns the player).
    const p = player.position;
    const yawDeg = Math.atan2(npc.pos[0] - p.x, npc.pos[2] - p.z) * RAD2DEG;
    player.autoWalkTo([p.x, p.y, p.z], yawDeg);
    npc.face(p.x, p.z);
    if (npc.view && npc.view.setTalking) npc.view.setTalking(true);
    this.modal = 'dialogue';
    const wait = this._waitFor(EV.DIALOGUE_CLOSED, (d) => d && d.npcId === npc.id && (d.stepId === undefined || d.stepId === null || d.stepId === step.id));
    this.bus.emit(EV.NPC_TALK, { npcId: npc.id, name: npc.name, role: npc.role, stepId: step.id, lines: (step.lines || []).slice() });
    await wait;
    this.modal = null;
    if (npc.view && npc.view.setTalking) npc.view.setTalking(false);
    npc.face(null);
    if (this._disposed || rt.completed) return;
    if (step.quizSlot && !rt.mission.quizAsked(step.quizSlot)) {
      await this._quiz(step.quizSlot);
      if (this._disposed || rt.completed) return;
    }
    if (step.once) npc.consumed.add(step.id);
    if (step.effects) rt.applyEffects(step.effects, npc.id);
    this.bus.emit(EV.NPC_STEP, { npcId: npc.id, stepId: step.id });
    rt.refreshDependents();
  }
}
