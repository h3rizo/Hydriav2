// Ouvrages : pannes, gravité, réparation, validation, re-panne, préventif, saisonniers (spec §3.1). Sans three.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';

export function setOuvrageState(sim, o, state) {
  if (o.state === state) return;
  o.state = state;
  sim.touch();
  sim.bus.emit(MEV.OUVRAGE_STATE, { id: o.id, state });
}

export function breakProbability(sim, o) {
  const s = sim.s;
  const base = MCONST.BREAK_BASE[o.type] || 0;
  if (!base) return 0;
  const year = 2025 + sim.date().year; // année de jeu 1 = 2026 (âge relatif aux années de réalisation réelles)
  const age = o.annee ? Math.max(0, year - o.annee) : MCONST.AGE_DEFAULT;
  const ageF = Math.min(MCONST.AGE_MAX, 1 + MCONST.AGE_K * Math.max(0, age - MCONST.AGE_FREE));
  const season = sim.season();
  const seasonF = season.breakFactor ? (season.breakFactor[o.type] || 1) : 1;
  const days = (s.t - o.lastCare) / MCONST.DAY_S;
  const wearF = Math.min(MCONST.WEAR_MAX, 1 + MCONST.WEAR_K * Math.max(0, days));
  const prevF = s.t < o.preventiveUntil ? MCONST.PREVENTIVE_FACTOR : 1;
  return base * ageF * seasonF * wearF * prevF;
}

export function drawSeverity(sim) {
  const r = sim.rng.next();
  const [p0, p1] = MCONST.SEVERITY_P;
  return r < p0 ? 0 : (r < p0 + p1 ? 1 : 2);
}

export function breakOuvrage(sim, o, severity) {
  if (o.state === 'broken' || !o.managed) return false;
  o.repair = {
    sev: severity, status: 'signalee', reportedAt: sim.s.t, doneAt: 0, workLeft: MCONST.REPAIR_HOURS[severity],
    validated: '', rebreakChecked: false,
    kind: MCONST.PART_KIND[severity], need: MCONST.PART_QTY[severity], onSite: 0, transit: 0,
  };
  setOuvrageState(sim, o, 'broken');
  sim.bus.emit(MEV.OUVRAGE_BROKEN, { id: o.id, severity });
  sim.message(`Panne ${['mineure', 'moyenne', 'majeure'][severity]} : ${sim.ouvrageName(o)}`, 'warning');
  sim.refreshTasks();
  return true;
}

/** Tirage quotidien (07:00) des pannes et des arrêts saisonniers. */
export function dailyOuvrages(sim) {
  const s = sim.s;
  const season = sim.season();
  for (const o of s.ouvrages) {
    if (!o.managed) continue;
    if (o.offToday) { o.offToday = false; if (o.state === 'off') setOuvrageState(sim, o, 'ok'); }
    if (o.state === 'broken') continue;
    if (sim.rng.next() < breakProbability(sim, o)) { breakOuvrage(sim, o, drawSeverity(sim)); continue; }
    if (o.saisonnier && season.dry && sim.rng.next() < MCONST.SEASONAL_OFF_P) {
      o.offToday = true;
      setOuvrageState(sim, o, 'off');
    }
  }
}

/** Réparation terminée (travail achevé sur place). */
export function finishRepair(sim, o, taskId) {
  const s = sim.s;
  const r = o.repair;
  if (!r) return;
  r.status = 'terminee';
  r.doneAt = s.t;
  const hours = (s.t - r.reportedAt) / MCONST.HOUR_S;
  s.stats.repairs += 1;
  s.stats.repairHours += hours;
  o.lastCare = s.t;
  setOuvrageState(sim, o, 'ok');
  if (hours < 24) sim.adjustVillagesOf(o, MCONST.SAT_FAST_REPAIR);
  sim.bus.emit(MEV.REPAIR_DONE, { taskId, ouvrageId: o.id, hours });
  sim.refreshTasks();
}

export function validateRepair(sim, o, how) {
  const r = o.repair;
  if (!r || r.status !== 'terminee' || r.validated) return false;
  r.validated = how;
  r.status = 'validee';
  sim.s.stats.validated += 1;
  if (how === 'sup') sim.adjustVillagesOf(o, MCONST.SAT_SUP_VALIDATE);
  sim.touch();
  sim.refreshTasks();
  return true;
}

/** Contrôle horaire : une réparation non validée sous 3 jours peut lâcher à nouveau. */
export function checkRebreaks(sim) {
  const s = sim.s;
  for (const o of s.ouvrages) {
    const r = o.repair;
    if (!r || r.rebreakChecked || !r.doneAt) continue;
    if (s.t - r.doneAt < MCONST.VALIDATE_DAYS * MCONST.DAY_S) continue;
    r.rebreakChecked = true;
    const p = r.validated === 'sup' ? 0 : (r.validated === 'remote' ? MCONST.REBREAK_REMOTE_P : MCONST.REBREAK_P);
    if (p && sim.rng.next() < p) {
      s.stats.rebreaks += 1;
      o.repair = null;
      breakOuvrage(sim, o, 0);
    } else if (r.status === 'validee' || r.validated) {
      o.repair = null;
    } else {
      r.status = 'validee_tacite';
      o.repair = null;
    }
    sim.refreshTasks();
  }
}

export function preventiveDone(sim, o) {
  const s = sim.s;
  o.preventiveUntil = s.t + MCONST.PREVENTIVE_DAYS * MCONST.DAY_S;
  o.lastCare = s.t;
  o.preventiveWanted = false;
  s.stats.preventive += 1;
  sim.adjustVillagesOf(o, MCONST.SAT_PREVENTIVE);
  sim.touch();
  sim.refreshTasks();
}

export function partsFor(severity) {
  return { kind: MCONST.PART_KIND[severity], qty: MCONST.PART_QTY[severity] };
}
