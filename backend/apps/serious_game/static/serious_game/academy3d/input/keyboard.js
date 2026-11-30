// input/keyboard.js — keyboard + mouse source (spec §9). Uses KeyboardEvent.code, so AZERTY (ZQSD) and QWERTY
// (WASD) map to the same physical keys. Mouse: right-button drag orbits, wheel zooms, middle click recentres.
import { TUNING } from 'a3d/core/tuning.js';

const C = TUNING.camera;
const DIAG = Math.SQRT1_2;
const WHEEL_STEP_MS = 180;

const DIGITS = Object.freeze({
  Digit1: 1, Digit2: 2, Digit3: 3, Digit4: 4, Numpad1: 1, Numpad2: 2, Numpad3: 3, Numpad4: 4,
});

/** Text fields keep every key. */
function isEditable(t) {
  if (!t || t.nodeType !== 1) return false;
  if (t.isContentEditable) return true;
  const tag = t.tagName;
  if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (tag === 'INPUT') {
    const type = (t.type || '').toLowerCase();
    return !['button', 'checkbox', 'radio', 'range', 'submit', 'reset', 'color', 'file', 'image'].includes(type);
  }
  return false;
}

/** Elements whose native Space / Enter activation must win while a menu is open. */
function isActivatable(t) {
  if (!t || t.nodeType !== 1) return false;
  const tag = t.tagName;
  return tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY' || (tag === 'INPUT') || t.getAttribute('role') === 'button';
}

export class KeyboardSource {
  /** @param {import('a3d/input/InputManager.js').InputManager} mgr */
  constructor(mgr) {
    this.mgr = mgr;
    this.element = mgr.element || null;
    this.win = globalThis.window || null;
    this.moveX = 0;
    this.moveY = 0;
    this.walk = false;
    this.jumpHeld = false;
    this.actHeld = false;
    this._held = new Set();
    this._dragId = null;
    this._lx = 0;
    this._ly = 0;
    this._lastWheel = 0;

    this._onKeyDown = this._onKeyDown.bind(this);
    this._onKeyUp = this._onKeyUp.bind(this);
    this._onBlur = this._onBlur.bind(this);
    this._onVisibility = this._onVisibility.bind(this);
    this._onPointerDown = this._onPointerDown.bind(this);
    this._onPointerMove = this._onPointerMove.bind(this);
    this._onPointerUp = this._onPointerUp.bind(this);
    this._onContextMenu = (e) => e.preventDefault();
    this._onMouseDown = (e) => { if (e.button === 1) e.preventDefault(); };   // no autoscroll on middle click
    this._onWheel = this._onWheel.bind(this);

    const w = this.win;
    if (w) {
      w.addEventListener('keydown', this._onKeyDown);
      w.addEventListener('keyup', this._onKeyUp);
      w.addEventListener('blur', this._onBlur);
    }
    if (globalThis.document) globalThis.document.addEventListener('visibilitychange', this._onVisibility);
    const el = this.element;
    if (el) {
      el.addEventListener('pointerdown', this._onPointerDown);
      el.addEventListener('pointermove', this._onPointerMove);
      el.addEventListener('pointerup', this._onPointerUp);
      el.addEventListener('pointercancel', this._onPointerUp);
      el.addEventListener('lostpointercapture', this._onPointerUp);
      el.addEventListener('contextmenu', this._onContextMenu);
      el.addEventListener('mousedown', this._onMouseDown);
      el.addEventListener('wheel', this._onWheel, { passive: false });
    }
  }

  // ---------------------------------------------------------------------------------------------
  // Keyboard
  // ---------------------------------------------------------------------------------------------

  _onKeyDown(e) {
    if (isEditable(e.target) || e.ctrlKey || e.metaKey || e.altKey) return;
    const code = e.code;
    if (!code) return;
    const mgr = this.mgr;
    const rep = !!e.repeat;
    const enabled = mgr.enabled;
    // In menus a focused button keeps its native Space / Enter activation (no double confirm);
    // during gameplay the game owns those keys even if a HUD button kept the focus.
    const nativeButton = !enabled && isActivatable(e.target);
    let used = true;
    let prevent = true;
    switch (code) {
      case 'KeyW': case 'KeyA': case 'KeyS': case 'KeyD':
        this._held.add(code); this._recalc(); break;
      case 'ArrowUp': this._held.add(code); this._recalc(); mgr.press('uiUp'); break;
      case 'ArrowDown': this._held.add(code); this._recalc(); mgr.press('uiDown'); break;
      case 'ArrowLeft': this._held.add(code); this._recalc(); mgr.press('uiLeft'); break;
      case 'ArrowRight': this._held.add(code); this._recalc(); mgr.press('uiRight'); break;
      case 'Space':
        this._held.add(code);
        if (!rep) { mgr.press('jumpPressed'); if (!nativeButton) mgr.press('uiConfirm'); }
        this.jumpHeld = true;
        prevent = !nativeButton;
        break;
      case 'KeyE':
        this._held.add(code);
        if (!rep) mgr.press('actPressed');
        this.actHeld = true;
        break;
      case 'Enter': case 'NumpadEnter':
        this._held.add(code);
        if (!rep) { mgr.press('actPressed'); if (!nativeButton) mgr.press('uiConfirm'); }
        this.actHeld = true;
        prevent = !nativeButton;
        break;
      case 'ShiftLeft': case 'ShiftRight':
        this._held.add(code); this.walk = true; prevent = false; break;
      case 'KeyC': if (!rep) mgr.press('recenterPressed'); break;
      case 'Tab':
        // Gameplay: objectives panel. Menus: native focus traversal stays available (accessibility).
        if (!rep) mgr.press('objectivesPressed');
        prevent = enabled;
        break;
      case 'Escape': if (!rep) { mgr.press('pausePressed'); mgr.press('uiBack'); } break;
      case 'KeyP': if (!rep) mgr.press('pausePressed'); break;
      case 'Backspace': if (!rep) mgr.press('uiBack'); break;
      default:
        if (DIGITS[code]) { if (!rep) mgr.pressDigit(DIGITS[code]); prevent = false; } else used = false;
    }
    if (!used) return;
    mgr.activity('kbm');
    if (prevent) e.preventDefault();
  }

