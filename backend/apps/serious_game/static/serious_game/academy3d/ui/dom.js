// ui/dom.js — tiny DOM helpers for the game UI (spec §2.4). Three-free.
// Rules: only a3d-* classes, text through pre-created Text nodes (nodeValue), visibility through `hidden`,
// movement through style.transform, class changes only on discrete state changes.

/**
 * h('button', {class:'a3d-btn', type:'button', onclick: fn, aria: {label:'Pause'}, data: {k:'v'}}, 'Texte', child)
 * Children: strings / numbers become Text nodes; null, undefined and false are skipped; arrays are flattened.
 */
export function h(tag, attrs = null, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const key of Object.keys(attrs)) {
      const v = attrs[key];
      if (v === undefined || v === null || v === false) continue;
      if (key === 'class') el.className = v;
      else if (key === 'text') el.appendChild(document.createTextNode(String(v)));
      else if (key === 'hidden') el.hidden = !!v;
      else if (key === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (key === 'aria' && typeof v === 'object') {
        for (const a of Object.keys(v)) if (v[a] !== undefined && v[a] !== null) el.setAttribute('aria-' + a, String(v[a]));
      } else if (key === 'data' && typeof v === 'object') {
        for (const d of Object.keys(v)) if (v[d] !== undefined && v[d] !== null) el.dataset[d] = String(v[d]);
      } else if (key.startsWith('on') && typeof v === 'function') {
        el.addEventListener(key.slice(2), v);
      } else if (key === 'disabled' || key === 'checked' || key === 'selected') {
        el[key] = !!v;
      } else if (key === 'value') {
        el.value = v;
      } else {
        el.setAttribute(key, v === true ? '' : String(v));
      }
    }
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children) {
    if (c === null || c === undefined || c === false) continue;
    if (Array.isArray(c)) append(el, c);
    else if (typeof c === 'string' || typeof c === 'number') el.appendChild(document.createTextNode(String(c)));
    else el.appendChild(c);
  }
}

/** A Text node handle: set() only touches the DOM when the value changes. */
export class TextHandle {
  constructor(initial = '') {
    this.value = String(initial);
    this.node = document.createTextNode(this.value);
  }

  set(v) {
    const s = String(v);
    if (s !== this.value) {
      this.value = s;
      this.node.nodeValue = s;
    }
  }
}

export function text(initial = '') {
  return new TextHandle(initial);
}

/** FontAwesome icon (decorative). */
export function icon(name, extra = '') {
  const el = document.createElement('i');
  el.className = 'fas fa-' + name + (extra ? ' ' + extra : '');
  el.setAttribute('aria-hidden', 'true');
  return el;
}

export function setHidden(el, hidden) {
  if (el && el.hidden !== !!hidden) el.hidden = !!hidden;
}

export function toggleClass(el, cls, on) {
  if (!el) return;
  const has = el.classList.contains(cls);
  if (on && !has) el.classList.add(cls);
  else if (!on && has) el.classList.remove(cls);
}

export function clear(el) {
  if (!el) return;
  while (el.firstChild) el.removeChild(el.firstChild);
}

export function remove(el) {
  if (el && el.parentNode) el.parentNode.removeChild(el);
}

/** Sets style.transform only when it changes. */
export function setTransform(el, value) {
  if (el && el._a3dTf !== value) {
    el._a3dTf = value;
    el.style.transform = value;
  }
}

/** Sets style.opacity only when the (quantised) value changes. */
export function setOpacity(el, value) {
  const q = Math.round(Math.max(0, Math.min(1, value)) * 20) / 20;
  if (el && el._a3dOp !== q) {
    el._a3dOp = q;
    el.style.opacity = String(q);
  }
}

export function prefersReducedMotion() {
  try {
    return !!(globalThis.matchMedia && globalThis.matchMedia('(prefers-reduced-motion: reduce)').matches);
  } catch (_) {
    return false;
  }
}

/** Whether the app currently runs with reduced motion (setting or OS preference). */
export function isReducedMotion(el) {
  const app = el && el.closest ? el.closest('.a3d-app') : null;
  if (app) return app.classList.contains('is-reduced-motion');
  return prefersReducedMotion();
}

