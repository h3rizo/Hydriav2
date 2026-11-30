// Index des scénarios du mode Gestionnaire. Sans three.
import S1 from 'a3d/manager/data/scenarios/S1_premier_mois.js';
import S2 from 'a3d/manager/data/scenarios/S2_saison_pannes.js';
import S3 from 'a3d/manager/data/scenarios/S3_pluies_pistes.js';
import S4 from 'a3d/manager/data/scenarios/S4_secteur_grandit.js';
import CAREER from 'a3d/manager/data/scenarios/career.js';

export const SCENARIOS = Object.freeze({ [S1.code]: S1, [S2.code]: S2, [S3.code]: S3, [S4.code]: S4 });
export const SCENARIO_ORDER = Object.freeze([S1.code, S2.code, S3.code, S4.code]);
export { CAREER };
export function getScenario(code) { return code === 'career' ? CAREER : SCENARIOS[code] || null; }
