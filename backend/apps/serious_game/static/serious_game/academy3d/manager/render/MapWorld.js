// Monde de la carte Gestionnaire (spec Gestionnaire §5.2) : sol, routes, contour, maisons et végétation instanciées.
import * as THREE from 'three';
import { PALETTE } from 'a3d/render/palette.js';
import { getFoliagePrototype } from 'a3d/render/props/village.js';
import { hashString, mulberry32 } from 'a3d/manager/sim/rng.js';
import { houseGeometry, officeGeometry, OBJECT_SCALE } from 'a3d/manager/render/props_manager.js';

const ROAD_STYLE = {
  nationale: { w: 3.0, y: 0.06, c: 0x8d6e5a },
  provinciale: { w: 2.4, y: 0.055, c: 0xb06a43 },
  communale: { w: 2.2, y: 0.05, c: 0xc0774a },
  route: { w: 2.2, y: 0.05, c: 0xc0774a },
  piste: { w: 1.6, y: 0.045, c: PALETTE.LATERITE_LIGHT },
  sentier: { w: 0.9, y: 0.04, c: PALETTE.EARTH_PATH },
  autre: { w: 1.0, y: 0.04, c: PALETTE.EARTH_PATH },
  raccord: { w: 0.8, y: 0.04, c: PALETTE.EARTH_PATH_DARK },
};
const FOLIAGE_BUDGET = { low: 110, medium: 240, high: 420 }; // budget §5.6 : maisons + feuillage <= 25k triangles en bas
const HOUSES_MAX = 12, HOUSES_MIN = 3;

function pointInPolygon(x, z, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, zi] = poly[i], [xj, zj] = poly[j];
    if ((zi > z) !== (zj > z) && x < ((xj - xi) * (z - zi)) / (zj - zi + 1e-12) + xi) inside = !inside;
  }
  return inside;
}

/** Ruban plat le long d'une polyligne [[x,z]...] : positions et couleurs ajoutées aux tableaux fournis. */
function ribbon(pts, width, y, color, pos, col) {
  if (pts.length < 2) return;
  const h = width / 2;
  const left = [], right = [];
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i];
    const a = pts[Math.max(0, i - 1)], b = pts[Math.min(pts.length - 1, i + 1)];
    let dx = b[0] - a[0], dz = b[1] - a[1];
    const L = Math.hypot(dx, dz) || 1;
    dx /= L; dz /= L;
    left.push([p[0] - dz * h, p[1] + dx * h]);
    right.push([p[0] + dz * h, p[1] - dx * h]);
  }
  for (let i = 0; i < pts.length - 1; i++) {
    const quad = [left[i], left[i + 1], right[i], right[i], left[i + 1], right[i + 1]]; // face vers le haut
    for (const q of quad) { pos.push(q[0], y, q[1]); col.push(color.r, color.g, color.b); }
  }
}

export class MapWorld {
  constructor(engine, map, { tier = 'medium' } = {}) {
    this.engine = engine;
    this.map = map;
    this.group = new THREE.Group();
    this.group.name = 'manager-world';
    this._disposables = [];
    this.villagePos = new Map(map.villages.map((v) => [v.id, v]));
    this._buildGround();
    this._buildRoads();
    this._buildContour();
    this._buildHouses();
    this._buildFoliage(tier);
    this.cutMesh = null;
    engine.scene.add(this.group);
  }

  _mat() { return this.engine.materials.get('worldSoft'); }

  _track(obj) { this._disposables.push(obj); return obj; }

