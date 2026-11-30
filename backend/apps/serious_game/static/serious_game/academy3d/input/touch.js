// input/touch.js — touch controls (spec §9): floating joystick, SAUTER (⌀96) and AGIR (⌀80) buttons, camera drag
// and double-tap recentre. Pointer Events (pointerType 'touch' / 'pen') with setPointerCapture, so two thumbs work
// at the same time (one per pointer id). DOM is created inside #a3d-touch; styling belongs to academy3d.css.
//
// Positioning contract with the CSS (P5):
//  - .a3d-stick is a zero-size anchor placed at the stick centre with style.left/top = 0 and style.transform;
//    .a3d-stick-base and .a3d-stick-knob must be centred on that anchor by CSS (negative left/top, NOT transform).
//    The knob is offset with style.transform. A released stick keeps neither is-ghost nor is-active.
//  - .a3d-tbtn buttons are positioned with style.left/top (top-left corner); CSS gives them position:absolute and
//    their diameter, and is free to use transform (e.g. a press scale on .is-active).
//  - State classes toggled here: is-ghost, is-active, is-disabled, is-ready, is-left-handed (on the layer); the AGIR
//    icon swaps its fa-* class following the act icon map.
import { TUNING } from 'a3d/core/tuning.js';

const TS = TUNING.input.touchStick;
const TB = TUNING.input.touchButtons;
const C = TUNING.camera;
const SVG_NS = 'http://www.w3.org/2000/svg';
const STICK_FOLLOW = 24;          // px beyond maxTravel after which the base follows the thumb
const DOUBLE_TAP_DIST = 48;       // px

const ACT_ICONS = Object.freeze({
  wrench: 'fa-wrench', coins: 'fa-coins', faucet_off: 'fa-faucet-drip', droplet: 'fa-faucet-drip', valve: 'fa-gear',
  speech: 'fa-comment', box: 'fa-box', receipt: 'fa-receipt', lock: 'fa-lock',
});
const ACT_ICON_DEFAULT = 'fa-hand';

const isTouchLike = (e) => e.pointerType === 'touch' || e.pointerType === 'pen';

/** Taps on game UI (HUD buttons, bubbles, modals) never start the stick or a camera drag. */
function isUiTarget(t) {
  if (!t || t.nodeType !== 1 || typeof t.closest !== 'function') return false;
  return !!t.closest('button, a, input, select, textarea, label, [role="button"], [data-a3d-ui]');
}

function nowMs() {
  return (globalThis.performance && performance.now) ? performance.now() : Date.now();
}

export class TouchSource {
  /** @param {import('a3d/input/InputManager.js').InputManager} mgr */
  constructor(mgr) {
    this.mgr = mgr;
    this.layer = mgr.touchLayer;
    this.stage = mgr.element || mgr.touchLayer;
    this.moveX = 0;
    this.moveY = 0;
    this.jumpHeld = false;
    this.actHeld = false;
    this.leftHanded = !!(mgr.settings && mgr.settings.leftHanded);

    this._w = 0; this._h = 0;
    this._rl = 0; this._rt = 0;
    this._safe = { l: 0, r: 0, b: 0 };
    this._stickId = null;
    this._camId = null;
    this._jumpId = null;
    this._actId = null;
    this._bx = 0; this._by = 0;      // stick base (layer px)
    this._kx = 0; this._ky = 0;      // knob offset
    this._cx = 0; this._cy = 0;      // last camera pointer position
    this._ghost = true;
    this._stickDirty = true;
    this._tapT = -1e9; this._tapX = 0; this._tapY = 0;
    this._icon = ACT_ICON_DEFAULT;
    this._actEnabled = false;
    this._actLabel = '';

    this._build();
    this._bind();
    this._layout();
  }

  // ---------------------------------------------------------------------------------------------
  // DOM
  // ---------------------------------------------------------------------------------------------

  _build() {
    const doc = this.layer.ownerDocument || globalThis.document;
    const frag = doc.createDocumentFragment();

    const stick = doc.createElement('div');
    stick.className = 'a3d-stick is-ghost';
    const base = doc.createElement('div');
    base.className = 'a3d-stick-base';
    const knob = doc.createElement('div');
    knob.className = 'a3d-stick-knob';
    stick.append(base, knob);
    stick.style.left = '0px';
    stick.style.top = '0px';
    stick.style.touchAction = 'none';

    const jump = doc.createElement('button');
    jump.type = 'button';
    jump.tabIndex = -1;
    jump.className = 'a3d-tbtn a3d-tbtn-jump';
    jump.setAttribute('aria-label', 'Sauter');
    jump.style.touchAction = 'none';
    const svg = doc.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'a3d-tbtn-icon');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    const drop = doc.createElementNS(SVG_NS, 'path');
    drop.setAttribute('d', 'M12 9.5c-2.3 3-4.2 5.3-4.2 7.6A4.2 4.2 0 0 0 12 21.3a4.2 4.2 0 0 0 4.2-4.2c0-2.3-1.9-4.6-4.2-7.6z');
    drop.setAttribute('fill', 'currentColor');
    const arrow = doc.createElementNS(SVG_NS, 'path');
    arrow.setAttribute('d', 'M12 2.2l-4.4 4.6h2.9v2.1h3V6.8h2.9z');
    arrow.setAttribute('fill', 'currentColor');
    svg.append(drop, arrow);
    const jl = doc.createElement('span');
    jl.className = 'a3d-tbtn-label';
    jl.appendChild(doc.createTextNode('SAUTER'));
    jump.append(svg, jl);

