// Satisfaction des villages (spec §3.3). Mise à jour quotidienne à minuit + effets ponctuels. Sans three.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { PT } from 'a3d/manager/sim/World.js';

const clamp = (x) => Math.max(0, Math.min(100, x));

/** Part de population d'un village desservie par chaque ouvrage : Map villageId -> Map ouvrageIdx -> part. */
export function servedShares(s) {
  const pop = new Map();
  const byOuv = new Map();
  for (const g of s.groups) {
    const p = (MCONST.POPULATION[g.kind] || 0) * g.count;
    pop.set(g.village, (pop.get(g.village) || 0) + p);
    let m = byOuv.get(g.village);
    if (!m) { m = new Map(); byOuv.set(g.village, m); }
    m.set(g.o, (m.get(g.o) || 0) + p);
  }
  for (const [vid, m] of byOuv) {
    const total = pop.get(vid) || 1;
    for (const [k, v] of m) m.set(k, v / total);
  }
  return byOuv;
}

export function dailySatisfaction(sim) {
  const s = sim.s;
  const shares = sim.shares();
  for (const v of s.villages) {
    if (!v.managed) continue;
    const m = shares.get(v.id);
    let delta = 0;
    let anyBroken = false;
    if (m) {
      for (const [oi, share] of m) {
        const o = s.ouvrages[oi];
        if (o.managed && o.state === 'broken') { delta -= MCONST.SAT_BROKEN_PER_DAY * share; anyBroken = true; }
      }
    }
    // Remises en eau en attente depuis plus de 24 h
    let pendingPop = 0;
    for (const g of s.groups) {
      if (g.village !== v.id) continue;
      for (let i = 0; i < g.count; i++) {
        if (g.st[i] === PT.RESTORE && s.t - g.restoreSince[i] > 24 * MCONST.HOUR_S) pendingPop += MCONST.POPULATION[g.kind] || 0;
      }
    }
    // -2 / jour pour le village dès qu'une remise en eau attend depuis plus de 24 h (non pondéré : signal fort).
    if (pendingPop) delta -= MCONST.SAT_RESTORE_PENDING_PER_DAY;
    if (!anyBroken && delta === 0) {
      const target = MCONST.SAT_NATURAL_TARGET;
      if (v.sat < target) delta += Math.min(MCONST.SAT_NATURAL_RATE, target - v.sat);
      else if (v.sat > target) delta -= Math.min(MCONST.SAT_NATURAL_RATE, v.sat - target);
    }
    v.sat = clamp(v.sat + delta);
  }
  sim.touch();
}

/** Effet d'une coupure : -5 pondéré sur le groupe coupé, -1 sur le reste du village. */
export function cutPenalty(sim, g, n) {
  const v = sim.villageById(g.village);
  if (!v || !v.pop) return;
  const share = Math.min(1, ((MCONST.POPULATION[g.kind] || 0) * n) / v.pop);
  v.sat = clamp(v.sat - MCONST.SAT_CUT_GROUP * share - MCONST.SAT_CUT_VILLAGE);
}

/** Variation ponctuelle sur les villages desservis par un ouvrage. */
export function adjustVillagesOf(sim, o, delta) {
  const seen = new Set();
  for (const gi of o.groups) {
    const vid = sim.s.groups[gi].village;
    if (seen.has(vid)) continue;
    seen.add(vid);
    const v = sim.villageById(vid);
    if (v) v.sat = clamp(v.sat + delta);
  }
}

/** Satisfaction globale (moyenne pondérée par la population des villages gérés). */
export function globalSatisfaction(s) {
  let num = 0, den = 0;
  for (const v of s.villages) {
    if (!v.managed || !v.pop) continue;
    num += v.sat * v.pop; den += v.pop;
  }
  return den ? num / den : MCONST.SAT_DEFAULT;
}
