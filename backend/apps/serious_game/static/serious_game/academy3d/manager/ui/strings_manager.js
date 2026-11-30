// Chaînes françaises du mode Gestionnaire (spec §9.1). Sans three, sans DOM.

export const MS = Object.freeze({
  modeTitle: 'Choisir un mode',
  modeTerrain: 'Mode Terrain',
  modeTerrainDesc: 'Parcourez les villages en 3D, réparez les ouvrages et répondez aux questions.',
  modeManager: 'Mode Gestionnaire',
  modeManagerDesc: 'Dirigez une équipe : encaissements, réparations, achats et reprise d’ouvrages.',
  scenarios: 'Scénarios',
  career: 'Carrière',
  careerDesc: 'Gérez un secteur mois après mois et montez en grade.',
  careerNew: 'Commencer une carrière',
  careerContinue: 'Continuer la carrière',
  careerReset: 'Recommencer à zéro',
  careerResetConfirm: 'Toute la progression de la carrière sera effacée. Les badges et l’XP déjà gagnés restent. Confirmer ?',
  back: 'Retour',
  play: 'Jouer',
  replay: 'Rejouer',
  next: 'Continuer',
  close: 'Fermer',
  apply: 'Appliquer',
  ignore: 'Ignorer',
  days: (n) => `${n} jours`,
  stars: 'Étoiles',
  bestScore: 'Meilleur score',
  objectives: 'Objectifs',
  starComplete: 'Terminer le scénario',
  fiche: 'Fiche réflexe',
  score: 'Score',
  xpGained: (n) => `+${n} XP`,
  offlineResult: 'Hors ligne : le résultat sera envoyé à la prochaine connexion (pas d’XP pour l’instant).',
  scenarioEnd: 'Fin du scénario',
  monthReport: 'Bilan du mois',
  rank: 'Grade',
  paused: 'Pause',
  speed: 'Vitesse',
  cash: 'Trésorerie',
  satisfaction: 'Satisfaction',
  recovery: 'Recouvrement',
  availability: 'Disponibilité',
  repairDelay: 'Délai moyen de réparation',
  unpaid: 'Impayés',
  managed: 'Ouvrages gérés',
  tasks: 'Tâches',
  shop: 'Boutique',
  dashboard: 'Tableau de bord',
  nearest: 'Le plus proche',
  nearestHint: 'Envoyer l’unité capable la plus proche',
  assignSel: 'Envoyer la sélection',
  noTasks: 'Aucune tâche en attente.',
  advisor: 'Conseil',
  advisorLevels: { auto: 'Automatique', suggest: 'Suggestions', off: 'Désactivé' },
  overdraft: 'Découvert : les achats sont bloqués et l’équipe travaille moins vite.',
  roadCut: 'Pistes coupées',
  dontShow: 'Ne plus afficher',
  tutorial: 'Didacticiel',
  ledger: 'Grand livre du mois',
  history: 'Mois précédents',
  receipts: 'Recettes',
  charges: 'Charges',
  invest: 'Investissements',
  operating: 'Résultat d’exploitation',
  noSelection: 'Cliquez sur une unité, un ouvrage ou un village.',
  team: 'Équipe',
  equipment: 'Équipement',
  parts: 'Pièces',
  ouvrages: 'Ouvrages',
  policies: 'Règles de gestion',
  hire: 'Recruter',
  fire: 'Licencier',
  fireConfirm: (name, amount) => `Licencier ${name} ? Indemnité : ${amount}.`,
  buy: 'Acheter',
  order: 'Commander',
  acquire: 'Reprendre',
  build: 'Construire un PMH',
  stock: 'Au magasin',
  onOrder: 'En commande',
  delivery: (n) => `livraison en ${n} j`,
  salary: 'Salaire',
  hireCost: 'Frais de recrutement',
  perMonth: '/ mois',
  owned: 'Équipé',
  forUnit: 'Pour',
  overtime: 'Heures supplémentaires',
  cancelTask: 'Annuler la tâche',
  carrying: 'Porte',
  skills: 'Compétences',
  skillRec: 'recouvrement',
  skillRep: 'réparation',
  arrivesTomorrow: 'Arrive demain à 7 h',
  acquireCond: (sat, rec) => `Conditions : satisfaction ≥ ${sat} % et recouvrement du mois précédent ≥ ${rec} %.`,
  acquireRisk: 'Risque de panne à la reprise : 40 %. Satisfaction des villages concernés −10.',
  smsPolicy: 'Rappels SMS avant échéance (50 Ar par SMS)',
  nightPolicy: 'Accélérer la nuit (temps de jeu ×4 entre 18 h et 6 h)',
  groupsTitle: 'Points de distribution',
  visitCare: 'Visite d’entretien',
  repairNearest: 'Réparer (le plus proche)',
  collect: 'Encaisser',
  cut: 'Couper',
  restore: 'Remettre en eau',
  validateRemote: 'Valider à distance',
  focus: 'Centrer',
  minimap: 'Mini-carte',
  messages: 'Messages',
});

