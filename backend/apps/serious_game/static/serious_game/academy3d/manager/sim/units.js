// Unités : déplacement le long des routes, exécution des tâches, pièces, argent, heures sup (spec §3.4). Sans three.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { isWorkHour } from 'a3d/manager/sim/calendar.js';
import { collectVisit, collectWorkHours, cutGroup, restoreGroup } from 'a3d/manager/sim/billing.js';
import { finishRepair, preventiveDone, validateRepair } from 'a3d/manager/sim/ouvrages.js';
import { income, spend, inOverdraft } from 'a3d/manager/sim/economy.js';
import { canDo } from 'a3d/manager/sim/tasks.js';

export function profileOf(unit) {
  if (unit.equipment.includes('moto')) return 'moto';
  if (unit.equipment.includes('velo')) return 'velo';
  return 'pied';
}

export function carryCapacity(unit) {
  if (unit.equipment.includes('moto')) return MCONST.CARRY_MOTO;
  if (unit.equipment.includes('sac')) return MCONST.CARRY_BAG;
  return MCONST.CARRY_BASE;
}

function partsCarried(unit) { return unit.parts.petit + unit.parts.pieces + unit.parts.gros; }

// ---------------------------------------------------------------------------
// Déplacements
// ---------------------------------------------------------------------------

function pathIndexAt(path, prog) {
  const times = path.times;
  let i = 0;
  while (i < times.length - 1 && times[i + 1] <= prog) i++;
  return i;
}

function placeUnitOnPath(unit) {
  const p = unit.path;
  const i = pathIndexAt(p, unit.prog);
  if (i >= p.pts.length - 1) { unit.x = p.pts[p.pts.length - 1][0]; unit.z = p.pts[p.pts.length - 1][1]; return; }
  const t0 = p.times[i], t1 = p.times[i + 1];
  const f = t1 > t0 ? Math.min(1, Math.max(0, (unit.prog - t0) / (t1 - t0))) : 1;
  const [x0, z0] = p.pts[i], [x1, z1] = p.pts[i + 1];
  unit.x = x0 + (x1 - x0) * f;
  unit.z = z0 + (z1 - z0) * f;
  if (x1 !== x0 || z1 !== z0) unit.heading = Math.atan2(x1 - x0, z1 - z0);
}

/** Lance un déplacement vers un village ; renvoie false si aucun chemin. */
export function travelTo(sim, unit, villageId) {
  const opts = sim.travelOpts(unit);
  let route;
  if (unit.place) {
    route = sim.router.route({ village: unit.place }, { village: villageId }, opts);
    if (!route) return false;
  } else if (unit.path) {
    // Déjà en route : on continue jusqu'au prochain carrefour puis on repart de là.
    const p = unit.path;
    let k = pathIndexAt(p, unit.prog) + 1;
    while (k < p.nodes.length && p.nodes[k] < 0) k++;
    if (k >= p.nodes.length) {
      route = sim.router.route({ village: unit.dest }, { village: villageId }, opts);
      if (!route) return false;
      const tail = p.times[p.times.length - 1] - unit.prog;
      route = prefixRoute(unit, p, p.pts.length - 1, tail, route);
    } else {
      const next = sim.router.route({ node: p.nodes[k] }, { village: villageId }, opts);
      if (!next) return false;
      route = prefixRoute(unit, p, k, p.times[k] - unit.prog, next);
    }
  } else {
    return false;
  }
  unit.path = { pts: route.pts, times: route.times, nodes: route.nodes, roadM: route.roadM };
  unit.prog = 0;
  unit.dest = villageId;
  unit.place = null;
  unit.state = 'moving';
  sim.touch();
  if (route.seconds === 0) arrive(sim, unit);
  return true;
}

function prefixRoute(unit, p, k, prefixSecs, next) {
  const pts = [[unit.x, unit.z]], times = [0], nodes = [-1];
  const base = unit.prog;
  for (let i = pathIndexAt(p, base) + 1; i <= k; i++) { pts.push(p.pts[i]); times.push(p.times[i] - base); nodes.push(p.nodes[i]); }
  for (let i = 1; i < next.pts.length; i++) { pts.push(next.pts[i]); times.push(prefixSecs + next.times[i]); nodes.push(next.nodes[i]); }
  return { pts, times, nodes, seconds: times[times.length - 1], roadM: next.roadM };
}