  _buildGround() {
    const b = this.map.bounds, m = 120;
    const w = b.maxX - b.minX + 2 * m, d = b.maxZ - b.minZ + 2 * m;
    const seg = 48;
    const geo = new THREE.PlaneGeometry(w, d, seg, seg).rotateX(-Math.PI / 2);
    geo.translate((b.minX + b.maxX) / 2, 0, (b.minZ + b.maxZ) / 2);
    geo.deleteAttribute('uv');
    const pos = geo.attributes.position;
    const colors = new Float32Array(pos.count * 3);
    const grass = new THREE.Color().setHex(PALETTE.GRASS), dark = new THREE.Color().setHex(PALETTE.GRASS_DARK);
    const outside = new THREE.Color().setHex(0xa3ad92);
    const c = new THREE.Color();
    const rand = mulberry32(hashString(this.map.code));
    const poly = this.map.contour && this.map.contour.length > 2 ? this.map.contour : null;
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i), z = pos.getZ(i);
      c.copy(grass).lerp(dark, rand() * 0.45);
      if (poly && !pointInPolygon(x, z, poly)) c.lerp(outside, 0.6);
      colors[i * 3] = c.r; colors[i * 3 + 1] = c.g; colors[i * 3 + 2] = c.b;
    }
    geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
    const mesh = new THREE.Mesh(geo, this._mat());
    mesh.receiveShadow = true;
    mesh.name = 'ground';
    this.group.add(mesh);
    this._track(geo);
  }

  _buildRoads() {
    const pos = [], col = [];
    const c = new THREE.Color();
    for (const e of this.map.edges) {
      const st = ROAD_STYLE[e.cat] || ROAD_STYLE.autre;
      c.setHex(st.c);
      ribbon(e.pts, st.w, st.y, c, pos, col);
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    geo.computeVertexNormals();
    const mesh = new THREE.Mesh(geo, this._mat());
    mesh.receiveShadow = true;
    mesh.name = 'roads';
    this.group.add(mesh);
    this._track(geo);
  }

  _buildContour() {
    const poly = this.map.contour;
    if (!poly || poly.length < 3) return;
    const pos = [], col = [];
    const c = new THREE.Color().setHex(0xfff7e0);
    ribbon([...poly, poly[0]], 0.8, 0.3, c, pos, col);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    geo.computeVertexNormals();
    const mesh = new THREE.Mesh(geo, this._mat());
    mesh.name = 'contour';
    this.group.add(mesh);
    this._track(geo);
  }

  _buildHouses() {
    const map = this.map;
    const placements = [];
    const rand = mulberry32(hashString(`${map.code}:houses`));
    for (const v of map.villages) {
      const n = Math.max(HOUSES_MIN, Math.min(HOUSES_MAX, Math.round(Math.sqrt(v.habitants || 0) / 4)));
      for (let i = 0; i < n; i++) {
        const ang = (i / n) * Math.PI * 2 + rand() * 0.6;
        const r = (6 + rand() * 10) * (1 + i / n);
        placements.push([v.x + Math.cos(ang) * r, v.z + Math.sin(ang) * r, rand() * Math.PI * 2, 0.8 + rand() * 0.4]);
      }
    }
    const mesh = new THREE.InstancedMesh(houseGeometry(), this._mat(), placements.length);
    const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), s = new THREE.Vector3(), p = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
    placements.forEach(([x, z, yaw, k], i) => {
      q.setFromAxisAngle(up, yaw); s.set(k, k, k); p.set(x, 0, z);
      mesh.setMatrixAt(i, m4.compose(p, q, s));
    });
    mesh.castShadow = true; mesh.receiveShadow = true;
    mesh.name = 'houses';
    this.group.add(mesh);
    this.houses = mesh;

    const bureau = map.villages.find((v) => v.id === map.bureau.village);
    if (bureau) {
      const office = new THREE.Mesh(officeGeometry(), this._mat());
      office.position.set(bureau.x + 4 * OBJECT_SCALE, 0, bureau.z - 3 * OBJECT_SCALE);
      office.castShadow = true;
      office.name = 'bureau';
      this.group.add(office);
      this.office = office;
    }
  }

  _buildFoliage(tier) {
    const map = this.map;
    const total = FOLIAGE_BUDGET[tier] || FOLIAGE_BUDGET.medium;
    const kinds = [['ravinala', 0.35], ['tree', 0.35], ['bush', 0.3]];
    const rand = mulberry32(hashString(`${map.code}:foliage`));
    const b = map.bounds;
    const poly = map.contour && map.contour.length > 2 ? map.contour : null;
    const lists = { ravinala: [], tree: [], bush: [] };
    let guard = 0;
    while (guard++ < total * 6 && lists.ravinala.length + lists.tree.length + lists.bush.length < total) {
      let x, z;
      if (rand() < 0.6 && map.villages.length) {
        const v = map.villages[Math.floor(rand() * map.villages.length)];
        const ang = rand() * Math.PI * 2, r = 18 + rand() * 45;
        x = v.x + Math.cos(ang) * r; z = v.z + Math.sin(ang) * r;
      } else {
        x = b.minX + rand() * (b.maxX - b.minX); z = b.minZ + rand() * (b.maxZ - b.minZ);
        if (poly && !pointInPolygon(x, z, poly)) continue;
      }
      const r = rand();
      const kind = r < kinds[0][1] ? 'ravinala' : (r < kinds[0][1] + kinds[1][1] ? 'tree' : 'bush');
      lists[kind].push([x, z, rand() * Math.PI * 2, OBJECT_SCALE * (0.8 + rand() * 0.5)]);
    }
    const low = true; // prototypes simplifiés : vue de haut, objets petits à l'écran
    const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), s = new THREE.Vector3(), p = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
    this.foliage = [];
    for (const kind of Object.keys(lists)) {
      const items = lists[kind];
      const proto = getFoliagePrototype(kind, 0, low);
      if (!proto || !items.length) continue;
      const mesh = new THREE.InstancedMesh(proto, this.engine.materials.foliage(kind), items.length);
      items.forEach(([x, z, yaw, k], i) => {
        q.setFromAxisAngle(up, yaw); s.set(k, k, k); p.set(x, 0, z);
        mesh.setMatrixAt(i, m4.compose(p, q, s));
      });
      mesh.castShadow = tier === 'high' && kind === 'tree';
      mesh.name = `foliage:${kind}`;
      this.group.add(mesh);
      this.foliage.push(mesh);
    }
  }

  /** Tronçons coupés : rubans rouges au-dessus de la route. */
  setCutEdges(edgeIds) {
    if (this.cutMesh) { this.group.remove(this.cutMesh); this.cutMesh.geometry.dispose(); this.cutMesh = null; }
    if (!edgeIds || !edgeIds.size) return;
    const pos = [], col = [];
    const c = new THREE.Color().setHex(0xef4444);
    for (const e of this.map.edges) if (edgeIds.has(e.id)) ribbon(e.pts, 2.2, 0.12, c, pos, col);
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    geo.setAttribute('color', new THREE.Float32BufferAttribute(col, 3));
    geo.computeVertexNormals();
    this.cutMesh = new THREE.Mesh(geo, this._mat());
    this.group.add(this.cutMesh);
  }

  dispose() {
    this.engine.scene.remove(this.group);
    for (const g of this._disposables) g.dispose();
    if (this.cutMesh) this.cutMesh.geometry.dispose();
    if (this.houses) this.houses.dispose();
    for (const f of this.foliage || []) f.dispose();
  }
}
