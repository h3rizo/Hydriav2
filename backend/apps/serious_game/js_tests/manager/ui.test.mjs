// Tests G4 (sans DOM) : formatage et didacticiel. Lancer depuis apps/serious_game :
// node --import ./js_tests/register.mjs --test "js_tests/manager/*.test.mjs"
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fmtNum, fmtAr, fmtArSigned, fmtArShort, fmtPct, fmtDuree, fmtHeure, fmtDate } from 'a3d/manager/ui/format.js';
import { MS, errorText, ERRORS, RULE_LABEL, LEDGER_CAT, TASK_LABEL } from 'a3d/manager/ui/strings_manager.js';
import { TUTORIAL_STEPS, newTutorialFlags, tutorialStep } from 'a3d/manager/ui/tutorial_steps.js';
import { STAR_RULES } from 'a3d/manager/sim/objectives.js';
import { TASK_TYPES } from 'a3d/manager/sim/constants.js';
import { newSim, goodPolicy } from './bots.mjs';

const NB = ' ';

test('format : séparateur de milliers et ariary', () => {
  assert.equal(fmtNum(0), '0');
  assert.equal(fmtNum(999), '999');
  assert.equal(fmtNum(1000), `1${NB}000`);
  assert.equal(fmtNum(1234567.6), `1${NB}234${NB}568`);
  assert.equal(fmtNum(-25000), `−25${NB}000`);
  assert.equal(fmtAr(1500000), `1${NB}500${NB}000${NB}Ar`);
  assert.equal(fmtArSigned(45000), `+45${NB}000${NB}Ar`);
  assert.equal(fmtArSigned(-12000), `−12${NB}000${NB}Ar`);
  assert.equal(fmtArShort(1250000), `1,3${NB}M${NB}Ar`);
  assert.equal(fmtArShort(45000), `45${NB}k${NB}Ar`);
});

test('format : pourcentages toujours entiers (0,5 vers le haut)', () => {
  assert.equal(fmtPct(45.3), `45${NB}%`);
  assert.equal(fmtPct(45.5), `46${NB}%`);
  assert.equal(fmtPct(0.783, true), `78${NB}%`);
  assert.equal(fmtPct(undefined), `0${NB}%`);
  for (const v of [0.1, 33.333, 66.666, 99.49]) assert.match(fmtPct(v), /^\d+ %$/);
});

test('format : durées, heures et dates', () => {
  assert.equal(fmtDuree(45 * 60), `45${NB}min`);
  assert.equal(fmtDuree(3 * 3600), `3${NB}h`);
  assert.equal(fmtDuree(3 * 3600 + 20 * 60), `3${NB}h${NB}20`);
  assert.equal(fmtDuree(52 * 3600), `2${NB}j${NB}4${NB}h`);
  assert.equal(fmtHeure({ minute: 7 * 60 + 5 }), '07:05');
  assert.equal(fmtHeure(23 * 60 + 59), '23:59');
  assert.equal(fmtDate({ day: 12, month: 10, year: 1 }), '12 octobre, année 1');
  assert.equal(fmtDate({ day: 3, month: 5, year: 2 }, true), `3${NB}mai`);
});

test('chaînes : toutes les règles, tâches et erreurs ont un libellé', () => {
  for (const rules of Object.values(STAR_RULES)) for (const r of rules) assert.ok(RULE_LABEL[r], r);
  for (const t of TASK_TYPES) assert.ok(TASK_LABEL[t], t);
  assert.equal(errorText('tresorerie'), ERRORS.tresorerie);
  assert.match(errorText('zzz'), /zzz/);
  assert.ok(MS.days(16).includes('16'));
  assert.ok(LEDGER_CAT.rbf && LEDGER_CAT.recette);
});

test('didacticiel : ordre, déclenchement par l’état et expiration', () => {
  const flags = newTutorialFlags();
  const progress = { done: new Set() };
  const view = { tasks: [], calendar: { day: 1 } };
  assert.equal(TUTORIAL_STEPS[tutorialStep(progress, flags, view)].id, 'camera');
  flags.camMoved = true; flags.camZoomed = true;
  assert.equal(TUTORIAL_STEPS[tutorialStep(progress, flags, view)].id, 'select');
  flags.selectedRoles.add('agent');
  // Sans tâche COLLECT ouverte, l'étape suivante affichable est la pause.
  assert.equal(TUTORIAL_STEPS[tutorialStep(progress, flags, view)].id, 'pause');
  view.tasks.push({ type: 'COLLECT', removed: false, assigned: [] });
  assert.equal(TUTORIAL_STEPS[tutorialStep(progress, flags, view)].id, 'collect');
  view.tasks[0].assigned = ['u1'];
  flags.pausedOnce = true;
  assert.equal(tutorialStep(progress, flags, view), -1);
  // L'étape « relances du 12 » apparaît le 12 et expire le 15.
  view.calendar.day = 12;
  assert.equal(TUTORIAL_STEPS[tutorialStep(progress, flags, view)].id, 'bp15');
  view.calendar.day = 15;
  tutorialStep(progress, flags, view);
  assert.ok(progress.done.has('bp15'));
});

test('didacticiel : compatible avec la vue réelle de la simulation S1', () => {
  const sim = newSim('S1_premier_mois');
  const flags = newTutorialFlags();
  const progress = { done: new Set() };
  for (let h = 0; h < 24 * 4; h++) {
    goodPolicy(sim);
    sim.advance(3600);
    const i = tutorialStep(progress, flags, sim.view());
    assert.ok(i >= -1 && i < TUTORIAL_STEPS.length);
  }
});
