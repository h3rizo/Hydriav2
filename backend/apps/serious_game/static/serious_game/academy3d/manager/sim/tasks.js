// Tâches générées par la simulation, priorités et « envoyer le plus proche » (spec §3.9). Sans three.
// La liste s.tasks n'est jamais réallouée : une tâche résolue reçoit removed = true.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { collectablePoints, cuttablePoints, restorePendingCount, deadline } from 'a3d/manager/sim/billing.js';
import { PT } from 'a3d/manager/sim/World.js';

const clamp100 = (x) => Math.max(0, Math.min(100, Math.round(x)));

function desiredTasks(sim) {
  const s = sim.s;
  const out = new Map();
  const H = MCONST.HOUR_S;
  s.ouvrages.forEach((o, oi) => {
    if (!o.managed) return;
    if (o.state === 'broken' && o.repair) {
      const waitH = (s.t - o.repair.reportedAt) / H;
      const pop = sim.ouvragePopulation(oi);
      out.set(`REPAIR:${oi}`, {
        type: 'REPAIR', ouvrage: oi, village: o.village,
        priority: clamp100(MCONST.PRIORITY.REPAIR + 10 * o.repair.sev + waitH + 0.05 * pop / 10),
      });
    } else if (o.repair && o.repair.status === 'terminee' && !o.repair.validated) {
      out.set(`VALIDATE:${oi}`, { type: 'VALIDATE', ouvrage: oi, village: o.village, priority: MCONST.PRIORITY.VALIDATE });
    } else if (o.state === 'ok' && s.t >= o.preventiveUntil
      && (o.preventiveWanted || s.t - o.lastCare > MCONST.PREVENTIVE_SUGGEST_DAYS * MCONST.DAY_S)) {
      out.set(`PREVENTIVE:${oi}`, { type: 'PREVENTIVE', ouvrage: oi, village: o.village, priority: MCONST.PRIORITY.PREVENTIVE });
    }
  });
  const day = sim.date().day;
  const villageDue = new Map();
  s.groups.forEach((g, gi) => {
    if (!s.ouvrages[g.o].managed) return;
    const pending = restorePendingCount(g);
    if (pending) {
      let oldest = s.t;
      for (let i = 0; i < g.count; i++) if (g.st[i] === PT.RESTORE) oldest = Math.min(oldest, g.restoreSince[i]);
      out.set(`RESTORE:${gi}`, {
        type: 'RESTORE', group: gi, village: g.village,
        priority: clamp100(MCONST.PRIORITY.RESTORE + 2 * (s.t - oldest) / H),
      });
    }
    if (cuttablePoints(sim, g)) {
      out.set(`CUT:${gi}`, { type: 'CUT', group: gi, village: g.village, priority: MCONST.PRIORITY.CUT });
    }
    const dl = deadline(g.kind);
    let due = 0, urgent = false;
    for (let i = 0; i < g.count; i++) {
      const st = g.st[i];
      if (st === PT.DUE || st === PT.ARREARS || st === PT.CUT) {
        due += g.amounts[i];
        if (st === PT.DUE && dl - day <= 2 && dl - day >= 0) urgent = true;
      }
    }
    if (due) {
      const cur = villageDue.get(g.village) || { due: 0, urgent: false };
      cur.due += due; cur.urgent = cur.urgent || urgent;
      villageDue.set(g.village, cur);
    }
  });
  for (const [vid, info] of villageDue) {
    if (!collectablePoints(sim, vid).length) continue;
    out.set(`COLLECT:${vid}`, {
      type: 'COLLECT', village: vid,
      priority: clamp100(MCONST.PRIORITY.COLLECT + (info.urgent ? 40 : 0) + 0.00002 * info.due),
    });
  }
  for (const u of s.units) {
    if (!u.removed && u.cash >= MCONST.CASH_ALERT) {
      out.set(`DEPOSIT:${u.id}`, { type: 'DEPOSIT', unit: u.id, village: s.bureau, priority: MCONST.PRIORITY.DEPOSIT });
    }
  }
  return out;
}

export function refreshTasks(sim) {
  const s = sim.s;
  const desired = desiredTasks(sim);
  const live = new Map();
  for (const task of s.tasks) if (!task.removed) live.set(task.key, task);
  for (const [key, task] of live) {
    const d = desired.get(key);
    if (d) {
      if (task.priority !== d.priority) { task.priority = d.priority; sim.touch(); }
      continue;
    }
    task.removed = true;
    task.assigned.length = 0;
    sim.touch();
    sim.bus.emit(MEV.TASK_DONE, { id: task.id });
  }
  for (const [key, d] of desired) {
    if (live.has(key)) continue;
    const task = {
      id: `t${s.nextTaskId++}`, key, type: d.type, ouvrage: d.ouvrage ?? null, group: d.group ?? null,
      unit: d.unit ?? null, village: d.village, priority: d.priority, assigned: [], removed: false, createdAt: s.t,
    };
    // Réutilise un emplacement libéré pour ne pas faire grossir le tableau sans limite.
    const slot = s.tasks.findIndex((x) => x.removed && !x.assigned.length && s.t - x.createdAt > MCONST.DAY_S);
    if (slot >= 0 && s.tasks.length > 200) s.tasks[slot] = task; else s.tasks.push(task);
    sim.touch();
    sim.bus.emit(MEV.TASK_NEW, { id: task.id });
  }
}

export function canDo(unit, type) { return MCONST.ROLES[unit.role].can.includes(type); }

/** Unité capable la plus proche (en temps de trajet) ; les unités libres passent avant les occupées. */
export function nearestUnit(sim, task, { idleOnly = false } = {}) {
  let best = null, bestScore = Infinity;
  for (const u of sim.s.units) {
    if (u.removed || !canDo(u, task.type)) continue;
    if (task.type === 'DEPOSIT' && u.id !== task.unit) continue;
    const busy = !!u.task;
    if (idleOnly && busy) continue;
    const from = u.place ? { village: u.place } : (u.dest ? { village: u.dest } : null);
    if (!from) continue;
    const secs = sim.router.seconds(from, { village: task.village }, sim.travelOpts(u));
    if (!Number.isFinite(secs)) continue;
    const score = secs + (busy ? 12 * MCONST.HOUR_S : 0);
    if (score < bestScore) { bestScore = score; best = u; }
  }
  return best;
}

export function taskById(sim, id) { return sim.s.tasks.find((t) => t.id === id && !t.removed) || null; }
