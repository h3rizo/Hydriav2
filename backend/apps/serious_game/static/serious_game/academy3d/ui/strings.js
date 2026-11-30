// ui/strings.js — every French UI string of Hydria Quest 3D, plus number / time formatting. Three-free.
// Templates use {name} placeholders, filled by fmt().

export const S = Object.freeze({
  // --- Start ---
  appTitle: 'Hydria Quest 3D',
  appKicker: 'Hydria Academy',
  startSubtitle: 'Une journée sur le terrain avec Koto, technicien Hydria',
  greeting: 'Bonjour {name} !',
  starsTotal: 'Étoiles : {n}/{max}',
  play: 'Jouer',
  fullscreen: 'Plein écran',
  exitFullscreen: 'Quitter le plein écran',
  version2d: 'Version 2D (simulation)',
  backAcademy: "Retour à l'Academy",
  softwareRender: 'Rendu logiciel détecté : le jeu sera lent.',
  pendingFlushed: 'Votre partie précédente a bien été enregistrée.',
  pendingWaiting: "Une partie terminée attend d'être enregistrée : elle sera envoyée dès que la connexion reviendra.",
  sessionExpired: 'Session expirée : rechargez la page pour enregistrer votre partie.',
  loadingEngine: 'Chargement du moteur 3D…',
  rotateContinue: 'Continuer en portrait',

  // --- Onboarding ---
  onboardingTitle: 'Avez-vous déjà joué à des jeux vidéo ?',
  onboardingNote: 'Vous pourrez changer ce réglage dans Pause › Aides.',
  onbNever: 'Jamais',
  onbNeverSub: 'Mode guidé : chemin lumineux, sauts assistés, pas de chute par accident.',
  onbSome: 'Un peu',
  onbSomeSub: 'Quelques aides au début, puis de plus en plus libre.',
  onbOften: 'Souvent',
  onbOftenSub: 'Aucune aide : vous connaissez les jeux de plateforme.',

  // --- Level select ---
  levelSelectTitle: 'Choisissez votre mission',
  levelLabel: 'Niveau {n}',
  levelLocked: 'Terminez le niveau précédent pour débloquer',
  levelBestTime: 'Meilleur temps : {t}',
  levelPlay: 'Jouer',
  levelReplay: 'Rejouer',
  back: 'Retour',
  starOf: 'Étoile {n} : {label}',
  star1Label: 'Terminer le niveau',
  star2Label: 'Ramasser toutes les gouttes',
  sessionUnlockNote: 'Débloqué pour cette session (partie hors ligne)',

  // --- Loading ---
  loading: 'Préparation du village…',
  loadingRun: 'Préparation de la mission…',
  loadingWait: 'Le serveur demande de patienter {s} s…',
  loadingOffline: 'Hors ligne : la partie ne sera pas enregistrée.',
  loadingTips: [
    'Astuce : une chute ne fait jamais perdre, vous repartez juste avant.',
    'Astuce : maintenez le saut pour aller plus haut.',
    "Astuce : approchez-vous d'un ouvrage puis appuyez sur Agir.",
    'Astuce : la bulle au-dessus des objets indique ce que vous pouvez faire.',
    'Astuce : une mauvaise réponse au quiz ne bloque jamais la partie.',
    'Astuce : ramassez toutes les gouttes pour gagner une étoile.',
  ],

  // --- HUD ---
  pause: 'Pause',
  objective: 'Objectif',
  objectiveDone: 'Mission accomplie !',
  objectivesTitle: 'Objectifs',
  objectivesToggle: 'Voir tous les objectifs',
  gouttes: 'Gouttes',
  score: 'Score',
  satisfaction: 'Satisfaction',
  receipts: 'Reçus {n}/{t}',
  brokenNow: 'Pannes en cours : {k}',
  missionTime: 'Temps',
  carrying: 'Vous portez : {item}',
  distance: '{d} m',
  items: Object.freeze({ caisse_materiel: 'Caisse de matériel', recu: 'Reçus' }),
  satisfactionToast: '{sign}{n} satisfaction',
  moneyToast: '+{amount}',
  scoreToast: '{sign}{n}',
  qualityLowered: 'Qualité graphique réduite pour garder le jeu fluide.',
  contextLost: "L'affichage 3D a été interrompu, reprise en cours…",
  checkpoint: 'Point de passage atteint',
  offlineChip: 'Hors ligne · non enregistré',

  // --- Prompts ---
  actionLine: '{act} {label}',
  actionInProgress: '{label}…',
  helpTitle: "Besoin d'un coup de main ?",
  helpText: 'Une passerelle peut apparaître pour vous aider à passer ce passage.',
  helpAccept: 'Faire apparaître la passerelle',
  helpDecline: 'Non merci',

  // --- Quiz ---
  quizKicker: 'Question',
  quizListen: 'Écouter',
  quizStop: 'Arrêter',
  quizChecking: 'Vérification…',
  quizCorrect: 'Bonne réponse !',
  quizTryAgain: 'Pas tout à fait… Essayez encore.',
  quizWrongSolved: 'Pas tout à fait. Voici la bonne réponse :',
  quizContinue: 'Continuer',
  quizUnderstood: 'Compris !',
  quizNoted: 'Réponse notée, correction à la fin de la partie.',
  quizOffline: 'Hors ligne : corrigé sur cet appareil.',
  quizKeysHint: 'Touches 1 à {n}',
  quizTrue: 'Vrai',
  quizFalse: 'Faux',

  // --- Dialogue ---
  dialogueContinue: 'Continuer',
  dialogueClose: 'Fermer',
  roles: Object.freeze({ cheffe: 'Cheffe de secteur', magasinier: 'Magasinier', caissiere: 'Caissière' }),

  // --- Pause menu ---
  pauseTitle: 'Pause',
  resume: 'Reprendre',
  restart: 'Recommencer le niveau',
  controls: 'Commandes',
  assists: 'Aides',
  options: 'Options',
  quitLevel: 'Quitter le niveau',
  confirmRestartTitle: 'Recommencer le niveau ?',
  confirmRestartText: 'Vous repartirez du début de ce niveau.',
  confirmQuitTitle: 'Quitter le niveau ?',
  confirmQuitText: "Votre progression dans ce niveau ne sera pas gardée.",
  yes: 'Oui',
  no: 'Non',
  saved: 'Enregistré',

  // --- Aides ---
  assistsIntro: 'Choisissez le niveau d’aide qui vous convient.',
  assistsApplyNote: 'Les changements s’appliquent au prochain niveau (la flèche vers l’objectif change tout de suite).',
  profileLabel: 'Profil',
  profiles: Object.freeze({ debutant: 'Mode guidé', occasionnel: 'Occasionnel', joueur: 'Joueur' }),
  profileSubs: Object.freeze({
    debutant: 'Toutes les aides sont actives.',
    occasionnel: 'Aides au début, puis plus de liberté.',
    joueur: 'Aucune aide, comme un jeu classique.',
  }),
  assistDetails: 'Réglages détaillés',
  assistNames: Object.freeze({
    guidePath: 'Chemin lumineux',
    objectiveArrow: 'Flèche vers l’objectif',
    landingAssist: 'Aide aux sauts',
    landingMarker: 'Ombre d’atterrissage',
    safeEdges: 'Bords sécurisés',
    infiniteGlide: 'Planer sans limite',
    relaxedTimers: 'Plus de temps',
    pauseTimersOnFall: 'Chrono arrêté après une chute',
    offerHelpBridge: 'Passerelle d’aide',
  }),
  assistDescs: Object.freeze({
    guidePath: 'Des points lumineux au sol montrent le chemin vers l’objectif.',
    objectiveArrow: 'Une flèche en haut de l’écran indique la direction et la distance.',
    landingAssist: 'Corrige un peu la trajectoire pour atterrir sur la plateforme visée.',
    landingMarker: 'Un rond au sol montre où vous allez atterrir.',
    safeEdges: 'Empêche de tomber d’un bord par accident en marchant.',
    infiniteGlide: 'Le planeur ne s’arrête pas tant que vous maintenez le saut.',
    relaxedTimers: 'Les pannes et les paiements laissent 50 % de temps en plus.',
    pauseTimersOnFall: 'Le temps de la mission s’arrête pendant une chute.',
    offerHelpBridge: 'Après plusieurs chutes au même endroit, une passerelle est proposée.',
  }),
  landingValues: Object.freeze({ fort: 'Fort', leger: 'Léger', off: 'Non' }),
  on: 'Oui',
  off: 'Non',

  // --- Options ---
  optQuality: 'Qualité graphique',
  qualityValues: Object.freeze({ auto: 'Auto', low: 'Économie', medium: 'Standard', high: 'Haute' }),
  optReducedMotion: 'Réduire les mouvements',
  optCameraDistance: 'Distance de la caméra',
  cameraValues: Object.freeze({ proche: 'Proche', normal: 'Normale', loin: 'Loin' }),
  optInvertY: "Inverser l'axe vertical",
  optVibration: 'Vibrations',
  optLeftHanded: 'Commandes pour gaucher',
  optShake: 'Secousses de caméra',
  optVolume: 'Volume',
  optTts: 'Lecture vocale',
  optBigText: 'Grand texte',
  optTtsUnavailable: 'Indisponible sur cet appareil',

  // --- Commandes ---
  controlsNew: 'Nouveau : Espace sert à sauter, E à agir.',
  deviceNames: Object.freeze({ kbm: 'Clavier et souris', pad: 'Manette', touch: 'Écran tactile' }),
  controlActions: Object.freeze({
    move: 'Se déplacer', jump: 'Sauter (maintenir = planer)', act: 'Agir', walk: 'Marcher doucement',
    cam: 'Tourner la caméra', zoom: 'Zoom de la caméra', recenter: 'Recentrer la caméra',
    objectives: 'Voir les objectifs', pause: 'Pause',
  }),

  // --- Complete ---
  completeTitle: 'Niveau terminé !',
  newStar: 'Nouvelle étoile !',
  statGouttes: 'Gouttes',
  statTime: 'Temps',
  statFalls: 'Chutes',
  statScore: 'Score',
  statGouttesValue: '{g}/{t}',
  xpGain: '+{xp} XP',
  xpLevel: 'Niveau {n}',
  xpToNext: 'Encore {xp} XP pour le niveau suivant',
  xpMax: 'Niveau maximum atteint',
  badgesEarned: 'Badge obtenu',
  ficheTitle: 'Fiche réflexe',
  ficheListen: 'Écouter',
  saving: 'Enregistrement…',
  savedOk: 'Progression enregistrée',
  savedOffline: 'Hors ligne : progression non enregistrée sur le serveur',
  savedPending: 'Connexion perdue : la partie sera envoyée au prochain chargement de la page',
  savedRejected: 'Partie non retenue ({reason})',
  savedAlready: 'Partie déjà enregistrée',
  savedError: "La partie n'a pas pu être enregistrée ({reason})",
  rejectReasons: Object.freeze({
    duree_trop_courte: 'durée trop courte',
    duree_incoherente: 'durée incohérente',
    gouttes_invalides: 'nombre de gouttes incohérent',
    partie_expiree: 'partie expirée',
    niveau_invalide: 'niveau invalide',
    partie_introuvable: 'partie introuvable',
    csrf: 'session expirée',
    session: 'session expirée',
    serveur: 'erreur du serveur',
  }),
  nextLevel: 'Niveau suivant',
  replay: 'Rejouer',
  chooseLevel: 'Choisir un niveau',
  practiceXp: 'Entraînement',
  starsXp: 'Étoiles',
  bonusXp: 'Bonus',
  allLevelsDone: 'Bravo, vous avez terminé toutes les missions !',

  // --- Fallbacks ---
  fallbackTitle: 'Impossible de lancer la 3D',
  fallbackWebgl2: 'Votre navigateur ne prend pas en charge la 3D (WebGL 2).',
  fallbackCdn: "Le moteur 3D n'a pas pu être chargé. Vérifiez votre connexion.",
  fallbackError: 'Une erreur est survenue. Rechargez la page.',
  fallbackPlay2d: 'Jouer à la version 2D',
  reload: 'Recharger la page',
});

/** Replaces {name} placeholders. */
export function fmt(template, vars = {}) {
  return String(template).replace(/\{(\w+)\}/g, (m, k) => (vars[k] !== undefined && vars[k] !== null ? String(vars[k]) : m));
}

/** Integer with the French thousands separator (>= 1000). */
export function formatInt(n) {
  const v = Math.round(Number(n) || 0);
  return v.toLocaleString('fr-FR');
}

/** Money: n.toLocaleString('fr-FR') + ' Ar' (spec §2.5). */
export function formatMoney(n) {
  return formatInt(n) + ' Ar';
}

/** Percentages never show decimals; 0.5 rounds up. */
export function formatPercent(value) {
  return Math.floor((Number(value) || 0) + 0.5) + ' %';
}

/** mm:ss (minutes may exceed 59). */
export function formatDuration(ms) {
  const total = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
  const m = Math.floor(total / 60);
  const s = total % 60;
  return String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
}

/** Signed integer for toasts ("+10", "−18"). */
export function signed(n) {
  const v = Math.round(Number(n) || 0);
  return (v >= 0 ? '+' : '−') + formatInt(Math.abs(v));
}
