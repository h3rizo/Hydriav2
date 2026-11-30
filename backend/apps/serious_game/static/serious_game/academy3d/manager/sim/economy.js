// Grand livre du jeu, charges, découvert et clôture mensuelle (spec §3.7). Sans three.
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';

export function newMonth(sim, monthIndex) {
  sim.s.month = {
    index: monthIndex,
    billed: 0, billedByKind: {}, paid: 0, paidByKind: {}, invoices: 0,
    recettes: 0, charges: 0, invest: 0, ledger: [],
  };
}

function addLine(sim, label, amount, cat) {
  const m = sim.s.month;
  if (m.ledger.length < 400) m.ledger.push([Math.round(sim.s.t), label, Math.round(amount), cat]);
}

/** Recette encaissée (dépôt, MVola, subvention). */
export function income(sim, amount, label, cat = 'recette') {
  if (amount <= 0) return;
  const s = sim.s;
  s.cash += amount;
  s.month.recettes += amount;
  s.totals.recettes += amount;
  addLine(sim, label, amount, cat);
}

/** Dépense ; renvoie false si refusée (trésorerie négative) quand `blocking`. */
export function spend(sim, amount, label, cat = 'charge', blocking = false) {
  const s = sim.s;
  if (amount <= 0) return true;
  if (blocking && s.cash < amount) return false;
  s.cash -= amount;
  s.month.charges += amount;
  if (MCONST.INVEST_CATS.includes(cat)) s.month.invest += amount;
  s.totals.charges += amount;
  addLine(sim, label, -amount, cat);
  if (s.cash < 0) sim.bus.emit(MEV.CASH_LOW, { cash: s.cash });
  return true;
}

export function inOverdraft(sim) { return sim.s.cash < 0; }

/** Charges du 30 à 17:00 : salaires, charges fixes, entretien et abonnements. */
export function payMonthly(sim) {
  const s = sim.s;
  for (const u of s.units) {
    if (u.removed) continue;
    spend(sim, MCONST.ROLES[u.role].salary, `Salaire ${u.name}`, 'salaire');
    for (const item of u.equipment) {
      const monthly = MCONST.ITEMS[item]?.monthly || 0;
      if (monthly) spend(sim, monthly, `Entretien ${item}`, 'entretien');
    }
  }
  spend(sim, MCONST.FIXED_CHARGES.caissiere, 'Salaire caissière', 'salaire');
  spend(sim, MCONST.FIXED_CHARGES.bureau, 'Frais de bureau', 'fixe');
}

/** Indemnités RBF du mois (amendement M7) : par ouvrage géré, au prorata des heures sans panne. */
export function payRbf(sim) {
  let total = 0;
  for (const o of sim.s.ouvrages) {
    if (!o.managed) continue;
    const rate = MCONST.RBF_AR[o.type] || 0;
    const n = o.availN || 0;
    const avail = n ? (o.availOk || 0) / n : 1;
    total += Math.round(rate * avail);
    o.availN = 0; o.availOk = 0;
  }
  if (total > 0) income(sim, total, 'Indemnités RBF', 'rbf');
  return total;
}

export function ledgerSummary(month) {
  const byCat = {};
  for (const [, , amount, cat] of month.ledger) byCat[cat] = (byCat[cat] || 0) + amount;
  return {
    recettes: month.recettes, charges: month.charges, investissements: month.invest,
    solde: month.recettes - (month.charges - month.invest), tresorerie: month.recettes - month.charges, byCat,
  };
}
