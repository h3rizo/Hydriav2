// gameplay/Mission.js — objectives, business timers, scoring, satisfaction, stars, hints, process track and run
// summary (spec §5.2 semantics, §11.5–§11.7). Three-free: it only talks to the bus and to its LevelRuntime.
import { EV } from 'a3d/core/events.js';
import { TUNING } from 'a3d/core/tuning.js';
import { storage } from 'a3d/core/storage.js';
import { FACILITY_STATE, CITIZEN_STATE } from 'a3d/gameplay/states.js';

const SC = TUNING.score;
const SAT = TUNING.satisfaction;
const HINT_KEY = 'hintsSeen';

/** Matcher test: every `where` field must be === to the payload field. */
export function matchWhere(where, payload) {
  if (!where) return true;
  if (!payload) return false;
  for (const k in where) if (payload[k] !== where[k]) return false;
  return true;
}

/**
 * Counts matcher hits from level start (out-of-order tolerant). One bus listener per event type.
 * add(matcher, onFire) returns a record {matcher, count, need, onFire}.
 */
export class MatcherHub {
  constructor(bus) {
    this.bus = bus;
    this.byEvent = new Map();
    this.offs = [];
  }

  add(matcher, onFire = null) {
    const rec = { matcher, count: 0, need: Math.max(1, Number(matcher && matcher.count) || 1), onFire };
    if (!matcher || typeof matcher.event !== 'string') return rec;
    let list = this.byEvent.get(matcher.event);
    if (!list) {
      list = [];
      this.byEvent.set(matcher.event, list);
      this.offs.push(this.bus.on(matcher.event, (p) => {
        for (const r of list) {
          if (!matchWhere(r.matcher.where, p)) continue;
          r.count++;
          if (r.onFire) r.onFire(r, p);
        }
      }));
    }
    list.push(rec);
    return rec;
  }

  dispose() {
    for (const off of this.offs) off();
    this.offs.length = 0;
    this.byEvent.clear();
  }
}

function emptyEvents() {
  return { repairs: 0, missed_breakdowns: 0, payments_due: 0, payments_overdue: 0, payments_cutoff: 0,
    restores: 0, on_time_payments: 0, receipts_delivered: 0, valves: 0 };
}

export class Mission {
  /**
   * @param {{bus, level, assists, runtime}} opts  runtime = the owning LevelRuntime (entities, effects, triggers).
   */
  constructor({ bus, level, assists, runtime }) {
    this.bus = bus;
    this.level = level;
    this.assists = assists || {};
    this.rt = runtime;
    this.hub = new MatcherHub(bus);
    this.k = this.assists.relaxedTimers ? 1.5 : 1;

    this.started = false;
    this.completed = false;
    this.elapsedS = 0;
    this._tickS = 0;
    this.score = 0;
    this.satisfaction = Math.max(0, Math.min(100, Number(level.satisfactionStart) || 80));
    this.satisfactionMin = this.satisfaction;
    this.inventory = {};
    this.events = emptyEvents();
    this.falls = 0;
    this.gouttes = 0;
    this.helpBridges = 0;
    this.helpBridgeIds = [];
    this.segments = [];
    this._segFalls = 0;
    this._segHelp = false;
    this.quiz = new Map();            // slot -> {firstTry, solved, skipped, attempts}
    this.quizFirstTry = 0;
    this.missed = 0;
    this.summary = null;

    // Objectives (sequential, counted from level start)
    this.objectives = (level.objectives || []).map((o, i) => ({
      def: o, index: i, done: false,
      rec: this.hub.add(o.done, () => this._onObjectiveMatcher(i)),
    }));
    this.current = 0;
    this._advancing = false;
    this._lastObjKey = '';

    // Process track (monotonic)
    this.process = level.process && Array.isArray(level.process.steps) ? level.process : null;
    this.processCurrent = -1;
    if (this.process) {
      (this.process.when || []).forEach((m, i) => this.hub.add(m, () => this._onProcessMatcher(i)));
    }

    // Hints
    let seen = storage.get(HINT_KEY, {});
    if (!seen || typeof seen !== 'object' || Array.isArray(seen)) seen = {};
    this._hintsSeen = seen;
    this._armSeq = 0;
    this.hints = (level.hints || []).map((h, idx) => {
      const r = {
        def: h, idx, trigger: h.trigger || null, done: false, visible: false, shownT: 0,
        idleS: (Number.isFinite(h.idleMs) ? h.idleMs : 2500) / 1000,
        maxShows: Number.isFinite(h.maxShows) ? h.maxShows : 3,
        durationS: Number.isFinite(h.durationMs) ? h.durationMs / 1000 : null,
        armed: !h.showOn, armedAt: 0, showRec: null, doneRec: null,
      };
      if (h.showOn) r.showRec = this.hub.add(h.showOn, (rec) => { if (rec.count >= rec.need) this._armHint(r); });
      if (h.doneWhen) r.doneRec = this.hub.add(h.doneWhen, (rec) => { if (rec.count >= rec.need) this._finishHint(r); });
      return r;
    });
    this.visibleHint = null;

    // Counters derived from gameplay events (single source: the bus)
    this._offs = [
      bus.on(EV.OUVRAGE_REPAIRED, () => { this.events.repairs++; }),
      bus.on(EV.OUVRAGE_MISSED, () => { this.events.missed_breakdowns++; }),
      bus.on(EV.USAGER_PAID, (p) => this._onPaid(p)),
      bus.on(EV.USAGER_RESTORED, () => { this.events.restores++; }),
      bus.on(EV.VALVE_OPENED, () => { this.events.valves++; }),
      bus.on(EV.ITEM_DELIVERED, (p) => { if (p && p.kind === 'recu') this.events.receipts_delivered += Number(p.count) || 0; }),
      bus.on(EV.PLAYER_FALL, () => { this.falls++; this._segFalls++; }),
      bus.on(EV.QUIZ_DONE, (p) => this._onQuizDone(p)),
      bus.on(EV.TRIGGER_ENTER, (p) => { for (const h of this.hints) if (h.trigger && p && h.trigger === p.id) this._armHint(h); }),
    ];
  }