/** One-shot Web Animation (no class churn); skipped with reduced motion. */
export function pulse(el, keyframes, opts = {}) {
  if (!el || typeof el.animate !== 'function' || isReducedMotion(el)) return null;
  try {
    return el.animate(keyframes, { duration: 380, easing: 'cubic-bezier(.2,.9,.3,1.3)', ...opts });
  } catch (_) {
    return null;
  }
}

export function bump(el) {
  return pulse(el, [{ transform: 'scale(1)' }, { transform: 'scale(1.18)' }, { transform: 'scale(1)' }]);
}

const FOCUSABLE = 'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Visible, enabled focusable elements inside `root`, in DOM order. */
export function focusables(root) {
  if (!root) return [];
  const out = [];
  for (const el of root.querySelectorAll(FOCUSABLE)) {
    if (el.closest('[hidden]')) continue;
    if (el.getAttribute('aria-disabled') === 'true') continue;
    out.push(el);
  }
  return out;
}

export function focusEl(el) {
  if (!el || typeof el.focus !== 'function') return;
  try { el.focus({ preventScroll: true }); } catch (_) { el.focus(); }
}

/** Focuses the element marked data-a3d-primary, else the first focusable. */
export function focusPrimary(root) {
  if (!root) return;
  const primary = root.querySelector('[data-a3d-primary]:not([disabled])');
  if (primary && !primary.closest('[hidden]')) { focusEl(primary); return; }
  const list = focusables(root);
  if (list.length) focusEl(list[0]);
}

/**
 * Generic menu navigation from a nav snapshot {up, down, left, right, confirm}.
 * Arrows move the focus through the focusables of `root`; confirm clicks the focused element (or the primary).
 * Returns true when something was handled.
 */
export function navigate(root, nav) {
  if (!root || !nav) return false;
  const list = focusables(root);
  if (!list.length) return false;
  const active = document.activeElement;
  const idx = list.indexOf(active);
  if (nav.up || nav.left || nav.down || nav.right) {
    // Range inputs keep left/right for their value.
    if (active && active.type === 'range' && idx >= 0 && (nav.left || nav.right)) {
      const step = Number(active.step) || 1;
      const v = Number(active.value) + (nav.right ? step : -step);
      active.value = String(Math.max(Number(active.min) || 0, Math.min(Number(active.max) || 100, v)));
      active.dispatchEvent(new Event('input', { bubbles: true }));
      active.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    }
    const back = nav.up || nav.left;
    let next;
    if (idx < 0) next = back ? list[list.length - 1] : list[0];
    else next = list[(idx + (back ? -1 : 1) + list.length) % list.length];
    focusEl(next);
    return true;
  }
  if (nav.confirm) {
    const target = idx >= 0 ? active : root.querySelector('[data-a3d-primary]:not([disabled])');
    if (target && !target.closest('[hidden]')) {
      if (target.type === 'checkbox') target.click();
      else target.click();
      return true;
    }
  }
  return false;
}

/** Fullscreen helpers (vendor-prefixed for older WebKit). */
export function fullscreenElement() {
  return document.fullscreenElement || document.webkitFullscreenElement || null;
}

export function canFullscreen(el) {
  return !!(el && (el.requestFullscreen || el.webkitRequestFullscreen));
}

export async function requestFullscreen(el) {
  try {
    if (el.requestFullscreen) await el.requestFullscreen({ navigationUI: 'hide' });
    else if (el.webkitRequestFullscreen) el.webkitRequestFullscreen();
    else return false;
    return true;
  } catch (_) {
    return false;
  }
}

export async function exitFullscreen() {
  try {
    if (document.exitFullscreen) await document.exitFullscreen();
    else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
  } catch (_) { /* ignore */ }
}

export function isCoarsePointer() {
  try { return !!(globalThis.matchMedia && globalThis.matchMedia('(pointer: coarse)').matches); } catch (_) { return false; }
}

export function nowMs() {
  return (globalThis.performance && performance.now) ? performance.now() : Date.now();
}