function arrive(sim, unit) {
  const s = sim.s;
  const roadKm = (unit.path?.roadM || 0) / 1000;
  if (profileOf(unit) === 'moto' && roadKm > 0) spend(sim, Math.round(roadKm * MCONST.FUEL_AR_KM), 'Carburant moto', 'carburant');
  unit.km += roadKm;
  unit.place = unit.dest;
  unit.path = null;
  unit.prog = 0;
  const v = sim.router.villages.get(unit.place);
  if (v) { unit.x = v.x; unit.z = v.z; }
  unit.state = 'idle';
  sim.touch();
  sim.bus.emit(MEV.UNIT_ARRIVED, { unitId: unit.id, target: unit.place });
  if (unit.place === s.bureau && unit.cash > 0) deposit(sim, unit);
  onArrive(sim, unit);
}

export function deposit(sim, unit) {
  const amount = unit.cash;
  if (amount <= 0) return;
  unit.cash = 0;
  income(sim, amount, `Dépôt ${unit.name}`, 'recette');
  sim.s.stats.deposits += 1;
  sim.bus.emit(MEV.DEPOSIT, { unitId: unit.id, amount });
  sim.refreshTasks();
}

// ---------------------------------------------------------------------------
// Tâches
// ---------------------------------------------------------------------------

/** Affecte une tâche (ou la met en file). Renvoie {ok} ou {ok:false, error}. */
export function assignTask(sim, unit, task, queue = false) {
  if (!canDo(unit, task.type)) return { ok: false, error: 'role' };
  if (task.type === 'DEPOSIT' && task.unit !== unit.id) return { ok: false, error: 'role' };
  if (queue && unit.task) {
    unit.queue.push({ task: task.id });
    return { ok: true, queued: true };
  }
  if (unit.task) releaseTask(sim, unit);
  unit.queue.length = queue ? unit.queue.length : 0;
  return startTask(sim, unit, task);
}

function startTask(sim, unit, task) {
  const s = sim.s;
  if (task.type === 'REPAIR') {
    const o = s.ouvrages[task.ouvrage];
    const r = o.repair;
    if (!r) return { ok: false, error: 'tache_terminee' };
    const missing = r.need - r.onSite - r.transit;
    if (missing > 0) {
      // Bon de livraison : l'unité apporte ce qu'elle porte déjà, puis retire au magasin ce qui manque (dans sa capacité).
      const fromInv = Math.min(unit.parts[r.kind], missing);
      const room = Math.max(0, carryCapacity(unit) - partsCarried(unit));
      const available = Math.max(0, s.stock[r.kind] - s.reserved[r.kind]);
      const pick = Math.min(missing - fromInv, room, available);
      if (fromInv + pick === 0) return { ok: false, error: available ? 'portage' : 'pieces_manquantes' };
      unit.bring = { o: task.ouvrage, n: fromInv + pick, pick };
      r.transit += fromInv + pick;
      if (r.status === 'signalee') r.status = 'planifiee';
      if (pick > 0) {
        s.reserved[r.kind] += pick;
        unit.task = task.id;
        if (!task.assigned.includes(unit.id)) task.assigned.push(unit.id);
        unit.step = 'pickup';
        if (!travelTo(sim, unit, s.bureau)) { cancelTask(sim, unit); return { ok: false, error: 'chemin' }; }
        sim.touch();
        return { ok: true };
      }
    }
    if (r.status === 'signalee') r.status = 'planifiee';
  }
  unit.task = task.id;
  if (!task.assigned.includes(unit.id)) task.assigned.push(unit.id);
  unit.step = 'travel';
  const dest = task.type === 'DEPOSIT' ? s.bureau : task.village;
  if (!travelTo(sim, unit, dest)) { cancelTask(sim, unit); return { ok: false, error: 'chemin' }; }
  sim.touch();
  return { ok: true };
}

