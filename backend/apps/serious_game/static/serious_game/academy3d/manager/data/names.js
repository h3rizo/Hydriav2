// Prénoms et noms malgaches courants, inventés pour le jeu (aucun usager réel). Sans three.
export const FIRST_NAMES = Object.freeze([
  'Aina', 'Andry', 'Bako', 'Fanja', 'Faly', 'Haja', 'Hery', 'Hanta', 'Lova', 'Mamy',
  'Miora', 'Nirina', 'Njaka', 'Noro', 'Rado', 'Rija', 'Sitraka', 'Tahina', 'Tiana', 'Toky',
  'Vola', 'Zo', 'Fara', 'Holy', 'Lalaina', 'Mahery', 'Ony', 'Riana', 'Sanda', 'Tsiry',
  'Voahirana', 'Fitia', 'Hasina', 'Koto', 'Liva', 'Mendrika', 'Nomena', 'Onja', 'Soa', 'Tojo',
]);

export const LAST_NAMES = Object.freeze([
  'Rakoto', 'Rabe', 'Rasoa', 'Randria', 'Rasolo', 'Razafy', 'Rafara', 'Ravelo', 'Rajao', 'Rabary',
  'Ranaivo', 'Rakotobe', 'Raharison', 'Rasoanaivo', 'Andriamanana', 'Rabemananjara', 'Razanaka', 'Raveloson',
  'Randrianasolo', 'Rakotondrabe', 'Ratsimba', 'Rafidy', 'Ramanana', 'Rasamoely', 'Rajaonarison',
  'Ralambo', 'Rainisoa', 'Ravaka', 'Rabearivelo', 'Rasendra',
]);

/** Nom déterministe à partir d'un entier (graine x indice). */
export function inventedName(n) {
  const i = Math.abs(n | 0);
  return `${FIRST_NAMES[i % FIRST_NAMES.length]} ${LAST_NAMES[Math.floor(i / FIRST_NAMES.length) % LAST_NAMES.length]}`;
}
