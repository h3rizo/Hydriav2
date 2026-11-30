// Façade de la simulation du mode Gestionnaire (spec §9.2, §9.3). Sans three, sans DOM, déterministe à graine fixe.
import { EventBus } from 'a3d/core/EventBus.js';
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { dateAt, season } from 'a3d/manager/sim/calendar.js';
import { Router } from 'a3d/manager/sim/Router.js';
import { createState, STATE_VERSION } from 'a3d/manager/sim/World.js';
import { newMonth, payMonthly, payRbf, ledgerSummary } from 'a3d/manager/sim/economy.js';
import { dailyPayments, issueInvoices, recoveryPct, refreshGroupState, smsReminders } from 'a3d/manager/sim/billing.js';
import { breakOuvrage, checkRebreaks, dailyOuvrages, setOuvrageState } from 'a3d/manager/sim/ouvrages.js';
import { adjustVillagesOf, cutPenalty, dailySatisfaction, servedShares } from 'a3d/manager/sim/satisfaction.js';
import { refreshTasks } from 'a3d/manager/sim/tasks.js';
import { nightCashLoss, profileOf, stepUnits } from 'a3d/manager/sim/units.js';
import { advisorTick } from 'a3d/manager/sim/advisor.js';
import { applyCommand } from 'a3d/manager/sim/commands.js';
import { computeKpis, computeScore, computeStars, eventCounts } from 'a3d/manager/sim/objectives.js';

/** Flux aléatoire dont l'état vit dans s.rng (sérialisé avec la partie). */
class StateRng {
  constructor(sim) { this.sim = sim; }
  next() {
    const s = this.sim.s;
    s.rng = (s.rng + 0x6d2b79f5) >>> 0;
    let t = s.rng;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  }
  normal() {
    const u = Math.max(1e-12, this.next());
    const v = this.next();
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
  }
  int(a, b) { return Math.floor(a + (b - a + 1) * this.next()); }
}

export class Simulation {
  constructor({ map, scenario, seed, career = null, bonuses = [], advisor = 'suggest', state = null, bus = null }) {
    this.map = map;
    this.scenario = scenario;
    this.bus = bus || new EventBus();
    this.router = new Router(map);
    this.rng = new StateRng(this);
    this._shares = null;
    this._view = null;
    this._ouvNames = new Map(map.ouvrages.map((o) => [o.id, o.nom]));
    this._villageIdx = new Map(map.villages.map((v, i) => [v.id, i]));
    if (state) {
      this.s = state;
      this.router.setCuts(this._activeCutEdges());
    } else {
      this.s = createState({ map, scenario, seed, advisor, bonuses });
      if (career) Object.assign(this.s, { rank: career.rank || 1 });
      newMonth(this, 0);
      issueInvoices(this);
      refreshTasks(this);
    }
  }

  // ------------------------------------------------------------------ accès communs aux systèmes
  date() { return dateAt(this.s.t, this.s.start); }
  season() { return season(this.date().month); }
  touch() { this.s.version = (this.s.version || 0) + 1; }
  message(text, level = 'info') { this.bus.emit(MEV.MESSAGE, { text, level }); }
  villageById(id) { const i = this._villageIdx.get(id); return i === undefined ? null : this.s.villages[i]; }
  ouvrageName(o) { return this._ouvNames.get(o.id) || o.id; }
  shares() { if (!this._shares) this._shares = servedShares(this.s); return this._shares; }
  invalidateShares() { this._shares = null; }
  ouvragePopulation(oi) {
    let p = 0;
    for (const gi of this.s.ouvrages[oi].groups) { const g = this.s.groups[gi]; p += (MCONST.POPULATION[g.kind] || 0) * g.count; }
    return p;
  }
  adjustVillagesOf(o, delta) { adjustVillagesOf(this, o, delta); }
  cutPenalty(g, n) { cutPenalty(this, g, n); }
  refreshTasks() { refreshTasks(this); }
  travelOpts(unit) { return { profile: profileOf(unit), mud: this.season().mud, boots: unit.equipment.includes('bottes') }; }

