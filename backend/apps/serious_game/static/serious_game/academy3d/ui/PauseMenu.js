// ui/PauseMenu.js — pause menu with Commandes, Aides and Options (spec §13.5). Three-free.
// Opening pauses with reason 'menu' (GAME_PAUSE); closing releases it (GAME_RESUME). Views are rebuilt only when
// they change (discrete), never per frame.
import { EV } from 'a3d/core/events.js';
import { ASSIST_KEYS, PROFILE_IDS, LANDING_ASSIST_VALUES, resolveAssists } from 'a3d/core/assists.js';
import { h, text, icon, clear, setHidden, focusEl, focusPrimary, navigate, isCoarsePointer } from 'a3d/ui/dom.js';
import { controlsSheet, renderParts } from 'a3d/ui/glyphs.js';
import { S, formatPercent } from 'a3d/ui/strings.js';

const ACTION_ICONS = Object.freeze({
  move: 'arrows-up-down-left-right', jump: 'arrow-up', act: 'hand', walk: 'person-walking', cam: 'camera-rotate',
  zoom: 'magnifying-glass-plus', recenter: 'crosshairs', objectives: 'list-check', pause: 'pause',
});
const PROFILE_ICONS = Object.freeze({ debutant: 'seedling', occasionnel: 'person-walking', joueur: 'gamepad' });

export class PauseMenu {
  /**
   * @param {{root:HTMLElement, bus, strings?, input?, audio?, speech?,
   *   getContext:()=>({settings:object, assistState:object, levelIndex:number, levelTitle:string}),
   *   onResume?:()=>void, onRestart:()=>void, onQuit:()=>void,
   *   onSettings:(settings:object, key:string)=>void, onAssists:(state:object)=>void}} opts
   */
  constructor({ root, bus, strings = S, input = null, audio = null, speech = null, getContext,
    onResume = null, onRestart, onQuit, onSettings, onAssists }) {
    this.root = root;
    this.bus = bus;
    this.S = strings || S;
    this.input = input;
    this.audio = audio;
    this.speech = speech;
    this.getContext = getContext;
    this.onResume = onResume;
    this.onRestart = onRestart;
    this.onQuit = onQuit;
    this.onSettings = onSettings;
    this.onAssists = onAssists;
    this.view = null;
    this.controlsDevice = null;
    this._open = false;
    this._build();
  }

  _build() {
    this.titleT = text(this.S.pauseTitle);
    this.subT = text('');
    this.backBtn = h('button', { class: 'a3d-iconbtn a3d-pause-back', type: 'button', 'aria-label': this.S.back,
      onclick: () => this._back() }, icon('arrow-left'));
    this.closeBtn = h('button', { class: 'a3d-iconbtn a3d-pause-close', type: 'button', 'aria-label': this.S.resume,
      onclick: () => this.close() }, icon('xmark'));
    this.body = h('div', { class: 'a3d-pause-body' });
    this.panel = h('div', { class: 'a3d-panel a3d-pause-panel' },
      h('div', { class: 'a3d-pause-head' },
        this.backBtn,
        h('div', { class: 'a3d-pause-titles' },
          h('h2', { class: 'a3d-title-md', id: 'a3d-pause-title' }, this.titleT.node),
          h('p', { class: 'a3d-pause-sub' }, this.subT.node)),
        this.closeBtn),
      this.body);
    this.el = h('div', { class: 'a3d-modal a3d-pause', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'a3d-pause-title',
      hidden: true, 'data-a3d-ui': '' }, this.panel);
    this.root.appendChild(this.el);
  }

  isOpen() {
    return this._open;
  }

  open(view = 'main') {
    if (!this._open) {
      this._open = true;
      this.bus.emit(EV.GAME_PAUSE, { reason: 'menu' });
      setHidden(this.el, false);
      if (this.audio) this.audio.play('ui');
    }
    this.controlsDevice = null;
    this.setView(view);
  }

  close() {
    if (!this._open) return;
    this._open = false;
    setHidden(this.el, true);
    if (this.speech) this.speech.cancel();
    this.bus.emit(EV.GAME_RESUME, { reason: 'menu' });
    if (this.onResume) this.onResume();
  }

  /** Hides without resuming (level teardown). */
  forceClose() {
    if (!this._open) return;
    this._open = false;
    setHidden(this.el, true);
    this.bus.emit(EV.GAME_RESUME, { reason: 'menu' });
  }

