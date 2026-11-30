// audio/Audio.js — WebAudio synthesized SFX and ambience, no audio files (spec §13.6). Three-free.
// Driven by bus events. The AudioContext is created in unlock(), which must run inside a user gesture (« Jouer »).
import { EV } from 'a3d/core/events.js';

const MAX_SFX_VOICES = 16;
const MAX_BIRD_VOICES = 6;
const SEMI = Math.pow(2, 1 / 12);

function nowS() {
  return ((globalThis.performance && performance.now) ? performance.now() : Date.now()) / 1000;
}

export class Audio {
  constructor({ bus, settings } = {}) {
    this.bus = bus || null;
    this.volume = settings && Number.isFinite(settings.volume) ? settings.volume : 0.8;
    this.ctx = null;
    this.master = null;
    this.sfxBus = null;
    this.ambBus = null;
    this._noise = null;
    this._voices = 0;
    this._birdVoices = 0;
    this._ambWanted = false;
    this._amb = null;
    this._birdTimer = 0;
    this._duck = false;
    this._suspended = false;
    this._combo = 0;
    this._lastGoutte = -10;
    this._action = null;
    this._offs = [];
    if (this.bus) this._bind();
  }

  // -------------------------------------------------------------------------------------------
  // Lifecycle
  // -------------------------------------------------------------------------------------------

  /** Creates / resumes the AudioContext. Call it in the « Jouer » click handler. */
  unlock() {
    try {
      if (!this.ctx) {
        const Ctx = globalThis.AudioContext || globalThis.webkitAudioContext;
        if (!Ctx) return;
        const ctx = new Ctx({ latencyHint: 'interactive' });
        this.ctx = ctx;
        this.master = ctx.createGain();
        this.master.gain.value = this._masterGain();
        const comp = ctx.createDynamicsCompressor();
        comp.threshold.value = -14;
        comp.ratio.value = 4;
        this.master.connect(comp);
        comp.connect(ctx.destination);
        this.sfxBus = ctx.createGain();
        this.sfxBus.gain.value = 0.9;
        this.sfxBus.connect(this.master);
        this.ambBus = ctx.createGain();
        this.ambBus.gain.value = 0.55;
        this.ambBus.connect(this.master);
        this._noise = this._makeNoise(ctx);
        // iOS: a silent buffer started inside the gesture unlocks output.
        const src = ctx.createBufferSource();
        src.buffer = ctx.createBuffer(1, 1, 22050);
        src.connect(ctx.destination);
        src.start(0);
      }
      if (this.ctx.state === 'suspended' && !this._suspended) this.ctx.resume().catch(() => {});
      if (this._ambWanted) this._startAmbience();
    } catch (e) {
      console.warn('[a3d] audio indisponible', e);
      this.ctx = null;
    }
  }

  _masterGain() {
    const v = Math.max(0, Math.min(1, this.volume));
    return v * v * 0.9 + v * 0.1;   // gentle perceptual curve
  }

  setVolume(v) {
    this.volume = Math.max(0, Math.min(1, Number(v) || 0));
    if (this.master) this.master.gain.setTargetAtTime(this._masterGain(), this.ctx.currentTime, 0.05);
  }

  /** Lowers the ambience while a menu or modal is open. */
  setDuck(on) {
    this._duck = !!on;
    if (this.ambBus && this.ctx) this.ambBus.gain.setTargetAtTime(this._duck ? 0.15 : 0.55, this.ctx.currentTime, 0.2);
  }

  suspend() {
    this._suspended = true;
    if (this.ctx && this.ctx.state === 'running') this.ctx.suspend().catch(() => {});
  }

  resume() {
    this._suspended = false;
    if (this.ctx && this.ctx.state === 'suspended') this.ctx.resume().catch(() => {});
  }

  setAmbience(on) {
    this._ambWanted = !!on;
    if (on) this._startAmbience();
    else this._stopAmbience();
  }

  dispose() {
    for (const off of this._offs) off();
    this._offs.length = 0;
    this._stopAmbience();
    if (this.ctx) { try { this.ctx.close(); } catch (_) { /* ignore */ } }
    this.ctx = null;
  }

  // -------------------------------------------------------------------------------------------
  // Bus wiring
  // -------------------------------------------------------------------------------------------

