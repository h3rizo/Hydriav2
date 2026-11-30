// ui/glyphs.js — device glyph substitution for {move} {jump} {act} {cam} {pause} (spec §13.3). Three-free.
// Each token expands to parts: {k:'kbd', v} rendered as <kbd class="a3d-kbd">, or {k:'txt', v}.

const TOKEN_RE = /\{(move|jump|act|cam|pause)\}/g;

// Physical WASD keys; labels follow the user's layout when navigator.keyboard.getLayoutMap() is available.
let moveKeys = 'ZQSD';

const TABLE = {
  kbm: {
    move: () => [{ k: 'kbd', v: moveKeys }, { k: 'txt', v: ' ou les flèches' }],
    jump: () => [{ k: 'kbd', v: 'Espace' }],
    act: () => [{ k: 'kbd', v: 'E' }],
    cam: () => [{ k: 'txt', v: 'clic droit + glisser' }],
    pause: () => [{ k: 'kbd', v: 'Échap' }],
  },
  pad: {
    move: () => [{ k: 'txt', v: 'le stick gauche' }],
    jump: () => [{ k: 'kbd', v: 'Ⓐ' }],
    act: () => [{ k: 'kbd', v: 'Ⓧ' }],
    cam: () => [{ k: 'txt', v: 'le stick droit' }],
    pause: () => [{ k: 'kbd', v: 'Start' }],
  },
  touch: {
    move: () => [{ k: 'txt', v: 'le pouce à gauche' }],
    jump: () => [{ k: 'kbd', v: 'SAUTER' }],
    act: () => [{ k: 'kbd', v: 'AGIR' }],
    cam: () => [{ k: 'txt', v: 'glissez à droite' }],
    pause: () => [{ k: 'kbd', v: '⏸' }],
  },
};

function table(device) {
  return TABLE[device] || TABLE.kbm;
}

/** Parts for one token on a device. */
export function glyphParts(token, device) {
  const fn = table(device)[token];
  return fn ? fn() : [{ k: 'txt', v: '{' + token + '}' }];
}

/** Plain-text version of a token (kbd shown as-is). */
export function glyphText(token, device) {
  return glyphParts(token, device).map((p) => p.v).join('');
}

/** Builds a DocumentFragment for `text`, replacing tokens with <kbd class="a3d-kbd"> / text. */
export function renderGlyphs(text, device, doc = document) {
  const frag = doc.createDocumentFragment();
  const src = String(text || '');
  let last = 0;
  TOKEN_RE.lastIndex = 0;
  let m;
  while ((m = TOKEN_RE.exec(src)) !== null) {
    if (m.index > last) frag.appendChild(doc.createTextNode(src.slice(last, m.index)));
    for (const part of glyphParts(m[1], device)) {
      if (part.k === 'kbd') {
        const kbd = doc.createElement('kbd');
        kbd.className = 'a3d-kbd';
        kbd.appendChild(doc.createTextNode(part.v));
        frag.appendChild(kbd);
      } else {
        frag.appendChild(doc.createTextNode(part.v));
      }
    }
    last = m.index + m[0].length;
  }
  if (last < src.length) frag.appendChild(doc.createTextNode(src.slice(last)));
  return frag;
}

/** Plain string with tokens substituted. */
export function plainGlyphs(text, device) {
  return String(text || '').replace(TOKEN_RE, (_, t) => glyphText(t, device));
}

/** One-line controls tip for the start screen. */
export function deviceTip(device) {
  if (device === 'touch') return 'Pouce gauche : se déplacer · SAUTER : sauter · AGIR : agir';
  if (device === 'pad') return 'Stick gauche : se déplacer · Ⓐ : sauter · Ⓧ : agir';
  return `Déplacement : ${moveKeys} ou flèches · Sauter : Espace · Agir : E`;
}

/**
 * Controls sheet rows for the pause menu: [{action, parts}] with action keys of S.controlActions.
 */