  _onKeyUp(e) {
    const code = e.code;
    if (!code || !this._held.has(code)) return;
    this._held.delete(code);
    const h = this._held;
    switch (code) {
      case 'KeyW': case 'KeyA': case 'KeyS': case 'KeyD':
      case 'ArrowUp': case 'ArrowDown': case 'ArrowLeft': case 'ArrowRight':
        this._recalc(); break;
      case 'Space': this.jumpHeld = false; break;
      case 'KeyE': case 'Enter': case 'NumpadEnter':
        this.actHeld = h.has('KeyE') || h.has('Enter') || h.has('NumpadEnter'); break;
      case 'ShiftLeft': case 'ShiftRight':
        this.walk = h.has('ShiftLeft') || h.has('ShiftRight'); break;
      default: break;
    }
  }

  _recalc() {
    const h = this._held;
    const up = h.has('KeyW') || h.has('ArrowUp');
    const down = h.has('KeyS') || h.has('ArrowDown');
    const left = h.has('KeyA') || h.has('ArrowLeft');
    const right = h.has('KeyD') || h.has('ArrowRight');
    let x = (right ? 1 : 0) - (left ? 1 : 0);
    let y = (up ? 1 : 0) - (down ? 1 : 0);
    if (x !== 0 && y !== 0) { x *= DIAG; y *= DIAG; }
    this.moveX = x;
    this.moveY = y;
  }

  /** Releases every held key (focus lost, tab hidden, input reset). */
  reset() {
    this._held.clear();
    this.moveX = 0; this.moveY = 0;
    this.walk = false; this.jumpHeld = false; this.actHeld = false;
    this._endDrag();
  }

  _onBlur() { this.reset(); }

  _onVisibility() {
    if (globalThis.document && globalThis.document.hidden) this.reset();
  }

  // ---------------------------------------------------------------------------------------------
  // Mouse (pointerType 'mouse' only, so touch compatibility events never switch the device)
  // ---------------------------------------------------------------------------------------------

  _onPointerDown(e) {
    if (e.pointerType !== 'mouse') return;
    this.mgr.activity('kbm');
    if (e.button === 2) {
      this._dragId = e.pointerId;
      this._lx = e.clientX;
      this._ly = e.clientY;
      try { this.element.setPointerCapture(e.pointerId); } catch (_) { /* not capturable */ }
      e.preventDefault();
    } else if (e.button === 1) {
      this.mgr.press('recenterPressed');
      e.preventDefault();
    }
  }

  _onPointerMove(e) {
    if (e.pointerType !== 'mouse' || e.pointerId !== this._dragId) return;
    const dx = e.clientX - this._lx, dy = e.clientY - this._ly;
    this._lx = e.clientX;
    this._ly = e.clientY;
    if (dx === 0 && dy === 0) return;
    // Drag right = look right (camera orbits left, ψ decreases); drag down = look down (pitch increases).
    this.mgr.addCamera(-dx * C.mouseDegPerPx, dy * C.mouseDegPerPx);
  }

  _onPointerUp(e) {
    if (e.pointerId !== this._dragId) return;
    this._endDrag();
  }

  _endDrag() {
    if (this._dragId === null) return;
    const id = this._dragId;
    this._dragId = null;
    try { if (this.element && this.element.hasPointerCapture && this.element.hasPointerCapture(id)) this.element.releasePointerCapture(id); } catch (_) { /* ignore */ }
  }

  _onWheel(e) {
    if (!this.mgr.enabled) return;   // menus: let the page / panels scroll
    e.preventDefault();
    const d = e.deltaY;
    if (Math.abs(d) < 1) return;
    const now = e.timeStamp || Date.now();
    if (now - this._lastWheel < WHEEL_STEP_MS) return;   // trackpads send dozens of events per gesture
    this._lastWheel = now;
    this.mgr.zoom(d > 0 ? 1 : -1);
    this.mgr.activity('kbm');
  }

  dispose() {
    const w = this.win;
    if (w) {
      w.removeEventListener('keydown', this._onKeyDown);
      w.removeEventListener('keyup', this._onKeyUp);
      w.removeEventListener('blur', this._onBlur);
    }
    if (globalThis.document) globalThis.document.removeEventListener('visibilitychange', this._onVisibility);
    const el = this.element;
    if (el) {
      el.removeEventListener('pointerdown', this._onPointerDown);
      el.removeEventListener('pointermove', this._onPointerMove);
      el.removeEventListener('pointerup', this._onPointerUp);
      el.removeEventListener('pointercancel', this._onPointerUp);
      el.removeEventListener('lostpointercapture', this._onPointerUp);
      el.removeEventListener('contextmenu', this._onContextMenu);
      el.removeEventListener('mousedown', this._onMouseDown);
      el.removeEventListener('wheel', this._onWheel);
    }
    this.reset();
  }
}
