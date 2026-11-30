import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const MAPS_DIR = path.resolve(here, '..', '..', 'static', 'serious_game', 'academy3d', 'manager', 'data', 'maps');
export const MAP_CODES = ['anjahambe', 'ampasina', 'vavatenina', 'mahambo'];
export function loadMap(code) { return JSON.parse(readFileSync(path.join(MAPS_DIR, `${code}.json`), 'utf8')); }
export function loadFixture(name) { return JSON.parse(readFileSync(path.join(here, 'fixtures', name), 'utf8')); }