  _back() {
    if (this.audio) this.audio.play('ui');
    if (this.view && this.view !== 'main') this.setView('main');
    else this.close();
  }

  handleNav(nav) {
    if (!this._open || !nav) return;
    if (nav.back || nav.pause) { this._back(); return; }
    navigate(this.body, nav);
  }

  // -------------------------------------------------------------------------------------------
  // Views
  // -------------------------------------------------------------------------------------------

  setView(view, focusKey = null) {
    this.view = view;
    const ctx = this.getContext ? this.getContext() : {};
    clear(this.body);
    setHidden(this.backBtn, view === 'main');
    this.subT.set(view === 'main' ? (ctx.levelTitle || '') : '');
    switch (view) {
      case 'controls': this.titleT.set(this.S.controls); this._viewControls(ctx); break;
      case 'assists': this.titleT.set(this.S.assists); this._viewAssists(ctx); break;
      case 'options': this.titleT.set(this.S.options); this._viewOptions(ctx); break;
      case 'confirmRestart': this.titleT.set(this.S.confirmRestartTitle); this._viewConfirm(this.S.confirmRestartText, () => this.onRestart && this.onRestart()); break;
      case 'confirmQuit': this.titleT.set(this.S.confirmQuitTitle); this._viewConfirm(this.S.confirmQuitText, () => this.onQuit && this.onQuit()); break;
      default: this.titleT.set(this.S.pauseTitle); this._viewMain(); break;
    }
    if (this.body.scrollTo) this.body.scrollTo(0, 0);
    const target = focusKey ? this.body.querySelector(`[data-focus-key="${focusKey}"]`) : null;
    if (target) focusEl(target);
    else if (!isCoarsePointer()) focusPrimary(this.body);
  }

  _menuButton(label, fa, onClick, extra = '') {
    return h('button', { class: 'a3d-btn a3d-btn-menu ' + extra, type: 'button',
      onclick: () => { if (this.audio) this.audio.play('ui'); onClick(); } },
    h('span', { class: 'a3d-btn-menu-icon' }, icon(fa)), h('span', null, label));
  }

  _viewMain() {
    const resume = this._menuButton(this.S.resume, 'play', () => this.close(), 'a3d-btn-primary');
    resume.setAttribute('data-a3d-primary', '');
    this.body.appendChild(h('div', { class: 'a3d-menu-list' },
      resume,
      this._menuButton(this.S.restart, 'rotate-right', () => this.setView('confirmRestart')),
      this._menuButton(this.S.controls, 'gamepad', () => this.setView('controls')),
      this._menuButton(this.S.assists, 'hand-holding-heart', () => this.setView('assists')),
      this._menuButton(this.S.options, 'sliders', () => this.setView('options')),
      this._menuButton(this.S.quitLevel, 'door-open', () => this.setView('confirmQuit'), 'a3d-btn-danger-soft')));
  }

