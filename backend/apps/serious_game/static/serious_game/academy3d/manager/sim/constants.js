// Hydria Quest 3D - mode Gestionnaire : constantes de simulation (spec Gestionnaire §2 et §3).
// Sans three, sans DOM. Seule source de vérité côté client ; valeurs gelées.

const deepFreeze = (o) => { Object.values(o).forEach((v) => { if (v && typeof v === 'object') deepFreeze(v); }); return Object.freeze(o); };

export const MCONST = deepFreeze({
  VERSION: 'a3dm-1.0.0',
  TIME_RATE: 1200,             // secondes de jeu par seconde réelle à x1 (72 s réelles par jour)
  DAY_S: 86400,
  HOUR_S: 3600,
  SUBSTEP_S: 60,               // sous-pas maximal
  WORK_START_H: 7,
  WORK_END_H: 17,
  MONTH_DAYS: 30,
  START_HOUR: 6,               // une partie commence le jour 1 à 06:00 (émission des factures)
  INVOICE_HOUR: 6,
  PAYMENT_HOUR: 12,            // tirage quotidien des paiements spontanés
  SMS_HOUR: 8,
  CLOSE_HOUR: 17,              // salaires et bilan le 30 à 17:00
  END_HOUR: 18,                // fin d'un scénario : dernier jour à 18:00

  // §2.3 saisons (mois 1 à 12)
  RAIN_MONTHS: [12, 1, 2, 3],
  LEAN_MONTHS: [2, 3, 4],
  COOL_MONTHS: [4, 5, 6, 7, 8],
  DRY_MONTHS: [9, 10, 11],
  LITCHI_MONTHS: [11, 12],
  LEAN_CAPACITY: 0.85,
  LITCHI_CAPACITY: 1.10,
  DRY_DEMAND: 1.15,
  RAIN_BREAK: { aepg: 1.4, pmh: 1.2, puits: 1.2, site: 1 },
  DRY_BREAK: { aepg: 1, pmh: 1.2, puits: 1, site: 1 },
  SEASONAL_OFF_P: 0.2,
  RAIN_WORK_PENALTY: 1.25,
  MUD: {
    pied: { nationale: 1.0, provinciale: 0.95, communale: 0.95, route: 0.95, piste: 0.85, sentier: 0.8, autre: 0.8, raccord: 0.85 },
    velo: { nationale: 0.95, provinciale: 0.85, communale: 0.85, route: 0.85, piste: 0.6, sentier: 0.55, autre: 0.55, raccord: 0.6 },
    moto: { nationale: 0.95, provinciale: 0.85, communale: 0.85, route: 0.85, piste: 0.6, sentier: 0.5, autre: 0.5, raccord: 0.6 },
  },
  VELO_KMH: { nationale: 14, provinciale: 13, communale: 12, route: 12, piste: 10, sentier: 6, autre: 8, raccord: 4 },
  WALK_KMH: 4,

  // §3.1 ouvrages
  BREAK_BASE: { aepg: 1 / 45, pmh: 1 / 90, puits: 1 / 180, site: 0 },
  AGE_K: 0.03, AGE_FREE: 5, AGE_MAX: 2.0, AGE_DEFAULT: 10,
  WEAR_K: 0.01, WEAR_MAX: 1.5,
  PREVENTIVE_FACTOR: 0.5, PREVENTIVE_DAYS: 30, PREVENTIVE_SUGGEST_DAYS: 60,
  SEVERITY_P: [0.6, 0.3, 0.1],            // mineure, moyenne, majeure
  REPAIR_HOURS: [2, 4, 16],
  PART_KIND: ['petit', 'pieces', 'gros'],
  PART_QTY: [1, 1, 2],
  PART_PRICE: { petit: 15000, pieces: 45000, gros: 120000 },
  PART_DELIVERY_DAYS: { petit: 2, pieces: 2, gros: 5 },
  MAJOR_TWO_TECHS: 1.5,
  SUP_AURA: 1.25,
  VALIDATE_DAYS: 3, REBREAK_P: 0.15, REBREAK_REMOTE_P: 0.08,
  VALIDATE_WORK_H: 0.5, PREVENTIVE_WORK_H: 1, CUT_WORK_H: 0.5, RESTORE_WORK_H: 0.5,
  ACQUIRE_BREAK_P: 0.4,

  // §3.2 facturation
  GROUP_DEADLINE: { bp: 15, bi: 15, kiosque: 5, bf: 30, pmh: 30, puits: 30 },
  GROUP_CUTTABLE: { bp: true, bi: true, kiosque: true, bf: false, pmh: false, puits: false },
  FORFAIT_AR: { bp: 6300, bf: 25000, pmh: 25000, puits: 25000 },
  VOLUME_AR: { bp: 9800, bi: 35000, kiosque: 60000 },
  VOLUME_SIGMA: 0.85,                     // log-normale (p25 4 300, p75 19 600 pour bp)
  VOLUME_MIN: 2000, VOLUME_MAX: 80000,
  POPULATION: { bp: 6, bi: 30, kiosque: 240, bf: 150, pmh: 180, puits: 120 },
  CUT_AFTER_DAYS: 7,
  ARREARS_EFFICIENCY: 0.6,
  P_SPONT_BASE: 0.15, P_SPONT_K: 0.45, P_SPONT_MAX: 0.6, SMS_BONUS: 1.12,
  P_VISIT_BASE: 0.30, P_VISIT_K: 0.50, P_VISIT_MIN: 0.2, P_VISIT_MAX: 0.9,
  VISIT_OVERDUE_BONUS: 0.10, VISIT_MVOLA_BONUS: 0.05, VISIT_SKILL_BONUS: 0.05, REVISIT_DAYS: 3,
  P_AFTER_CUT: 0.12,
  MVOLA_SHARE: 0.3,
  SMS_COST: 50,
  COLLECT_MIN_PER_INVOICE: 6, COLLECT_MAX_H: 4,
  // Usagers réticents (calibrage §9.5) : part = K x (1 - S/100), probabilités de paiement x FACTOR.
  RELUCTANT_K: 0.6, RELUCTANT_FACTOR: 0.1,
  // Amendement M7 : indemnité RBF mensuelle par ouvrage géré, au prorata de sa disponibilité (montants provisoires).
  RBF_AR: { aepg: 50000, pmh: 30000, puits: 20000, site: 0 },
  INVEST_CATS: ['equipement', 'reprise', 'construction'],

  // §3.3 satisfaction
  SAT_DEFAULT: 65,
  SAT_BROKEN_PER_DAY: 1.5,
  SAT_RESTORE_PENDING_PER_DAY: 2,
  SAT_CUT_GROUP: 5, SAT_CUT_VILLAGE: 1,
  SAT_FAST_REPAIR: 3, SAT_SUP_VALIDATE: 2, SAT_PREVENTIVE: 1,
  SAT_NATURAL_TARGET: 70, SAT_NATURAL_RATE: 0.5,
  SAT_ACQUIRE: -10,
  LATE_RESTORE_H: 48,

  // §3.4 unités
  ROLES: {
    agent: { salary: 350000, hire: 50000, can: ['COLLECT', 'CUT', 'RESTORE', 'DEPOSIT'] },
    tech: { salary: 250000, hire: 50000, can: ['REPAIR', 'PREVENTIVE', 'CUT', 'RESTORE', 'PICKUP'] },
    sup: { salary: 700000, hire: 100000, can: ['REPAIR', 'PREVENTIVE', 'CUT', 'RESTORE', 'PICKUP', 'VALIDATE'] },
  },
  FIXED_CHARGES: { caissiere: 300000, bureau: 100000 },
  SKILL_STEP: 10, SKILL_MAX: 2, REPAIR_SKILL: 0.10,
  FIRE_INDEMNITY: 0.5,
  OVERTIME_AR_H: 2500,
  CARRY_BASE: 1, CARRY_BAG: 2, CARRY_MOTO: 4,
  CASH_ALERT: 400000,
  CASH_NIGHT_LOSS: 0.05,
  DEPOSIT_WORK_H: 0.25,

  // §3.5 équipement
  ITEMS: {
    bottes: { price: 35000, monthly: 0 },
    impermeable: { price: 45000, monthly: 0 },
    sac: { price: 60000, monthly: 0 },
    outils: { price: 120000, monthly: 0 },
    mvola: { price: 80000, monthly: 5000 },
    velo: { price: 400000, monthly: 5000 },
    moto: { price: 4200000, monthly: 25000 },
  },
  TOOLBOX_FACTOR: 0.8,
  FUEL_AR_KM: 133,

  // §3.7 et §3.8
  OVERDRAFT_SPEED: 0.85,
  ACQUIRE_PRICE: { pmh: 300000, puits: 300000, aepg: 800000, site: 0 },
  ACQUIRE_MIN_SAT: 60, ACQUIRE_MIN_RECOVERY: 60,
  BUILD_PRICE: 2500000, BUILD_DAYS: 5,

  // §3.9 priorités
  PRIORITY: { RESTORE: 90, REPAIR: 50, COLLECT: 30, CUT: 20, VALIDATE: 25, PREVENTIVE: 15, DEPOSIT: 60, PICKUP: 40 },
  ADVICE_INTERVAL_S: 2400,                // 20 s réelles à x2
  MIN_PLAYER_COMMANDS: 10,
  CYCLONE_CUT_DAYS: [3, 5],
});

export const ROLE_LABELS = Object.freeze({ agent: 'Agent de recouvrement', tech: 'Mpikojakoja ifotony', sup: 'Superviseur technique' });
export const TASK_TYPES = Object.freeze(['REPAIR', 'VALIDATE', 'PREVENTIVE', 'COLLECT', 'CUT', 'RESTORE', 'DEPOSIT', 'PICKUP']);
