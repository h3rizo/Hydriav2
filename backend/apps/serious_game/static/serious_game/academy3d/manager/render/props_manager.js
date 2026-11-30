// Géométries légères du mode Gestionnaire : jetons d'ouvrage, pion d'unité, maison, puits (spec Gestionnaire §5.3).
// Couleurs de sommets blanches ou neutres : la couleur d'état/rôle vient de instanceColor.
import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { PALETTE } from 'a3d/render/palette.js';

export const OBJECT_SCALE = 3;

function colored(geo, hex) {
  const g = geo.index ? geo.toNonIndexed() : geo;
  g.deleteAttribute('uv');
  const c = new THREE.Color().setHex(hex);
  const n = g.attributes.position.count;
  const arr = new Float32Array(n * 3);
  for (let i = 0; i < n; i++) { arr[i * 3] = c.r; arr[i * 3 + 1] = c.g; arr[i * 3 + 2] = c.b; }
  g.setAttribute('color', new THREE.BufferAttribute(arr, 3));
  return g;
}

function at(geo, x, y, z) { geo.translate(x, y, z); return geo; }

const _cache = new Map();
function cached(key, build) {
  let g = _cache.get(key);
  if (!g) { g = build(); g.computeBoundingSphere(); _cache.set(key, g); }
  return g;
}

/** Jeton d'ouvrage (≈ 40 à 80 triangles), à l'échelle du jeu (déjà multiplié par OBJECT_SCALE). */
export function tokenGeometry(type) {
  return cached(`token:${type}`, () => {
    const W = 0xffffff, G = 0xe5e7eb;
    const parts = [colored(at(new THREE.CylinderGeometry(1.1, 1.25, 0.35, 6), 0, 0.175, 0), G)];
    if (type === 'aepg') {
      parts.push(colored(at(new THREE.CylinderGeometry(0.18, 0.22, 2.2, 5), 0, 1.45, 0), W));
      parts.push(colored(at(new THREE.CylinderGeometry(0.75, 0.75, 0.9, 8), 0, 2.9, 0), W));
      parts.push(colored(at(new THREE.ConeGeometry(0.85, 0.45, 8), 0, 3.6, 0), G));
    } else if (type === 'pmh') {
      parts.push(colored(at(new THREE.BoxGeometry(0.35, 1.5, 0.35), 0, 1.1, 0), W));
      parts.push(colored(at(new THREE.BoxGeometry(1.2, 0.12, 0.12), 0.35, 1.75, 0), G));
      parts.push(colored(at(new THREE.CylinderGeometry(0.08, 0.08, 0.5, 4), 0, 0.7, 0.35), W));
    } else if (type === 'puits') {
      parts.push(colored(at(new THREE.CylinderGeometry(0.75, 0.8, 0.7, 8, 1, true), 0, 0.7, 0), W));
      parts.push(colored(at(new THREE.BoxGeometry(0.1, 1.3, 0.1), -0.7, 1.2, 0), G));
      parts.push(colored(at(new THREE.BoxGeometry(0.1, 1.3, 0.1), 0.7, 1.2, 0), G));
      parts.push(colored(at(new THREE.CylinderGeometry(0.1, 0.1, 1.5, 5).rotateZ(Math.PI / 2), 0, 1.75, 0), W));
    } else {
      parts.push(colored(at(new THREE.BoxGeometry(0.12, 1.6, 0.12), 0, 1.0, 0), W));
      parts.push(colored(at(new THREE.BoxGeometry(0.9, 0.55, 0.06), 0.4, 1.55, 0), W));
    }
    const g = mergeGeometries(parts, false);
    g.scale(OBJECT_SCALE, OBJECT_SCALE, OBJECT_SCALE);
    return g;
  });
}

/** Pion d'unité : capsule + casquette (couleur du rôle par instanceColor). */
export function pawnGeometry() {
  return cached('pawn', () => {
    const body = colored(at(new THREE.CapsuleGeometry(0.32, 0.6, 2, 8), 0, 0.62, 0), 0xffffff);
    const head = colored(at(new THREE.SphereGeometry(0.24, 8, 6), 0, 1.3, 0), 0xf1d2b6);
    const cap = colored(at(new THREE.CylinderGeometry(0.26, 0.28, 0.12, 8), 0, 1.47, 0), 0xffffff);
    const brim = colored(at(new THREE.BoxGeometry(0.3, 0.04, 0.22), 0, 1.42, -0.2), 0xffffff);
    const g = mergeGeometries([body, head, cap, brim], false);
    g.scale(OBJECT_SCALE * 0.9, OBJECT_SCALE * 0.9, OBJECT_SCALE * 0.9);
    return g;
  });
}

/** Maison à toit de tôle (≈ 30 triangles). */
export function houseGeometry() {
  return cached('house', () => {
    const walls = colored(at(new THREE.BoxGeometry(2.4, 1.6, 2.0), 0, 0.8, 0), 0xe7d3b0);
    const roof = colored(at(new THREE.ConeGeometry(1.9, 1.0, 4).rotateY(Math.PI / 4), 0, 2.1, 0), 0x9aa4ad);
    const door = colored(at(new THREE.BoxGeometry(0.5, 0.9, 0.05), 0, 0.45, 1.02), PALETTE.TRUNK_DARK);
    const g = mergeGeometries([walls, roof, door], false);
    g.scale(OBJECT_SCALE * 0.8, OBJECT_SCALE * 0.8, OBJECT_SCALE * 0.8);
    return g;
  });
}

/** Bureau Hydria : bâtiment bleu avec enseigne. */
export function officeGeometry() {
  return cached('office', () => {
    const walls = colored(at(new THREE.BoxGeometry(4.2, 2.2, 3.0), 0, 1.1, 0), 0xf3f4f6);
    const roof = colored(at(new THREE.BoxGeometry(4.6, 0.3, 3.4), 0, 2.35, 0), PALETTE.HYDRIA_BLUE);
    const sign = colored(at(new THREE.BoxGeometry(2.4, 0.6, 0.1), 0, 2.9, 1.2), PALETTE.HYDRIA_YELLOW);
    const g = mergeGeometries([walls, roof, sign], false);
    g.scale(OBJECT_SCALE, OBJECT_SCALE, OBJECT_SCALE);
    return g;
  });
}

export const ROLE_COLORS = Object.freeze({ agent: PALETTE.HYDRIA_YELLOW, tech: PALETTE.HYDRIA_BLUE, sup: PALETTE.GLOVE_ORANGE });
export const TOKEN_COLORS = Object.freeze({
  ok: 0x22c55e, broken: 0xef4444, repairing: 0xfacc15, off: 0x94a3b8, unmanaged: 0x9ca3af, acquirable: 0xd1d5db, site: 0xcbd5e1,
});

export function ouvrageVisualState(o) {
  if (!o.managed) return o.type === 'site' ? 'site' : (o.acquirable ? 'acquirable' : 'unmanaged');
  if (o.state === 'broken') return o.repairStatus === 'planifiee' || o.repairStatus === 'en_cours' ? 'repairing' : 'broken';
  if (o.state === 'off') return 'off';
  return 'ok';
}