export const ROLE_SHORT = Object.freeze({ agent: 'Agent', tech: 'Mpikojakoja', sup: 'Superviseur' });

export const UNIT_STATE = Object.freeze({
  idle: 'Libre', moving: 'En route', working: 'Au travail', waiting: 'Attend les pièces', off: 'Absent',
});

export const TASK_LABEL = Object.freeze({
  REPAIR: 'Réparer', VALIDATE: 'Valider la réparation', PREVENTIVE: 'Visite d’entretien', COLLECT: 'Encaisser',
  CUT: 'Couper les impayés', RESTORE: 'Remettre en eau', DEPOSIT: 'Déposer à la caisse', PICKUP: 'Retirer les pièces',
});

export const TASK_ICON = Object.freeze({
  REPAIR: 'wrench', VALIDATE: 'clipboard-check', PREVENTIVE: 'screwdriver-wrench', COLLECT: 'coins',
  CUT: 'scissors', RESTORE: 'droplet', DEPOSIT: 'building-columns', PICKUP: 'box-open',
});

export const OUVRAGE_TYPE = Object.freeze({ aepg: 'Réseau AEPG', pmh: 'Pompe à motricité humaine', puits: 'Puits', site: 'Site à équiper' });
export const OUVRAGE_STATE = Object.freeze({ ok: 'En service', broken: 'En panne', repairing: 'En réparation', building: 'En construction' });
export const SEVERITY = Object.freeze(['mineure', 'moyenne', 'majeure']);
export const REPAIR_STATUS = Object.freeze({ signalee: 'signalée', planifiee: 'planifiée', en_cours: 'en cours', terminee: 'terminée', validee: 'validée', validee_tacite: 'validée (tacite)' });

export const GROUP_KIND = Object.freeze({
  bp: 'Branchements privés', bi: 'Branchements institutionnels', kiosque: 'Kiosques', bf: 'Bornes fontaines',
  pmh: 'Usagers PMH', puits: 'Usagers du puits',
});
export const BILLING = Object.freeze({ forfait: 'forfait', volume: 'au volume' });

export const ITEM = Object.freeze({
  bottes: { label: 'Bottes', icon: 'socks', desc: 'Moins ralenti dans la boue.' },
  impermeable: { label: 'Imperméable', icon: 'umbrella', desc: 'Travaille sous la pluie sans pénalité.' },
  sac: { label: 'Sac à dos', icon: 'bag-shopping', desc: 'Porte 2 lots de pièces au lieu d’un.' },
  outils: { label: 'Caisse à outils', icon: 'toolbox', desc: 'Réparations 20 % plus rapides.' },
  mvola: { label: 'Téléphone MVola', icon: 'mobile', desc: 'Plus d’usagers paient lors des visites.' },
  velo: { label: 'Vélo', icon: 'bicycle', desc: 'Environ 3 fois plus rapide qu’à pied sur route.' },
  moto: { label: 'Moto', icon: 'motorcycle', desc: 'Très rapide, porte 4 lots ; carburant au kilomètre.' },
});

