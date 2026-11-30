// levels/L0_premier_jour.js — three-free (TF). Tutorial level, Ampasina (spec §6.1).
// Must match game3d_levels.LEVELS[0]: gouttes 30, slot q1, par 240 s, min 60 s.
import { box, padArc } from 'a3d/levels/helpers.js';

export default {
  id: 'L0_premier_jour', index: 0, title: 'Premier jour au village', place: 'Ampasina',
  description: "Découvrez les trois gestes du technicien : se déplacer, sauter et agir. Réparez une borne fontaine et rendez l'eau à Tiana.",
  durationLabel: '≈ 4 min', theme: { sky: 'matin', fogNear: null, fogFar: null },
  abilities: { glide: false }, hud: { satisfaction: false, receipts: false, missionTimer: false }, satisfactionStart: 80,
  spawn: { pos: [0, 0, -3], yaw: 0 }, killY: -8, bounds: { min: [-10, -6], max: [10, 80] },
  parTimeS: 240, minTimeS: 60,
  stars: { s3: 'quiz_first_try', s3Label: 'Quiz réussi du premier coup' },
  quizSlots: [{ slot: 'q1', module: 'usage_intro', intro: 'Avant de réparer, une question :' }],
  ficheReflexe: ['Signalez toute fuite, même petite.', 'Manœuvrez le robinet sans forcer.', "Chaque point d'eau est suivi dans Hydria."],
  statics: [
    box([-10, -1, -6], [10, 0, 26], 'grass'),               // village square + path
    box([-9, 0, -5], [-5, 2.6, -1], 'house_tin', { sign: 'BUREAU HYDRIA' }),
    box([-10, 0, 23.4], [10, 0.5, 24.0], 'brick'),          // muret (must jump)
    box([-10, -1, 26], [10, -0.6, 27], 'laterite'),         // caniveau, 0.6 m deep ditch (safe)
    box([-10, -1, 27], [10, 0, 40], 'grass'),
    box([-1.5, -1, 41.2], [1.5, 0, 44.2], 'rock'),          // stepping stone S1 (gaps 1.2 / 1.4 / 1.4)
    box([-0.5, -1, 45.6], [2.5, 0, 48.6], 'rock'),          // stepping stone S2
    box([-10, -1, 50], [10, 0, 80], 'grass'),
    box([-9.5, 0, 53.5], [-6, 2.6, 56.5], 'house_tin'),     // Aina's house
    box([6, 0, 57.5], [9.5, 2.6, 60.5], 'house_tin'),       // Tiana's house
    box([-3, 0, 69], [3, 4, 75], 'kiosque', { sign: 'KIOSQUE HYDRIA' }),
  ],
  waters: [{ min: [-10, -3, 40], max: [10, -0.4, 50], deep: true, flow: [1, 0] }],
  decor: [
    { kind: 'path', points: [[0, 0, -3], [0, 0, 8], [3, 0, 16], [4, 0, 19]], width: 2.2 },
    { kind: 'path', points: [[0, 0, 28], [0, 0, 40]], width: 2.2 },
    { kind: 'path', points: [[0, 0, 50], [0, 0, 63]], width: 2.2 },
    { kind: 'ravinala', pos: [-8, 0, 6] }, { kind: 'ravinala', pos: [8, 0, 8], yaw: 40 },
    { kind: 'ravinala', pos: [-8, 0, 18], yaw: 80 }, { kind: 'ravinala', pos: [8, 0, 32] },
    { kind: 'ravinala', pos: [-8, 0, 35], yaw: 120 }, { kind: 'ravinala', pos: [-8, 0, 65] }, { kind: 'ravinala', pos: [8, 0, 66], yaw: 200 },
    { kind: 'baobab', pos: [8, 0, 37], collider: { type: 'cyl', r: 1.0, h: 6 } },
    { kind: 'rock', pos: [-6, 0, 39.5], scale: 1.2 }, { kind: 'rock', pos: [6, 0, 50.5] },
    { kind: 'flowers', pos: [-3, 0, 12] }, { kind: 'bush', pos: [6, 0, 14] },
  ],
  movers: [], blocks: [],
  jumpPads: [{ id: 'pad1', pos: [0, 0, 63], r: 0.8, target: [0, 4, 72], apexAbove: 2.5, lockMs: 600 }],
  checkpoints: [{ id: 'cp1', pos: [0, 0, 28.5], yaw: 0 }, { id: 'cp2', pos: [0, 0, 52], yaw: 0 }],
  ouvrages: [{ id: 'bf1', kind: 'bf', name: 'Borne fontaine BF1', pos: [4, 0, 19], yaw: 180, state: 'broken', quizSlot: 'q1' }],
  usagers: [
    { id: 'aina', name: 'Aina', pos: [-4, 0, 55], yaw: 90, state: 'due', amount: 2500, branchement: 'BP', restoreBy: 'action', variant: 0 },
    { id: 'tiana', name: 'Tiana', pos: [4, 0, 59], yaw: 270, state: 'cut_off', amount: 3000, branchement: 'BP', restoreBy: 'action', variant: 1 },
  ],
  valves: [],
  npcs: [{ id: 'rasoa', name: 'Rasoa', role: 'cheffe', pos: [-2.5, 0, 1], yaw: 150, autoTalk: false, variant: 0, script: [
    { id: 'accueil', when: 'always', once: true, lines: ['Bonjour, je suis Rasoa, cheffe de site.', "Aujourd'hui, vous êtes Koto, technicien Hydria.", "Suivez l'objectif affiché en haut de l'écran."] },
    { id: 'rappel', when: 'always', lines: ['Courage, vous vous débrouillez très bien !'] },
  ] }],
  // P4 fix: spec [1, 4, 73] is 1.41 m from the pad landing [0, 4, 72] (< goalRadius 1.5), which ended the level on
  // landing and made the roof goutte [-1.5, 4.6, 73.5] (and ★2) unreachable. Moved to the far corner of the roof.
  goal: { id: 'goal', pos: [1.8, 4, 73.8] },
  gouttes: [
    [0, 0.6, 2], [0, 0.6, 4], [0, 0.6, 6], [0.5, 0.6, 8], [1.2, 0.6, 10], [2, 0.6, 12], [2.8, 0.6, 14], [3.5, 0.6, 16],
    [2.5, 0.6, 20.5], [5.5, 0.6, 20.5],
    [1, 1.3, 23.7], [3, 1.3, 23.7], [1, 1.0, 26.5], [3, 1.0, 26.5],
    [0, 1.4, 40.6], [0, 0.9, 42.7], [1, 1.4, 44.9], [1, 0.9, 47.1], [1, 1.4, 49.3],
    [-2, 0.6, 53], [-2, 0.6, 56], [2, 0.6, 56], [2, 0.6, 59],
    ...padArc([0, 0, 63], [0, 4, 72], 2.5, 6),
    [-1.5, 4.6, 73.5],
  ],                                                         // total = 30
  triggers: [
    { id: 't_bf1', min: [0, -1, 15], max: [8, 3, 23] },
    { id: 't_muret', min: [-10, -1, 21], max: [10, 3, 23.4] },
    { id: 't_river', min: [-10, -1, 36], max: [10, 3, 40] },
    { id: 't_river_done', min: [-10, -1, 50], max: [10, 3, 54] },
    { id: 't_aina', min: [-8, -1, 51], max: [0, 3, 58] },
    { id: 't_pad', min: [-3, -1, 60], max: [3, 3, 66] },
  ],
  cameraZones: [{ id: 'L0_river', min: [-10, -3, 37], max: [10, 4, 50], yaw: 0, pitch: 32, distance: 9, blendS: 0.8, orbitLimitDeg: 30 }],
  helpBridges: [{ id: 'hb_river', zone: { min: [-10, -3, 38], max: [10, 3, 50] },
                  block: { shapes: [{ type: 'box', min: [-1.5, -0.3, 40], max: [1.5, 0, 50] }], style: 'pipe' } }],
  hints: [
    { id: 'h_move', text: 'Avancez avec {move}', idleMs: 2500, doneWhen: { event: 'goutte:collected', count: 3 } },
    { id: 'h_act', trigger: 't_bf1', anchorId: 'bf1', text: 'Approchez-vous, puis {act} pour réparer', doneWhen: { event: 'action:start', where: { id: 'bf1' } } },
    { id: 'h_jump', trigger: 't_muret', text: 'Sautez avec {jump}', idleMs: 1500, doneWhen: { event: 'player:jump', count: 2 } },
    // idleMs: 0 added (P4): with the 2500 ms default the reassurance would almost never show right after a fall.
    { id: 'h_fall', showOn: { event: 'player:fall' }, idleMs: 0, maxShows: 1, durationMs: 3500, text: 'Pas de panique : vous revenez juste avant.' },
    { id: 'h_pay', trigger: 't_aina', anchorId: 'aina', text: "Approchez-vous d'Aina, puis {act} pour encaisser", doneWhen: { event: 'usager:paid', where: { id: 'aina' } } },
    { id: 'h_restore', showOn: { event: 'usager:state', where: { id: 'tiana', state: 'restore_pending' } }, idleMs: 0, anchorId: 'tiana',
      text: "Paiement reçu : remettez l'eau avec {act} !", doneWhen: { event: 'usager:restored', where: { id: 'tiana' } } },
    { id: 'h_pad', trigger: 't_pad', text: "Marchez sur le jet d'eau pour monter sur le toit", doneWhen: { event: 'player:jump', where: { kind: 'pad' } } },
  ],
  objectives: [
    { id: 'o1', text: "Avancez jusqu'à la borne fontaine BF1", target: 'bf1', done: { event: 'trigger:enter', where: { id: 't_bf1' } } },
    { id: 'o2', text: 'Réparez la borne fontaine BF1', target: 'bf1', done: { event: 'ouvrage:repaired', where: { id: 'bf1' } } },
    { id: 'o3', text: 'Franchissez le muret et le ruisseau', target: 'cp2', done: { event: 'trigger:enter', where: { id: 't_river_done' } } },
    { id: 'o4', text: "Encaissez le paiement d'Aina", target: 'aina', done: { event: 'usager:paid', where: { id: 'aina' } } },
    { id: 'o5', text: "Encaissez Tiana, puis remettez-lui l'eau", target: 'tiana', done: { event: 'usager:restored', where: { id: 'tiana' } } },
    { id: 'o6', text: "Prenez le jet d'eau et rejoignez le drapeau", target: 'goal', done: { event: 'goal:reached' } },
  ],
  process: null,
};
