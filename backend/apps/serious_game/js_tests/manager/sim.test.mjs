// Tests du cœur de simulation du mode Gestionnaire (spec §9.5).
// node --import ./js_tests/register.mjs --test "js_tests/manager/*.test.mjs"
import test from 'node:test';
import assert from 'node:assert/strict';
import { Simulation } from 'a3d/manager/sim/Simulation.js';
import { MCONST } from 'a3d/manager/sim/constants.js';
import { PT } from 'a3d/manager/sim/World.js';
import { computeStars, computeScore } from 'a3d/manager/sim/objectives.js';
import { getScenario } from 'a3d/manager/data/scenarios/index.js';
import { taskById } from 'a3d/manager/sim/tasks.js';
import { goodPolicy, mapFor, newSim, runScenario } from './bots.mjs';
import { loadFixture } from './helpers.mjs';

const hash = (obj) => JSON.stringify(obj);

test('déterminisme : même graine + mêmes commandes = même résultat', () => {
  const a = runScenario(newSim('S1_premier_mois', 1234), goodPolicy);
  const b = runScenario(newSim('S1_premier_mois', 1234), goodPolicy);
  assert.equal(hash(a), hash(b));
  const c = runScenario(newSim('S1_premier_mois', 999), goodPolicy);
  assert.notEqual(hash(a.kpis), hash(c.kpis));
});

test('sérialisation : reprise identique à une simulation continue', () => {
  const continuous = newSim('S3_pluies_pistes', 77);
  const split = newSim('S3_pluies_pistes', 77);
  for (let h = 0; h < 24 * 6; h++) { goodPolicy(continuous); continuous.advance(3600); goodPolicy(split); split.advance(3600); }
  const data = split.serialize();
  assert.ok(JSON.stringify(data).length < 256 * 1024);
  const resumed = Simulation.deserialize(mapFor('vavatenina'), data, { scenario: getScenario('S3_pluies_pistes') });
  for (let h = 0; h < 24 * 10; h++) { goodPolicy(continuous); continuous.advance(3600); goodPolicy(resumed); resumed.advance(3600); }
  assert.equal(hash(resumed.serialize()), hash(continuous.serialize()));
});

test('calibrage Monte-Carlo S1 : bonne gestion 75 à 88 %, aucune visite 35 à 55 %', () => {
  const N = 40;
  let good = 0, none = 0, satNoRepair = 0;
  for (let i = 1; i <= N; i++) {
    good += runScenario(newSim('S1_premier_mois', i * 101), goodPolicy).kpis.recouvrement_pct / N;
    const r = runScenario(newSim('S1_premier_mois', i * 101), null);
    none += r.kpis.recouvrement_pct / N;
    satNoRepair += r.kpis.satisfaction_pct / N;
  }
  assert.ok(good >= 75 && good <= 88, `bonne gestion ${good}`);
  assert.ok(none >= 35 && none <= 55, `aucune visite ${none}`);
  assert.ok(satNoRepair < 65, `satisfaction sans action ${satNoRepair}`);
});

test('échéances : Kiosque le 5, BP / BI le 15, forfaits le 30', () => {
  assert.equal(MCONST.GROUP_DEADLINE.kiosque, 5);
  assert.equal(MCONST.GROUP_DEADLINE.bp, 15);
  assert.equal(MCONST.GROUP_DEADLINE.bi, 15);
  assert.equal(MCONST.GROUP_DEADLINE.pmh, 30);
  const sim = newSim('S1_premier_mois', 5);
  const g = sim.s.groups.find((x) => x.kind === 'kiosque' && sim.s.ouvrages[x.o].managed);
  assert.ok(g, 'S1 gère au moins un kiosque');
  assert.equal(g.state, 'due');
  sim.advance(5 * 86400);
  if (g.st.some((st) => st === PT.DUE)) assert.equal(g.state, 'overdue');
});