  get time() {
    const d = this.date();
    return { day: d.day, month: d.month, year: d.year, minute: d.minute, hour: d.hour, dayIndex: d.dayIndex, t: this.s.t };
  }

  // ------------------------------------------------------------------ boucle
  advance(gameSeconds) {
    let remaining = Math.max(0, gameSeconds);
    const s = this.s;
    while (remaining > 1e-9 && !s.finished) {
      const nextHour = (Math.floor(s.t / MCONST.HOUR_S) + 1) * MCONST.HOUR_S;
      const dt = Math.min(MCONST.SUBSTEP_S, remaining, nextHour - s.t);
      stepUnits(this, dt);
      s.t += dt;
      remaining -= dt;
      if (Math.abs(s.t - nextHour) < 1e-6) { s.t = nextHour; this._hourTick(); }
    }
  }

  _hourTick() {
    const s = this.s;
    const d = this.date();
    const H = d.hour;
    if (H === 0) {
      dailySatisfaction(this);
      nightCashLoss(this);
      for (const g of s.groups) refreshGroupState(this, g); // passage des échéances
      if (d.day === 6) s.snap.kioskJ5 = recoveryPct(s.month, ['kiosque']);
      if (d.day === 16) s.snap.volumeJ15 = recoveryPct(s.month, ['bp', 'bi']);
      this.bus.emit(MEV.DAY_START, { day: d.day, month: d.month, year: d.year });
    }
    if (H === MCONST.INVOICE_HOUR && d.day === 1 && d.dayIndex > 0) {
      s.snap = { kioskJ5: null, volumeJ15: null };
      newMonth(this, d.monthIndex);
      issueInvoices(this);
    }
    if (H === MCONST.WORK_START_H) {
      this._deliveries(d);
      this._buildings(d);
      dailyOuvrages(this);
    }
    if (H === MCONST.SMS_HOUR) smsReminders(this);
    if (H === MCONST.PAYMENT_HOUR) dailyPayments(this);
    if (H === MCONST.CLOSE_HOUR && d.day === MCONST.MONTH_DAYS) this._closeMonth(d);
    this._scripted(d);
    this._roadsReopen();
    checkRebreaks(this);
    this._sampleAvailability();
    refreshTasks(this);
    advisorTick(this);
    if (s.days > 0 && d.dayIndex === s.days - 1 && H === MCONST.END_HOUR) {
      s.finished = true;
      this.touch();
      this.bus.emit(MEV.SCENARIO_END, {});
    }
  }

  _deliveries(d) {
    const s = this.s;
    let changed = false;
    for (const o of s.orders) {
      if (!o.delivered && d.dayIndex >= o.dayIndex) { s.stock[o.kind] += o.qty; o.delivered = true; changed = true; }
    }
    if (changed) {
      s.orders = s.orders.filter((o) => !o.delivered);
      this.message('Livraison de pièces au magasin', 'info');
      this.touch();
    }
  }

  _buildings(d) {
    for (const o of this.s.ouvrages) {
      if (o.building && d.dayIndex >= o.building) {
        o.building = 0; o.type = 'pmh'; o.managed = true; o.acquirable = false; o.annee = 2025 + d.year;
        setOuvrageState(this, o, 'ok');
      }
    }
  }

  _closeMonth(d) {
    const s = this.s;
    payMonthly(this);
    payRbf(this);
    const kpis = computeKpis(this);
    s.prevRecovery = kpis.recouvrement_pct;
    s.closedMonths.push({ monthIndex: d.monthIndex, month: d.month, year: d.year, kpis });
    if (s.closedMonths.length > 24) s.closedMonths.shift();
    this.bus.emit(MEV.MONTH_CLOSE, { month: d.month, ledger: ledgerSummary(s.month), kpis });
  }