export const PART = Object.freeze({
  petit: 'Petit matériel', pieces: 'Pièces de rechange', gros: 'Gros matériel',
});

export const LEDGER_CAT = Object.freeze({
  recette: 'Encaissements', rbf: 'Indemnités RBF', salaire: 'Salaires', fixe: 'Frais fixes', entretien: 'Entretien',
  equipement: 'Équipement', pieces: 'Pièces', reprise: 'Reprises', construction: 'Construction', recrutement: 'Recrutement',
  carburant: 'Carburant', sms: 'SMS', heures_sup: 'Heures supplémentaires', perte: 'Pertes', charge: 'Autres charges',
});

export const ERRORS = Object.freeze({
  pieces_manquantes: 'Pièces manquantes : commandez-les ou passez au magasin.',
  role: 'Cette unité ne sait pas faire cette tâche.',
  tresorerie: 'Trésorerie insuffisante.',
  aucune_unite: 'Aucune unité capable n’est disponible.',
  parametres: 'Action impossible.',
  chemin: 'Aucun chemin praticable (piste coupée ?).',
  rien_a_couper: 'Rien à couper ici.',
  rien_a_remettre: 'Aucun point à remettre en eau.',
  ouvrage_en_panne: 'L’ouvrage est en panne : réparez-le d’abord.',
  deja_entretenu: 'Visite d’entretien déjà faite récemment.',
  derniere_unite: 'Impossible de licencier la dernière personne de l’équipe.',
  deja_equipe: 'Cette personne a déjà cet équipement.',
  pas_au_meme_endroit: 'Les deux personnes doivent être au même endroit.',
  non_reprenable: 'Cet ouvrage ne peut pas être repris.',
  satisfaction: 'Satisfaction trop basse pour reprendre un ouvrage.',
  recouvrement: 'Recouvrement du mois précédent trop bas pour reprendre un ouvrage.',
  non_disponible: 'Disponible à partir du grade 3 en carrière.',
  superviseur: 'Un superviseur technique est nécessaire.',
  partie_terminee: 'La partie est terminée.',
  tache_terminee: 'Cette tâche est déjà terminée.',
  grade: 'Débloqué au grade 2 de la carrière (Responsable de secteur).',
  commande_inconnue: 'Commande inconnue.',
  occupe: 'Cette unité est occupée.',
  absent: 'Cette unité n’est pas encore arrivée.',
});

export function errorText(code) { return ERRORS[code] || `Action refusée (${code || 'inconnu'}).`; }

/** Libellés des objectifs (étoiles 2 et 3) par règle, alignés sur objectives.js. */
export const RULE_LABEL = Object.freeze({
  s1_echeances: 'Kiosques encaissés à 80 % le 5 et branchements à 70 % le 15',
  s1_remises_tresorerie: 'Aucune remise en eau en retard et trésorerie finale ≥ trésorerie de départ',
  s2_delai: 'Délai moyen de réparation ≤ 36 h',
  s2_preventif: 'Au moins 3 visites d’entretien, aucune re-panne, toutes les réparations validées',
  s3_satisfaction: 'Satisfaction ≥ 65 % à la fin',
  s3_solde: 'Résultat d’exploitation du mois ≥ 0',
  s4_croissance: 'Reprendre au moins 3 ouvrages avec une satisfaction ≥ 60 %',
  s4_resultat: 'Résultat du mois ≥ 300 000 Ar et recouvrement ≥ 75 %',
});

export const RANK_TITLE = Object.freeze({
  1: 'Responsable stagiaire', 2: 'Responsable de secteur', 3: 'Responsable de commune', 4: 'Chef de zone',
});
