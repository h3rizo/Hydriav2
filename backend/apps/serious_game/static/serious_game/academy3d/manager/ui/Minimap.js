// Mini-carte (spec §9.1) : canvas 2D de 160 px. Fond (contour, routes, villages) dessiné une fois ;
// unités, pannes, tâches urgentes et cadre de la caméra redessinés au plus 10 fois par seconde. Clic = centrer la vue.
import { h } from 'a3d/ui/dom.js';
import { MS } from 'a3d/manager/ui/strings_manager.js';

const SIZE = 160;
const ROLE_COLOR = { agent: '#facc15', tech: '#38bdf8', sup: '#fb923c' };
const ROAD_W = { nationale: 1.6, provinciale: 1.3, communale: 1.1, route: 1.1, piste: 0.8 };

export class Minimap {
  constructor(ui, map) {
    this.ui = ui;
    this.map = map;
    const dpr = Math.min(2, (typeof devicePixelRatio === 'number' && devicePixelRatio) || 1);
    this.dpr = dpr;
    this.canvas = h('canvas', { class: 'a3d-m-minimap-canvas', width: SIZE * dpr, height: SIZE * dpr, role: 'img', aria: { label: MS.minimap } });
    this.el = h('div', { class: 'a3d-m-minimap', title: MS.minimap }, this.canvas);
    const b = map.bounds;
    const w = b.maxX - b.minX, d = b.maxZ - b.minZ;
    this.scale = (SIZE - 8) / Math.max(w, d, 1);
    this.ox = (SIZE - w * this.scale) / 2 - b.minX * this.scale;
    this.oz = (SIZE - d * this.scale) / 2 - b.minZ * this.scale;
    this.bg = this._drawBackground();
    this.g = this.canvas.getContext('2d');
    this._drag = false;
    const go = (e) => {
      const r = this.canvas.getBoundingClientRect();
      const px = ((e.clientX - r.left) / r.width) * SIZE, py = ((e.clientY - r.top) / r.height) * SIZE;
      ui.focus((px - this.ox) / this.scale, (py - this.oz) / this.scale, null, true);
    };
    this.el.addEventListener('pointerdown', (e) => { e.stopPropagation(); e.preventDefault(); this._drag = true; this.el.setPointerCapture?.(e.pointerId); go(e); });
    this.el.addEventListener('pointermove', (e) => { if (this._drag) go(e); });
    const end = () => { this._drag = false; };
    this.el.addEventListener('pointerup', end);
    this.el.addEventListener('pointercancel', end);
    this.el.addEventListener('wheel', (e) => e.stopPropagation(), { passive: true });
  }

  px(x) { return x * this.scale + this.ox; }
  pz(z) { return z * this.scale + this.oz; }

  _drawBackground() {
    const c = document.createElement('canvas');
    c.width = SIZE * this.dpr; c.height = SIZE * this.dpr;
    const g = c.getContext('2d');
    if (!g) return c;
    g.scale(this.dpr, this.dpr);
    g.fillStyle = '#9fae8e';
    g.fillRect(0, 0, SIZE, SIZE);
    const poly = this.map.contour;
    if (poly && poly.length > 2) {
      g.beginPath();
      poly.forEach(([x, z], i) => (i ? g.lineTo(this.px(x), this.pz(z)) : g.moveTo(this.px(x), this.pz(z))));
      g.closePath();
      g.fillStyle = '#6fae5a'; g.fill();
      g.strokeStyle = '#fff7e0'; g.lineWidth = 1; g.stroke();
    }
    g.lineCap = 'round';
    for (const e of this.map.edges) {
      const w = ROAD_W[e.cat];
      if (!w) continue;
      g.strokeStyle = e.cat === 'piste' ? '#d6a46f' : '#b9653d';
      g.lineWidth = w;
      g.beginPath();
      e.pts.forEach(([x, z], i) => (i ? g.lineTo(this.px(x), this.pz(z)) : g.moveTo(this.px(x), this.pz(z))));
      g.stroke();
    }
    for (const v of this.map.villages) {
      g.fillStyle = 'rgba(255,255,255,0.75)';
      g.fillRect(this.px(v.x) - 1, this.pz(v.z) - 1, 2, 2);
    }
    const bureau = this.map.villages.find((v) => v.id === this.map.bureau.village);
    if (bureau) {
      g.fillStyle = '#0284c7'; g.strokeStyle = '#facc15'; g.lineWidth = 1.5;
      g.fillRect(this.px(bureau.x) - 3.5, this.pz(bureau.z) - 3.5, 7, 7);
      g.strokeRect(this.px(bureau.x) - 3.5, this.pz(bureau.z) - 3.5, 7, 7);
    }
    return c;
  }

  /** frame : 4 points sol [[x,z]...] du champ de la caméra (ou null). */
  update(view, frame) {
    const g = this.g;
    if (!g) return;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.drawImage(this.bg, 0, 0);
    g.scale(this.dpr, this.dpr);
    for (const o of view.ouvrages) {
      if (!o.managed && !o.acquirable) continue;
      g.fillStyle = !o.managed ? '#cbd5e1' : (o.state === 'broken' ? '#ef4444' : (o.repairStatus === 'terminee' ? '#f59e0b' : '#1d4ed8'));
      const r = o.state === 'broken' ? 3 : 2;
      g.beginPath(); g.arc(this.px(o.x), this.pz(o.z), r, 0, Math.PI * 2); g.fill();
    }
    for (const u of view.units) {
      if (u.removed || !u.available) continue;
      g.fillStyle = ROLE_COLOR[u.role] || '#fff';
      g.strokeStyle = this.ui.selection.includes(u.id) ? '#22d3ee' : '#0f172a';
      g.lineWidth = this.ui.selection.includes(u.id) ? 2 : 1;
      g.beginPath(); g.arc(this.px(u.x), this.pz(u.z), 3, 0, Math.PI * 2); g.fill(); g.stroke();
    }
    if (frame && frame.length === 4) {
      g.strokeStyle = 'rgba(255,255,255,0.95)'; g.lineWidth = 1.2;
      g.beginPath();
      frame.forEach(([x, z], i) => (i ? g.lineTo(this.px(x), this.pz(z)) : g.moveTo(this.px(x), this.pz(z))));
      g.closePath(); g.stroke();
    }
  }
}