  // -------------------------------------------------------------------------------------------
  // Lifecycle
  // -------------------------------------------------------------------------------------------

  /** Emits the initial HUD state and the first objective. Called once by the runtime at LEVEL_START. */
  start() {
    if (this.started) return;
    this.started = true;
    const bus = this.bus;
    bus.emit(EV.SCORE_CHANGED, { score: this.score, delta: 0, reason: 'start' });
    bus.emit(EV.SATISFACTION_CHANGED, { value: this.satisfaction, delta: 0 });
    bus.emit(EV.INVENTORY_CHANGED, { items: { ...this.inventory } });
    if (this.process) bus.emit(EV.PROCESS_CHANGED, { title: this.process.title, steps: this.process.steps.slice(), current: this.processCurrent });
    for (const e of this.rt.entities.ouvrages) bus.emit(EV.OUVRAGE_STATE, { id: e.id, name: e.name, state: e.state });
    for (const e of this.rt.entities.usagers) bus.emit(EV.USAGER_STATE, { id: e.id, name: e.name, state: e.state });
    if (this.objectives.length) {
      this._emitObjective(true);
      this._advance();
    }
  }

  dispose() {
    this.hub.dispose();
    for (const off of this._offs) off();
    this._offs.length = 0;
  }

  // -------------------------------------------------------------------------------------------
  // Clock, soft timers, hints (fixed step)
  // -------------------------------------------------------------------------------------------

  /**
   * @param {number} dt
   * @param {boolean} clockRunning  false while paused, in a quiz/dialogue, or in a fall pause
   * @param {{idleS:number, canShowHints:boolean}} ctx
   */
  fixedUpdate(dt, clockRunning, ctx) {
    if (!this.started || this.completed) return;
    if (clockRunning) {
      this.elapsedS += dt;
      this._timers();
      if (this.completed) return;
      this._tickS += dt;
      if (this._tickS >= 1) {
        this._tickS -= 1;
        this.bus.emit(EV.MISSION_TICK, { elapsedS: Math.floor(this.elapsedS), brokenCount: this.brokenCount(), missed: this.missed });
      }
    }
    this._refreshObjectiveTarget();
    this._updateHints(dt, ctx);
  }

  brokenCount() {
    let n = 0;
    for (const e of this.rt.entities.ouvrages) if (e.broken) n++;
    return n;
  }

