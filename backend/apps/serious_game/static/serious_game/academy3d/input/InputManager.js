// input/InputManager.js — unified InputState over keyboard + mouse, gamepad and touch (spec §9).
// poll() returns the same mutable object every frame. Edges are latched when the event happens and stay true in
// every poll() until consumeEdges(). The last input source wins (INPUT_DEVICE on change).
import { EV } from 'a3d/core/events.js';
import { KeyboardSource } from 'a3d/input/keyboard.js';
import { GamepadSource } from 'a3d/input/gamepad.js';
import { TouchSource } from 'a3d/input/touch.js';

/** Edges cleared by consumeEdges() (snapshot + latch). */
const LATCHED_EDGES = Object.freeze(['jumpPressed', 'actPressed', 'pausePressed',
  'uiUp', 'uiDown', 'uiLeft', 'uiRight', 'uiConfirm', 'uiBack']);
/**
 * Frame-scoped edges: moved from the latch into the snapshot by exactly one poll() and NOT cleared on the snapshot
 * by consumeEdges(), because their readers (CameraRig.update, Hud.update) run in update(), after the
 * consumeEdges() that follows the first fixed step (§15.2 frame order).
 */
const FRAME_EDGES = Object.freeze(['recenterPressed', 'objectivesPressed']);

function isCoarse() {
  try { return !!(globalThis.matchMedia && globalThis.matchMedia('(pointer: coarse)').matches); } catch (_) { return false; }
}

function nowMs() {
  return (globalThis.performance && performance.now) ? performance.now() : Date.now();
}

/**
 * @typedef {{moveX:number, moveY:number, walk:boolean, jumpPressed:boolean, jumpHeld:boolean, actPressed:boolean,
 *   actHeld:boolean, camYawDelta:number, camPitchDelta:number, zoomStep:-1|0|1, recenterPressed:boolean,
 *   pausePressed:boolean, objectivesPressed:boolean, uiUp:boolean, uiDown:boolean, uiLeft:boolean, uiRight:boolean,
 *   uiConfirm:boolean, uiBack:boolean, digit:number, device:'kbm'|'pad'|'touch'}} InputState
 * camYawDelta > 0 orbits the camera to the right (ψ increases, the view turns left); a rightward drag / right stick
 * produces a negative value (the view turns right). camPitchDelta > 0 raises the camera (looks further down).
 */
function createState(device) {
  return {
    moveX: 0, moveY: 0, walk: false,
    jumpPressed: false, jumpHeld: false, actPressed: false, actHeld: false,
    camYawDelta: 0, camPitchDelta: 0, zoomStep: 0,
    recenterPressed: false, pausePressed: false, objectivesPressed: false,
    uiUp: false, uiDown: false, uiLeft: false, uiRight: false, uiConfirm: false, uiBack: false,
    digit: 0, device,
  };
}

export class InputManager {
  /** settings: {leftHanded, vibration, invertY} */
  constructor({ element, touchLayer, bus, settings } = {}) {
    this.element = element || null;
    this.touchLayer = touchLayer || null;
    this.bus = bus || null;
    this.settings = { leftHanded: false, vibration: true, invertY: false, ...(settings || {}) };
    this._device = isCoarse() ? 'touch' : 'kbm';
    this._enabled = true;
    this._touchVisible = true;
    this._last = nowMs();
    this.state = createState(this._device);
    this.latch = {
      jumpPressed: false, actPressed: false, pausePressed: false,
      uiUp: false, uiDown: false, uiLeft: false, uiRight: false, uiConfirm: false, uiBack: false,
      recenterPressed: false, objectivesPressed: false, zoomStep: 0, digit: 0,
    };
    this._camYaw = 0;
    this._camPitch = 0;

    this.keyboard = new KeyboardSource(this);
    this.gamepad = new GamepadSource(this);
    this.touch = this.touchLayer && this.element ? new TouchSource(this) : null;
    this._applyTouchVisibility();
    if (this.bus) this.bus.emit(EV.INPUT_DEVICE, { device: this._device });
  }

  get device() { return this._device; }

  get enabled() { return this._enabled; }

  /** True while the touch controls may be shown (P5 visibility flag). */
  get touchActive() { return this._touchVisible; }

  // ---------------------------------------------------------------------------------------------
  // Called by the sources
  // ---------------------------------------------------------------------------------------------

  press(name) {
    if (name in this.latch) this.latch[name] = true;
  }

  pressDigit(n) {
    this.latch.digit = n | 0;
  }

  zoom(step) {
    this.latch.zoomStep = step > 0 ? 1 : -1;
  }

  /** Degrees; invertY flips the pitch for every device. */
  addCamera(yawDeg, pitchDeg) {
    this._camYaw += yawDeg;
    this._camPitch += this.settings.invertY ? -pitchDeg : pitchDeg;
  }

  activity(device) {
    if (device === this._device) return;
    this._device = device;
    this.state.device = device;
    this._applyTouchVisibility();
    if (this.bus) this.bus.emit(EV.INPUT_DEVICE, { device });
  }

