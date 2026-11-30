// Étapes du didacticiel progressif de S1 (spec §6.4). Sans three, sans DOM : déclenchées par l'état, jamais par le temps seul.
// f = drapeaux tenus par l'interface (actions du joueur), v = vue de simulation (§9.3).

const openTask = (v, type) => v.tasks.some((t) => !t.removed && t.type === type);
const taskAssigned = (v, type) => v.tasks.some((t) => !t.removed && t.type === type && t.assigned.length);

export const TUTORIAL_STEPS = Object.freeze([
  {
    id: 'camera', target: 'stage',
    text: 'Déplacez la vue : glissez avec le doigt ou utilisez ZQSD / les flèches, et zoomez avec la molette ou en pinçant.',
    when: () => true,
    done: (f) => f.camMoved && f.camZoomed,
  },
  {
    id: 'select', target: 'stage',
    text: 'Cliquez sur l’agent de recouvrement (pion jaune) pour le sélectionner.',
    when: () => true,
    done: (f) => f.selectedRoles.has('agent'),
  },
  {
    id: 'collect', target: 'tasks',
    text: 'Les kiosques doivent payer avant le 5. Avec l’agent sélectionné, faites un clic droit (ou touchez) sur un village marqué de pièces pour encaisser.',
    when: (f, v) => openTask(v, 'COLLECT'),
    done: (f, v) => f.cmdTypes.has('COLLECT') || taskAssigned(v, 'COLLECT'),
  },
  {
    id: 'pause', target: 'pause',
    text: 'La pause active (Espace) arrête le temps : vous pouvez réfléchir et donner des ordres pendant la pause.',
    when: () => true,
    done: (f) => f.pausedOnce,
  },
  {
    id: 'deposit', target: 'cash',
    text: 'L’argent encaissé doit revenir à la caisse du bureau le jour même : sinon il y a des pertes la nuit. Envoyez l’agent au bureau (touche H pour le voir).',
    when: (f) => f.collectedOnce,
    done: (f) => f.depositedOnce,
  },
  {
    id: 'repair', target: 'nearest',
    text: 'Une panne ! Ouvrez les tâches (T) et touchez « Le plus proche » : le mpikojakoja le mieux placé part réparer.',
    when: (f, v) => openTask(v, 'REPAIR') || f.brokenOnce,
    done: (f, v) => f.cmdTypes.has('REPAIR') || taskAssigned(v, 'REPAIR'),
  },
  {
    id: 'validate', target: 'tasks',
    text: 'La réparation est terminée : validez-la (sur place avec un superviseur, ou « Valider à distance » dans la fiche de l’ouvrage). Sans validation, risque de re-panne.',
    when: (f, v) => openTask(v, 'VALIDATE'),
    done: (f) => f.validatedOnce,
  },
  {
    id: 'bp15', target: 'tasks',
    text: 'Nous sommes le 12 : les branchements privés doivent payer avant le 15. Envoyez l’agent encaisser les villages qui ont encore des factures.',
    when: (f, v) => v.calendar && v.calendar.day >= 12 && v.calendar.day < 15,
    done: (f) => f.collectAfter12,
    expired: (f, v) => !!v.calendar && v.calendar.day >= 15,
  },
  {
    id: 'cut', target: 'selection',
    text: 'Après l’échéance, les impayés peuvent être coupés. Dès qu’un usager coupé paie, remettez-le en eau dans les 48 h.',
    when: (f, v) => openTask(v, 'CUT') || openTask(v, 'RESTORE'),
    done: (f) => f.cmdTypes.has('CUT') || f.cmdTypes.has('RESTORE'),
  },
  {
    id: 'dashboard', target: 'dashboard',
    text: 'Ouvrez le tableau de bord (Tab) pour suivre le recouvrement, la satisfaction et le grand livre du mois.',
    when: (f) => f.stepsDone >= 6,
    done: (f) => f.dashboardOpened,
  },
]);

export function newTutorialFlags() {
  return {
    camMoved: false, camZoomed: false, selectedRoles: new Set(), cmdTypes: new Set(), pausedOnce: false,
    collectedOnce: false, depositedOnce: false, brokenOnce: false, validatedOnce: false, collectAfter12: false,
    dashboardOpened: false, stepsDone: 0,
  };
}

/**
 * Avance le didacticiel : renvoie l'index de l'étape à afficher (ou -1) et met à jour `progress.done`.
 * Une étape déjà accomplie (même avant son tour) ou expirée est sautée ; on affiche la première étape non faite
 * dont la condition d'apparition est remplie (ordre de la liste).
 */
export function tutorialStep(progress, flags, view) {
  const steps = TUTORIAL_STEPS;
  for (let i = 0; i < steps.length; i++) {
    if (progress.done.has(steps[i].id)) continue;
    if (steps[i].done(flags, view) || (steps[i].expired && steps[i].expired(flags, view))) {
      progress.done.add(steps[i].id);
      flags.stepsDone = progress.done.size;
    }
  }
  for (let i = 0; i < steps.length; i++) {
    const st = steps[i];
    if (!progress.done.has(st.id) && st.when(flags, view)) return i;
  }
  return -1;
}
