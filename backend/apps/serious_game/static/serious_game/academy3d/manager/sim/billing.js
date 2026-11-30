// Facturation : émission, échéances, paiements, impayés, coupures, remises en eau, SMS (spec §3.2). Sans three.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { PT } from 'a3d/manager/sim/World.js';
import { income, spend } from 'a3d/manager/sim/economy.js';

const UNPAID = (st) => st === PT.DUE || st === PT.ARREARS || st === PT.CUT;

export function deadline(kind) { return MCONST.GROUP_DEADLINE[kind] || 30; }

function roundUp100(x) { return Math.ceil(x / 100) * 100; }

function reluctantShare(sim, g) {
  const v = sim.villageById(g.village);
  return MCONST.RELUCTANT_K * (1 - (v ? v.sat : MCONST.SAT_DEFAULT) / 100);
}

function relFactor(g, i) { return g.rel && g.rel[i] ? MCONST.RELUCTANT_FACTOR : 1; }

function baseAmount(sim, g) {
  if (g.billing === 'forfait') return MCONST.FORFAIT_AR[g.kind] || 25000;
  const median = MCONST.VOLUME_AR[g.kind] || MCONST.VOLUME_AR.bp;
  if (g.kind === 'bp') {
    const x = median * Math.exp(MCONST.VOLUME_SIGMA * sim.rng.normal());
    return Math.min(MCONST.VOLUME_MAX, Math.max(MCONST.VOLUME_MIN, x));
  }
  const x = median * Math.exp(0.35 * sim.rng.normal());
  return Math.min(median * 2, Math.max(median * 0.5, x));
}

/** Jour 1 à 06:00 : impayés reportés, nouvelles factures pour les groupes gérés. */
export function issueInvoices(sim) {
  const s = sim.s;
  const season = sim.season();
  let count = 0, total = 0;
  for (const g of s.groups) {
    const managed = s.ouvrages[g.o].managed;
    if (!g.base) g.base = new Array(g.count).fill(0);
    if (!g.cur) g.cur = new Array(g.count).fill(0);
    for (let i = 0; i < g.count; i++) {
      if (g.st[i] === PT.DUE) g.st[i] = PT.ARREARS;
      g.cur[i] = 0;
      if (!managed || g.st[i] === PT.CUT || g.st[i] === PT.RESTORE) continue;
      if (!g.base[i]) g.base[i] = baseAmount(sim, g);
      const demand = g.billing === 'volume' ? season.demand : 1;
      const amount = roundUp100(g.base[i] * demand);
      g.cur[i] = amount;
      if (!g.rel) g.rel = new Array(g.count).fill(0);
      g.rel[i] = sim.rng.next() < reluctantShare(sim, g) ? 1 : 0;
      g.amounts[i] = (g.st[i] === PT.ARREARS ? g.amounts[i] : 0) + amount;
      if (g.st[i] !== PT.ARREARS) g.st[i] = PT.DUE;
      count++; total += amount;
      s.month.billedByKind[g.kind] = (s.month.billedByKind[g.kind] || 0) + amount;
    }
    refreshGroupState(sim, g);
  }
  s.month.billed += total;
  s.month.invoices += count;
  s.totals.billed = (s.totals.billed || 0) + total;
  sim.bus.emit(MEV.INVOICES_ISSUED, { count, total });
}

/** Factures du mois en cours pour un ouvrage repris en cours de mois. */
export function issueGroupInvoices(sim, o) {
  const s = sim.s;
  const season = sim.season();
  let count = 0, total = 0;
  for (const gi of o.groups) {
    const g = s.groups[gi];
    for (let i = 0; i < g.count; i++) {
      if (g.st[i] !== PT.NONE && g.st[i] !== PT.PAID) continue;
      if (!g.base[i]) g.base[i] = baseAmount(sim, g);
      const amount = roundUp100(g.base[i] * (g.billing === 'volume' ? season.demand : 1));
      g.cur[i] = amount; g.amounts[i] = amount; g.st[i] = PT.DUE;
      if (!g.rel) g.rel = new Array(g.count).fill(0);
      g.rel[i] = sim.rng.next() < reluctantShare(sim, g) ? 1 : 0;
      count++; total += amount;
      s.month.billedByKind[g.kind] = (s.month.billedByKind[g.kind] || 0) + amount;
    }
    refreshGroupState(sim, g);
  }
  s.month.billed += total;
  s.month.invoices += count;
  s.totals.billed = (s.totals.billed || 0) + total;
  if (count) sim.bus.emit(MEV.INVOICES_ISSUED, { count, total });
}

