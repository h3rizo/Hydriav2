// levels/L3_chateau.js — three-free (TF). Hub, then scaffold (spec §6.4).
// Must match game3d_levels.LEVELS[3]: gouttes 50, slots q1 q2 q3, par 360 s, min 80 s.
import { box, line, padArc } from 'a3d/levels/helpers.js';

export default {
  id: 'L3_chateau', index: 3, title: "Journée chargée au château d'eau", place: 'Andranomena-Centre',
  description: "Les pannes s'enchaînent : traitez la plus urgente, puis grimpez remplir le château d'eau.",
  durationLabel: '≈ 6 min', theme: { sky: 'midi', fogNear: null, fogFar: null },
  abilities: { glide: true }, hud: { satisfaction: true, receipts: false, missionTimer: true }, satisfactionStart: 80,
  spawn: { pos: [0, 0, -14], yaw: 0 }, killY: -8, bounds: { min: [-20, -20], max: [20, 40] },
  parTimeS: 360, minTimeS: 80,
  stars: { s3: 'service_exemplaire', s3Label: 'Service exemplaire : aucune panne manquée' },
  quizSlots: [{ slot: 'q1', module: 'dashboards_controles', intro: 'Avant de tourner la vanne :' },
              { slot: 'q2', module: 'data_villages_ouvrages', intro: 'Avant de tourner la vanne :' },
              { slot: 'q3', module: 'dashboards_controles', intro: 'Avant la vanne maîtresse :' }],
  ficheReflexe: ["Une vanne fermée prive tout un quartier d'eau.", "Traitez d'abord la panne la plus ancienne.", 'Les tableaux de bord servent à repérer les anomalies.'],
  statics: [
    box([-20, -1, -20], [20, 0, 20], 'grass'),                                // hub
    box([-20, -1, 27], [20, 0, 40], 'grass'),                                 // behind the château (decor only, unreachable)
    box([-20, 0, 25], [20, 12.5, 26], 'invisible'),                           // back wall of the scaffold
    box([-8, 0, 2], [-4, 2.6, 6], 'house_tin'), box([4, 0, 6], [8, 2.6, 10], 'house_tin'),
    box([2, 0, -8], [4, 1.0, -6], 'wood'), box([-4, 0, -4], [-2, 1.0, -2], 'wood'),          // stalls
    box([-3.6, 0, 3], [-2, 1.2, 5], 'wood'), box([8.4, 0, 7], [9.8, 1.2, 9], 'wood'),        // climb aids to the roofs
    // scaffold row 1 (z 22..25)
    box([-10, -1, 20], [-6, 0.8, 25], 'wood'),                                // P1 (entry from the hub, behind the gate)
    box([-4.4, 1.4, 22], [-0.4, 1.8, 25], 'wood'),                            // P2
    box([1.2, 2.4, 22], [5.2, 2.8, 25], 'wood'),                              // P3
    box([6.8, 3.4, 22], [10.8, 3.8, 25], 'wood'),                             // P4 balcony 1
    // scaffold row 2
    box([6.8, 7.6, 22], [10.8, 8.0, 25], 'wood'),                             // P5
    box([1.2, 8.6, 22], [5.2, 9.0, 25], 'wood'),                              // P6
    box([-4.4, 9.6, 22], [-0.4, 10.0, 25], 'wood'),                           // P7 balcony 2
    box([-10, 10.6, 22], [-6, 11.0, 25], 'wood'),                             // P8 balcony 3 + pad
  ],
  waters: [{ min: [-20, -3, 20], max: [20, -0.4, 27], deep: true }],          // settling basin under the scaffold
  decor: [
    { kind: 'pipe', points: [[0, -0.2, 27], [0, 0.15, 19], [-14, 0.15, 8]], radius: 0.18 },
    { kind: 'pipe', points: [[0, 0.15, 10], [14, 0.15, -4]], radius: 0.15 },
    { kind: 'pipe', points: [[0, 0.15, 10], [-12, 0.15, -12]], radius: 0.15 },
    { kind: 'ravinala', pos: [-18, 0, -18] }, { kind: 'ravinala', pos: [18, 0, -18] }, { kind: 'ravinala', pos: [18, 0, 10] },
    { kind: 'baobab', pos: [16, 0, 14], collider: { type: 'cyl', r: 1.0, h: 6 } },
    { kind: 'rice_patch', pos: [14, 0, -14], size: [8, 6] }, { kind: 'flowers', pos: [-15, 0, 0] },
  ],
  movers: [{ id: 'lift', size: [2.5, 0.4, 3], path: [[12.55, 3.6, 23.5], [12.55, 7.8, 23.5]], speed: 1.0, pauseS: 1.5, mode: 'pingpong', phase: 0, style: 'metal' }],
  blocks: [{ id: 'gate', style: 'metal', solidAtStart: true, offsetHidden: [0, -2.4, 0], animMs: 1000, shapes: [
    { type: 'box', min: [-11, 0, 19.4], max: [-5, 2.2, 20] },
    { type: 'box', min: [-11, 0, 20], max: [-10, 2.2, 21.5] },
    { type: 'box', min: [-6, 0, 20], max: [-5, 2.2, 21.5] } ] }],
  // activeAfter (P4 extension): the pad stays inert until o4 (vanne maîtresse) is done, so landing on P8 from P7
  // cannot launch the player onto the tank before the last valve is opened.
  jumpPads: [{ id: 'pad_top', pos: [-7, 11.0, 23.5], r: 0.7, target: [-2, 15, 29], apexAbove: 1.5, lockMs: 600, activeAfter: 'o4' }],
  checkpoints: [{ id: 'cp1', pos: [8.5, 3.8, 23.3], yaw: 90 }, { id: 'cp2', pos: [-1.5, 10.0, 23.3], yaw: 270 }, { id: 'cp3', pos: [-9.3, 11.0, 22.7], yaw: 90 }],
  ouvrages: [
    { id: 'bf2', kind: 'bf', name: 'Borne fontaine BF2', pos: [-14, 0, 8], yaw: 90, state: 'healthy', failAtS: 8, deadlineS: 35 },
    { id: 'pmh', kind: 'pompe', name: 'Pompe PMH Est', pos: [14, 0, -4], yaw: 270, state: 'healthy', failAtS: 30, deadlineS: 35 },
    { id: 'kiosque_so', kind: 'kiosque', name: 'Kiosque Sud-Ouest', pos: [-12, 0, -12], yaw: 90, state: 'healthy', failAtS: 34, deadlineS: 35 },
    { id: 'chateau', kind: 'chateau', name: "Château d'eau", pos: [0, 0, 31], yaw: 180, state: 'healthy', interactive: false,
      params: { tankBottom: 12.6, tankTop: 15, radius: 6, level: 0 },
      colliders: [ { type: 'cyl', c: [0, 31], r: 6, y0: 12.6, y1: 15, style: 'metal' },
                   { type: 'cyl', c: [-4.2, 27.2], r: 0.45, y0: 0, y1: 12.6 }, { type: 'cyl', c: [4.2, 27.2], r: 0.45, y0: 0, y1: 12.6 },
                   { type: 'cyl', c: [-4.2, 34.8], r: 0.45, y0: 0, y1: 12.6 }, { type: 'cyl', c: [4.2, 34.8], r: 0.45, y0: 0, y1: 12.6 } ] },
  ],
  usagers: [],
  valves: [
    { id: 'v1', pos: [9.8, 3.8, 24.2], yaw: 180, quizSlot: 'q1', label: 'Ouvrir la vanne 1', effects: [{ op: 'setLevel', id: 'chateau', value: 0.33 }] },
    { id: 'v2', pos: [-3.6, 10.0, 24.2], yaw: 180, quizSlot: 'q2', label: 'Ouvrir la vanne 2', effects: [{ op: 'setLevel', id: 'chateau', value: 0.66 }] },
    { id: 'v3', pos: [-9.2, 11.0, 24.2], yaw: 180, quizSlot: 'q3', label: 'Ouvrir la vanne maîtresse', effects: [{ op: 'setLevel', id: 'chateau', value: 1.0 }] },
  ],
  npcs: [{ id: 'rasoa', name: 'Rasoa', role: 'cheffe', pos: [1.5, 0, -11], yaw: 200, autoTalk: true, script: [
    { id: 'brief', when: 'always', once: true, lines: ['Journée chargée : les ouvrages vont tomber en panne.', "Quand plusieurs pannes arrivent, traitez d'abord la plus ancienne.", "Ensuite, montez remplir le château d'eau."] },
    { id: 'rappel', when: 'always', lines: ['La flèche vous montre la panne la plus urgente.'] } ] }],
  goal: { id: 'goal', pos: [0, 15, 32] },
  gouttes: [
    ...line([-4, 0.6, -10], [4, 0.6, -10], 5), ...line([-6, 0.6, -2], [-12, 0.6, 6], 4), ...line([5, 0.6, -9], [12, 0.6, -5], 4),
    [-6, 3.2, 4], [6, 3.2, 8], [3, 1.6, -7], [-3, 1.6, -3], [-9, 0.6, -9], [-6, 0.6, -12], [-10, 0.6, -15],
    [-9, 1.4, 23.5], [-7, 1.4, 23.5], [-5.2, 2.6, 23.5], [-3.4, 2.4, 23.5], [-1.4, 2.4, 23.5], [0.4, 3.6, 23.5],
    [2.2, 3.4, 23.5], [4.2, 3.4, 23.5], [6.0, 4.6, 23.5], [7.8, 4.4, 23.0], [9.0, 4.4, 23.0],
    [12.55, 5.0, 23.5], [12.55, 6.6, 23.5],
    [7.8, 8.6, 23.5], [9.8, 8.6, 23.5], [6.0, 9.8, 23.5], [2.2, 9.6, 23.5], [4.2, 9.6, 23.5], [0.4, 10.8, 23.5],
    [-2.4, 10.6, 23.0], [-1.0, 10.6, 23.0], [-5.2, 11.8, 23.5], [-8.5, 11.6, 23.0], [-6.6, 11.6, 22.6],
    // P4 fix: the spec's tank gouttes [1, 15.6, 31] / [-1, 15.6, 33] sat 1.41 m from the flag (inside goalRadius 1.5),
    // so walking to them ended the level first. Moved to ≥ 3 m from the flag, still on the tank top.
    ...padArc([-7, 11.0, 23.5], [-2, 15, 29], 1.5, 4), [2.5, 15.6, 30], [-3, 15.6, 32],
  ],                                                         // total = 20 + 24 + 6 = 50
  triggers: [
    { id: 't_gate', min: [-12, -1, 15], max: [-4, 3, 20] },
    { id: 't_lift', min: [6.8, 3.5, 22], max: [11, 6, 25] },
    { id: 't_row2', min: [-11, 7.5, 21], max: [14, 12, 26] },
  ],
  cameraZones: [{ id: 'L3_scaffold', min: [-13, 0, 18], max: [15, 20, 27], yaw: 0, pitch: 12, distance: 15, blendS: 1.0, orbitLimitDeg: 15, targetLock: { z: 23.5 } }],
  helpBridges: [],
  hints: [
    { id: 'h_prio', showOn: { event: 'ouvrage:broken' }, idleMs: 0, maxShows: 1, durationMs: 4500, text: 'Une panne ! Suivez la flèche et réparez avec {act}' },
    { id: 'h_two', showOn: { event: 'ouvrage:broken', count: 2 }, idleMs: 0, maxShows: 1, durationMs: 4500, text: 'Plusieurs pannes : commencez par la plus ancienne.' },
    { id: 'h_gate', trigger: 't_gate', text: 'La passerelle ouvrira quand toutes les pannes seront traitées.', doneWhen: { event: 'objective:done', where: { id: 'o1' } } },
    { id: 'h_lift', trigger: 't_lift', text: "Attendez l'ascenseur, puis montez dessus", doneWhen: { event: 'trigger:enter', where: { id: 't_row2' } } },
  ],
  objectives: [
    { id: 'o1', text: 'Réparez les pannes des ouvrages ({done}/{total})', target: '@urgent', done: { event: 'ouvrage:resolved', count: 3, total: 3 },
      onDone: [{ op: 'setSolid', id: 'gate', solid: false }, { op: 'feed', text: "Toutes les pannes sont traitées : montez remplir le château d'eau.", tone: 'success' }] },
    { id: 'o2', text: "Ouvrez la vanne 1 du château d'eau", target: 'v1', done: { event: 'valve:opened', where: { id: 'v1' } } },
    { id: 'o3', text: 'Ouvrez la vanne 2', target: 'v2', done: { event: 'valve:opened', where: { id: 'v2' } } },
    { id: 'o4', text: 'Ouvrez la vanne maîtresse', target: 'v3', done: { event: 'valve:opened', where: { id: 'v3' } } },
    { id: 'o5', text: 'Montez sur la cuve et rejoignez le drapeau', target: 'goal', done: { event: 'goal:reached' } },
  ],
  process: null,
};
