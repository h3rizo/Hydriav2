// Validation et application des commandes du joueur ou du conseiller (spec §9.2). Sans three.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { makeUnit } from 'a3d/manager/sim/World.js';
import { spend, inOverdraft } from 'a3d/manager/sim/economy.js';
import { issueGroupInvoices } from 'a3d/manager/sim/billing.js';
import { breakOuvrage, validateRepair } from 'a3d/manager/sim/ouvrages.js';
import { assignTask, cancelTask, moveUnit, deposit } from 'a3d/manager/sim/units.js';
import { nearestUnit, taskById } from 'a3d/manager/sim/tasks.js';
import { globalSatisfaction, adjustVillagesOf } from 'a3d/manager/sim/satisfaction.js';

const ERR = (error) => ({ ok: false, error });

function unitById(sim, id) { return sim.s.units.find((u) => u.id === id && !u.removed) || null; }
function units(sim, ids) { return (ids || []).map((id) => unitById(sim, id)).filter(Boolean); }
function ouvrageIndex(sim, id) { return sim.s.ouvrages.findIndex((o) => o.id === id); }
function groupIndex(sim, id) { return sim.s.groups.findIndex((g) => g.id === id); }
function taskByKey(sim, key) { return sim.s.tasks.find((t) => t.key === key && !t.removed) || null; }

/** Carrière : superviseur, moto et reprise d'ouvrages débloqués au grade 2 (spec §7.2). */
export function careerLocked(sim, what) {
  const s = sim.s;
  if (s.scenario !== 'career') return false;
  const rank = s.rank || 1;
  if (what === 'build') return rank < 3;
  return rank < 2;
}

function sendTo(sim, task, unitId) {
  const u = unitId ? unitById(sim, unitId) : nearestUnit(sim, task);
  if (!u) return ERR('aucune_unite');
  return assignTask(sim, u, task, false);
}

