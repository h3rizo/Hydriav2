// Politiques automatiques pour les tests (jamais servies au navigateur).
import { Simulation } from 'a3d/manager/sim/Simulation.js';
import { getScenario } from 'a3d/manager/data/scenarios/index.js';
import { nearestUnit } from 'a3d/manager/sim/tasks.js';
import { loadMap } from './helpers.mjs';

const maps = new Map();
export function mapFor(code) { if (!maps.has(code)) maps.set(code, loadMap(code)); return maps.get(code); }

export function newSim(scenarioCode, seed, opts = {}) {
  const scenario = getScenario(scenarioCode);
  return new Simulation({ map: mapFor(scenario.map), scenario, seed, advisor: 'off', ...opts });
}

/** Bonne gestion : chaque heure, chaque tâche libre va à l'unité libre la plus proche ; stock entretenu. */
export function goodPolicy(sim) {
  const s = sim.s;
  for (const kind of ['petit', 'pieces']) {
    const pending = s.orders.filter((o) => o.kind === kind).reduce((a, o) => a + o.qty, 0);
    if (s.stock[kind] - s.reserved[kind] + pending < 2 && s.cash > 300000) sim.command({ type: 'orderParts', kind, qty: 2 });
  }
  const tasks = s.tasks.filter((t) => !t.removed && !t.assigned.length).sort((a, b) => b.priority - a.priority);
  for (const t of tasks) {
    const u = nearestUnit(sim, t, { idleOnly: true });
    if (u) sim.command({ type: 'assign', unitIds: [u.id], taskId: t.id });
  }
}

export function runScenario(sim, policy, hourStep = 3600) {
  let guard = 0;
  while (!sim.isFinished() && guard++ < 24 * 400) {
    if (policy) policy(sim);
    sim.advance(hourStep);
  }
  return sim.result();
}
