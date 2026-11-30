// Entrées du mode Gestionnaire (spec Gestionnaire §6) : souris, clavier et tactile -> caméra + intentions.
// Les touches de déplacement utilisent event.code (position physique) : WASD en QWERTY = ZQSD en AZERTY.
// Intentions envoyées à `handler` : onSelect(ids, add), onPick(target), onOrder(target, {queue, touch, x, y}),
// onLongPress(target, x, y), onSpeed(n), onPause(), onBureau(), onKey(code, event), onGroupStore(n), onGroupRecall(n).

const DRAG_PX = 6, LONG_PRESS_MS = 450, PAN_SPEED = 1.1; // fraction de la distance caméra par seconde

export class RtsInput {
  constructor({ element, stage, camera, picking, getView, handler }) {
    this.el = element;
    this.stage = stage || element.parentElement;
    this.cam = camera;
    this.picking = picking;
    this.getView = getView;
    this.h = handler;
    this.keys = new Set();
    this.pointers = new Map();
    this._down = null;
    this._pinch = null;
    this._long = 0;
    this.box = document.createElement('div');
    this.box.className = 'a3d-m-box';
    Object.assign(this.box.style, {
      position: 'absolute', left: '0', top: '0', width: '1px', height: '1px', border: '1px solid #22d3ee',
      background: 'rgba(34,211,238,0.12)', pointerEvents: 'none', display: 'none', transformOrigin: '0 0', zIndex: '5',
    });
    this.stage.appendChild(this.box);
    this._bind();
  }

  _local(e) {
    const r = this.el.getBoundingClientRect();
    return { x: e.clientX - r.left, y: e.clientY - r.top };
  }

  _bind() {
    const el = this.el;
    this._on = [];
    const on = (t, type, fn, opts) => { t.addEventListener(type, fn, opts); this._on.push([t, type, fn, opts]); };
    on(el, 'contextmenu', (e) => e.preventDefault());
    on(el, 'pointerdown', (e) => this._pointerDown(e));
    on(el, 'pointermove', (e) => this._pointerMove(e));
    on(el, 'pointerup', (e) => this._pointerUp(e));
    on(el, 'pointercancel', (e) => this._pointerUp(e, true));
    on(el, 'wheel', (e) => { e.preventDefault(); this.cam.zoom(Math.exp(Math.sign(e.deltaY) * 0.12)); }, { passive: false });
    on(window, 'keydown', (e) => this._keyDown(e));
    on(window, 'keyup', (e) => this.keys.delete(e.code));
    on(window, 'blur', () => this.keys.clear());
  }

  _pointerDown(e) {
    const p = this._local(e);
    el_capture(this.el, e);
    this.pointers.set(e.pointerId, { ...p, type: e.pointerType, button: e.button, sx: p.x, sy: p.y });
    if (e.pointerType === 'touch') {
      if (this.pointers.size === 2) { this._startPinch(); this._cancelLong(); this._down = null; return; }
      this._down = { ...p, touch: true, moved: false, t: performance.now() };
      this._long = setTimeout(() => {
        if (this._down && !this._down.moved) {
          const target = this.picking.pick(p.x, p.y, this.getView(), { touch: true });
          this._down = null;
          this.h.onLongPress && this.h.onLongPress(target, p.x, p.y);
        }
      }, LONG_PRESS_MS);
      return;
    }
    this._down = { ...p, button: e.button, shift: e.shiftKey, moved: false };
  }

  _pointerMove(e) {
    const ptr = this.pointers.get(e.pointerId);
    if (!ptr) return;
    const p = this._local(e);
    const dx = p.x - ptr.x, dy = p.y - ptr.y;
    ptr.x = p.x; ptr.y = p.y;
    if (this._pinch && this.pointers.size === 2) { this._updatePinch(); return; }
    const d = this._down;
    if (!d) return;
    if (!d.moved && Math.hypot(p.x - d.x, p.y - d.y) > DRAG_PX) { d.moved = true; this._cancelLong(); }
    if (!d.moved) return;
    if (d.touch) { this.cam.panPixels(dx, dy); return; }
    if (d.button === 1 || (d.button === 2)) { this.cam.rotate(-dx * 0.006); this.cam.tilt(dy * 0.004); return; }
    if (d.button === 0) this._drawBox(d.x, d.y, p.x, p.y);
  }