  _bind() {
    const on = (t, fn) => this._offs.push(this.bus.on(t, fn));
    on(EV.PLAYER_JUMP, (p) => this.play(p && p.kind === 'pad' ? 'whoosh' : 'jump'));
    on(EV.PLAYER_LAND, (p) => this.play('land', { heavy: !!(p && p.heavy) }));
    on(EV.PLAYER_FALL, (p) => { if (p && p.reason === 'water') this.play('splash'); });
    on(EV.PLAYER_RESPAWN, () => this.play('whoosh', { soft: true }));
    on(EV.GOUTTE_COLLECTED, () => this.play('goutte'));
    on(EV.ACTION_START, (p) => { this._action = { id: p && p.id, dur: (p && p.durationMs) || 1500, next: 500 }; });
    on(EV.ACTION_PROGRESS, (p) => {
      const a = this._action;
      if (!a || !p || p.id !== a.id) return;
      const ms = (p.t || 0) * a.dur;
      if (ms >= a.next) { a.next += 500; this.play('tick'); }
    });
    on(EV.ACTION_CANCEL, () => { this._action = null; });
    on(EV.ACTION_DONE, () => { this._action = null; });
    on(EV.OUVRAGE_REPAIRED, () => this.play('repair_done'));
    on(EV.OUVRAGE_BROKEN, () => this.play('alert'));
    on(EV.USAGER_PAID, () => this.play('coins'));
    on(EV.USAGER_RESTORED, () => this.play('restore'));
    on(EV.VALVE_OPENED, () => this.play('valve'));
    on(EV.CHECKPOINT_REACHED, () => this.play('checkpoint'));
    on(EV.ITEM_RECEIVED, (p) => { if (p && p.kind !== 'recu') this.play('pickup'); });
    on(EV.LEVEL_COMPLETE, () => this.play('fanfare'));
    on(EV.SETTINGS_CHANGED, (p) => { if (p && p.settings) this.setVolume(p.settings.volume); });
  }

  // -------------------------------------------------------------------------------------------
  // Synthesis helpers
  // -------------------------------------------------------------------------------------------

  _ready() {
    return !!(this.ctx && this.ctx.state === 'running' && !this._suspended && this.volume > 0.001);
  }

  _makeNoise(ctx) {
    const len = Math.floor(ctx.sampleRate * 1.5);
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const d = buf.getChannelData(0);
    let seed = 1234567;
    for (let i = 0; i < len; i++) {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      d[i] = (seed / 4294967296) * 2 - 1;
    }
    return buf;
  }

  _voice(dest, kind) {
    if (kind === 'bird') {
      if (this._birdVoices >= MAX_BIRD_VOICES) return false;
      this._birdVoices++;
    } else {
      if (this._voices >= MAX_SFX_VOICES) return false;
      this._voices++;
    }
    return true;
  }

  _release(kind) {
    if (kind === 'bird') this._birdVoices = Math.max(0, this._birdVoices - 1);
    else this._voices = Math.max(0, this._voices - 1);
  }