test('coupure puis paiement : remise en eau en attente, puis remise en eau', () => {
  const sim = newSim('S1_premier_mois', 8);
  const s = sim.s;
  const gi = s.groups.findIndex((x) => x.kind === 'bp' && s.ouvrages[x.o].managed);
  const g = s.groups[gi];
  g.st[0] = PT.ARREARS; g.amounts[0] = 10000;
  sim.refreshTasks();
  const cut = s.tasks.find((t) => t.key === `CUT:${gi}` && !t.removed);
  assert.ok(cut);
  const agent = s.units.find((u) => u.role === 'agent');
  assert.ok(sim.command({ type: 'assign', unitIds: [agent.id], taskId: cut.id }).ok);
  for (let i = 0; i < 48 && g.st[0] !== PT.CUT; i++) sim.advance(3600);
  assert.equal(g.st[0], PT.CUT);
  assert.equal(s.stats.cuts >= 1, true);
  // paiement forcé -> remise en eau en attente -> tâche RESTORE
  g.st[0] = PT.CUT;
  const before = s.stats.restores;
  g.st[0] = PT.RESTORE; g.restoreSince[0] = s.t;
  sim.refreshTasks();
  const restore = s.tasks.find((t) => t.key === `RESTORE:${gi}` && !t.removed);
  assert.ok(restore);
  assert.ok(sim.command({ type: 'sendNearest', taskId: restore.id }).ok);
  for (let i = 0; i < 72 && g.st[0] !== PT.PAID; i++) sim.advance(3600);
  assert.equal(g.st[0], PT.PAID);
  assert.equal(s.stats.restores, before + 1);
});

test('réparation majeure : refusée sans superviseur ni deuxième mpikojakoja', () => {
  const sim = newSim('S2_saison_pannes', 3);
  const s = sim.s;
  s.scripted.forEach((e) => { e.done = true; });
  const o = s.ouvrages.find((x) => x.managed && x.state === 'ok');
  s.stock.gros = 4;
  const oi = s.ouvrages.indexOf(o);
  return import('a3d/manager/sim/ouvrages.js').then(({ breakOuvrage: br }) => {
    br(sim, o, 2);
    const task = s.tasks.find((t) => t.key === `REPAIR:${oi}` && !t.removed);
    const [t1, t2] = s.units.filter((u) => u.role === 'tech');
    assert.ok(sim.command({ type: 'assign', unitIds: [t1.id], taskId: task.id }).ok);
    for (let i = 0; i < 24 * 3; i++) sim.advance(3600);
    assert.equal(o.state, 'broken', 'un seul mpikojakoja ne répare pas une panne majeure');
    assert.equal(t1.state, 'waiting');
    assert.ok(sim.command({ type: 'assign', unitIds: [t2.id], taskId: task.id }).ok);
    for (let i = 0; i < 24 * 6 && o.state === 'broken'; i++) sim.advance(3600);
    assert.equal(o.state, 'ok');
    assert.equal(s.reserved.gros, 0);
  });
});

test('pièces : réservées par le bon de livraison, erreur sans stock', async () => {
  const { breakOuvrage } = await import('a3d/manager/sim/ouvrages.js');
  const sim = newSim('S2_saison_pannes', 4);
  const s = sim.s;
  s.stock = { petit: 0, pieces: 0, gros: 0 };
  const o = s.ouvrages.find((x) => x.managed && x.state === 'ok');
  breakOuvrage(sim, o, 0);
  const task = s.tasks.find((t) => t.key === `REPAIR:${s.ouvrages.indexOf(o)}` && !t.removed);
  const tech = s.units.find((u) => u.role === 'tech');
  assert.deepEqual(sim.command({ type: 'assign', unitIds: [tech.id], taskId: task.id }), { ok: false, error: 'pieces_manquantes' });
  s.stock.petit = 1;
  assert.ok(sim.command({ type: 'assign', unitIds: [tech.id], taskId: task.id }).ok);
  // L'unité est au bureau : retrait immédiat au magasin, pièce portée, plus rien de réservé.
  assert.equal(s.stock.petit, 0);
  assert.equal(tech.parts.petit + o.repair.onSite, 1); // portée, ou déjà sur place si l'ouvrage est au bureau
  assert.equal(s.reserved.petit, 0);
  for (let i = 0; i < 48 && o.state === 'broken'; i++) sim.advance(3600);
  assert.equal(o.state, 'ok');
  assert.equal(tech.parts.petit, 0);
});