const HANDLERS = {
  move(sim, c) {
    const list = units(sim, c.unitIds);
    const village = c.target && c.target.village;
    if (!list.length || !village || !sim.router.villages.has(village)) return ERR('parametres');
    let ok = false;
    for (const u of list) ok = moveUnit(sim, u, village, !!c.queue).ok || ok;
    return ok ? { ok: true } : ERR('chemin');
  },
  assign(sim, c) {
    const task = taskById(sim, c.taskId);
    const list = units(sim, c.unitIds);
    if (!task || !list.length) return ERR('parametres');
    let last = ERR('role');
    for (const u of list) { const r = assignTask(sim, u, task, !!c.queue); if (r.ok) last = r; else if (!last.ok) last = r; }
    return last;
  },
  sendNearest(sim, c) {
    const task = taskById(sim, c.taskId);
    if (!task) return ERR('parametres');
    return sendTo(sim, task, null);
  },
  cut(sim, c) {
    const gi = groupIndex(sim, c.groupId);
    if (gi < 0) return ERR('parametres');
    const task = taskByKey(sim, `CUT:${gi}`);
    if (!task) return ERR('rien_a_couper');
    return sendTo(sim, task, c.unitId);
  },
  restore(sim, c) {
    const gi = groupIndex(sim, c.groupId);
    if (gi < 0) return ERR('parametres');
    const task = taskByKey(sim, `RESTORE:${gi}`);
    if (!task) return ERR('rien_a_remettre');
    return sendTo(sim, task, c.unitId);
  },
  preventive(sim, c) {
    const oi = ouvrageIndex(sim, c.ouvrageId);
    const o = sim.s.ouvrages[oi];
    if (!o || !o.managed) return ERR('parametres');
    if (o.state !== 'ok') return ERR('ouvrage_en_panne');
    o.preventiveWanted = true;
    sim.refreshTasks();
    const task = taskByKey(sim, `PREVENTIVE:${oi}`);
    if (!task) return ERR('deja_entretenu');
    return sendTo(sim, task, c.unitId);
  },
  validate(sim, c) {
    const task = taskById(sim, c.taskId);
    if (!task || task.type !== 'VALIDATE') return ERR('parametres');
    return validateRepair(sim, sim.s.ouvrages[task.ouvrage], 'remote') ? { ok: true } : ERR('parametres');
  },
  hire(sim, c) {
    const role = MCONST.ROLES[c.role];
    if (!role) return ERR('parametres');
    if (c.role === 'sup' && careerLocked(sim, 'sup')) return ERR('grade');
    if (inOverdraft(sim) || sim.s.cash < role.hire) return ERR('tresorerie');
    spend(sim, role.hire, `Recrutement (${c.role})`, 'recrutement');
    const u = makeUnit(sim.s, c.role, sim.s.bureau, sim.map);
    if (c.role === 'sup' && sim.s.bonuses.includes('sup_competent')) u.skills.rep = Math.max(u.skills.rep, 1);
    const d = sim.date();
    u.arriveAt = (d.dayIndex + 1) * MCONST.DAY_S + MCONST.WORK_START_H * MCONST.HOUR_S;
    sim.s.units.push(u);
    sim.touch();
    return { ok: true, unitId: u.id };
  },
  fire(sim, c) {
    const u = unitById(sim, c.unitId);
    if (!u) return ERR('parametres');
    if (sim.s.units.filter((x) => !x.removed).length <= 1) return ERR('derniere_unite');
    cancelTask(sim, u);
    if (u.cash > 0) deposit(sim, u);
    spend(sim, Math.round(MCONST.ROLES[u.role].salary * MCONST.FIRE_INDEMNITY), `Indemnité ${u.name}`, 'salaire');
    u.removed = true;
    u.path = null;
    sim.touch();
    sim.refreshTasks();
    return { ok: true };
  },
  buy(sim, c) {
    const item = MCONST.ITEMS[c.item];
    const u = unitById(sim, c.unitId);
    if (!item || !u) return ERR('parametres');
    if (u.equipment.includes(c.item)) return ERR('deja_equipe');
    if (c.item === 'moto' && careerLocked(sim, 'moto')) return ERR('grade');
    let price = item.price;
    if (c.item === 'moto' && sim.s.bonuses.includes('moto_remise')) price = Math.round(price * 0.7);
    if (inOverdraft(sim) || sim.s.cash < price) return ERR('tresorerie');
    spend(sim, price, `Achat ${c.item} (${u.name})`, 'equipement');
    u.equipment.push(c.item);
    sim.touch();
    return { ok: true };
  },
  transfer(sim, c) {
    const a = unitById(sim, c.fromUnitId), b = unitById(sim, c.toUnitId);
    if (!a || !b || !a.equipment.includes(c.item)) return ERR('parametres');
    if (!a.place || a.place !== b.place) return ERR('pas_au_meme_endroit');
    if (b.equipment.includes(c.item)) return ERR('deja_equipe');
    a.equipment.splice(a.equipment.indexOf(c.item), 1);
    b.equipment.push(c.item);
    sim.touch();
    return { ok: true };
  },
  orderParts(sim, c) {
    const price = MCONST.PART_PRICE[c.kind];
    const qty = Math.max(1, Math.min(20, c.qty | 0));
    if (!price) return ERR('parametres');
    if (inOverdraft(sim) || sim.s.cash < price * qty) return ERR('tresorerie');
    spend(sim, price * qty, `Bon de commande ${qty} x ${c.kind}`, 'pieces');
    const d = sim.date();
    sim.s.orders.push({ kind: c.kind, qty, dayIndex: d.dayIndex + MCONST.PART_DELIVERY_DAYS[c.kind] });
    sim.touch();
    return { ok: true };
  },
  acquire(sim, c) {
    const s = sim.s;
    const oi = ouvrageIndex(sim, c.ouvrageId);
    const o = s.ouvrages[oi];
    if (!o || o.managed || !o.acquirable) return ERR('non_reprenable');
    if (careerLocked(sim, 'acquire')) return ERR('grade');
    if (!s.acquireFromDay1) {
      if (globalSatisfaction(s) < MCONST.ACQUIRE_MIN_SAT) return ERR('satisfaction');
      if ((s.prevRecovery ?? 0) < MCONST.ACQUIRE_MIN_RECOVERY) return ERR('recouvrement');
    }
    const price = MCONST.ACQUIRE_PRICE[o.type] || 0;
    if (inOverdraft(sim) || s.cash < price) return ERR('tresorerie');
    spend(sim, price, `Reprise ${sim.ouvrageName(o)}`, 'reprise');
    o.managed = true;
    o.acquirable = false;
    for (const gi of o.groups) {
      const v = sim.villageById(s.groups[gi].village);
      if (v) v.managed = true;
    }
    s.stats.acquired += 1;
    adjustVillagesOf(sim, o, MCONST.SAT_ACQUIRE);
    issueGroupInvoices(sim, o);
    if (sim.rng.next() < MCONST.ACQUIRE_BREAK_P) breakOuvrage(sim, o, 1);
    sim.invalidateShares();
    sim.touch();
    sim.refreshTasks();
    return { ok: true };
  },
  build(sim, c) {
    const s = sim.s;
    if (s.scenario !== 'career' || careerLocked(sim, 'build')) return ERR('non_disponible');
    const o = s.ouvrages[ouvrageIndex(sim, c.ouvrageId)];
    if (!o || o.type !== 'site' || o.building) return ERR('parametres');
    if (!s.units.some((u) => !u.removed && u.role === 'sup')) return ERR('superviseur');
    if (inOverdraft(sim) || s.cash < MCONST.BUILD_PRICE) return ERR('tresorerie');
    spend(sim, MCONST.BUILD_PRICE, `Construction PMH ${sim.ouvrageName(o)}`, 'construction');
    o.building = sim.date().dayIndex + MCONST.BUILD_DAYS;
    sim.touch();
    return { ok: true };
  },
  setPolicy(sim, c) {
    if (typeof c.smsRappels === 'boolean') sim.s.policies.sms = c.smsRappels;
    if (typeof c.nuitRapide === 'boolean') sim.s.policies.nuitRapide = c.nuitRapide;
    sim.touch();
    return { ok: true };
  },
  setOvertime(sim, c) {
    const u = unitById(sim, c.unitId);
    if (!u) return ERR('parametres');
    u.overtime = !!c.on;
    sim.touch();
    return { ok: true };
  },
  cancel(sim, c) {
    const u = unitById(sim, c.unitId);
    if (!u) return ERR('parametres');
    u.queue.length = 0;
    cancelTask(sim, u);
    return { ok: true };
  },
};

const LOG_FIELDS = ['unitIds', 'unitId', 'taskId', 'groupId', 'ouvrageId', 'role', 'item', 'kind', 'qty'];

export function applyCommand(sim, cmd) {
  if (!cmd || typeof cmd.type !== 'string' || !HANDLERS[cmd.type]) return ERR('commande_inconnue');
  if (sim.s.finished) return ERR('partie_terminee');
  const result = HANDLERS[cmd.type](sim, cmd) || ERR('inconnu');
  if (result.ok) {
    const s = sim.s;
    const entry = [Math.round(s.t), cmd.type];
    for (const f of LOG_FIELDS) if (cmd[f] !== undefined) entry.push(Array.isArray(cmd[f]) ? cmd[f].join('+') : cmd[f]);
    if (cmd.target?.village) entry.push(cmd.target.village);
    if (s.commands.length < 2000) s.commands.push(entry);
    if ((cmd.source || 'player') === 'player') s.playerCommands += 1;
    sim.bus.emit(MEV.OBJECTIVE, { key: 'commands', value: s.playerCommands });
  }
  return result;
}