export function refreshGroupState(sim, g) {
  const day = sim.date().day;
  let state = 'none', cut = false, restore = false, overdue = false, due = false, paid = false;
  const dl = deadline(g.kind);
  for (let i = 0; i < g.count; i++) {
    const st = g.st[i];
    if (st === PT.CUT) cut = true;
    else if (st === PT.RESTORE) restore = true;
    else if (st === PT.ARREARS || (st === PT.DUE && day > dl)) overdue = true;
    else if (st === PT.DUE) due = true;
    else if (st === PT.PAID) paid = true;
  }
  if (cut) state = 'cut_off';
  else if (restore) state = 'restore_pending';
  else if (overdue) state = 'overdue';
  else if (due) state = 'due';
  else if (paid) state = 'paid';
  if (state !== g.state) {
    g.state = state;
    sim.touch();
    sim.bus.emit(MEV.GROUP_STATE, { groupId: g.id, state });
  }
}

function markPaid(sim, g, i, via, unit) {
  const s = sim.s;
  const amount = g.amounts[i];
  s.month.paid += g.cur[i] || 0;
  s.month.paidByKind[g.kind] = (s.month.paidByKind[g.kind] || 0) + (g.cur[i] || 0);
  if (g.st[i] === PT.CUT) { g.st[i] = PT.RESTORE; g.restoreSince[i] = s.t; } else g.st[i] = PT.PAID;
  g.amounts[i] = 0;
  g.cur[i] = 0;
  if (unit && via === 'visite') unit.cash += amount;
  else income(sim, amount, via === 'mvola' ? 'Paiement MVola' : 'Paiement au bureau', 'recette');
  sim.bus.emit(MEV.PAYMENT, { groupId: g.id, amount, via });
  return amount;
}

function spontaneousP(sim, g, st, day) {
  const s = sim.s;
  const village = sim.villageById(g.village);
  const S = village ? village.sat : MCONST.SAT_DEFAULT;
  let P = Math.min(MCONST.P_SPONT_MAX, Math.max(0, MCONST.P_SPONT_BASE + MCONST.P_SPONT_K * S / 100));
  P *= sim.season().capacity * (s.policies.sms ? MCONST.SMS_BONUS : 1);
  P = Math.min(0.95, P);
  const dl = deadline(g.kind);
  const daily = 1 - Math.pow(1 - P, 1 / dl);
  if (st === PT.CUT) return MCONST.P_AFTER_CUT;
  if (st === PT.ARREARS) return (daily / 3) * MCONST.ARREARS_EFFICIENCY;
  return day <= dl ? daily : daily / 3;
}

/** Tirage quotidien (12:00) des paiements spontanés (bureau ou MVola). */
export function dailyPayments(sim) {
  const s = sim.s;
  const day = sim.date().day;
  for (const g of s.groups) {
    if (!s.ouvrages[g.o].managed) continue;
    let changed = false;
    for (let i = 0; i < g.count; i++) {
      const st = g.st[i];
      if (!UNPAID(st)) continue;
      if (sim.rng.next() < spontaneousP(sim, g, st, day) * relFactor(g, i)) {
        markPaid(sim, g, i, sim.rng.next() < MCONST.MVOLA_SHARE ? 'mvola' : 'bureau', null);
        changed = true;
      }
    }
    if (changed) refreshGroupState(sim, g);
  }
}

/** Rappels SMS à J-3 et J-1 (08:00), 50 Ar par rappel. */
export function smsReminders(sim) {
  const s = sim.s;
  if (!s.policies.sms) return;
  const day = sim.date().day;
  let n = 0;
  for (const g of s.groups) {
    if (!s.ouvrages[g.o].managed) continue;
    const dl = deadline(g.kind);
    if (day !== dl - 3 && day !== dl - 1) continue;
    for (let i = 0; i < g.count; i++) if (g.st[i] === PT.DUE) n++;
  }
  if (n) spend(sim, n * MCONST.SMS_COST, `Rappels SMS (${n})`, 'sms');
}

/** Points recouvrables lors d'une visite dans un village. */
export function collectablePoints(sim, villageId) {
  const s = sim.s;
  const out = [];
  for (let gi = 0; gi < s.groups.length; gi++) {
    const g = s.groups[gi];
    if (g.village !== villageId || !s.ouvrages[g.o].managed) continue;
    for (let i = 0; i < g.count; i++) {
      if (UNPAID(g.st[i]) && s.t - g.lastVisit[i] >= MCONST.REVISIT_DAYS * MCONST.DAY_S) out.push(gi, i);
    }
  }
  return out; // paires [gi, i] aplaties
}

