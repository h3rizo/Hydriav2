// Carrière du mode Gestionnaire (spec §7.2, §3.10) : communes par grade, bonus Terrain, changement de commune. Sans three.
import { Simulation } from 'a3d/manager/sim/Simulation.js';
import { CAREER } from 'a3d/manager/data/scenarios/index.js';

/** Commune de la carrière selon le grade (spec §7.2). */
export const CAREER_MAPS = Object.freeze({ 1: 'anjahambe', 2: 'anjahambe', 3: 'ampasina', 4: 'mahambo' });

/** Bonus des étoiles Terrain, carrière seulement (spec §3.10). */
export function terrainBonuses(stars) {
  const n = stars | 0;
  const out = [];
  if (n >= 3) out.push('sac');
  if (n >= 6) out.push('formation');
  if (n >= 9) out.push('moto_remise');
  if (n >= 12) out.push('sup_competent');
  return out;
}

export function careerScenario(mapCode, extra = {}) {
  return { ...CAREER, map: mapCode, ...extra };
}

/**
 * Nouvelle partie de carrière dans une autre commune : l'équipe suit (compétences, équipement), 50 % de la trésorerie,
 * le grade est conservé, la date reprend au mois suivant.
 */
export function relocateCareer(oldSim, newMap, rank) {
  const s = oldSim.s;
  const team = s.units.filter((u) => !u.removed);
  const d = oldSim.date();
  const start = d.month === 12 ? { year: d.year + 1, month: 1 } : { year: d.year, month: d.month + 1 };
  const scenario = careerScenario(newMap.code, {
    start, startCash: Math.max(0, Math.round(s.cash * 0.5)), team: team.map((u) => u.role), equipment: [], stock: { ...s.stock },
  });
  const sim = new Simulation({ map: newMap, scenario, seed: (s.seed + rank * 7919) >>> 0, advisor: s.advisor, bonuses: s.bonuses, career: { rank } });
  sim.s.units.forEach((u, i) => {
    const o = team[i];
    if (!o) return;
    u.name = o.name; u.skills = { ...o.skills }; u.done = { ...o.done }; u.equipment = [...o.equipment];
  });
  sim.touch();
  return sim;
}