  _timers() {
    const t = this.elapsedS;
    const rt = this.rt;
    for (const e of rt.entities.ouvrages) {
      if (e.failAtS !== null && !e.failed && e.state === FACILITY_STATE.HEALTHY && e.failAtS <= t) {
        e.failed = true;
        e.resolved = false;
        e.brokenAt = t;
        e.deadline = e.deadlineS !== null ? t + e.deadlineS * this.k : null;
        this.addSatisfaction(SAT.broken);
        rt.setOuvrageState(e, FACILITY_STATE.BROKEN);
        this.bus.emit(EV.OUVRAGE_BROKEN, { id: e.id, name: e.name });
        rt.feed(`Panne détectée sur ${e.name}.`, 'warn');
      }
      if (e.broken && !e.resolved && e.deadline !== null && t > e.deadline) {
        e.resolved = true;
        rt.interactions.cancelFor(e.id);
        this.missed++;
        this.addScore(SC.missed, 'missed', e.pos);
        this.addSatisfaction(SAT.missed);
        rt.setOuvrageState(e, FACILITY_STATE.HEALTHY);
        this.bus.emit(EV.OUVRAGE_MISSED, { id: e.id, name: e.name });
        this.bus.emit(EV.OUVRAGE_RESOLVED, { id: e.id, name: e.name, how: 'missed' });
        rt.feed(`Panne non traitée à temps sur ${e.name} : l'équipe de secours est intervenue.`, 'warn');
        if (this.completed) return;
      }
    }
    for (const u of rt.entities.usagers) {
      if (u.state === CITIZEN_STATE.DUE && u.overdueAtS !== null && u.overdueAtS * this.k <= t) {
        this.addSatisfaction(SAT.overdue);
        rt.setUsagerState(u, CITIZEN_STATE.OVERDUE);
        rt.feed(`${u.name} devient impayé.`, 'warn');
      }
    }
  }

  // -------------------------------------------------------------------------------------------
  // Score, satisfaction, inventory
  // -------------------------------------------------------------------------------------------

  addScore(delta, reason, pos = null) {
    const d = Math.round(Number(delta) || 0);
    if (!d || this.completed) return;
    const before = this.score;
    // SPEC-QUESTION: the total is clamped at 0 (a missed breakdown early on must not show a negative score).
    this.score = Math.max(0, this.score + d);
    const p = { score: this.score, delta: this.score - before, reason };
    if (pos) { p.x = pos[0] ?? pos.x; p.y = pos[1] ?? pos.y; p.z = pos[2] ?? pos.z; }
    this.bus.emit(EV.SCORE_CHANGED, p);
  }

  addSatisfaction(delta) {
    const d = Number(delta) || 0;
    if (!d || this.completed) return;
    const before = this.satisfaction;
    this.satisfaction = Math.max(0, Math.min(100, this.satisfaction + d));
    if (this.satisfaction < this.satisfactionMin) this.satisfactionMin = this.satisfaction;
    if (this.satisfaction !== before) this.bus.emit(EV.SATISFACTION_CHANGED, { value: this.satisfaction, delta: this.satisfaction - before });
  }

  itemCount(kind) { return Number(this.inventory[kind]) || 0; }

  /** Adds items; returns the new total. Emits INVENTORY_CHANGED (ITEM_RECEIVED is the caller's job). */
  addItem(kind, count) {
    const n = Math.max(0, Math.round(Number(count) || 0));
    this.inventory[kind] = this.itemCount(kind) + n;
    this.bus.emit(EV.INVENTORY_CHANGED, { items: { ...this.inventory } });
    return this.inventory[kind];
  }

  /** Removes up to `count` items; returns how many were removed. */
  removeItem(kind, count) {
    const have = this.itemCount(kind);
    const n = Math.min(have, Math.max(0, Math.round(Number(count) || 0)));
    if (n > 0) {
      this.inventory[kind] = have - n;
      if (!this.inventory[kind]) delete this.inventory[kind];
      this.bus.emit(EV.INVENTORY_CHANGED, { items: { ...this.inventory } });
    }
    return n;
  }

  // -------------------------------------------------------------------------------------------
  // Quiz, payments, segments, help bridges
  // -------------------------------------------------------------------------------------------

  quizAsked(slot) { return this.quiz.has(slot); }

  _onQuizDone(p) {
    if (!p || !p.slot || this.quiz.has(p.slot)) return;
    const attempts = Array.isArray(p.attempts) ? p.attempts : [];
    const skipped = !!p.skipped;
    const solved = !skipped && !!p.solved;
    const firstTry = !skipped && !!p.firstTryCorrect;
    this.quiz.set(p.slot, { firstTry, solved, skipped, attempts: attempts.slice() });
    if (firstTry) this.quizFirstTry++;
    if (solved) {
      const i = Math.max(0, Math.min(attempts.length - 1, SC.quiz.length - 1));
      this.addScore(SC.quiz[i], 'quiz');
    }
  }

