// levels/L2_tournee.js — three-free (TF). Ampasina-Haut (spec §6.3).
// Must match game3d_levels.LEVELS[2]: gouttes 40, slots q1 q2 q3, par 330 s, min 100 s.
import { box, ramp, line } from 'a3d/levels/helpers.js';

export default {
  id: 'L2_tournee', index: 2, title: "Tournée d'encaissement", place: 'Ampasina-Haut',
  description: "Encaissez quatre usagers, remettez l'eau chez Mamy et rapportez les reçus à la caissière. Nouveau : planer !",
  durationLabel: '≈ 5 min', theme: { sky: 'midi', fogNear: null, fogFar: null },
  abilities: { glide: true }, hud: { satisfaction: true, receipts: true, missionTimer: false }, satisfactionStart: 80,
  spawn: { pos: [0, 0, -3], yaw: 0 }, killY: -8, bounds: { min: [-12, -6], max: [16, 70] },
  parTimeS: 330, minTimeS: 100,
  stars: { s3: 'tournee_a_l_heure', s3Label: "Tournée à l'heure : Tiana et Hery payés à temps, eau remise chez Mamy" },
  quizSlots: [{ slot: 'q1', module: 'encaissements', intro: 'Avant de régulariser cet impayé :' },
              { slot: 'q2', module: 'encaissements', intro: "Avant de remettre l'eau :" },
              { slot: 'q3', module: 'releves_facturation', intro: 'Avant de pointer les reçus :' }],
  ficheReflexe: ['Date limite de paiement : le 5 du mois pour un kiosque, le 15 pour un BP ou une BI volume.', "Après le paiement d'un usager coupé, la remise en eau est obligatoire.", 'Chaque reçu revient à la caissière pour être pointé.'],
  statics: [
    box([-8, -1, -6], [8, 0, 8], 'laterite'),
    box([-12, -1, 8], [16, 0, 46], 'laterite'),             // E1 street
    box([-12, -1, 46], [4, 0, 58], 'laterite'),             // E2
    box([9, -1, 46], [16, 0, 58], 'laterite'),              // E3
    box([-12, -1, 58], [16, 0, 70], 'laterite'),            // E4
    box([-7.5, 0, -5.5], [-3.5, 2.6, -1.5], 'house_tin', { sign: 'BUREAU HYDRIA' }),
    box([-12, 0, 10], [-9, 2.6, 14], 'house_tin'),          // Tiana
    box([-3, 0, 15], [-1, 1.0, 17], 'wood'), box([2, 0, 18], [4, 1.0, 20], 'wood'),   // market stalls
    box([5, 0, 22], [11, 1.2, 28], 'concrete'),             // estrade
    ramp([1, 0, 23], [5, 1.2, 27], '+x', 'concrete'),
    box([7, 1.2, 26], [11, 3.8, 28], 'kiosque', { sign: 'KIOSQUE HYDRIA' }),
    box([-12, 0, 34], [-9, 2.6, 38], 'house_tin'),          // Mamy
    box([-12, 0, 44], [-8, 1.1, 48], 'house_tin'),          // R1
    box([-12, 0, 49], [-8, 2.2, 53], 'house_tin'),          // R2
    box([-7, 0, 49], [-3, 3.3, 53], 'house_tin'),           // R3
    box([-2, 0, 49], [4, 4.4, 54], 'house_tin'),            // R4 (valve)
    box([9, 0, 47], [15, 3.0, 57], 'concrete'),             // H (Hery), reachable only by gliding
    box([-6, 0, 64], [6, 2.8, 69], 'house_tin', { sign: 'CAISSE' }),
  ],
  waters: [{ min: [4, -3, 46], max: [9, -0.4, 58], deep: true, flow: [0, 1] }],   // channel under the glide gap
  decor: [
    { kind: 'path', points: [[0, 0, -3], [0, 0, 62]], width: 3.0 },
    { kind: 'ravinala', pos: [14, 0, 12] }, { kind: 'ravinala', pos: [14, 0, 33] }, { kind: 'ravinala', pos: [-11, 0, 62] },
    { kind: 'tree', pos: [14, 0, 62] }, { kind: 'cart', pos: [12, 0, 17], yaw: 90, collider: { type: 'box', size: [1.6, 1.2, 3] } },
    { kind: 'crate', pos: [10.5, 1.2, 24] }, { kind: 'barrel', pos: [-8.6, 0, 9.5] },
    { kind: 'fence', points: [[4, 0, 45.8], [4, 0, 46]] },
  ],
  movers: [], blocks: [], jumpPads: [],
  checkpoints: [{ id: 'cp1', pos: [0, 0, 30], yaw: 0 }, { id: 'cp2', pos: [2.5, 4.4, 50], yaw: 90 }, { id: 'cp3', pos: [12, 3.0, 49], yaw: 0 }],
  ouvrages: [],
  usagers: [
    { id: 'tiana', name: 'Tiana', pos: [-7.5, 0, 12], yaw: 90, state: 'due', amount: 3000, branchement: 'BP', overdueAtS: 150, restoreBy: 'action', variant: 1 },
    { id: 'soa', name: 'Soa', pos: [7.5, 1.2, 24.5], yaw: 270, state: 'overdue', amount: 5000, branchement: 'kiosque', quizSlot: 'q1', restoreBy: 'action', variant: 2 },
    { id: 'mamy', name: 'Mamy', pos: [-7.5, 0, 36], yaw: 90, state: 'cut_off', amount: 3500, branchement: 'BP', restoreBy: 'valve', variant: 3 },
    { id: 'hery', name: 'Hery', pos: [12, 3.0, 52], yaw: 270, state: 'due', amount: 4000, branchement: 'BI', overdueAtS: 150, restoreBy: 'action', variant: 4 },
  ],
  valves: [{ id: 'v_mamy', pos: [1, 4.4, 52], yaw: 270, quizSlot: 'q2', label: "Remettre l'eau chez Mamy", effects: [{ op: 'restore', id: 'mamy' }] }],
  npcs: [
    { id: 'rasoa', name: 'Rasoa', role: 'cheffe', pos: [1.5, 0, 1.5], yaw: 200, autoTalk: true, script: [
      { id: 'brief', when: 'always', once: true, lines: ['Votre tournée : Tiana, Soa, Mamy, puis Hery.', 'Les voyants au-dessus des usagers montrent leur état : jaune à payer, orange impayé, rouge eau coupée.', 'Rapportez ensuite les reçus à Voahirana, à la caisse.'] },
      { id: 'rappel', when: 'always', lines: ["Bonne tournée ! Suivez l'objectif en haut de l'écran."] } ] },
    { id: 'voahirana', name: 'Voahirana', role: 'caissiere', pos: [0, 0, 62.5], yaw: 180, script: [
      { id: 'remise', when: { hasItem: { kind: 'recu', count: 4 } }, once: true, quizSlot: 'q3', lines: ['Merci ! Je pointe les 4 reçus de la tournée.', 'Chaque reçu doit revenir à la caisse pour être enregistré.'],
        effects: [{ op: 'take', kind: 'recu', count: 4 }] },
      { id: 'rappel', when: 'always', lines: ['Rapportez-moi les 4 reçus de la tournée.'] } ] },
  ],
  goal: null,
  gouttes: [
    [0, 0.6, 2], [0, 0.6, 5], [-3, 0.6, 9], [-5, 0.6, 11],
    [-2, 1.6, 16], [3, 1.6, 19], [0, 0.6, 22],
    [2, 0.9, 25], [4, 1.5, 25], [9, 1.8, 23],
    [0, 0.6, 30], [-3, 0.6, 33], [-5, 0.6, 38],
    [-10, 0.6, 41], [-10, 1.7, 46], [-10, 2.8, 51], [-5, 3.9, 51], [-1, 5.0, 52], [3, 5.0, 52],
    ...line([5, 6.3, 51.5], [8, 6.0, 51.5], 4),
    [10, 3.6, 49], [14, 3.6, 49], [14, 3.6, 55], [10, 3.6, 55],
    [6, 0.6, 59], [3, 0.6, 60], [-3, 0.6, 60], [-6, 0.6, 58], [-8, 0.6, 64],
    [12, 0.6, 30], [14, 0.6, 40], [13, 0.6, 20], [-10, 0.6, 26], [-10, 0.6, 30], [8, 0.6, 36], [5, 0.6, 44], [-4, 0.6, 44],
  ],                                                         // total = 40
  triggers: [{ id: 't_roofs', min: [-12, -1, 40], max: [-6, 3, 44] }, { id: 't_glide', min: [-2, 4, 49], max: [4, 9, 54] }],
  cameraZones: [{ id: 'L2_roofs', min: [-12, -1, 40], max: [16, 12, 58], yaw: 60, pitch: 28, distance: 11, blendS: 0.8, orbitLimitDeg: 30 }],
  helpBridges: [{ id: 'hb_glide', zone: { min: [4, -3, 44], max: [9, 6, 60] },
                  block: { shapes: [{ type: 'ramp', min: [4, 3.0, 50.5], max: [9, 4.4, 53], up: '-x', thickness: 0.3 }], style: 'pipe' } }],
  hints: [
    { id: 'h_roof', trigger: 't_roofs', text: 'Grimpez de toit en toit avec {jump}', doneWhen: { event: 'valve:opened', where: { id: 'v_mamy' } } },
    { id: 'h_glide', trigger: 't_glide', idleMs: 500, maxShows: 5, text: "Sautez, puis maintenez {jump} pendant la chute pour planer jusqu'à Hery",
      doneWhen: { event: 'player:glide', where: { active: true } } },
  ],
  objectives: [
    { id: 'o1', text: 'Encaissez Tiana (branchement particulier)', target: 'tiana', done: { event: 'usager:paid', where: { id: 'tiana' } } },
    { id: 'o2', text: "Régularisez l'impayé de Soa au kiosque", target: 'soa', done: { event: 'usager:paid', where: { id: 'soa' } } },
    { id: 'o3', text: 'Encaissez Mamy (eau coupée)', target: 'mamy', done: { event: 'usager:paid', where: { id: 'mamy' } } },
    { id: 'o4', text: "Remettez l'eau chez Mamy : ouvrez la vanne sur les toits", target: 'v_mamy', done: { event: 'usager:restored', where: { id: 'mamy' } } },
    { id: 'o5', text: "Planez jusqu'à Hery et encaissez-le", target: 'hery', done: { event: 'usager:paid', where: { id: 'hery' } } },
    { id: 'o6', text: 'Rapportez les 4 reçus à Voahirana (caisse)', target: 'voahirana', done: { event: 'npc:step', where: { npcId: 'voahirana', stepId: 'remise' } } },
  ],
  process: null,
};