  // ---------------------------------------------------------------------------------------------
  // Public API (§9)
  // ---------------------------------------------------------------------------------------------

  /** Once per frame (beginFrame). Returns the same mutable InputState every frame. */
  poll() {
    const now = nowMs();
    const dt = Math.min(0.1, Math.max(0, (now - this._last) / 1000));
    this._last = now;
    this.gamepad.poll(dt);
    if (this.touch) this.touch.flush();

    const st = this.state, L = this.latch, kb = this.keyboard, gp = this.gamepad, tc = this.touch;
    let mx = kb.moveX, my = kb.moveY;
    let best = mx * mx + my * my;
    let m2 = gp.moveX * gp.moveX + gp.moveY * gp.moveY;
    if (m2 > best) { mx = gp.moveX; my = gp.moveY; best = m2; }
    if (tc) {
      m2 = tc.moveX * tc.moveX + tc.moveY * tc.moveY;
      if (m2 > best) { mx = tc.moveX; my = tc.moveY; best = m2; }
    }
    if (best > 1) { const k = 1 / Math.sqrt(best); mx *= k; my *= k; }

    const en = this._enabled;
    st.moveX = en ? mx : 0;
    st.moveY = en ? my : 0;
    st.walk = en && kb.walk;
    st.jumpHeld = en && (kb.jumpHeld || gp.jumpHeld || (!!tc && tc.jumpHeld));
    st.actHeld = en && (kb.actHeld || gp.actHeld || (!!tc && tc.actHeld));
    st.jumpPressed = en && L.jumpPressed;
    st.actPressed = en && L.actPressed;
    st.pausePressed = en && L.pausePressed;
    for (let i = 0; i < FRAME_EDGES.length; i++) {
      const k = FRAME_EDGES[i];
      st[k] = en && L[k];
      L[k] = false;
    }
    st.zoomStep = en ? L.zoomStep : 0;
    L.zoomStep = 0;
    st.camYawDelta = en ? this._camYaw : 0;
    st.camPitchDelta = en ? this._camPitch : 0;
    this._camYaw = 0;
    this._camPitch = 0;
    st.uiUp = L.uiUp; st.uiDown = L.uiDown; st.uiLeft = L.uiLeft; st.uiRight = L.uiRight;
    st.uiConfirm = L.uiConfirm; st.uiBack = L.uiBack;
    st.digit = L.digit;
    st.device = this._device;
    return st;
  }

  /** Clears every *Pressed / ui* / digit edge on the snapshot and in the latch (see FRAME_EDGES for the exceptions). */
  consumeEdges() {
    const L = this.latch, st = this.state;
    for (let i = 0; i < LATCHED_EDGES.length; i++) {
      const k = LATCHED_EDGES[i];
      L[k] = false;
      st[k] = false;
    }
    L.digit = 0;
    st.digit = 0;
  }

  /** Latches actPressed (world-bubble click / tap, owned by P5). */
  injectAct() {
    this.latch.actPressed = true;
  }

  /** Touch AGIR button: hint {icon:IconKey, label:string, enabled?:boolean} | null. */
  setActionHint(hint) {
    if (this.touch) this.touch.setActionHint(hint || null);
  }

  setTouchVisible(visible) {
    this._touchVisible = !!visible;
    this._applyTouchVisibility();
  }

  /** false: gameplay fields read 0/false (held keys keep their state); ui* edges and digit still work. */
  setEnabled(enabled) {
    const e = !!enabled;
    if (e === this._enabled) return;
    this._enabled = e;
    const L = this.latch;
    L.jumpPressed = false; L.actPressed = false; L.pausePressed = false;
    L.recenterPressed = false; L.objectivesPressed = false; L.zoomStep = 0;
    this._camYaw = 0;
    this._camPitch = 0;
  }

  applySettings(settings) {
    this.settings = { ...this.settings, ...(settings || {}) };
    if (this.touch) this.touch.setLeftHanded(!!this.settings.leftHanded);
  }

  /** navigator.vibrate on touch; gamepad 'dual-rumble'; respects settings.vibration. */
  vibrate(ms, strength = 0.5) {
    if (!this.settings.vibration) return;
    const d = Math.max(0, ms | 0);
    if (!d) return;
    if (this._device === 'touch') {
      try {
        const nav = globalThis.navigator;
        if (nav && typeof nav.vibrate === 'function') nav.vibrate(d);
      } catch (_) { /* blocked */ }
    } else if (this._device === 'pad') {
      this.gamepad.vibrate(d, strength);
    }
  }

  dispose() {
    this.keyboard.dispose();
    this.gamepad.dispose();
    if (this.touch) { this.touch.dispose(); this.touch = null; }
  }

  _applyTouchVisibility() {
    const layer = this.touchLayer;
    if (!layer) return;
    const show = this._touchVisible && this._device === 'touch';
    if (layer.hidden === show) layer.hidden = !show;
    if (!show && this.touch) this.touch.reset();
  }
}