function onArrive(sim, unit) {
  const s = sim.s;
  if (unit.step === 'move') { unit.step = null; nextOrIdle(sim, unit); return; }
  if (!unit.task) { nextOrIdle(sim, unit); return; }
  const task = s.tasks.find((t) => t.id === unit.task);
  if (!task || task.removed) { finishTask(sim, unit); return; }
  if (unit.step === 'pickup') {
    const o = s.ouvrages[task.ouvrage];
    if (o.repair && unit.bring) {
      const kind = o.repair.kind;
      const take = Math.min(unit.bring.pick, s.stock[kind]);
      s.stock[kind] -= take;
      s.reserved[kind] = Math.max(0, s.reserved[kind] - unit.bring.pick);
      unit.parts[kind] += take;
      const short = unit.bring.pick - take;
      unit.bring.n -= short; o.repair.transit -= short; unit.bring.pick = 0;
    }
    unit.step = 'travel';
    if (!travelTo(sim, unit, task.village)) cancelTask(sim, unit);
    return;
  }
  // Arrivé sur place : début du travail.
  unit.step = 'work';
  unit.state = 'working';
  switch (task.type) {
    case 'REPAIR': {
      const o = s.ouvrages[task.ouvrage];
      if (o.repair) {
        o.repair.status = 'en_cours';
        if (unit.bring && unit.bring.o === task.ouvrage) {
          const n = Math.min(unit.bring.n, unit.parts[o.repair.kind]);
          unit.parts[o.repair.kind] -= n;
          o.repair.onSite += n;
          o.repair.transit = Math.max(0, o.repair.transit - unit.bring.n);
          unit.bring = null;
        }
      }
      break;
    }
    case 'COLLECT': unit.workLeft = collectWorkHours(sim, task.village); break;
    case 'CUT': unit.workLeft = MCONST.CUT_WORK_H; break;
    case 'RESTORE': unit.workLeft = MCONST.RESTORE_WORK_H; break;
    case 'PREVENTIVE': unit.workLeft = MCONST.PREVENTIVE_WORK_H; break;
    case 'VALIDATE': unit.workLeft = MCONST.VALIDATE_WORK_H; break;
    case 'DEPOSIT': unit.workLeft = 0; break;
    default: unit.workLeft = 0.5;
  }
  sim.touch();
}

function workRate(sim, unit, type) {
  let rate = 1;
  if (type === 'REPAIR' || type === 'PREVENTIVE') {
    rate /= (1 - MCONST.REPAIR_SKILL * unit.skills.rep);
    if (unit.equipment.includes('outils')) rate /= MCONST.TOOLBOX_FACTOR;
    if (sim.s.bonuses.includes('formation')) rate *= 1.1;
  }
  if (sim.season().rain && !unit.equipment.includes('impermeable')) rate /= MCONST.RAIN_WORK_PENALTY;
  if (inOverdraft(sim)) rate *= MCONST.OVERDRAFT_SPEED;
  return rate;
}

function repairWorkers(sim, task) {
  const s = sim.s;
  const out = [];
  for (const id of task.assigned) {
    const u = s.units.find((x) => x.id === id);
    if (u && !u.removed && u.task === task.id && u.step === 'work' && u.place === task.village) out.push(u);
  }
  return out;
}

function workStep(sim, unit, dt) {
  const s = sim.s;
  const task = s.tasks.find((t) => t.id === unit.task);
  if (!task || task.removed) { finishTask(sim, unit); return; }
  if (task.type === 'REPAIR') {
    const o = s.ouvrages[task.ouvrage];
    if (!o.repair || o.state !== 'broken') { finishTask(sim, unit); return; }
    const workers = repairWorkers(sim, task);
    const hasSup = workers.some((u) => u.role === 'sup');
    const techs = workers.filter((u) => u.role === 'tech').length;
    if (o.repair.onSite < o.repair.need) { unit.state = 'waiting'; return; } // pièces pas encore toutes sur place
    let rate = workRate(sim, unit, 'REPAIR');
    if (o.repair.sev === 2) {
      if (!hasSup && techs < 2) { unit.state = 'waiting'; return; }
      if (!hasSup) rate /= (MCONST.MAJOR_TWO_TECHS * techs);
    }
    if (hasSup && unit.role === 'tech') rate *= MCONST.SUP_AURA;
    unit.state = 'working';
    o.repair.workLeft -= rate * dt / MCONST.HOUR_S;
    if (o.repair.workLeft <= 0) {
      for (const w of workers) {
        w.done.rep += 1;
        if (w.done.rep % MCONST.SKILL_STEP === 0) w.skills.rep = Math.min(MCONST.SKILL_MAX, w.skills.rep + 1);
      }
      finishRepair(sim, o, task.id);
      for (const w of workers) if (w !== unit) finishTask(sim, w);
      finishTask(sim, unit);
    }
    return;
  }
  unit.workLeft -= workRate(sim, unit, task.type) * dt / MCONST.HOUR_S;
  if (unit.workLeft > 0) return;
  switch (task.type) {
    case 'COLLECT':
      collectVisit(sim, unit, task.village);
      unit.done.rec += 1;
      if (unit.done.rec % MCONST.SKILL_STEP === 0) unit.skills.rec = Math.min(MCONST.SKILL_MAX, unit.skills.rec + 1);
      break;
    case 'CUT': cutGroup(sim, s.groups[task.group]); break;
    case 'RESTORE': restoreGroup(sim, s.groups[task.group]); break;
    case 'PREVENTIVE': {
      const o = s.ouvrages[task.ouvrage];
      if (o.state === 'ok') preventiveDone(sim, o);
      break;
    }
    case 'VALIDATE': validateRepair(sim, s.ouvrages[task.ouvrage], unit.role === 'sup' ? 'sup' : 'remote'); break;
    case 'DEPOSIT': if (unit.cash > 0) deposit(sim, unit); break;
    default: break;
  }
  finishTask(sim, unit);
}

