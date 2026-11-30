// Tests G5 (sans three) : carrière, verrous de grade, bonus Terrain, changement de commune, sauvegarde / reprise.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Simulation } from 'a3d/manager/sim/Simulation.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { CAREER_MAPS, terrainBonuses, careerScenario, relocateCareer } from 'a3d/manager/career.js';
import { mapFor } from './bots.mjs';

function careerSim(rank = 1, bonuses = []) {
  const map = mapFor('anjahambe');
  return new Simulation({ map, scenario: careerScenario('anjahambe'), seed: 42, advisor: 'suggest', bonuses, career: { rank } });
}

test('bonus Terrain par paliers de 3 étoiles', () => {
  assert.deepEqual(terrainBonuses(0), []);
  assert.deepEqual(terrainBonuses(5), ['sac']);
  assert.deepEqual(terrainBonuses(9), ['sac', 'formation', 'moto_remise']);
  assert.deepEqual(terrainBonuses(12), ['sac', 'formation', 'moto_remise', 'sup_competent']);
  assert.equal(CAREER_MAPS[3], 'ampasina');
  assert.equal(CAREER_MAPS[4], 'mahambo');
});

test('verrous de grade : superviseur, moto et reprise au grade 2', () => {
  const sim = careerSim(1);
  sim.s.cash = 10_000_000;
  assert.equal(sim.command({ type: 'hire', role: 'sup' }).error, 'grade');
  const u = sim.s.units[0];
  assert.equal(sim.command({ type: 'buy', item: 'moto', unitId: u.id }).error, 'grade');
  const o = sim.s.ouvrages.find((x) => x.acquirable);
  assert.ok(o, 'la carrière propose des ouvrages à reprendre');
  assert.equal(sim.command({ type: 'acquire', ouvrageId: o.id }).error, 'grade');
  assert.ok(sim.command({ type: 'buy', item: 'velo', unitId: u.id }).ok);
  sim.s.rank = 2;
  assert.ok(sim.command({ type: 'hire', role: 'sup' }).ok);
  assert.ok(sim.command({ type: 'buy', item: 'moto', unitId: u.id }).ok);
  assert.equal(sim.command({ type: 'build', ouvrageId: o.id }).error, 'non_disponible');
});

test('bonus « superviseur compétent » : réparation niveau 1 à l’embauche', () => {
  const sim = careerSim(2, terrainBonuses(12));
  sim.s.cash = 5_000_000;
  const r = sim.command({ type: 'hire', role: 'sup' });
  assert.ok(r.ok);
  assert.equal(sim.s.units.find((u) => u.id === r.unitId).skills.rep, 1);
  assert.ok(sim.s.units[0].equipment.includes('sac'));
});

test('clôture du mois de carrière puis sauvegarde / reprise identique', () => {
  const sim = careerSim(1);
  let closed = null;
  sim.bus.on(MEV.MONTH_CLOSE, (p) => { closed = p; });
  for (let h = 0; h < 30 * 24 && !closed; h++) sim.advance(3600);
  assert.ok(closed, 'le mois se clôture le 30');
  assert.ok(Number.isInteger(closed.kpis.recouvrement_pct));
  const data = sim.serialize();
  assert.ok(JSON.stringify(data).length < 262144, 'état ≤ 256 Ko');
  const copy = Simulation.deserialize(mapFor('anjahambe'), data, { scenario: careerScenario('anjahambe') });
  sim.advance(5 * 86400);
  copy.advance(5 * 86400);
  assert.equal(copy.s.cash, sim.s.cash);
  assert.deepEqual(copy.kpis(), sim.kpis());
});

test('changement de commune : l’équipe suit, 50 % de la trésorerie, mois suivant', () => {
  const sim = careerSim(2);
  sim.s.cash = 3_000_000;
  sim.s.units[0].skills.rec = 2;
  sim.s.units[0].equipment.push('velo');
  sim.advance(29 * 86400);
  const d = sim.date();
  const next = relocateCareer(sim, mapFor('ampasina'), 3);
  assert.equal(next.map.code, 'ampasina');
  assert.equal(next.s.rank, 3);
  assert.equal(next.s.cash, Math.round(sim.s.cash * 0.5));
  assert.equal(next.s.units.length, sim.s.units.filter((u) => !u.removed).length);
  assert.equal(next.s.units[0].name, sim.s.units[0].name);
  assert.equal(next.s.units[0].skills.rec, 2);
  assert.ok(next.s.units[0].equipment.includes('velo'));
  assert.equal(next.date().month, d.month === 12 ? 1 : d.month + 1);
  assert.ok(next.s.ouvrages.some((o) => o.managed));
});