  _onPaid(p) {
    if (!p) return;
    if (p.stateBefore === CITIZEN_STATE.DUE) {
      this.events.payments_due++;
      const u = this.rt.entities.byId.get(p.id);
      if (u && u.overdueAtS !== null && u.overdueAtS !== undefined) this.events.on_time_payments++;
    } else if (p.stateBefore === CITIZEN_STATE.OVERDUE) this.events.payments_overdue++;
    else if (p.stateBefore === CITIZEN_STATE.CUT_OFF) this.events.payments_cutoff++;
  }

  onGoutte() { this.gouttes++; }

  /** Checkpoint reached: closes the current segment (§11.6). */
  pushSegment(cpId) {
    this.segments.push({ cp: cpId, t_ms: Math.round(this.elapsedS * 1000), falls: this._segFalls, help_bridge: this._segHelp });
    this._segFalls = 0;
    this._segHelp = false;
  }

  onHelpBridge(bridgeId) {
    this.helpBridges++;
    if (!this.helpBridgeIds.includes(bridgeId)) this.helpBridgeIds.push(bridgeId);
    this._segHelp = true;
  }

  // -------------------------------------------------------------------------------------------
  // Objectives
  // -------------------------------------------------------------------------------------------

  get currentObjective() { return this.current < this.objectives.length ? this.objectives[this.current] : null; }

  isObjectiveDone(id) {
    const o = this.objectives.find((x) => x.def.id === id);
    return !!(o && o.done);
  }

  /** True when `id` is the current objective or an earlier one (used by NPC `{objective}` steps). */
  objectiveReached(id) {
    const i = this.objectives.findIndex((x) => x.def.id === id);
    return i >= 0 && i <= this.current && !this.completed;
  }

  /** The goal is active only when every objective before the last one is done. */
  allButLastDone() {
    return this.objectives.length > 0 && this.current >= this.objectives.length - 1;
  }

  _onObjectiveMatcher(i) {
    if (!this.started || this.completed) return;
    if (i === this.current) {
      this._advance();
      const o = this.currentObjective;
      if (o && o.index === i && /\{done\}/.test(o.def.text || '')) this._emitObjective(false);
    }
  }

  _advance() {
    if (this._advancing) return;
    this._advancing = true;
    try {
      let guard = 0;
      while (!this.completed && this.current < this.objectives.length && guard++ < 64) {
        const o = this.objectives[this.current];
        if (o.rec.count < o.rec.need) break;
        o.done = true;
        this.bus.emit(EV.OBJECTIVE_DONE, { id: o.def.id });
        if (o.def.onDone) this.rt.applyEffects(o.def.onDone, o.def.id);
        this.current++;
        if (this.current >= this.objectives.length) this._completeLevel();
        else this._emitObjective(true);
      }
    } finally {
      this._advancing = false;
    }
  }

  /** Resolved target id of the current objective ('@urgent' → broken ouvrage with the earliest deadline). */
  resolveTargetId() {
    const o = this.currentObjective;
    if (!o) return null;
    const t = o.def.target;
    if (t !== '@urgent') return t || null;
    let best = null;
    for (const e of this.rt.entities.ouvrages) {
      if (!e.interactive || !e.broken || e.resolved) continue;
      const dl = e.deadline === null ? Infinity : e.deadline;
      const bd = best ? (best.deadline === null ? Infinity : best.deadline) : Infinity;
      if (!best || dl < bd || (dl === bd && (e.brokenAt ?? 0) < (best.brokenAt ?? 0))) best = e;
    }
    return best ? best.id : null;
  }

  _objectiveText(o) {
    const total = Number.isFinite(o.def.done && o.def.done.total) ? o.def.done.total : o.rec.need;
    return String(o.def.text || '')
      .replace(/\{done\}/g, String(Math.min(o.rec.count, total)))
      .replace(/\{total\}/g, String(total));
  }

  _emitObjective(changed) {
    const o = this.currentObjective;
    if (!o) return;
    const text = this._objectiveText(o);
    const targetId = this.resolveTargetId();
    const key = `${o.index}|${text}|${targetId}`;
    if (!changed && key === this._lastObjKey) return;
    this._lastObjKey = key;
    this.bus.emit(EV.OBJECTIVE_CHANGED, { index: o.index, total: this.objectives.length, id: o.def.id, text, targetId });
    this.rt.onObjectiveTarget(targetId);
  }

  _refreshObjectiveTarget() {
    const o = this.currentObjective;
    if (!o || o.def.target !== '@urgent') return;
    this._emitObjective(false);
  }

  _onProcessMatcher(i) {
    if (!this.process || i <= this.processCurrent) return;
    this.processCurrent = i;
    if (this.started) this.bus.emit(EV.PROCESS_CHANGED, { title: this.process.title, steps: this.process.steps.slice(), current: i });
  }

