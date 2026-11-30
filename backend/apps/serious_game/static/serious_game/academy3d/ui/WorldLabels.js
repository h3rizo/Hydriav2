// ui/WorldLabels.js — name labels for the 4 nearest entities within 15 m (spec §13.3). Three-free.
// The nearest set is re-selected at 10 Hz; projection runs every frame so labels stay glued to the scene.
import { h, text, setTransform, setOpacity, setHidden, nowMs } from 'a3d/ui/dom.js';

const MAX_LABELS = 4;
const RANGE = 15;
const SELECT_MS = 100;

export class WorldLabels {
  constructor({ root, engine }) {
    this.root = root;
    this.engine = engine;
    this.el = h('div', { class: 'a3d-wlabels' });
    root.appendChild(this.el);
    this.slots = [];
    for (let i = 0; i < MAX_LABELS; i++) {
      const t = text('');
      const el = h('div', { class: 'a3d-wlabel', hidden: true }, t.node);
      this.el.appendChild(el);
      this.slots.push({ el, t, anchor: null, d2: 0 });
    }
    this._lastSelect = -1e9;
    this._proj = { x: 0, y: 0, visible: false };
    this._best = new Array(MAX_LABELS).fill(null);
    this._bestD = new Float64Array(MAX_LABELS);
    this.enabled = true;
  }

  setEnabled(on) {
    this.enabled = !!on;
    if (!this.enabled) this.clear();
  }

  /**
   * anchors: Array<{id, text, x, y, z}> (the runtime reuses the same array); playerPos {x,y,z};
   * hideId: the current interaction target (its action bubble replaces the label).
   */
  update(anchors, playerPos, hideId = null) {
    if (!this.enabled || !anchors || !playerPos || !this.engine) { this.clear(); return; }
    const now = nowMs();
    if (now - this._lastSelect >= SELECT_MS) {
      this._lastSelect = now;
      this._select(anchors, playerPos);
    }
    for (const s of this.slots) {
      const a = s.anchor;
      if (!a || a.id === hideId) { setHidden(s.el, true); continue; }
      const p = this.engine.project(a, this._proj);
      if (!p.visible) { setHidden(s.el, true); continue; }
      const dx = a.x - playerPos.x, dz = a.z - playerPos.z;
      const d = Math.sqrt(dx * dx + dz * dz);
      setHidden(s.el, false);
      setTransform(s.el, `translate3d(${Math.round(p.x)}px, ${Math.round(p.y)}px, 0) translate(-50%, -100%)`);
      setOpacity(s.el, d < RANGE - 4 ? 1 : Math.max(0, (RANGE - d) / 4));
    }
  }

  _select(anchors, pp) {
    const best = this._best, bestD = this._bestD;
    let n = 0;
    const r2 = RANGE * RANGE;
    for (let i = 0; i < anchors.length; i++) {
      const a = anchors[i];
      if (!a || !a.text) continue;
      const dx = a.x - pp.x, dz = a.z - pp.z;
      const d2 = dx * dx + dz * dz;
      if (d2 > r2) continue;
      // insertion into the sorted top-N
      let j = n < MAX_LABELS ? n++ : MAX_LABELS;
      if (j === MAX_LABELS) {
        if (d2 >= bestD[MAX_LABELS - 1]) continue;
        j = MAX_LABELS - 1;
      }
      while (j > 0 && bestD[j - 1] > d2) { best[j] = best[j - 1]; bestD[j] = bestD[j - 1]; j--; }
      best[j] = a; bestD[j] = d2;
    }
    // Keep a label in the same slot while it stays selected (no text churn).
    const used = [false, false, false, false];
    for (const s of this.slots) {
      let keep = false;
      for (let k = 0; k < n; k++) {
        if (!used[k] && best[k] && s.anchor && best[k].id === s.anchor.id) { used[k] = true; keep = true; s.anchor = best[k]; break; }
      }
      if (!keep) s.anchor = null;
    }
    for (let k = 0; k < n; k++) {
      if (used[k]) continue;
      const free = this.slots.find((s) => !s.anchor);
      if (!free) break;
      free.anchor = best[k];
      free.t.set(best[k].text);
    }
    for (let k = n; k < MAX_LABELS; k++) best[k] = null;
  }

  clear() {
    for (const s of this.slots) {
      s.anchor = null;
      setHidden(s.el, true);
    }
  }

  dispose() {
    this.clear();
    if (this.el.parentNode) this.el.parentNode.removeChild(this.el);
  }
}
