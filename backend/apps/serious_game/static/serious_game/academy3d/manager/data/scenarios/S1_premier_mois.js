// S1 « Premier mois de facturation » (spec Gestionnaire §7.1). Sans three.
export default Object.freeze({
  code: 'S1_premier_mois',
  titre: 'Premier mois de facturation',
  map: 'anjahambe',
  days: 16,
  start: { year: 1, month: 10 },
  startCash: 1500000,
  satisfaction: 65,
  managed: { count: 6, kioskMin: 2, types: ['aepg', 'pmh', 'puits'] },
  acquirable: 0,
  team: ['agent', 'tech'],
  equipment: [],
  stock: { petit: 4, pieces: 2, gros: 0 },
  scripted: [
    { day: 3, hour: 9, type: 'breakdown', rank: 1, severity: 0 },
    { day: 9, hour: 10, type: 'breakdown', rank: 3, severity: 1 },
  ],
  intro: 'Encaissez les kiosques avant le 5 et les branchements avant le 15, déposez l’argent à la caisse, réparez vite.',
  fiche: [
    'Kiosques avant le 5, BP avant le 15.',
    'Tout encaissement revient à la caisse le jour même.',
    'Payé = remis en eau dans les 48 h.',
  ],
});
