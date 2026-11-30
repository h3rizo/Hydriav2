// Carrière (spec Gestionnaire §7.2) : départ à Anjahambe, rang 1. Sans three.
export default Object.freeze({
  code: 'career',
  titre: 'Carrière',
  map: 'anjahambe',
  days: 0,
  start: { year: 1, month: 10 },
  startCash: 2000000,
  satisfaction: 65,
  managed: { count: 6, kioskMin: 2, types: ['aepg', 'pmh', 'puits'] },
  acquirable: -1,
  team: ['agent', 'tech'],
  equipment: [],
  stock: { petit: 4, pieces: 2, gros: 0 },
  scripted: [],
  events: true,
  intro: 'Gérez votre secteur mois après mois.',
  fiche: [],
});