  _scripted(d) {
    const s = this.s;
    for (const ev of s.scripted) {
      if (ev.done || ev.day - 1 !== d.dayIndex || ev.hour !== d.hour) continue;
      ev.done = true;
      if (ev.type === 'breakdown') {
        const managed = s.ouvrages.filter((o) => o.managed);
        const o = managed[ev.rank % Math.max(1, managed.length)];
        if (o && o.state !== 'broken') breakOuvrage(this, o, ev.severity);
      } else if (ev.type === 'cyclone') {
        this._cyclone(ev);
      }
    }
  }

  _cyclone(ev) {
    const s = this.s;
    const candidates = this.map.edges.filter((e) => (e.cat === 'piste' || e.cat === 'sentier') && e.len_m > 200);
    const edges = [];
    for (let i = 0; i < (ev.cuts || 3) && candidates.length; i++) {
      const k = Math.floor(this.rng.next() * candidates.length);
      edges.push(candidates.splice(k, 1)[0].id);
    }
    s.roadCuts.push({ edges, until: s.t + (ev.days || 4) * MCONST.DAY_S });
    this.router.setCuts(this._activeCutEdges());
    this.bus.emit(MEV.ROAD_CUT, { edgeIds: edges });
    this.message('Cyclone : des pistes sont coupées et des réseaux sont endommagés', 'danger');
    const aepg = s.ouvrages.filter((o) => o.managed && o.type === 'aepg' && o.state !== 'broken');
    for (let i = 0; i < (ev.breakdowns || 0) && aepg.length; i++) {
      const k = Math.floor(this.rng.next() * aepg.length);
      breakOuvrage(this, aepg.splice(k, 1)[0], 1);
    }
    this.touch();
  }

  _activeCutEdges() {
    const out = [];
    for (const c of this.s.roadCuts) if (this.s.t < c.until) out.push(...c.edges);
    return out;
  }

  _roadsReopen() {
    const s = this.s;
    const open = s.roadCuts.filter((c) => s.t >= c.until);
    if (!open.length) return;
    s.roadCuts = s.roadCuts.filter((c) => s.t < c.until);
    this.router.setCuts(this._activeCutEdges());
    for (const c of open) this.bus.emit(MEV.ROAD_OPEN, { edgeIds: c.edges });
    this.touch();
  }

  _sampleAvailability() {
    const s = this.s;
    let n = 0, ok = 0;
    for (const o of s.ouvrages) {
      if (!o.managed) continue;
      n++;
      o.availN = (o.availN || 0) + 1;
      if (o.state !== 'broken') { ok++; o.availOk = (o.availOk || 0) + 1; }
    }
    if (n) { s.stats.availSum += ok / n; s.stats.availN += 1; }
  }

  // ------------------------------------------------------------------ API publique
  command(cmd) { return applyCommand(this, cmd); }
  kpis() { return computeKpis(this); }
  isFinished() { return !!this.s.finished; }

  result() {
    const s = this.s;
    const kpis = computeKpis(this);
    const events = eventCounts(s);
    const completed = !!s.finished && s.days > 0;
    return {
      scenario: s.scenario,
      completed,
      sim_days: s.days,
      advisor: s.advisor,
      kpis,
      events,
      player_commands: s.playerCommands,
      commands: s.commands.slice(0, 2000),
      stars_mask: computeStars(s.scenario, kpis, events, s.playerCommands, completed),
      score: computeScore(kpis, s.advisor),
      fiche: (this.scenario && this.scenario.fiche) || [],
    };
  }

  serialize() { return JSON.parse(JSON.stringify(this.s)); }

  static deserialize(map, data, opts = {}) {
    if (!data || data.v !== STATE_VERSION) throw new Error('etat_incompatible');
    return new Simulation({ ...opts, map, state: JSON.parse(JSON.stringify(data)) });
  }