  // -------------------------------------------------------------------------------------------
  // Hints (§11.6)
  // -------------------------------------------------------------------------------------------

  _armHint(h) {
    if (h.done) return;
    h.armed = true;
    if (!h.visible) h.armedAt = ++this._armSeq;
  }

  _finishHint(h) {
    if (h.done) return;
    h.done = true;
    if (h.visible) this._hideHint(h);
  }

  _shows(h) { return Number(this._hintsSeen[h.def.id]) || 0; }

  _eligible(h) {
    if (h.done || !h.armed || this._shows(h) >= h.maxShows) return false;
    if (h.showRec && h.showRec.count < h.showRec.need) return false;
    if (h.trigger && !this.rt.isInsideTrigger(h.trigger)) return false;
    return true;
  }

  _updateHints(dt, ctx) {
    const vh = this.visibleHint;
    if (vh) {
      vh.shownT += dt;
      if (vh.done) this._hideHint(vh);
      else if (vh.trigger && !this.rt.isInsideTrigger(vh.trigger)) { vh.armed = false; this._hideHint(vh); }
      else if (vh.durationS !== null && vh.shownT >= vh.durationS) { vh.armed = false; this._hideHint(vh); }
      return;
    }
    if (!ctx || !ctx.canShowHints) return;
    let pick = null;
    for (const h of this.hints) {
      if (!this._eligible(h)) continue;
      if (ctx.idleS < h.idleS) continue;
      if (!pick || h.armedAt < pick.armedAt || (h.armedAt === pick.armedAt && h.idx < pick.idx)) pick = h;
    }
    if (pick) this._showHint(pick);
  }

  _showHint(h) {
    h.visible = true;
    h.shownT = 0;
    this.visibleHint = h;
    this._hintsSeen[h.def.id] = this._shows(h) + 1;
    storage.set(HINT_KEY, this._hintsSeen);
    this.bus.emit(EV.HINT_SHOW, { id: h.def.id, text: h.def.text, anchorId: h.def.anchorId || null,
      durationMs: Number.isFinite(h.def.durationMs) ? h.def.durationMs : null });
  }

  _hideHint(h) {
    if (!h.visible) return;
    h.visible = false;
    if (this.visibleHint === h) this.visibleHint = null;
    this.bus.emit(EV.HINT_HIDE, { id: h.def.id });
  }

  hideAllHints() {
    if (this.visibleHint) this._hideHint(this.visibleHint);
  }

  // -------------------------------------------------------------------------------------------
  // Completion, stars, summary
  // -------------------------------------------------------------------------------------------

  _completeLevel() {
    if (this.completed) return;
    this.addScore(SC.levelComplete, 'levelComplete');
    this.completed = true;               // freezes the clock
    this.pushSegment('fin');             // last segment (after the last checkpoint), so no fall is lost
    this.hideAllHints();
    this.summary = this.getRunSummary();
    this.rt.onLevelComplete();
    this.bus.emit(EV.LEVEL_COMPLETE, { summary: this.summary });
  }

  stars() {
    const total = (this.level.gouttes || []).length;
    const s1 = this.completed;
    const s2 = this.gouttes === total;
    let s3 = false;
    const ev = this.events;
    switch (this.level.stars && this.level.stars.s3) {
      case 'quiz_first_try': {
        const count = this.quiz.size;
        s3 = count > 0 && this.quizFirstTry === count;
        break;
      }
      case 'tournee_a_l_heure': s3 = ev.on_time_payments >= 2 && ev.restores >= 1; break;
      case 'service_exemplaire': s3 = ev.missed_breakdowns === 0 && ev.repairs >= 3; break;
      default: s3 = false;
    }
    return [!!s1, !!s2, !!s3];
  }

  /** @returns {import('a3d/core/events.js').RunSummary} */
  getRunSummary() {
    const total = (this.level.gouttes || []).length;
    return {
      levelIndex: this.level.index,
      completed: this.completed,
      durationMs: Math.round(this.elapsedS * 1000),
      gouttes: this.gouttes,
      gouttesTotal: total,
      falls: this.falls,
      helpBridges: this.helpBridges,
      helpBridgeIds: this.helpBridgeIds.slice(),
      events: { ...this.events },
      segments: this.segments.map((s) => ({ ...s })),
      scoreClient: this.score,
      satisfactionMin: this.level.hud && this.level.hud.satisfaction ? this.satisfactionMin : null,
      quizFirstTry: this.quizFirstTry,
      quizCount: this.quiz.size,
      starsClient: this.stars(),
    };
  }
}
