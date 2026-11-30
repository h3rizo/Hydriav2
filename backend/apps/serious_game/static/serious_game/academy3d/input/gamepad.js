// input/gamepad.js — gamepad source (spec §9), 'standard' mapping, polled once per frame from InputManager.poll().
// Left stick: radial deadzone 0.18 then rescaled. Right stick: camera, deadzone 0.20, 140°/s × frame dt.
import { TUNING } from 'a3d/core/tuning.js';

const I = TUNING.input, C = TUNING.camera;
const BUTTONS = 17;
const UI_ON = 0.6, UI_OFF = 0.3;

/** Radial deadzone then rescale to [0, 1]; writes into out {x, y, m}. */
function radial(x, y, dz, out) {
  const m = Math.hypot(x, y);
  if (!(m > dz)) { out.x = 0; out.y = 0; out.m = 0; return out; }
  const r = Math.min(1, (m - dz) / (1 - dz));
  out.x = x / m * r; out.y = y / m * r; out.m = r;
  return out;
}

export class GamepadSource {
  constructor(mgr) {
    this.mgr = mgr;
    this.moveX = 0;
    this.moveY = 0;
    this.jumpHeld = false;
    this.actHeld = false;
    this.connected = false;
    this._index = -1;
    this._pad = null;
    this._prev = new Uint8Array(BUTTONS);
    this._uiDir = { up: false, down: false, left: false, right: false };
    this._l = { x: 0, y: 0, m: 0 };
    this._r = { x: 0, y: 0, m: 0 };
  }

  _pressed(b, i) {
    if (i >= b.length) return false;
    const btn = b[i];
    return !!btn && (btn.pressed || btn.value > 0.5);
  }

  /** dt: real frame time in seconds (camera rate is in degrees per second). */
  poll(dt) {
    const nav = globalThis.navigator;
    if (!nav || typeof nav.getGamepads !== 'function') return;
    let pads;
    try { pads = nav.getGamepads(); } catch (_) { return; }
    let gp = null;
    if (pads && this._index >= 0 && pads[this._index] && pads[this._index].connected) gp = pads[this._index];
    else if (pads) {
      for (let i = 0; i < pads.length; i++) {
        const p = pads[i];
        if (!p || !p.connected) continue;
        if (!gp || (p.mapping === 'standard' && gp.mapping !== 'standard')) gp = p;
      }
    }
    if (!gp) { this._clear(); return; }
    this.connected = true;
    this._index = gp.index;
    this._pad = gp;
    const ax = gp.axes || [];
    const b = gp.buttons || [];
    const mgr = this.mgr;

    const l = radial(ax[0] || 0, ax[1] || 0, I.padDeadzone, this._l);
    this.moveX = l.x;
    this.moveY = -l.y;
    let active = l.m > 0;

    const r = radial(ax[2] || 0, ax[3] || 0, I.padCamDeadzone, this._r);
    if (r.m > 0) {
      active = true;
      // Stick right = look right (ψ decreases); stick down = look down (pitch increases).
      mgr.addCamera(-r.x * C.padDegPerSec * dt, r.y * C.padDegPerSec * dt);
    }

    for (let i = 0; i < BUTTONS; i++) {
      const now = this._pressed(b, i);
      const was = this._prev[i] === 1;
      this._prev[i] = now ? 1 : 0;
      if (now) active = true;
      if (now && !was) this._edge(i);
    }
    this.jumpHeld = this._pressed(b, 0);
    this.actHeld = this._pressed(b, 2) || this._pressed(b, 1);

    // Menus: a left-stick flick also navigates (hysteresis so one flick = one step).
    const raw = l.m > 0 ? 1 : 0;
    if (raw || this._uiDir.up || this._uiDir.down || this._uiDir.left || this._uiDir.right) this._stickUi(ax[0] || 0, ax[1] || 0);

    if (active) mgr.activity('pad');
  }

  _stickUi(x, y) {
    const u = this._uiDir, mgr = this.mgr;
    if (!u.up && y < -UI_ON) { u.up = true; mgr.press('uiUp'); } else if (u.up && y > -UI_OFF) u.up = false;
    if (!u.down && y > UI_ON) { u.down = true; mgr.press('uiDown'); } else if (u.down && y < UI_OFF) u.down = false;
    if (!u.left && x < -UI_ON) { u.left = true; mgr.press('uiLeft'); } else if (u.left && x > -UI_OFF) u.left = false;
    if (!u.right && x > UI_ON) { u.right = true; mgr.press('uiRight'); } else if (u.right && x < UI_OFF) u.right = false;
  }

  _edge(i) {
    const mgr = this.mgr;
    switch (i) {
      case 0: mgr.press('jumpPressed'); mgr.press('uiConfirm'); break;
      case 1: mgr.press('actPressed'); mgr.press('uiBack'); break;
      case 2: mgr.press('actPressed'); break;
      case 4: case 5: mgr.press('recenterPressed'); break;
      case 9: mgr.press('pausePressed'); break;
      case 12: mgr.press('objectivesPressed'); mgr.press('uiUp'); break;
      case 13: mgr.press('uiDown'); break;
      case 14: mgr.press('uiLeft'); break;
      case 15: mgr.press('uiRight'); break;
      default: break;
    }
  }

  _clear() {
    this.connected = false;
    this._pad = null;
    this._index = -1;
    this.moveX = 0; this.moveY = 0;
    this.jumpHeld = false; this.actHeld = false;
    this._prev.fill(0);
  }

  reset() {
    this.moveX = 0; this.moveY = 0;
    this.jumpHeld = false; this.actHeld = false;
  }

  /** 'dual-rumble' through vibrationActuator when available. */
  vibrate(ms, strength = 0.5) {
    const gp = this._pad;
    const act = gp && gp.vibrationActuator;
    if (!act || typeof act.playEffect !== 'function') return;
    const s = Math.min(1, Math.max(0, Number(strength) || 0));
    try {
      const p = act.playEffect('dual-rumble', { startDelay: 0, duration: Math.max(0, ms | 0), strongMagnitude: s, weakMagnitude: Math.min(1, s * 0.7) });
      if (p && typeof p.catch === 'function') p.catch(() => {});
    } catch (_) { /* unsupported */ }
  }

  dispose() {
    this._clear();
  }
}
