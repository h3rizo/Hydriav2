// audio/Speech.js — optional French text-to-speech (spec §13.6). Three-free, feature-detected.
// Only a fr* voice is used; when none exists, available() is false and the UI hides its « Écouter » buttons.

let voice = null;
let voicesLoaded = false;
let enabled = true;
let current = null;
const listeners = new Set();

function synth() {
  try {
    return globalThis.speechSynthesis && typeof globalThis.SpeechSynthesisUtterance === 'function'
      ? globalThis.speechSynthesis : null;
  } catch (_) {
    return null;
  }
}

function pickVoice() {
  const s = synth();
  if (!s) return;
  let list = [];
  try { list = s.getVoices() || []; } catch (_) { list = []; }
  if (!list.length) return;
  voicesLoaded = true;
  const fr = list.filter((v) => /^fr(\b|[-_])/i.test(v.lang || ''));
  const prev = voice;
  voice = fr.find((v) => /fr[-_]FR/i.test(v.lang) && v.localService)
    || fr.find((v) => /fr[-_]FR/i.test(v.lang))
    || fr.find((v) => v.localService)
    || fr[0] || null;
  if (prev !== voice) for (const fn of listeners) { try { fn(); } catch (_) { /* ignore */ } }
}

(function init() {
  const s = synth();
  if (!s) return;
  pickVoice();
  try {
    if (typeof s.addEventListener === 'function') s.addEventListener('voiceschanged', pickVoice);
    else s.onvoiceschanged = pickVoice;
  } catch (_) { /* ignore */ }
})();

export const Speech = {
  /** True when a French voice exists and TTS is enabled in the settings. */
  available() {
    if (!voicesLoaded) pickVoice();
    return enabled && !!synth() && !!voice;
  },

  /** Settings toggle (« Lecture vocale »). */
  setEnabled(on) {
    enabled = !!on;
    if (!enabled) Speech.cancel();
  },

  /** Hardware support, independent of the setting. */
  supported() {
    if (!voicesLoaded) pickVoice();
    return !!synth() && !!voice;
  },

  /** Called when the voice list changes (buttons may appear late on some browsers). Returns an unsubscribe. */
  onChange(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  },

  speaking() {
    return !!current;
  },

  speak(text, onEnd) {
    const s = synth();
    if (!s || !voice || !enabled || !text) { if (onEnd) onEnd(); return; }
    Speech.cancel();
    const u = new SpeechSynthesisUtterance(String(text));
    u.voice = voice;
    u.lang = voice.lang || 'fr-FR';
    u.rate = 0.95;
    u.pitch = 1;
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      if (current === u) current = null;
      if (onEnd) { try { onEnd(); } catch (_) { /* ignore */ } }
    };
    u.onend = finish;
    u.onerror = finish;
    current = u;
    try { s.speak(u); } catch (_) { finish(); }
  },

  cancel() {
    const s = synth();
    const u = current;
    current = null;
    if (u && u.onend) {
      const cb = u.onend;
      u.onend = null;
      u.onerror = null;
      try { cb(); } catch (_) { /* ignore */ }
    }
    if (s) { try { s.cancel(); } catch (_) { /* ignore */ } }
  },
};
