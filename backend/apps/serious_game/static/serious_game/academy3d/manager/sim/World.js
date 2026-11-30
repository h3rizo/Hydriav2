// État initial d'une partie Gestionnaire à partir d'une carte et d'un scénario (spec §3, §7.1). Sans three.
// Tout l'état modifiable est un objet JSON pur (sérialisable pour la carrière).
import { MCONST } from 'a3d/manager/sim/constants.js';
import { hashString } from 'a3d/manager/sim/rng.js';
import { inventedName } from 'a3d/manager/data/names.js';

export const STATE_VERSION = 1;

// Codes d'état d'un point d'eau facturé.
export const PT = Object.freeze({ NONE: 0, DUE: 1, PAID: 2, ARREARS: 3, CUT: 4, RESTORE: 5 });

function dist2(a, b) { return (a.x - b.x) ** 2 + (a.z - b.z) ** 2; }

/** Ouvrages gérés au départ : les plus proches du bureau, avec les contraintes du scénario. */
export function pickManaged(map, rule) {
  const bureau = map.villages.find((v) => v.id === map.bureau.village) || map.villages[0];
  const candidates = map.ouvrages
    .filter((o) => (rule.types || ['aepg', 'pmh', 'puits']).includes(o.type) || (rule.aepgCount && o.type === 'aepg'))
    .map((o) => ({ o, d: dist2(o, bureau) }))
    .sort((a, b) => a.d - b.d || (a.o.id < b.o.id ? -1 : 1));
  const chosen = [];
  const take = (pred, n) => {
    for (const c of candidates) {
      if (chosen.length >= rule.count || n <= 0) break;
      if (!chosen.includes(c.o) && pred(c.o)) { chosen.push(c.o); n--; }
    }
  };
  if (rule.kioskMin) take((o) => o.groupes.some((g) => g.kind === 'kiosque'), rule.kioskMin);
  if (rule.aepgCount) take((o) => o.type === 'aepg', rule.aepgCount);
  const baseTypes = rule.types || ['aepg', 'pmh', 'puits'];
  take((o) => baseTypes.includes(o.type), rule.count);
  // Ordre stable : distance au bureau (le « rang » des événements scriptés)
  return chosen.sort((a, b) => dist2(a, bureau) - dist2(b, bureau) || (a.id < b.id ? -1 : 1)).map((o) => o.id);
}

export function makeUnit(s, role, villageId, map) {
  const n = s.nextUnitId++;
  const v = map.villages.find((x) => x.id === villageId);
  return {
    id: `u${n}`, role, name: inventedName(hashString(`${s.seed}:${n}`)), removed: false,
    place: villageId, x: v ? v.x : 0, z: v ? v.z : 0, heading: 0,
    state: 'idle', path: null, prog: 0, dest: null,
    task: null, step: null, workLeft: 0, queue: [],
    equipment: [], parts: { petit: 0, pieces: 0, gros: 0 }, cash: 0,
    skills: { rec: 0, rep: 0 }, done: { rec: 0, rep: 0 }, overtime: false,
    arriveAt: 0, km: 0, bring: null, otSec: 0,
  };
}

export function createState({ map, scenario, seed, advisor = 'suggest', bonuses = [] }) {
  const managedIds = new Set(pickManaged(map, scenario.managed));
  const s = {
    v: STATE_VERSION,
    scenario: scenario.code,
    mapCode: map.code,
    seed: seed >>> 0,
    rng: (seed ^ 0x9e3779b9) >>> 0,
    t: MCONST.START_HOUR * MCONST.HOUR_S,
    start: { year: scenario.start.year, month: scenario.start.month },
    days: scenario.days,
    cash: scenario.startCash,
    cashStart: scenario.startCash,
    advisor,
    bonuses: [...bonuses],
    policies: { sms: false, nuitRapide: true },
    bureau: map.bureau.village,
    nextUnitId: 1,
    nextTaskId: 1,
    units: [],
    villages: map.villages.map((v) => ({ id: v.id, sat: scenario.satisfaction ?? MCONST.SAT_DEFAULT, pop: 0, managed: false })),
    ouvrages: [],
    groups: [],
    tasks: [],
    stock: { ...scenario.stock },
    reserved: { petit: 0, pieces: 0, gros: 0 },
    orders: [],
    roadCuts: [],
    month: null,
    closedMonths: [],
    snap: { kioskJ5: null, volumeJ15: null },
    stats: {
      repairs: 0, rebreaks: 0, validated: 0, preventive: 0, restores: 0, late_restores: 0, cuts: 0,
      acquired: 0, deposits: 0, repairHours: 0, availSum: 0, availN: 0,
    },
    totals: { recettes: 0, charges: 0 },
    commands: [],
    playerCommands: 0,
    lastAdviceT: -1e9,
    adviceSeq: 0,
    scripted: scenario.scripted.map((e) => ({ ...e, done: false })),
    finished: false,
    prevRecovery: null,
    acquireFromDay1: !!scenario.acquireFromDay1,
    version: 1,
  };

  const villageIdx = new Map(s.villages.map((v, i) => [v.id, i]));
  const acquirableIds = new Set();
  if (scenario.acquirable > 0) {
    const bureau = map.villages.find((v) => v.id === s.bureau) || map.villages[0];
    map.ouvrages
      .filter((o) => !managedIds.has(o.id) && o.type !== 'site')
      .sort((a, b) => dist2(a, bureau) - dist2(b, bureau) || (a.id < b.id ? -1 : 1))
      .slice(0, scenario.acquirable)
      .forEach((o) => acquirableIds.add(o.id));
  }

  for (const o of map.ouvrages) {
    const managed = managedIds.has(o.id);
    const ouv = {
      id: o.id, type: o.type, village: o.village, x: o.x, z: o.z, managed,
      acquirable: !managed && (scenario.acquirable < 0 ? o.type !== 'site' : acquirableIds.has(o.id)),
      state: 'ok', annee: o.annee, saisonnier: !!o.saisonnier,
      lastCare: s.t - 20 * MCONST.DAY_S, preventiveUntil: 0, repair: null, offToday: false, groups: [],
    };
    s.ouvrages.push(ouv);
    for (const g of o.groupes) {
      const gi = s.groups.length;
      s.groups.push({
        id: `g${gi + 1}`, o: s.ouvrages.length - 1, village: g.village, kind: g.kind, billing: g.billing,
        count: g.count, amounts: new Array(g.count).fill(0), st: new Array(g.count).fill(PT.NONE),
        base: new Array(g.count).fill(0), cur: new Array(g.count).fill(0), rel: new Array(g.count).fill(0),
        lastVisit: new Array(g.count).fill(-1e9), restoreSince: new Array(g.count).fill(0), state: 'none',
      });
      ouv.groups.push(gi);
      const vi = villageIdx.get(g.village);
      if (vi !== undefined) {
        s.villages[vi].pop += (MCONST.POPULATION[g.kind] || 0) * g.count;
        if (managed) s.villages[vi].managed = true;
      }
    }
  }

  for (const role of scenario.team) s.units.push(makeUnit(s, role, s.bureau, map));
  for (const eq of scenario.equipment || []) {
    const u = s.units.find((x) => x.role === eq.role && !x.equipment.includes(eq.item));
    if (u) u.equipment.push(eq.item);
  }
  if (bonuses.includes('sac') && s.units[0]) s.units[0].equipment.push('sac');
  return s;
}