export function collectWorkHours(sim, villageId) {
  const n = collectablePoints(sim, villageId).length / 2;
  return Math.min(MCONST.COLLECT_MAX_H, Math.max(0.25, n * MCONST.COLLECT_MIN_PER_INVOICE / 60));
}

/** Fin d'une visite de recouvrement : tirage par facture. Renvoie le montant encaissé. */
export function collectVisit(sim, unit, villageId) {
  const s = sim.s;
  const pts = collectablePoints(sim, villageId);
  const village = sim.villageById(villageId);
  const S = village ? village.sat : MCONST.SAT_DEFAULT;
  const day = sim.date().day;
  const mvola = unit.equipment.includes('mvola');
  let total = 0;
  const touched = new Set();
  for (let k = 0; k < pts.length; k += 2) {
    const g = s.groups[pts[k]], i = pts[k + 1];
    const st = g.st[i];
    const overdue = st !== PT.DUE || day > deadline(g.kind);
    let p = MCONST.P_VISIT_BASE + MCONST.P_VISIT_K * S / 100 + (overdue ? MCONST.VISIT_OVERDUE_BONUS : 0)
      + (mvola ? MCONST.VISIT_MVOLA_BONUS : 0) + MCONST.VISIT_SKILL_BONUS * unit.skills.rec;
    p = Math.min(MCONST.P_VISIT_MAX, Math.max(MCONST.P_VISIT_MIN, p));
    if (st === PT.ARREARS) p *= MCONST.ARREARS_EFFICIENCY;
    p *= relFactor(g, i);
    g.lastVisit[i] = s.t;
    touched.add(g);
    if (sim.rng.next() < p) total += markPaid(sim, g, i, mvola ? 'mvola' : 'visite', unit);
  }
  for (const g of touched) refreshGroupState(sim, g);
  return total;
}

/** Points coupables d'un groupe : impayés au-delà de l'échéance + 7 jours, ou reportés. */
export function cuttablePoints(sim, g) {
  if (!MCONST.GROUP_CUTTABLE[g.kind]) return 0;
  const day = sim.date().day;
  let n = 0;
  for (let i = 0; i < g.count; i++) {
    if (g.st[i] === PT.ARREARS || (g.st[i] === PT.DUE && day > deadline(g.kind) + MCONST.CUT_AFTER_DAYS)) n++;
  }
  return n;
}

export function cutGroup(sim, g) {
  if (!MCONST.GROUP_CUTTABLE[g.kind]) return 0;
  const day = sim.date().day;
  let n = 0;
  for (let i = 0; i < g.count; i++) {
    if (g.st[i] === PT.ARREARS || (g.st[i] === PT.DUE && day > deadline(g.kind) + MCONST.CUT_AFTER_DAYS)) {
      g.st[i] = PT.CUT; n++;
    }
  }
  if (n) {
    sim.s.stats.cuts += n;
    sim.cutPenalty(g, n);
    refreshGroupState(sim, g);
  }
  return n;
}

export function restoreGroup(sim, g) {
  const s = sim.s;
  let n = 0, late = false;
  for (let i = 0; i < g.count; i++) {
    if (g.st[i] !== PT.RESTORE) continue;
    if (s.t - g.restoreSince[i] > MCONST.LATE_RESTORE_H * MCONST.HOUR_S) late = true;
    g.st[i] = PT.PAID; n++;
  }
  if (n) {
    s.stats.restores += 1;
    if (late) s.stats.late_restores += 1;
    refreshGroupState(sim, g);
  }
  return n;
}

export function restorePendingCount(g) {
  let n = 0;
  for (let i = 0; i < g.count; i++) if (g.st[i] === PT.RESTORE) n++;
  return n;
}

/** Montant restant dû (factures courantes + impayés). */
export function unpaidTotal(sim) {
  let total = 0;
  for (const g of sim.s.groups) {
    if (!sim.s.ouvrages[g.o].managed) continue;
    for (let i = 0; i < g.count; i++) if (UNPAID(g.st[i])) total += g.amounts[i];
  }
  return total;
}

export function recoveryPct(month, kinds = null) {
  if (!kinds) return month.billed ? (100 * month.paid) / month.billed : 0;
  let billed = 0, paid = 0;
  for (const k of kinds) { billed += month.billedByKind[k] || 0; paid += month.paidByKind[k] || 0; }
  return billed ? (100 * paid) / billed : null;
}
