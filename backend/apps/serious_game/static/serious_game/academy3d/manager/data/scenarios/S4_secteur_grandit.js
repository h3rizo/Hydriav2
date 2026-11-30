// S4 « Le secteur grandit » (spec Gestionnaire §7.1). Sans three.
export default Object.freeze({
  code: 'S4_secteur_grandit',
  titre: 'Le secteur grandit',
  map: 'mahambo',
  days: 30,
  start: { year: 1, month: 11 },
  startCash: 2500000,
  satisfaction: 65,
  managed: { count: 30, types: ['aepg', 'pmh', 'puits'] },
  acquirable: 30,
  acquireFromDay1: true,
  team: ['agent', 'tech', 'tech'],
  equipment: [{ role: 'agent', item: 'velo' }],
  stock: { petit: 3, pieces: 2, gros: 0 },
  scripted: [],
  intro: 'La campagne de litchi rapporte : reprenez de nouveaux ouvrages sans dégrader le service.',
  fiche: [
    'Reprendre un ouvrage, c’est aussi reprendre ses pannes.',
    'Embauchez avant de grandir, pas après.',
    'Un bon recouvrement finance la croissance.',
  ],
});