    const act = doc.createElement('button');
    act.type = 'button';
    act.tabIndex = -1;
    act.className = 'a3d-tbtn a3d-tbtn-act is-disabled';
    act.setAttribute('aria-label', 'Agir');
    act.style.touchAction = 'none';
    const ico = doc.createElement('i');
    ico.className = 'a3d-tbtn-fa fas ' + ACT_ICON_DEFAULT;
    ico.setAttribute('aria-hidden', 'true');
    const al = doc.createElement('span');
    al.className = 'a3d-tbtn-label';
    al.appendChild(doc.createTextNode('AGIR'));
    act.append(ico, al);

    // Hidden probe that resolves the CSS safe-area variables to pixels.
    const probe = doc.createElement('div');
    probe.setAttribute('aria-hidden', 'true');
    const ps = probe.style;
    ps.position = 'absolute'; ps.left = '0px'; ps.top = '0px'; ps.width = '0px'; ps.height = '0px';
    ps.visibility = 'hidden'; ps.pointerEvents = 'none'; ps.overflow = 'hidden';
    ps.paddingLeft = 'var(--a3d-safe-left, 0px)';
    ps.paddingRight = 'var(--a3d-safe-right, 0px)';
    ps.paddingBottom = 'var(--a3d-safe-bottom, 0px)';

    frag.append(stick, jump, act, probe);
    this.layer.appendChild(frag);
    if (this.layer.style) this.layer.style.touchAction = 'none';
    if (this.leftHanded) this.layer.classList.add('is-left-handed');

