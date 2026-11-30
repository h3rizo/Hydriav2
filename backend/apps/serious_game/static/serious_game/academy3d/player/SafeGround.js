// player/SafeGround.js — ring buffer of safe ground positions used to respawn after a fall (spec §7.2 step 13, §7.4).
// Entries are preallocated objects that are overwritten in place (no allocation while playing).
import { TUNING } from 'a3d/core/tuning.js';

/** An entry is usable while its collider is still registered, solid and walkable. */
function isValid(e) {
  const c = e.collider;
  return !!c && c._alive !== false && c.solid !== false && c.walkable !== false;
}

export class SafeGround {
  constructor(size = TUNING.safety.ringSize) {
    this.size = Math.max(1, size | 0);
    this._buf = [];
    for (let i = 0; i < this.size; i++) this._buf.push({ x: 0, y: 0, z: 0, yaw: 0, collider: null, edge: 0 });
    this._head = 0;    // next write slot
    this._len = 0;
  }

  get length() { return this._len; }

  clear() {
    this._head = 0;
    this._len = 0;
    for (let i = 0; i < this.size; i++) this._buf[i].collider = null;
  }

  /** Records a safe sample (feet position, facing yaw in radians, supporting collider, edge distance). */
  push(x, y, z, yaw, collider, edge = 0) {
    const e = this._buf[this._head];
    e.x = x; e.y = y; e.z = z; e.yaw = yaw; e.collider = collider || null; e.edge = edge;
    this._head = (this._head + 1) % this.size;
    if (this._len < this.size) this._len++;
  }

  /** Entry by age: 0 = oldest … length - 1 = newest. */
  at(i) {
    if (i < 0 || i >= this._len) return null;
    const start = (this._head - this._len + this.size) % this.size;
    return this._buf[(start + i) % this.size];
  }

  newestValid() {
    for (let i = this._len - 1; i >= 0; i--) {
      const e = this.at(i);
      if (isValid(e)) return e;
    }
    return null;
  }

  /**
   * Respawn choice (§7.4): start at index len − 1 − lookback and prefer entries whose edge distance is at least
   * `margin` (searching older entries first, then newer ones); otherwise the newest valid entry; otherwise null
   * (the caller then uses the checkpoint).
   */
  pickRespawn(lookback = TUNING.safety.lookbackSamples, margin = TUNING.safety.respawnEdgeMargin) {
    if (this._len === 0) return null;
    const start = Math.max(0, this._len - 1 - lookback);
    for (let i = start; i >= 0; i--) {
      const e = this.at(i);
      if (isValid(e) && e.edge >= margin) return e;
    }
    for (let i = start + 1; i < this._len; i++) {
      const e = this.at(i);
      if (isValid(e) && e.edge >= margin) return e;
    }
    return this.newestValid();
  }
}

export { isValid as isSafeEntryValid };