  /** Vue stable pour le rendu et l'UI : mêmes objets d'un appel à l'autre (spec §9.3). */
  view() {
    const s = this.s;
    if (!this._view) {
      this._view = {
        version: -1, units: [], ouvrages: [], villages: [], groups: [], tasks: [],
        roads: { cutEdgeIds: new Set() }, cash: 0, ledgerMonth: null, calendar: null, advice: null, stock: null,
      };
    }
    const v = this._view;
    while (v.units.length < s.units.length) v.units.push({ path: null, equipment: [] });
    s.units.forEach((u, i) => {
      const w = v.units[i];
      w.id = u.id; w.role = u.role; w.name = u.name; w.x = u.x; w.z = u.z; w.heading = u.heading;
      w.moving = !!u.path; w.state = u.state; w.path = u.path ? u.path.pts : null; w.pathTimes = u.path ? u.path.times : null;
      w.prog = u.prog; w.dest = u.dest;
      w.carry = u.parts.petit + u.parts.pieces + u.parts.gros; w.cash = u.cash; w.equipment = u.equipment;
      w.task = u.task; w.place = u.place; w.removed = u.removed; w.overtime = u.overtime; w.skills = u.skills;
      w.available = u.arriveAt <= s.t;
    });
    if (v.version !== s.version) {
      while (v.ouvrages.length < s.ouvrages.length) v.ouvrages.push({});
      s.ouvrages.forEach((o, i) => {
        const w = v.ouvrages[i];
        w.id = o.id; w.type = o.type; w.x = o.x; w.z = o.z; w.state = o.state; w.managed = o.managed;
        w.acquirable = o.acquirable; w.village = o.village; w.nom = this.ouvrageName(o);
        w.severity = o.repair ? o.repair.sev : null; w.repairStatus = o.repair ? o.repair.status : null;
        w.progress = o.repair ? 1 - Math.max(0, o.repair.workLeft) / MCONST.REPAIR_HOURS[o.repair.sev] : null;
      });
      while (v.villages.length < s.villages.length) v.villages.push({});
      s.villages.forEach((x, i) => {
        const w = v.villages[i]; const m = this.map.villages[i];
        w.id = x.id; w.nom = m.nom; w.x = m.x; w.z = m.z; w.satisfaction = Math.round(x.sat); w.managed = x.managed; w.pop = x.pop;
      });
      while (v.groups.length < s.groups.length) v.groups.push({});
      s.groups.forEach((g, i) => {
        const w = v.groups[i];
        let due = 0, overdue = 0, cutoff = 0, pending = 0, paid = 0;
        for (let k = 0; k < g.count; k++) {
          const st = g.st[k];
          if (st === 1) due++; else if (st === 3) overdue++; else if (st === 4) cutoff++; else if (st === 5) pending++; else if (st === 2) paid++;
        }
        w.id = g.id; w.ouvrageId = s.ouvrages[g.o].id; w.villageId = g.village; w.kind = g.kind; w.billing = g.billing;
        w.count = g.count; w.state = g.state; w.due = due; w.overdue = overdue; w.cutoff = cutoff; w.restorePending = pending; w.paid = paid;
      });
      while (v.tasks.length < s.tasks.length) v.tasks.push({ assigned: [] });
      s.tasks.forEach((t, i) => {
        const w = v.tasks[i];
        w.id = t.id; w.type = t.type; w.village = t.village; w.priority = t.priority; w.removed = t.removed;
        w.assigned = t.assigned; w.ouvrage = t.ouvrage !== null ? s.ouvrages[t.ouvrage].id : null;
        w.group = t.group !== null ? s.groups[t.group].id : null; w.unit = t.unit;
      });
      v.roads.cutEdgeIds = new Set(this._activeCutEdges());
      v.stock = { ...s.stock };
      v.advice = s.advice || null;
      v.version = s.version;
    }
    v.cash = s.cash;
    v.ledgerMonth = s.month;
    v.calendar = this.time;
    v.season = this.season();
    v.finished = s.finished;
    return v;
  }
}
