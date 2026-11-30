// ui/Toasts.js — floating "+10", money and satisfaction toasts (spec §13.3). Three-free, pooled (12 nodes).
// World toasts follow their projected position; screen toasts (worldPos null) rise from the top centre.
import { h, text, setTransform, setOpacity, setHidden, isReducedMotion } from 'a3d/ui/dom.js';

const POOL = 12;
const LIFE_S = 1.25;
const RISE_PX = 46;

export class Toasts {
  constructor({ root, engine }) {
    this.root = root;
    this.engine = engine;
    this.el = h('div', { class: 'a3d-toasts', 'aria-hidden': 'true' });
    root.appendChild(this.el);
    this.items = [];
    for (let i = 0; i < POOL; i++) {
      const t = text('');
      const el = h('div', { class: 'a3d-toast', hidden: true }, t.node);
      this.el.appendChild(el);
      this.items.push({ el, t, tone: '', active: false, life: 0, world: false, x: 0, y: 0, z: 0, sx: 0, sy: 0, order: 0 });
    }
    this._proj = { x: 0, y: 0, visible: false };
    this._order = 0;
    this._screenSlot = 0;
  }

  /** tone: 'score' | 'minus' | 'money' | 'satisfaction' | 'warn' | 'success' | 'info' */
  show(textValue, worldPos = null, tone = 'score') {
    let item = null;
    for (const it of this.items) if (!it.active) { item = it; break; }
    if (!item) {
      item = this.items[0];
      for (const it of this.items) if (it.order < item.order) item = it;
    }
    item.t.set(textValue);
    if (item.tone !== tone) {
      item.tone = tone;
      item.el.className = 'a3d-toast is-' + tone;
    }
    item.active = true;
    item.life = 0;
    item.order = ++this._order;
    if (worldPos) {
      item.world = true;
      item.x = worldPos.x; item.y = worldPos.y + 1.4; item.z = worldPos.z;
    } else {
      item.world = false;
      const w = (this.engine && this.engine.width) || this.root.clientWidth || 800;
      const hgt = (this.engine && this.engine.height) || this.root.clientHeight || 450;
      this._screenSlot = (this._screenSlot + 1) % 3;
      item.sx = w * 0.5 + (this._screenSlot - 1) * 70;
      item.sy = Math.max(110, hgt * 0.24);
    }
    this._place(item);
    setHidden(item.el, false);
  }

  update(dt) {
    const reduced = isReducedMotion(this.root);
    for (const it of this.items) {
      if (!it.active) continue;
      it.life += dt;
      if (it.life >= LIFE_S) {
        it.active = false;
        setHidden(it.el, true);
        continue;
      }
      this._place(it, reduced);
    }
  }

  _place(it, reduced = false) {
    const k = it.life / LIFE_S;
    let x = it.sx, y = it.sy;
    if (it.world && this.engine) {
      const p = this.engine.project(it, this._proj);
      if (!p.visible) { setOpacity(it.el, 0); return; }
      x = p.x; y = p.y;
    }
    const rise = reduced ? 0 : RISE_PX * (1 - (1 - k) * (1 - k));
    const alpha = k < 0.12 ? k / 0.12 : (k > 0.7 ? 1 - (k - 0.7) / 0.3 : 1);
    setTransform(it.el, `translate3d(${Math.round(x)}px, ${Math.round(y - rise)}px, 0) translate(-50%, -50%)`);
    setOpacity(it.el, alpha);
  }

  clear() {
    for (const it of this.items) {
      it.active = false;
      setHidden(it.el, true);
    }
  }

  dispose() {
    this.clear();
    if (this.el.parentNode) this.el.parentNode.removeChild(this.el);
  }
}
