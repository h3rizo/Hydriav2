// levels/L1_pompe_panne.js — three-free (TF). Andranomena (spec §6.2).
// Must match game3d_levels.LEVELS[1]: gouttes 40, slots q1 q2, par 300 s, min 90 s.
import { box } from 'a3d/levels/helpers.js';

export default {
  id: 'L1_pompe_panne', index: 1, title: 'La pompe en panne', place: 'Andranomena',
  description: 'Suivez une réparation de bout en bout : signalement, matériel du magasin, réparation, validation.',
  durationLabel: '≈ 5 min', theme: { sky: 'matin', fogNear: null, fogFar: null },
  abilities: { glide: false }, hud: { satisfaction: false, receipts: false, missionTimer: false }, satisfactionStart: 80,
  spawn: { pos: [0, 0, -3], yaw: 0 }, killY: -8, bounds: { min: [-20, -6], max: [16, 36] },
  parTimeS: 300, minTimeS: 90,
  stars: { s3: 'quiz_first_try', s3Label: 'Les 2 quiz réussis du premier coup' },
  quizSlots: [{ slot: 'q1', module: 'stocks_livraisons', intro: 'Avant de sortir le matériel :' },
              { slot: 'q2', module: 'planning_validation', intro: 'Avant de réparer :' }],
  ficheReflexe: ['Tout signalement devient une réparation suivie dans Hydria.', 'Le matériel sort du magasin avec un bon de livraison.', "Une réparation n'est finie qu'après validation du responsable."],
  statics: [
    box([-8, -1, -6], [8, 0, 2], 'grass'), box([-8, -1, 2], [6, 0, 14], 'grass'),    // zone A
    box([8, -1, -6], [16, 0, 2], 'grass'),                                           // A2 (south of plateau)
    box([-7.5, 0, -5.5], [-3.5, 2.6, -1.5], 'house_tin', { sign: 'BUREAU HYDRIA' }),
    box([-20, -1, -2], [-8, 0, 12], 'laterite'),                                     // B magasin yard
    box([-19.5, 0, -1.5], [-14.5, 3, 3.5], 'house_tin', { sign: 'MAGASIN' }),
    box([-20, -1, 22], [-2, 0, 36], 'grass'),                                        // D (BF3)
    box([4, -1, 22], [16, 0, 36], 'grass'),                                          // F
    box([6, -1, 18], [16, 0.8, 22], 'laterite'),                                     // terrace T1
    box([6, -1, 14], [16, 1.6, 18], 'laterite'),                                     // terrace T2
    box([6, -1, 2], [16, 2.4, 14], 'concrete'),                                      // plateau P (station); west edge = 2.4 m drop onto A
  ],
  waters: [
    { min: [-20, -3, 12], max: [-8, -0.4, 22], deep: true },                        // canal W1
    { min: [-8, -3, 14], max: [6, -0.4, 22], deep: true },                          // lagoon W2
    { min: [-2, -3, 22], max: [4, -0.4, 36], deep: true, flow: [0, 1] },            // ravine W3
  ],
  decor: [
    { kind: 'path', points: [[0, 0, -3], [-8, 0, 2], [-12, 0, 2]], width: 2.2 },
    { kind: 'path', points: [[-14, 0, 22], [-10, 0, 28]], width: 2.0 },
    { kind: 'ravinala', pos: [6, 0, -4] }, { kind: 'ravinala', pos: [-19, 0, 10] }, { kind: 'ravinala', pos: [-18, 0, 24] },
    { kind: 'ravinala', pos: [-3, 0, 34] }, { kind: 'ravinala', pos: [15, 0, 35] }, { kind: 'ravinala', pos: [5, 0, 35] },
    { kind: 'baobab', pos: [14.5, 0, 32], collider: { type: 'cyl', r: 1.0, h: 6 } },
    { kind: 'crate', pos: [-13.5, 0, 4] }, { kind: 'barrel', pos: [-13.8, 0, 5.2] },
    { kind: 'pipe', points: [[11, 2.45, 6], [11, 2.45, 3], [7, 2.45, 3]], radius: 0.15 },
  ],
  movers: [{ id: 'raft', size: [3, 0.4, 3], path: [[-14, -0.2, 13.6], [-14, -0.2, 20.4]], speed: 1.2, pauseS: 1.5, mode: 'pingpong', phase: 0, style: 'wood' }],
  blocks: [{ id: 'bridge1', shapes: [{ type: 'box', min: [-2, -0.3, 27], max: [4, 0, 31] }], style: 'wood',
             solidAtStart: false, offsetHidden: [6, 0, 0], animMs: 1200 }],
  jumpPads: [],
  checkpoints: [{ id: 'cp1', pos: [-14, 0, 24.5], yaw: 0 }, { id: 'cp2', pos: [10, 0, 26], yaw: 180 }, { id: 'cp3', pos: [11, 2.4, 13], yaw: 180 }],
  ouvrages: [
    { id: 'bf3', kind: 'bf', name: 'Borne fontaine BF3', pos: [-10, 0, 30], yaw: 180, state: 'broken', requiresItem: 'caisse_materiel', quizSlot: 'q2' },
    { id: 'station', kind: 'station', name: 'Station de pompage', pos: [11, 2.4, 8], yaw: 0, state: 'broken', requiresItem: 'caisse_materiel' },
  ],
  usagers: [],
  valves: [{ id: 'v1', pos: [-3.5, 0, 24.5], yaw: 180, label: 'Sortir le pont', effects: [{ op: 'setSolid', id: 'bridge1', solid: true }] }],
  npcs: [
    { id: 'rasoa', name: 'Rasoa', role: 'cheffe', pos: [1.5, 0, 1.5], yaw: 200, script: [
      { id: 'signalement', when: { objective: 'o1' }, once: true, lines: ['Bonjour ! Hery signale une fuite à la borne fontaine BF3.', 'La station de pompage fait aussi des étincelles.', 'Je crée la réparation dans Hydria : statut « Signalée ». Allez chercher le matériel au magasin.'] },
      { id: 'validation', when: { objective: 'o7' }, once: true, lines: ['Les deux ouvrages fonctionnent ? Parfait.', 'Je contrôle et je valide la réparation dans Hydria.', "Une réparation n'est terminée qu'après validation !"] },
      { id: 'rappel', when: 'always', lines: ["Suivez l'objectif affiché en haut de l'écran."] } ] },
    { id: 'fara', name: 'Fara', role: 'magasinier', pos: [-12, 0, 1.5], yaw: 90, script: [
      { id: 'remise', when: { objective: 'o2' }, once: true, quizSlot: 'q1', lines: ['Voici la caisse : joint, clé et fusible.', 'Le matériel sort du magasin avec un bon de livraison.'],
        effects: [{ op: 'give', kind: 'caisse_materiel', count: 1 }] },
      { id: 'rappel', when: 'always', lines: ['Le magasin est ouvert : revenez si besoin.'] } ] },
  ],
  goal: null,
  gouttes: [
    [0, 0.6, 1], [-3, 0.6, 4], [-6, 0.6, 6],
    [-10, 0.6, 5], [-12, 0.6, 8], [-14, 0.6, 10], [-17, 0.6, 7], [-17, 0.6, 4],
    [-14, 1.0, 15], [-14, 1.0, 17], [-14, 1.0, 19],
    [-14, 0.6, 26], [-12, 0.6, 28], [-8, 0.6, 32], [-6, 0.6, 34], [-16, 0.6, 32], [-18, 0.6, 34], [-4, 0.6, 28],
    [-1, 0.8, 29], [1, 0.8, 29], [3, 0.8, 29],
    [6, 0.6, 30], [8, 0.6, 33], [12, 0.6, 33], [14, 0.6, 29], [12, 0.6, 25], [8, 0.6, 24],
    [9, 1.5, 20], [13, 1.5, 20], [9, 2.3, 16], [13, 2.3, 16],
    [8, 3.0, 12], [14, 3.0, 12], [14, 3.0, 4], [8, 3.0, 4],
    [5, 0.6, 4], [3, 0.6, 6], [-4, 0.6, -2], [4, 0.6, -2], [0, 0.6, -5],
  ],                                                         // total = 40
  triggers: [
    { id: 't_raft', min: [-20, -1, 8], max: [-8, 3, 12] },
    { id: 't_canal_nord', min: [-20, -1, 22], max: [-2, 3, 26] },
    { id: 't_drop', min: [6, 1.5, 2], max: [9, 5, 14] },
  ],
  cameraZones: [
    { id: 'L1_canal', min: [-20, -1, 8], max: [-8, 6, 24], yaw: 0, pitch: 35, distance: 10, blendS: 0.8, orbitLimitDeg: 30 },
    { id: 'L1_terraces', min: [4, -1, 12], max: [16, 8, 24], yaw: 180, pitch: 30, distance: 9, blendS: 0.8, orbitLimitDeg: 30 },
  ],
  helpBridges: [{ id: 'hb_canal', zone: { min: [-20, -3, 10], max: [-8, 3, 22] },
                  block: { shapes: [{ type: 'box', min: [-19, -0.3, 12], max: [-17, 0, 22] }], style: 'pipe' } }],
  hints: [
    { id: 'h_talk', idleMs: 4000, anchorId: 'rasoa', text: 'Approchez-vous de Rasoa et appuyez sur {act} pour parler', doneWhen: { event: 'npc:step', where: { npcId: 'rasoa', stepId: 'signalement' } } },
    { id: 'h_raft', trigger: 't_raft', text: 'Attendez le radeau, puis montez dessus', doneWhen: { event: 'trigger:enter', where: { id: 't_canal_nord' } } },
    { id: 'h_drop', trigger: 't_drop', text: 'Pour descendre, maintenez {move} vers le bord', doneWhen: { event: 'npc:step', where: { npcId: 'rasoa', stepId: 'validation' } } },
  ],
  objectives: [
    { id: 'o1', text: 'Parlez à Rasoa (signalement de la panne)', target: 'rasoa', done: { event: 'npc:step', where: { npcId: 'rasoa', stepId: 'signalement' } } },
    { id: 'o2', text: 'Allez chercher le matériel au magasin', target: 'fara', done: { event: 'item:received', where: { kind: 'caisse_materiel' } } },
    { id: 'o3', text: 'Traversez le canal sur le radeau', target: 'cp1', done: { event: 'trigger:enter', where: { id: 't_canal_nord' } } },
    { id: 'o4', text: 'Réparez la borne fontaine BF3', target: 'bf3', done: { event: 'ouvrage:repaired', where: { id: 'bf3' } } },
    { id: 'o5', text: 'Ouvrez la vanne pour sortir le pont', target: 'v1', done: { event: 'valve:opened', where: { id: 'v1' } } },
    { id: 'o6', text: 'Montez réparer la station de pompage', target: 'station', done: { event: 'ouvrage:repaired', where: { id: 'station' } } },
    { id: 'o7', text: 'Redescendez faire valider la réparation par Rasoa', target: 'rasoa', done: { event: 'npc:step', where: { npcId: 'rasoa', stepId: 'validation' } } },
  ],
  process: { title: 'Réparation BF3 + station', steps: ['Signalée', 'Planifiée', 'En cours', 'Terminée', 'Validée'], when: [
    { event: 'npc:step', where: { npcId: 'rasoa', stepId: 'signalement' } },
    { event: 'item:received', where: { kind: 'caisse_materiel' } },
    { event: 'action:start', where: { id: 'bf3' } },
    { event: 'ouvrage:repaired', where: { id: 'station' } },
    { event: 'npc:step', where: { npcId: 'rasoa', stepId: 'validation' } } ] },
};
