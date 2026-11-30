// S3 « Pluies sur les pistes » (spec Gestionnaire §7.1). Sans three.
export default Object.freeze({
  code: 'S3_pluies_pistes',
  titre: 'Pluies sur les pistes',
  map: 'vavatenina',
  days: 30,
  start: { year: 1, month: 2 },
  startCash: 2000000,
  satisfaction: 65,
  managed: { count: 20, kioskMin: 1, types: ['aepg', 'pmh', 'puits'] },
  acquirable: 0,
  team: ['agent', 'tech', 'tech'],
  equipment: [],
  stock: { petit: 3, pieces: 2, gros: 1 },
  scripted: [
    { day: 12, hour: 6, type: 'cyclone', cuts: 3, days: 4, breakdowns: 2 },
  ],
  intro: 'La saison des pluies ralentit tout le monde : équipez vos équipes, gardez la confiance des villages et finissez le mois à l’équilibre.',
  fiche: [
    'Bottes et imperméables avant les pluies.',
    'Après un cyclone : d’abord les réseaux AEPG.',
    'Les salaires tombent le 30 : surveillez la trésorerie.',
  ],
});
