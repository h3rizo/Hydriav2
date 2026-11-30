// Conseiller : mode automatique (débutant) et suggestions (spec §3.9). Sans three.
import { MCONST, ROLE_LABELS } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { nearestUnit } from 'a3d/manager/sim/tasks.js';
import { applyCommand } from 'a3d/manager/sim/commands.js';

const AUTO_TYPES = new Set(['COLLECT', 'DEPOSIT', 'RESTORE']);
const LABELS = {
  REPAIR: 'Réparer', VALIDATE: 'Valider la réparation', PREVENTIVE: 'Visite d\'entretien', COLLECT: 'Encaisser',
  CUT: 'Couper les impayés', RESTORE: 'Remettre en eau', DEPOSIT: 'Déposer à la caisse', PICKUP: 'Retirer les pièces',
};

function openTasks(sim) {
  return sim.s.tasks.filter((t) => !t.removed && !t.assigned.length).sort((a, b) => b.priority - a.priority || (a.id < b.id ? -1 : 1));
}

export function taskLabel(sim, task) {
  const v = sim.router.villages.get(task.village);
  const where = v ? v.nom : '';
  if (task.ouvrage !== null && task.ouvrage !== undefined) return `${LABELS[task.type]} : ${sim.ouvrageName(sim.s.ouvrages[task.ouvrage])}`;
  return `${LABELS[task.type] || task.type}${where ? ` à ${where}` : ''}`;
}

/** Appelé chaque heure de jeu. */
export function advisorTick(sim) {
  const s = sim.s;
  if (s.advisor === 'off') return;
  if (s.advisor === 'auto') {
    // Fin de journée : les agents libres qui portent de l'argent rentrent déposer (évite l'écart de caisse).
    if (sim.date().hour === 16) {
      for (const u of s.units) {
        if (!u.removed && u.cash > 0 && !u.task && !u.path && u.place !== s.bureau) {
          applyCommand(sim, { type: 'move', unitIds: [u.id], target: { village: s.bureau }, source: 'advisor' });
        }
      }
    }
    for (const task of openTasks(sim)) {
      if (!AUTO_TYPES.has(task.type)) continue;
      const u = nearestUnit(sim, task, { idleOnly: true });
      if (u) applyCommand(sim, { type: 'assign', unitIds: [u.id], taskId: task.id, source: 'advisor' });
    }
    return;
  }
  if (s.t - s.lastAdviceT < MCONST.ADVICE_INTERVAL_S) return;
  for (const task of openTasks(sim)) {
    const u = nearestUnit(sim, task, { idleOnly: true });
    if (!u) continue;
    s.lastAdviceT = s.t;
    s.adviceSeq += 1;
    const advice = {
      id: `a${s.adviceSeq}`,
      text: `${taskLabel(sim, task)} : envoyer ${u.name} (${ROLE_LABELS[u.role]}).`,
      cmd: { type: 'assign', unitIds: [u.id], taskId: task.id, source: 'advisor' },
    };
    s.advice = advice;
    sim.bus.emit(MEV.ADVICE, advice);
    return;
  }
}
