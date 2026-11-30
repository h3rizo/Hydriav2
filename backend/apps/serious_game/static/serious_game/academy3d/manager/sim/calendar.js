// Calendrier du mode Gestionnaire : mois de 30 jours, saisons de la côte Est (spec §2.2, §2.3).
import { MCONST } from 'a3d/manager/sim/constants.js';

/** Date de jeu à partir du temps écoulé t (s) et de la date de départ {year, month}. */
export function dateAt(t, start) {
  const dayIndex = Math.floor(t / MCONST.DAY_S);          // 0 = jour 1 de la partie
  const secOfDay = t - dayIndex * MCONST.DAY_S;
  const monthOffset = Math.floor(dayIndex / MCONST.MONTH_DAYS);
  const m0 = (start.month - 1) + monthOffset;
  return {
    dayIndex,
    day: (dayIndex % MCONST.MONTH_DAYS) + 1,
    month: (m0 % 12) + 1,
    year: start.year + Math.floor(m0 / 12),
    monthIndex: monthOffset,
    minute: Math.floor(secOfDay / 60),
    hour: Math.floor(secOfDay / 3600),
  };
}

export function isWorkHour(hour) { return hour >= MCONST.WORK_START_H && hour < MCONST.WORK_END_H; }

/** Facteurs saisonniers d'un mois. mud : 0 (sec), 0.5 (fraîche), 1 (pluies). */
export function season(month) {
  const rain = MCONST.RAIN_MONTHS.includes(month);
  const cool = !rain && MCONST.COOL_MONTHS.includes(month);
  const dry = MCONST.DRY_MONTHS.includes(month);
  let capacity = 1;
  if (MCONST.LEAN_MONTHS.includes(month)) capacity *= MCONST.LEAN_CAPACITY;
  if (MCONST.LITCHI_MONTHS.includes(month)) capacity *= MCONST.LITCHI_CAPACITY;
  return {
    rain,
    dry,
    mud: rain ? 1 : (cool ? 0.5 : 0),
    capacity,
    demand: dry ? MCONST.DRY_DEMAND : 1,
    breakFactor: rain ? MCONST.RAIN_BREAK : (dry ? MCONST.DRY_BREAK : null),
    label: rain ? 'Saison des pluies' : (dry ? 'Saison sèche' : 'Saison fraîche'),
  };
}

/** Multiplicateur de vitesse « boue » d'une catégorie (avant équipement), bottes comprises. */
export function mudMultiplier(profile, cat, mud, boots) {
  if (!mud) return 1;
  const table = MCONST.MUD[profile] || MCONST.MUD.pied;
  const m = table[cat] ?? table.autre;
  let penalty = (1 - m) * mud;
  if (boots) penalty /= 2;
  return 1 - penalty;
}