  _viewConfirm(message, onYes) {
    const no = h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-lg', type: 'button', 'data-a3d-primary': '',
      onclick: () => this.setView('main') }, this.S.no);
    const yes = h('button', { class: 'a3d-btn a3d-btn-danger a3d-btn-lg', type: 'button',
      onclick: () => { if (this.audio) this.audio.play('ui'); onYes(); } }, this.S.yes);
    this.body.appendChild(h('div', { class: 'a3d-confirm' },
      h('p', { class: 'a3d-text-lg' }, message),
      h('div', { class: 'a3d-actions' }, no, yes)));
  }

  _viewControls() {
    const current = this.input ? this.input.device : 'kbm';
    const device = this.controlsDevice || current;
    const tabs = h('div', { class: 'a3d-seg a3d-seg-wide', role: 'tablist' });
    for (const d of ['kbm', 'pad', 'touch']) {
      tabs.appendChild(h('button', {
        class: 'a3d-seg-btn' + (d === device ? ' is-on' : ''), type: 'button', role: 'tab',
        'aria-selected': d === device ? 'true' : 'false', 'data-focus-key': 'dev-' + d,
        onclick: () => { this.controlsDevice = d; this.setView('controls', 'dev-' + d); },
      }, icon(d === 'kbm' ? 'keyboard' : (d === 'pad' ? 'gamepad' : 'hand-pointer')), ' ', this.S.deviceNames[d]));
    }
    const rows = h('div', { class: 'a3d-controls' });
    for (const row of controlsSheet(device)) {
      rows.appendChild(h('div', { class: 'a3d-controls-row' },
        h('span', { class: 'a3d-controls-icon', 'aria-hidden': 'true' }, icon(ACTION_ICONS[row.action] || 'circle')),
        h('span', { class: 'a3d-controls-action' }, this.S.controlActions[row.action] || row.action),
        h('span', { class: 'a3d-controls-keys' }, renderParts(row.parts))));
    }
    this.body.appendChild(tabs);
    if (device === 'kbm') {
      this.body.appendChild(h('div', { class: 'a3d-callout' }, icon('circle-info'), ' ', this.S.controlsNew));
    }
    this.body.appendChild(rows);
  }

  // --- Aides -------------------------------------------------------------------------------

  _viewAssists(ctx) {
    const state = ctx.assistState || { profile: 'debutant', overrides: {} };
    const resolved = resolveAssists(state, ctx.levelIndex || 0);
    this.body.appendChild(h('p', { class: 'a3d-text-muted' }, this.S.assistsIntro));

    const profiles = h('div', { class: 'a3d-profile-grid', role: 'radiogroup', 'aria-label': this.S.profileLabel });
    for (const p of PROFILE_IDS) {
      const on = state.profile === p;
      profiles.appendChild(h('button', {
        class: 'a3d-profile' + (on ? ' is-on' : ''), type: 'button', role: 'radio', 'aria-checked': on ? 'true' : 'false',
        'data-focus-key': 'profile-' + p,
        onclick: () => this._setAssists({ profile: p, overrides: {} }, 'profile-' + p),
      },
      h('span', { class: 'a3d-profile-icon', 'aria-hidden': 'true' }, icon(PROFILE_ICONS[p])),
      h('span', { class: 'a3d-profile-name' }, this.S.profiles[p]),
      h('span', { class: 'a3d-profile-sub' }, this.S.profileSubs[p])));
    }
    this.body.appendChild(profiles);
    this.body.appendChild(h('h3', { class: 'a3d-title-sm' }, this.S.assistDetails));

    const list = h('div', { class: 'a3d-settings' });
    for (const key of ASSIST_KEYS) {
      const name = this.S.assistNames[key];
      const desc = this.S.assistDescs[key];
      if (key === 'landingAssist') {
        list.appendChild(this._segRow(name, desc, LANDING_ASSIST_VALUES.map((v) => ({ value: v, label: this.S.landingValues[v] })),
          resolved.landingAssist, (v) => this._setAssists(withOverride(state, key, v), 'a-' + key + '-' + v), 'a-' + key));
      } else {
        list.appendChild(this._switchRow(name, desc, !!resolved[key],
          (v) => this._setAssists(withOverride(state, key, v), 'a-' + key), 'a-' + key));
      }
    }
    this.body.appendChild(list);
    this.body.appendChild(h('p', { class: 'a3d-note' }, icon('circle-info'), ' ', this.S.assistsApplyNote));
  }

  _setAssists(state, focusKey) {
    if (this.onAssists) this.onAssists(state);
    this.setView('assists', focusKey);
  }

  // --- Options -----------------------------------------------------------------------------

  _viewOptions(ctx) {
    const s = ctx.settings || {};
    const list = h('div', { class: 'a3d-settings' });
    const set = (key, value, focusKey) => {
      if (this.onSettings) this.onSettings({ ...s, [key]: value, ...(key === 'reducedMotion' ? { _reducedMotionAuto: false } : {}) }, key);
      this.setView('options', focusKey);
    };
    list.appendChild(this._segRow(this.S.optQuality, null, ['auto', 'low', 'medium', 'high'].map((v) => ({ value: v, label: this.S.qualityValues[v] })),
      s.quality || 'auto', (v) => set('quality', v, 'o-quality-' + v), 'o-quality'));
    list.appendChild(this._switchRow(this.S.optReducedMotion, null, !!s.reducedMotion, (v) => set('reducedMotion', v, 'o-rm'), 'o-rm'));
    list.appendChild(this._segRow(this.S.optCameraDistance, null, ['proche', 'normal', 'loin'].map((v) => ({ value: v, label: this.S.cameraValues[v] })),
      s.cameraDistance || 'normal', (v) => set('cameraDistance', v, 'o-cam-' + v), 'o-cam'));
    list.appendChild(this._switchRow(this.S.optInvertY, null, !!s.invertY, (v) => set('invertY', v, 'o-inv'), 'o-inv'));
    list.appendChild(this._switchRow(this.S.optVibration, null, !!s.vibration, (v) => set('vibration', v, 'o-vib'), 'o-vib'));
    list.appendChild(this._switchRow(this.S.optLeftHanded, null, !!s.leftHanded, (v) => set('leftHanded', v, 'o-lh'), 'o-lh'));
    list.appendChild(this._switchRow(this.S.optShake, null, !!s.shake, (v) => set('shake', v, 'o-shake'), 'o-shake'));
    list.appendChild(this._volumeRow(s, (v) => { if (this.onSettings) this.onSettings({ ...s, volume: v }, 'volume'); s.volume = v; }));
    const ttsOk = !this.speech || this.speech.supported();
    list.appendChild(this._switchRow(this.S.optTts, ttsOk ? null : this.S.optTtsUnavailable, !!s.tts && ttsOk,
      (v) => set('tts', v, 'o-tts'), 'o-tts', !ttsOk));
    list.appendChild(this._switchRow(this.S.optBigText, null, !!s.bigText, (v) => set('bigText', v, 'o-big'), 'o-big'));
    this.body.appendChild(list);
  }

  _volumeRow(s, onChange) {
    const pctT = text(formatPercent((s.volume ?? 0.8) * 100));
    const input = h('input', {
      class: 'a3d-range', type: 'range', min: '0', max: '100', step: '10', value: String(Math.round((s.volume ?? 0.8) * 100)),
      'aria-label': this.S.optVolume, 'data-focus-key': 'o-vol',
    });
    input.addEventListener('input', () => {
      const v = Math.max(0, Math.min(100, Number(input.value) || 0)) / 100;
      pctT.set(formatPercent(v * 100));
      onChange(v);
    });
    input.addEventListener('change', () => { if (this.audio) this.audio.play('ui'); });
    return h('div', { class: 'a3d-setting' },
      h('div', { class: 'a3d-setting-text' }, h('span', { class: 'a3d-setting-name' }, icon('volume-high'), ' ', this.S.optVolume)),
      h('div', { class: 'a3d-setting-control a3d-volume' }, input, h('span', { class: 'a3d-volume-value' }, pctT.node)));
  }

  _switchRow(name, desc, on, onChange, focusKey, disabled = false) {
    const sw = h('button', {
      class: 'a3d-switch' + (on ? ' is-on' : ''), type: 'button', role: 'switch', 'aria-checked': on ? 'true' : 'false',
      'aria-label': name, 'data-focus-key': focusKey, disabled,
      onclick: () => { if (this.audio) this.audio.play('ui'); onChange(!on); },
    }, h('span', { class: 'a3d-switch-knob' }), h('span', { class: 'a3d-switch-text' }, on ? this.S.on : this.S.off));
    return h('div', { class: 'a3d-setting' + (disabled ? ' is-disabled' : '') },
      h('div', { class: 'a3d-setting-text' },
        h('span', { class: 'a3d-setting-name' }, name),
        desc ? h('span', { class: 'a3d-setting-desc' }, desc) : null),
      h('div', { class: 'a3d-setting-control' }, sw));
  }

  _segRow(name, desc, options, value, onChange, focusKey) {
    const seg = h('div', { class: 'a3d-seg', role: 'radiogroup', 'aria-label': name });
    for (const o of options) {
      const on = o.value === value;
      seg.appendChild(h('button', {
        class: 'a3d-seg-btn' + (on ? ' is-on' : ''), type: 'button', role: 'radio', 'aria-checked': on ? 'true' : 'false',
        'data-focus-key': focusKey + '-' + o.value,
        onclick: () => { if (this.audio) this.audio.play('ui'); if (!on) onChange(o.value); },
      }, o.label));
    }
    return h('div', { class: 'a3d-setting a3d-setting-seg' },
      h('div', { class: 'a3d-setting-text' },
        h('span', { class: 'a3d-setting-name' }, name),
        desc ? h('span', { class: 'a3d-setting-desc' }, desc) : null),
      h('div', { class: 'a3d-setting-control' }, seg));
  }

  dispose() {
    this.forceClose();
    if (this.el.parentNode) this.el.parentNode.removeChild(this.el);
  }
}

function withOverride(state, key, value) {
  return { profile: state.profile, overrides: { ...(state.overrides || {}), [key]: value } };
}