  /** Oscillator with an attack/decay envelope. f1 = optional end frequency (exponential glide). */
  _tone({ f0, f1 = null, type = 'sine', dur = 0.2, gain = 0.2, attack = 0.005, when = 0, dest = null, kind = 'sfx' }) {
    const ctx = this.ctx;
    if (!this._voice(dest, kind)) return;
    const t = ctx.currentTime + when;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(f0, t);
    if (f1) osc.frequency.exponentialRampToValueAtTime(Math.max(20, f1), t + dur);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(Math.max(0.0002, gain), t + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    osc.connect(g);
    g.connect(dest || this.sfxBus);
    osc.onended = () => { this._release(kind); try { g.disconnect(); } catch (_) { /* ignore */ } };
    osc.start(t);
    osc.stop(t + dur + 0.02);
  }

  /** Filtered noise burst. */
  _noiseBurst({ dur = 0.3, gain = 0.2, type = 'lowpass', f0 = 800, f1 = null, q = 1, attack = 0.01, when = 0 }) {
    const ctx = this.ctx;
    if (!this._noise || !this._voice(null, 'sfx')) return;
    const t = ctx.currentTime + when;
    const src = ctx.createBufferSource();
    src.buffer = this._noise;
    const filter = ctx.createBiquadFilter();
    filter.type = type;
    filter.Q.value = q;
    filter.frequency.setValueAtTime(f0, t);
    if (f1) filter.frequency.exponentialRampToValueAtTime(Math.max(30, f1), t + dur);
    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(Math.max(0.0002, gain), t + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
    src.connect(filter);
    filter.connect(g);
    g.connect(this.sfxBus);
    src.onended = () => { this._release('sfx'); try { g.disconnect(); } catch (_) { /* ignore */ } };
    src.start(t, Math.random() * 0.8);
    src.stop(t + dur + 0.02);
  }

  // -------------------------------------------------------------------------------------------
  // Sound bank
  // -------------------------------------------------------------------------------------------

  /** name: jump, land, goutte, tick, repair_done, coins, restore, valve, splash, whoosh, checkpoint,
   *  quiz_ok, quiz_ko, ui, star, alert, pickup, fanfare, xp. */
  play(name, opts = {}) {
    if (!this._ready()) return;
    try {
      switch (name) {
        case 'jump':
          this._tone({ f0: 300, f1: 760, type: 'triangle', dur: 0.14, gain: 0.16 });
          break;
        case 'land': {
          const heavy = !!opts.heavy;
          this._tone({ f0: heavy ? 150 : 130, f1: 50, type: 'sine', dur: heavy ? 0.22 : 0.12, gain: heavy ? 0.4 : 0.18 });
          this._noiseBurst({ dur: heavy ? 0.14 : 0.06, gain: heavy ? 0.18 : 0.06, f0: 500, type: 'lowpass' });
          break;
        }
        case 'goutte': {
          const t = nowS();
          this._combo = t - this._lastGoutte < 1.5 ? Math.min(this._combo + 1, 12) : 0;
          this._lastGoutte = t;
          const f = 880 * Math.pow(SEMI, this._combo * 1);
          this._tone({ f0: f, type: 'sine', dur: 0.28, gain: 0.16 });
          this._tone({ f0: f * 2.76, type: 'sine', dur: 0.12, gain: 0.04 });
          break;
        }
        case 'tick':
          this._tone({ f0: 1250, type: 'square', dur: 0.035, gain: 0.04 });
          break;
        case 'repair_done': {
          const notes = [523.25, 659.25, 783.99, 1046.5];
          notes.forEach((f, i) => this._tone({ f0: f, type: 'triangle', dur: 0.22, gain: 0.16, when: i * 0.09 }));
          break;
        }
        case 'coins':
          this._tone({ f0: 1318.5, type: 'sine', dur: 0.18, gain: 0.13 });
          this._tone({ f0: 1975.5, type: 'sine', dur: 0.14, gain: 0.07 });
          this._tone({ f0: 1568, type: 'sine', dur: 0.22, gain: 0.13, when: 0.09 });
          this._tone({ f0: 2349, type: 'sine', dur: 0.18, gain: 0.07, when: 0.09 });
          break;
        case 'restore':
          this._noiseBurst({ dur: 0.9, gain: 0.16, type: 'bandpass', f0: 500, f1: 2200, q: 1.2, attack: 0.45 });
          this._tone({ f0: 392, f1: 784, type: 'sine', dur: 0.8, gain: 0.05, attack: 0.4 });
          break;
        case 'valve':
          this._tone({ f0: 210, type: 'square', dur: 0.09, gain: 0.07 });
          this._tone({ f0: 317, type: 'square', dur: 0.08, gain: 0.05, when: 0.005 });
          this._noiseBurst({ dur: 0.12, gain: 0.12, type: 'bandpass', f0: 2600, q: 6 });
          this._tone({ f0: 180, type: 'square', dur: 0.1, gain: 0.06, when: 0.16 });
          this._noiseBurst({ dur: 0.1, gain: 0.08, type: 'bandpass', f0: 2200, q: 6, when: 0.16 });
          break;
        case 'splash':
          this._noiseBurst({ dur: 0.55, gain: 0.3, type: 'lowpass', f0: 2400, f1: 260, attack: 0.01 });
          this._tone({ f0: 240, f1: 90, type: 'sine', dur: 0.25, gain: 0.12 });
          break;
        case 'whoosh':
          this._noiseBurst({ dur: opts.soft ? 0.3 : 0.4, gain: opts.soft ? 0.07 : 0.14, type: 'bandpass', f0: 280, f1: 1600, q: 0.9, attack: 0.12 });
          break;
        case 'checkpoint':
          this._tone({ f0: 783.99, type: 'sine', dur: 0.32, gain: 0.13 });
          this._tone({ f0: 1174.66, type: 'sine', dur: 0.45, gain: 0.12, when: 0.12 });
          break;
        case 'quiz_ok':
          this._tone({ f0: 659.25, type: 'triangle', dur: 0.18, gain: 0.15 });
          this._tone({ f0: 987.77, type: 'triangle', dur: 0.32, gain: 0.15, when: 0.12 });
          break;
        case 'quiz_ko':
          this._tone({ f0: 233, f1: 185, type: 'sine', dur: 0.38, gain: 0.12, attack: 0.03 });
          break;
        case 'ui':
          this._tone({ f0: 920, type: 'sine', dur: 0.045, gain: 0.07 });
          break;
        case 'star': {
          const base = 1400 + (opts.index || 0) * 180;
          for (let i = 0; i < 4; i++) this._tone({ f0: base * Math.pow(SEMI, i * 4), type: 'sine', dur: 0.16, gain: 0.08, when: i * 0.045 });
          break;
        }
        case 'alert':
          this._tone({ f0: 660, type: 'triangle', dur: 0.14, gain: 0.12 });
          this._tone({ f0: 494, type: 'triangle', dur: 0.2, gain: 0.12, when: 0.16 });
          break;
        case 'pickup':
          this._tone({ f0: 587.33, type: 'triangle', dur: 0.12, gain: 0.12 });
          this._tone({ f0: 880, type: 'triangle', dur: 0.18, gain: 0.12, when: 0.08 });
          break;
        case 'xp':
          this._tone({ f0: 700, f1: 1400, type: 'triangle', dur: 0.25, gain: 0.08 });
          break;
        case 'fanfare': {
          const seq = [[523.25, 0], [659.25, 0.12], [783.99, 0.24], [1046.5, 0.36], [783.99, 0.52], [1046.5, 0.64]];
          for (const [f, w] of seq) this._tone({ f0: f, type: 'triangle', dur: w >= 0.6 ? 0.6 : 0.2, gain: 0.15, when: w });
          this._tone({ f0: 261.63, type: 'sine', dur: 1.1, gain: 0.08, when: 0.36, attack: 0.05 });
          break;
        }
        default:
          break;
      }
    } catch (e) {
      console.warn('[a3d] son', name, e);
    }
  }

  // -------------------------------------------------------------------------------------------
  // Ambience: low wind + synthesized birds (≤ 6 voices)
  // -------------------------------------------------------------------------------------------

  _startAmbience() {
    const ctx = this.ctx;
    if (!ctx || this._amb || !this._noise) return;
    const src = ctx.createBufferSource();
    src.buffer = this._noise;
    src.loop = true;
    const lp = ctx.createBiquadFilter();
    lp.type = 'lowpass';
    lp.frequency.value = 420;
    lp.Q.value = 0.4;
    const g = ctx.createGain();
    g.gain.value = 0.05;
    const lfo = ctx.createOscillator();
    lfo.frequency.value = 0.09;
    const lfoGain = ctx.createGain();
    lfoGain.gain.value = 0.025;
    lfo.connect(lfoGain);
    lfoGain.connect(g.gain);
    const lfo2 = ctx.createOscillator();
    lfo2.frequency.value = 0.05;
    const lfo2Gain = ctx.createGain();
    lfo2Gain.gain.value = 160;
    lfo2.connect(lfo2Gain);
    lfo2Gain.connect(lp.frequency);
    src.connect(lp);
    lp.connect(g);
    g.connect(this.ambBus);
    src.start();
    lfo.start();
    lfo2.start();
    this._amb = { src, lfo, lfo2, g };
    this._scheduleBird();
  }

  _stopAmbience() {
    if (this._birdTimer) { clearTimeout(this._birdTimer); this._birdTimer = 0; }
    const a = this._amb;
    this._amb = null;
    if (!a) return;
    try {
      a.src.stop(); a.lfo.stop(); a.lfo2.stop();
      a.g.disconnect();
    } catch (_) { /* ignore */ }
  }

  _scheduleBird() {
    if (this._birdTimer) clearTimeout(this._birdTimer);
    this._birdTimer = setTimeout(() => {
      this._birdTimer = 0;
      if (!this._amb) return;
      if (this._ready() && !this._duck) this._bird();
      this._scheduleBird();
    }, 2200 + Math.random() * 5200);
  }

  _bird() {
    const n = 2 + Math.floor(Math.random() * 3);
    const base = 2300 + Math.random() * 1500;
    for (let i = 0; i < n; i++) {
      const f = base * (0.9 + Math.random() * 0.25);
      this._tone({ f0: f, f1: f * (Math.random() < 0.5 ? 1.35 : 0.75), type: 'sine', dur: 0.07 + Math.random() * 0.05,
        gain: 0.022, attack: 0.01, when: i * (0.1 + Math.random() * 0.06), dest: this.ambBus, kind: 'bird' });
    }
  }
}