export function controlsSheet(device) {
  if (device === 'touch') {
    return [
      { action: 'move', parts: [{ k: 'txt', v: 'Pouce sur la moitié gauche de l’écran' }] },
      { action: 'jump', parts: [{ k: 'kbd', v: 'SAUTER' }] },
      { action: 'act', parts: [{ k: 'kbd', v: 'AGIR' }, { k: 'txt', v: ' ou touchez la bulle' }] },
      { action: 'cam', parts: [{ k: 'txt', v: 'Glissez le doigt à droite' }] },
      { action: 'recenter', parts: [{ k: 'txt', v: 'Double tap à droite' }] },
      { action: 'objectives', parts: [{ k: 'txt', v: 'Touchez l’objectif en haut' }] },
      { action: 'pause', parts: [{ k: 'kbd', v: '⏸' }] },
    ];
  }
  if (device === 'pad') {
    return [
      { action: 'move', parts: [{ k: 'txt', v: 'Stick gauche' }] },
      { action: 'jump', parts: [{ k: 'kbd', v: 'Ⓐ' }] },
      { action: 'act', parts: [{ k: 'kbd', v: 'Ⓧ' }, { k: 'txt', v: ' ou ' }, { k: 'kbd', v: 'Ⓑ' }] },
      { action: 'cam', parts: [{ k: 'txt', v: 'Stick droit' }] },
      { action: 'recenter', parts: [{ k: 'kbd', v: 'LB' }, { k: 'txt', v: ' / ' }, { k: 'kbd', v: 'RB' }] },
      { action: 'objectives', parts: [{ k: 'txt', v: 'Croix : haut' }] },
      { action: 'pause', parts: [{ k: 'kbd', v: 'Start' }] },
    ];
  }
  return [
    { action: 'move', parts: [{ k: 'kbd', v: moveKeys }, { k: 'txt', v: ' ou ' }, { k: 'kbd', v: '← ↑ ↓ →' }] },
    { action: 'jump', parts: [{ k: 'kbd', v: 'Espace' }] },
    { action: 'act', parts: [{ k: 'kbd', v: 'E' }, { k: 'txt', v: ' ou ' }, { k: 'kbd', v: 'Entrée' }] },
    { action: 'walk', parts: [{ k: 'kbd', v: 'Maj' }, { k: 'txt', v: ' maintenue' }] },
    { action: 'cam', parts: [{ k: 'txt', v: 'Clic droit + glisser' }] },
    { action: 'zoom', parts: [{ k: 'txt', v: 'Molette' }] },
    { action: 'recenter', parts: [{ k: 'kbd', v: 'C' }, { k: 'txt', v: ' ou clic molette' }] },
    { action: 'objectives', parts: [{ k: 'kbd', v: 'Tab' }] },
    { action: 'pause', parts: [{ k: 'kbd', v: 'Échap' }, { k: 'txt', v: ' ou ' }, { k: 'kbd', v: 'P' }] },
  ];
}

/** Renders a parts array into a fragment. */
export function renderParts(parts, doc = document) {
  const frag = doc.createDocumentFragment();
  for (const part of parts) {
    if (part.k === 'kbd') {
      const kbd = doc.createElement('kbd');
      kbd.className = 'a3d-kbd';
      kbd.appendChild(doc.createTextNode(part.v));
      frag.appendChild(kbd);
    } else {
      frag.appendChild(doc.createTextNode(part.v));
    }
  }
  return frag;
}

/**
 * Best effort: reads the physical WASD labels from the keyboard layout (Chromium only).
 * Resolves true when the labels changed.
 */
export async function detectKeyboardLayout() {
  try {
    const kb = globalThis.navigator && navigator.keyboard;
    if (!kb || typeof kb.getLayoutMap !== 'function') return false;
    const map = await kb.getLayoutMap();
    const keys = ['KeyW', 'KeyA', 'KeyS', 'KeyD'].map((c) => String(map.get(c) || '').toUpperCase());
    if (keys.every((k) => k.length === 1)) {
      const next = keys.join('');
      if (next !== moveKeys) { moveKeys = next; return true; }
    }
  } catch (_) { /* not allowed in this context */ }
  return false;
}

export function moveKeysLabel() {
  return moveKeys;
}