test('argent : compté en recette seulement au dépôt ; salaires le 30 ; découvert sans fin de partie', () => {
  const sim = newSim('S3_pluies_pistes', 21);
  const s = sim.s;
  const agent = s.units.find((u) => u.role === 'agent');
  agent.cash = 500000;
  const rec = s.totals.recettes;
  sim.command({ type: 'move', unitIds: [agent.id], target: { village: s.bureau } });
  assert.equal(s.totals.recettes, rec + 500000); // déjà au bureau : dépôt immédiat
  assert.equal(agent.cash, 0);
  s.cash = -10;
  assert.deepEqual(sim.command({ type: 'hire', role: 'tech' }), { ok: false, error: 'tresorerie' });
  sim.advance(29 * 86400 + 11 * 3600 + 60); // jour 30, 17:01 : clôture faite, partie pas finie
  const salaries = s.month.ledger.filter((l) => l[3] === 'salaire');
  assert.ok(salaries.length >= s.units.length);
  assert.equal(sim.isFinished(), false);
});

test('étoiles client = étoiles serveur (cas partagés)', () => {
  const { cases } = loadFixture('stars_cases.json');
  for (const c of cases) {
    assert.equal(computeStars(c.scenario, c.kpis, c.events, c.player_commands, c.completed), c.expected, c.name);
  }
  assert.equal(computeScore({ recouvrement_pct: 100, satisfaction_pct: 100, disponibilite_pct: 100, solde_mois: 2, facture_total: 1 }, 'auto'), 900);
});

test('résultat : charge utile conforme à la spec §8.4', () => {
  const r = runScenario(newSim('S1_premier_mois', 55), goodPolicy);
  assert.equal(r.completed, true);
  assert.equal(r.sim_days, 16);
  for (const key of ['recouvrement_pct', 'recouvrement_kiosque_j5_pct', 'recouvrement_volume_j15_pct', 'satisfaction_pct',
    'disponibilite_pct', 'tresorerie_debut', 'tresorerie_fin', 'recettes', 'charges', 'solde_mois', 'facture_total', 'impayes']) {
    assert.equal(Number.isInteger(r.kpis[key]), true, key);
  }
  assert.equal(r.kpis.tresorerie_debut, 1500000);
  assert.ok(r.kpis.tresorerie_fin <= r.kpis.tresorerie_debut + r.kpis.recettes);
  assert.ok(r.player_commands >= 10);
});

test('performance : 30 jours sans affichage sur Mahambo en moins de 150 ms', () => {
  const sim = newSim('S4_secteur_grandit', 9);
  const t0 = performance.now();
  for (let d = 0; d < 30; d++) sim.advance(86400);
  const ms = performance.now() - t0;
  assert.ok(sim.isFinished());
  assert.ok(ms < 150, `${ms.toFixed(0)} ms`);
});

test('vue stable : mêmes objets d\'un appel à l\'autre', () => {
  const sim = newSim('S1_premier_mois', 2);
  const v1 = sim.view();
  const u0 = v1.units[0], o0 = v1.ouvrages[0];
  sim.advance(3 * 3600);
  const v2 = sim.view();
  assert.equal(v1, v2);
  assert.equal(v2.units[0], u0);
  assert.equal(v2.ouvrages[0], o0);
  assert.ok(v2.tasks.length > 0);
});

test('commande inconnue ou partie terminée', () => {
  const sim = newSim('S2_saison_pannes', 1);
  assert.deepEqual(sim.command({ type: 'teleport' }), { ok: false, error: 'commande_inconnue' });
  assert.equal(taskById(sim, 'zzz'), null);
});