function releaseTask(sim, unit) {
  const task = sim.s.tasks.find((t) => t.id === unit.task);
  if (task) {
    const i = task.assigned.indexOf(unit.id);
    if (i >= 0) task.assigned.splice(i, 1);
    if (task.type === 'REPAIR' && unit.bring) {
      const o = sim.s.ouvrages[task.ouvrage];
      if (o.repair) {
        if (unit.bring.pick > 0) sim.s.reserved[o.repair.kind] = Math.max(0, sim.s.reserved[o.repair.kind] - unit.bring.pick);
        o.repair.transit = Math.max(0, o.repair.transit - unit.bring.n);
      }
      unit.bring = null; // pièces déjà portées : elles restent dans l'inventaire de l'unité
    }
  }
  unit.task = null;
  unit.step = null;
  unit.workLeft = 0;
}

export function cancelTask(sim, unit) {
  releaseTask(sim, unit);
  if (unit.state === 'working' || unit.state === 'waiting') unit.state = 'idle';
  sim.touch();
}

function finishTask(sim, unit) {
  releaseTask(sim, unit);
  unit.state = unit.path ? 'moving' : 'idle';
  sim.touch();
  sim.refreshTasks();
  nextOrIdle(sim, unit);
}

function nextOrIdle(sim, unit) {
  while (unit.queue.length) {
    const next = unit.queue.shift();
    if (next.task) {
      const task = sim.s.tasks.find((t) => t.id === next.task && !t.removed);
      if (task && startTask(sim, unit, task).ok) return;
    } else if (next.village) {
      unit.step = 'move';
      if (travelTo(sim, unit, next.village)) return;
    }
  }
  if (!unit.path) {
    unit.state = 'idle';
    sim.bus.emit(MEV.UNIT_IDLE, { unitId: unit.id });
  }
}

export function moveUnit(sim, unit, villageId, queue = false) {
  if (queue && (unit.task || unit.path)) { unit.queue.push({ village: villageId }); return { ok: true, queued: true }; }
  if (unit.task) releaseTask(sim, unit);
  unit.queue.length = 0;
  unit.step = 'move';
  if (!travelTo(sim, unit, villageId)) { unit.step = null; return { ok: false, error: 'chemin' }; }
  return { ok: true };
}

// ---------------------------------------------------------------------------
// Pas de simulation
// ---------------------------------------------------------------------------

export function stepUnits(sim, dt) {
  const s = sim.s;
  const hour = sim.date().hour;
  const work = isWorkHour(hour);
  const speed = inOverdraft(sim) ? MCONST.OVERDRAFT_SPEED : 1;
  for (const unit of s.units) {
    if (unit.removed) continue;
    if (unit.arriveAt > s.t) continue; // recrue pas encore arrivée
    if (!work && !unit.overtime) continue;
    const active = unit.path || unit.step === 'work';
    if (!work && unit.overtime && active) {
      unit.otSec = (unit.otSec || 0) + dt;
      if (unit.otSec >= MCONST.HOUR_S) { unit.otSec -= MCONST.HOUR_S; spend(sim, MCONST.OVERTIME_AR_H, `Heures sup ${unit.name}`, 'heures_sup'); }
    }
    if (unit.path) {
      unit.prog += dt * speed;
      const total = unit.path.times[unit.path.times.length - 1];
      if (unit.prog >= total) arrive(sim, unit);
      else placeUnitOnPath(unit);
    } else if (unit.step === 'work') {
      workStep(sim, unit, dt);
    }
  }
}

/** Minuit : écart de caisse pour l'argent gardé la nuit. */
export function nightCashLoss(sim) {
  for (const u of sim.s.units) {
    if (u.removed || u.cash <= 0) continue;
    const loss = Math.round(u.cash * MCONST.CASH_NIGHT_LOSS);
    u.cash -= loss;
    sim.message(`Écart de caisse : ${u.name} a perdu ${loss.toLocaleString('fr-FR')} Ar gardés la nuit`, 'warning');
  }
}
