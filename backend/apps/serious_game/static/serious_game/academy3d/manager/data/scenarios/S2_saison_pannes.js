// S2 « La saison des pannes » (spec Gestionnaire §7.1). Sans three.
export default Object.freeze({
  code: 'S2_saison_pannes',
  titre: 'La saison des pannes',
  map: 'ampasina',
  days: 15,
  start: { year: 1, month: 3 },
  startCash: 1200000,
  satisfaction: 65,
  managed: { count: 10, aepgCount: 1, types: ['pmh', 'puits'] },
  acquirable: 0,
  team: ['tech', 'tech'],
  equipment: [],
  stock: { petit: 2, pieces: 1, gros: 0 },
  scripted: [
    { day: 1, hour: 9, type: 'breakdown', rank: 0, severity: 0 },
    { day: 2, hour: 11, type: 'breakdown', rank: 4, severity: 1 },
    { day: 4, hour: 8, type: 'breakdown', rank: 2, severity: 2 },
    { day: 6, hour: 14, type: 'breakdown', rank: 7, severity: 0 },
    { day: 9, hour: 10, type: 'breakdown', rank: 5, severity: 1 },
    { day: 12, hour: 9, type: 'breakdown', rank: 9, severity: 0 },
  ],
  intro: 'Les pompes vieillissent : réparez vite, gardez du stock, faites du préventif et faites valider les réparations.',
  fiche: [
    'Une panne signalée est planifiée le jour même.',
    'Pas de pièce, pas de réparation : commandez avant la rupture.',
    'Une réparation validée ne revient pas.',
  ],
});