    this.el = { stick, base, knob, jump, act, ico, probe };
  }

  _bind() {
    const st = this.stage, el = this.el;
    this._onDown = this._onDown.bind(this);
    this._onMove = this._onMove.bind(this);
    this._onUp = this._onUp.bind(this);
    this._onContext = (e) => { if (e.target && this.layer.contains(e.target)) e.preventDefault(); };
    st.addEventListener('pointerdown', this._onDown);
    st.addEventListener('pointermove', this._onMove);
    st.addEventListener('pointerup', this._onUp);
    st.addEventListener('pointercancel', this._onUp);
    st.addEventListener('lostpointercapture', this._onUp);
    st.addEventListener('contextmenu', this._onContext);

    this._onJumpDown = (e) => this._btnDown(e, 'jump');
    this._onActDown = (e) => this._btnDown(e, 'act');
    this._onBtnUp = (e) => this._btnUp(e);
    for (const b of [el.jump, el.act]) {
      b.addEventListener('pointerdown', b === el.jump ? this._onJumpDown : this._onActDown);
      b.addEventListener('pointerup', this._onBtnUp);
      b.addEventListener('pointercancel', this._onBtnUp);
      b.addEventListener('lostpointercapture', this._onBtnUp);
      b.addEventListener('contextmenu', this._onContext);
    }

    this._onResize = () => this._layout();
    if (typeof globalThis.ResizeObserver === 'function') {
      this._ro = new globalThis.ResizeObserver(this._onResize);
      this._ro.observe(st);
    } else if (globalThis.window) {
      globalThis.window.addEventListener('resize', this._onResize);
    }
  }

  /** Layout reads/writes happen only here (resize, handedness change). */
  _layout() {
    const st = this.stage;
    this._w = st.clientWidth || 0;
    this._h = st.clientHeight || 0;
    const s = this._safe;
    try {
      const cs = globalThis.getComputedStyle ? globalThis.getComputedStyle(this.el.probe) : null;
      s.l = cs ? parseFloat(cs.paddingLeft) || 0 : 0;
      s.r = cs ? parseFloat(cs.paddingRight) || 0 : 0;
      s.b = cs ? parseFloat(cs.paddingBottom) || 0 : 0;
    } catch (_) { s.l = s.r = s.b = 0; }
    const W = this._w, H = this._h, lh = this.leftHanded;
    const place = (btn, cfg) => {
      const cx = lh ? s.l + cfg.right : W - s.r - cfg.right;
      const cy = H - s.b - cfg.bottom;
      btn.style.left = `${Math.round(cx - cfg.d / 2)}px`;
      btn.style.top = `${Math.round(cy - cfg.d / 2)}px`;
    };
    place(this.el.jump, TB.jump);
    place(this.el.act, TB.act);
    if (this._ghost || this._stickId === null) {
      if (this._ghost) {
        this._bx = lh ? W - s.r - TS.ghostLeft : s.l + TS.ghostLeft;
        this._by = H - s.b - TS.ghostBottom;
      }
      this._kx = 0; this._ky = 0;
      this._stickDirty = true;
      this.flush();
    }
  }

  /** Applies pending stick transforms (called once per frame from InputManager.poll()). */
  flush() {
    if (!this._stickDirty) return;
    this._stickDirty = false;
    const el = this.el;
    el.stick.style.transform = `translate3d(${this._bx.toFixed(1)}px, ${this._by.toFixed(1)}px, 0)`;
    el.knob.style.transform = `translate3d(${this._kx.toFixed(1)}px, ${this._ky.toFixed(1)}px, 0)`;
  }

  // ---------------------------------------------------------------------------------------------
  // Stage pointers: joystick and camera
  // ---------------------------------------------------------------------------------------------

  _local(e) {
    return { x: e.clientX - this._rl, y: e.clientY - this._rt };
  }

  _onDown(e) {
    if (!isTouchLike(e)) return;
    const mgr = this.mgr;
    mgr.activity('touch');
    if (!mgr.enabled || !mgr.touchActive || isUiTarget(e.target)) return;
    const r = this.stage.getBoundingClientRect();
    this._rl = r.left; this._rt = r.top;
    if (r.width) this._w = r.width;
    if (r.height) this._h = r.height;
    const x = e.clientX - r.left, y = e.clientY - r.top;
    const W = this._w, H = this._h, lh = this.leftHanded;
    const inStickZone = (lh ? x > W * (1 - TS.zoneW) : x < W * TS.zoneW) && y > H * (1 - TS.zoneH);
    const inCamHalf = lh ? x < W * 0.5 : x >= W * 0.5;
    if (inStickZone && this._stickId === null) {
      this._stickId = e.pointerId;
      this._capture(e.pointerId);
      this._bx = x; this._by = y; this._kx = 0; this._ky = 0;
      this.moveX = 0; this.moveY = 0;
      const cl = this.el.stick.classList;
      if (this._ghost) { this._ghost = false; cl.remove('is-ghost'); }
      cl.add('is-active');
      this._stickDirty = true;
      e.preventDefault();
    } else if (inCamHalf && this._camId === null) {
      this._camId = e.pointerId;
      this._capture(e.pointerId);
      this._cx = x; this._cy = y;
      const t = nowMs();
      if (t - this._tapT <= TUNING.input.doubleTapMs && Math.hypot(x - this._tapX, y - this._tapY) <= DOUBLE_TAP_DIST) {
        mgr.press('recenterPressed');
        this._tapT = -1e9;
      } else {
        this._tapT = t; this._tapX = x; this._tapY = y;
      }
      e.preventDefault();
    }
  }

  _onMove(e) {
    const id = e.pointerId;
    if (id === this._stickId) {
      const p = this._local(e);
      let dx = p.x - this._bx, dy = p.y - this._by;
      let d = Math.hypot(dx, dy);
      const follow = TS.maxTravel + STICK_FOLLOW;
      if (d > follow) {
        // Floating base: follows the thumb when it drifts well past the travel.
        const k = (d - follow) / d;
        this._bx += dx * k; this._by += dy * k;
        dx = p.x - this._bx; dy = p.y - this._by;
        d = follow;
      }
      const travel = Math.min(d, TS.maxTravel);
      const ux = d > 1e-6 ? dx / d : 0, uy = d > 1e-6 ? dy / d : 0;
      this._kx = ux * travel; this._ky = uy * travel;
      let mag = travel / TS.maxTravel;
      if (mag < TS.deadzone) mag = 0;
      this.moveX = ux * mag;
      this.moveY = -uy * mag;
      this._stickDirty = true;
    } else if (id === this._camId) {
      const p = this._local(e);
      const dx = p.x - this._cx, dy = p.y - this._cy;
      this._cx = p.x; this._cy = p.y;
      if (dx !== 0 || dy !== 0) this.mgr.addCamera(-dx * C.touchDegPerPx, dy * C.touchDegPerPx);
    }
  }

  _onUp(e) {
    const id = e.pointerId;
    if (id === this._stickId) this._releaseStick();
    else if (id === this._camId) this._camId = null;
  }

  _releaseStick() {
    if (this._stickId !== null) this._release(this._stickId);
    this._stickId = null;
    this.moveX = 0; this.moveY = 0;
    this._kx = 0; this._ky = 0;
    this.el.stick.classList.remove('is-active');
    this._stickDirty = true;
  }

  _capture(id) {
    try { this.stage.setPointerCapture(id); } catch (_) { /* pointer already gone */ }
  }

  _release(id) {
    try { if (this.stage.hasPointerCapture && this.stage.hasPointerCapture(id)) this.stage.releasePointerCapture(id); } catch (_) { /* ignore */ }
  }

  // ---------------------------------------------------------------------------------------------
  // Buttons (each tracks its own pointer id: jump + stick + act can be held together)
  // ---------------------------------------------------------------------------------------------

  _btnDown(e, which) {
    e.preventDefault();
    e.stopPropagation();
    const mgr = this.mgr;
    if (isTouchLike(e)) mgr.activity('touch');
    const btn = which === 'jump' ? this.el.jump : this.el.act;
    if (which === 'jump') {
      if (this._jumpId !== null) return;
      this._jumpId = e.pointerId;
      this.jumpHeld = true;
      mgr.press('jumpPressed');
    } else {
      if (this._actId !== null) return;
      this._actId = e.pointerId;
      this.actHeld = true;
      mgr.press('actPressed');
    }
    try { btn.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
    btn.classList.add('is-active');
    if (which === 'act') mgr.vibrate(12, 0.3);
  }

  _btnUp(e) {
    const id = e.pointerId;
    if (id === this._jumpId) {
      this._jumpId = null;
      this.jumpHeld = false;
      this.el.jump.classList.remove('is-active');
    } else if (id === this._actId) {
      this._actId = null;
      this.actHeld = false;
      this.el.act.classList.remove('is-active');
    }
  }

  // ---------------------------------------------------------------------------------------------
  // API used by InputManager
  // ---------------------------------------------------------------------------------------------

  /** hint: {icon:IconKey, label:string, enabled?:boolean} | null */
  setActionHint(hint) {
    const el = this.el;
    const icon = hint ? (ACT_ICONS[hint.icon] || ACT_ICON_DEFAULT) : ACT_ICON_DEFAULT;
    if (icon !== this._icon) {
      el.ico.classList.replace(this._icon, icon);
      this._icon = icon;
    }
    const enabled = !!hint && hint.enabled !== false;
    if (enabled !== this._actEnabled) {
      this._actEnabled = enabled;
      el.act.classList.toggle('is-disabled', !enabled);
      el.act.classList.toggle('is-ready', enabled);
    }
    const label = hint && hint.label ? String(hint.label) : '';
    if (label !== this._actLabel) {
      this._actLabel = label;
      el.act.setAttribute('aria-label', label ? `Agir : ${label}` : 'Agir');
    }
  }

  setLeftHanded(b) {
    const lh = !!b;
    if (lh === this.leftHanded) return;
    this.leftHanded = lh;
    this.layer.classList.toggle('is-left-handed', lh);
    this.reset();
    this._layout();
  }

  /** Releases every pointer and held state (hidden controls, disabled input, handedness change). */
  reset() {
    if (this._stickId !== null) this._releaseStick();
    if (this._camId !== null) { this._release(this._camId); this._camId = null; }
    if (this._jumpId !== null) { this._jumpId = null; this.jumpHeld = false; this.el.jump.classList.remove('is-active'); }
    if (this._actId !== null) { this._actId = null; this.actHeld = false; this.el.act.classList.remove('is-active'); }
    this.moveX = 0; this.moveY = 0;
  }

  dispose() {
    const st = this.stage, el = this.el;
    st.removeEventListener('pointerdown', this._onDown);
    st.removeEventListener('pointermove', this._onMove);
    st.removeEventListener('pointerup', this._onUp);
    st.removeEventListener('pointercancel', this._onUp);
    st.removeEventListener('lostpointercapture', this._onUp);
    st.removeEventListener('contextmenu', this._onContext);
    for (const b of [el.jump, el.act]) {
      b.removeEventListener('pointerdown', b === el.jump ? this._onJumpDown : this._onActDown);
      b.removeEventListener('pointerup', this._onBtnUp);
      b.removeEventListener('pointercancel', this._onBtnUp);
      b.removeEventListener('lostpointercapture', this._onBtnUp);
      b.removeEventListener('contextmenu', this._onContext);
    }
    if (this._ro) { this._ro.disconnect(); this._ro = null; } else if (globalThis.window) globalThis.window.removeEventListener('resize', this._onResize);
    this.reset();
    for (const k of ['stick', 'jump', 'act', 'probe']) if (el[k] && el[k].parentNode) el[k].parentNode.removeChild(el[k]);
  }
}
