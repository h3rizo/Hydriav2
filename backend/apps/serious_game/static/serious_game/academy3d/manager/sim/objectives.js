// Indicateurs, étoiles (miroir exact de game3d_manager_services.compute_manager_stars), score et fiche réflexe. Sans three.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { recoveryPct, unpaidTotal } from 'a3d/manager/sim/billing.js';
import { globalSatisfaction } from 'a3d/manager/sim/satisfaction.js';

const pct = (x) => Math.max(0, Math.min(100, Math.floor(x + 0.5)));

export const STAR_RULES = Object.freeze({
  S1_premier_mois: ['s1_echeances', 's1_remises_tresorerie'],
  S2_saison_pannes: ['s2_delai', 's2_preventif'],
  S3_pluies_pistes: ['s3_satisfaction', 's3_solde'],
  S4_secteur_grandit: ['s4_croissance', 's4_resultat'],
});

export function computeKpis(sim) {
  const s = sim.s;
  const m = s.month;
  const kpis = {
    recouvrement_pct: pct(recoveryPct(m)),
    satisfaction_pct: pct(globalSatisfaction(s)),
    disponibilite_pct: pct(s.stats.availN ? (100 * s.stats.availSum) / s.stats.availN : 100),
    delai_reparation_h: s.stats.repairs ? Math.round(s.stats.repairHours / s.stats.repairs) : 0,
    tresorerie_debut: s.cashStart,
    tresorerie_fin: Math.round(s.cash),
    recettes: Math.round(s.totals.recettes),
    charges: Math.round(s.totals.charges),
    solde_mois: Math.round(m.recettes - (m.charges - (m.invest || 0))),
    facture_total: Math.round(s.totals.billed || 0),
    impayes: Math.round(unpaidTotal(sim)),
    ouvrages_geres: s.ouvrages.filter((o) => o.managed).length,
  };
  const j5 = s.snap.kioskJ5 ?? recoveryPct(m, ['kiosque']);
  const j15 = s.snap.volumeJ15 ?? recoveryPct(m, ['bp', 'bi']);
  if (j5 !== null && j5 !== undefined) kpis.recouvrement_kiosque_j5_pct = pct(j5);
  if (j15 !== null && j15 !== undefined) kpis.recouvrement_volume_j15_pct = pct(j15);
  return kpis;
}

export function eventCounts(s) {
  const st = s.stats;
  return {
    repairs: st.repairs, rebreaks: st.rebreaks, validated: st.validated, preventive: st.preventive,
    restores: st.restores, late_restores: st.late_restores, cuts: st.cuts, acquired: st.acquired, deposits: st.deposits,
  };
}

function num(src, key, def = 0) {
  const v = src[key];
  return typeof v === 'number' && Number.isFinite(v) ? v : def;
}

export function ruleOk(rule, k, e) {
  switch (rule) {
    case 's1_echeances': return num(k, 'recouvrement_kiosque_j5_pct') >= 80 && num(k, 'recouvrement_volume_j15_pct') >= 70;
    case 's1_remises_tresorerie': return num(e, 'late_restores', 1) === 0 && num(k, 'tresorerie_fin') >= num(k, 'tresorerie_debut');
    case 's2_delai': return num(e, 'repairs') >= 1 && num(k, 'delai_reparation_h', 10000) <= 36;
    case 's2_preventif': {
      const repairs = num(e, 'repairs');
      return num(e, 'preventive') >= 3 && num(e, 'rebreaks', 1) === 0 && repairs >= 1 && num(e, 'validated') >= repairs;
    }
    case 's3_satisfaction': return num(k, 'satisfaction_pct') >= 65;
    case 's3_solde': return num(k, 'solde_mois', -1) >= 0;
    case 's4_croissance': return num(e, 'acquired') >= 3 && num(k, 'satisfaction_pct') >= 60;
    case 's4_resultat': return num(k, 'solde_mois', -1) >= 300000 && num(k, 'recouvrement_pct') >= 75;
    default: return false;
  }
}

export function computeStars(scenario, kpis, events, playerCommands, completed) {
  if (!completed) return 0;
  let mask = 1;
  if ((playerCommands || 0) < MCONST.MIN_PLAYER_COMMANDS) return mask;
  const rules = STAR_RULES[scenario];
  if (!rules) return mask;
  if (ruleOk(rules[0], kpis || {}, events || {})) mask |= 2;
  if (ruleOk(rules[1], kpis || {}, events || {})) mask |= 4;
  return mask;
}

export function computeScore(kpis, advisor) {
  const k = kpis || {};
  const p = (key) => Math.max(0, Math.min(100, num(k, key))) / 100;
  const facture = num(k, 'facture_total');
  const finances = facture > 0 ? Math.max(0, Math.min(1, num(k, 'solde_mois') / facture)) : 0;
  const raw = 0.35 * p('recouvrement_pct') + 0.30 * p('satisfaction_pct') + 0.20 * p('disponibilite_pct') + 0.15 * finances;
  return Math.max(0, Math.min(1000, Math.floor(raw * 1000 * (advisor === 'auto' ? 0.9 : 1) + 0.5)));
}