  _pointerUp(e, cancel = false) {
    const ptr = this.pointers.get(e.pointerId);
    this.pointers.delete(e.pointerId);
    if (this.pointers.size < 2) this._pinch = null;
    this._cancelLong();
    const d = this._down;
    this._down = null;
    this.box.style.display = 'none';
    if (!d || cancel || !ptr) return;
    const view = this.getView();
    if (d.touch) {
      if (d.moved) return;
      const target = this.picking.pick(d.x, d.y, view, { touch: true });
      if (target && target.kind === 'unit') this.h.onSelect([target.id], false);
      else this.h.onOrder(target, { queue: false, touch: true, x: d.x, y: d.y });
      return;
    }
    if (d.button === 0) {
      if (d.moved) {
        const ids = this.picking.unitsInRect(d.x, d.y, ptr.x, ptr.y, view);
        this.h.onSelect(ids, d.shift);
        return;
      }
      const target = this.picking.pick(d.x, d.y, view);
      if (target && target.kind === 'unit') this.h.onSelect([target.id], d.shift);
      else if (this.h.onPick) this.h.onPick(target);
      return;
    }
    if (d.button === 2 && !d.moved) {
      const target = this.picking.pick(d.x, d.y, view);
      this.h.onOrder(target, { queue: d.shift, touch: false, x: d.x, y: d.y });
    }
  }

  _drawBox(x0, y0, x1, y1) {
    const s = this.box.style;
    s.display = 'block';
    s.transform = `translate(${Math.min(x0, x1)}px, ${Math.min(y0, y1)}px)`;
    s.width = `${Math.abs(x1 - x0)}px`;
    s.height = `${Math.abs(y1 - y0)}px`;
  }

  _startPinch() {
    const [a, b] = [...this.pointers.values()];
    this._pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), ang: Math.atan2(b.y - a.y, b.x - a.x), cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2 };
  }

  _updatePinch() {
    const [a, b] = [...this.pointers.values()];
    const d = Math.hypot(a.x - b.x, a.y - b.y), ang = Math.atan2(b.y - a.y, b.x - a.x);
    const cx = (a.x + b.x) / 2, cy = (a.y + b.y) / 2;
    const p = this._pinch;
    if (p.d > 0 && d > 0) this.cam.zoom(p.d / d);
    this.cam.rotate(-(ang - p.ang));
    this.cam.panPixels(cx - p.cx, cy - p.cy);
    Object.assign(p, { d, ang, cx, cy });
  }

  _cancelLong() { if (this._long) { clearTimeout(this._long); this._long = 0; } }

  _keyDown(e) {
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    this.keys.add(e.code);
    const digit = /^Digit([1-9])$/.exec(e.code);
    if (digit) {
      const n = Number(digit[1]);
      if (e.ctrlKey || e.metaKey) { e.preventDefault(); this.h.onGroupStore && this.h.onGroupStore(n); return; }
      if (e.altKey) { e.preventDefault(); this.h.onGroupRecall && this.h.onGroupRecall(n); return; }
      if (n <= 3) { this.h.onSpeed(n); return; }
    }
    switch (e.code) {
      case 'Space': e.preventDefault(); this.h.onPause(); return;
      case 'KeyQ': this.cam.rotate(Math.PI / 4); return;
      case 'KeyE': this.cam.rotate(-Math.PI / 4); return;
      case 'KeyH': this.h.onBureau(); return;
      default: if (this.h.onKey) this.h.onKey(e.code, e);
    }
  }

  /** Déplacement continu au clavier (temps réel). */
  update(dt) {
    let x = 0, y = 0;
    const k = this.keys;
    if (k.has('KeyW') || k.has('ArrowUp')) y += 1;
    if (k.has('KeyS') || k.has('ArrowDown')) y -= 1;
    if (k.has('KeyA') || k.has('ArrowLeft')) x -= 1;
    if (k.has('KeyD') || k.has('ArrowRight')) x += 1;
    if (x || y) {
      const step = this.cam.cur.dist * PAN_SPEED * dt;
      this.cam.pan(x * step, y * step);
    }
  }

  dispose() {
    for (const [t, type, fn, opts] of this._on) t.removeEventListener(type, fn, opts);
    this._cancelLong();
    this.box.remove();
  }
}

function el_capture(el, e) {
  try { el.setPointerCapture(e.pointerId); } catch (_) { /* pointeur déjà relâché */ }
}
