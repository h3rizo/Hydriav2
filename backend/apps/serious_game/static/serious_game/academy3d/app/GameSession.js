// app/GameSession.js — wires engine, collision, player, camera, input, level runtime and UI for level runs
// (spec §15.2). Owns the frame order and the pause model. One Engine + one InputManager are reused across levels.
// Lazy-imported by main.js after the WebGL2 check (this module reaches three through the engine).
import { EV } from 'a3d/core/events.js';
import { storage } from 'a3d/core/storage.js';
import { resolveAssists, assistsUsedList, saveSettings, saveAssistState } from 'a3d/core/assists.js';
import { Engine } from 'a3d/engine/Engine.js';
import { detectTier, QUALITY_PRESETS } from 'a3d/engine/quality.js';
import { CollisionWorld } from 'a3d/physics/CollisionWorld.js';
import { createCollisionDebugView } from 'a3d/physics/debugDraw.js';
import { Player } from 'a3d/player/Player.js';
import { CameraRig } from 'a3d/camera/CameraRig.js';
import { InputManager } from 'a3d/input/InputManager.js';
import { LevelBuilder } from 'a3d/gameplay/LevelBuilder.js';
import { LEVELS, getLevel } from 'a3d/levels/index.js';
import { Hud } from 'a3d/ui/Hud.js';
import { Prompts } from 'a3d/ui/Prompts.js';
import { QuizModal } from 'a3d/ui/QuizModal.js';
import { Dialogue } from 'a3d/ui/Dialogue.js';
import { PauseMenu } from 'a3d/ui/PauseMenu.js';
import { WorldLabels } from 'a3d/ui/WorldLabels.js';
import { Toasts } from 'a3d/ui/Toasts.js';
import { S, fmt, formatMoney, signed } from 'a3d/ui/strings.js';
import { nowMs, toggleClass } from 'a3d/ui/dom.js';

const COMPLETE_DELAY_MS = 1500;
const TIER_REQUESTS_FORCE = 3;

/** Questions of a run keyed by slot. */
function bySlot(questions) {
  const out = {};
  for (const q of questions || []) if (q && q.slot) out[q.slot] = q;
  return out;
}

export class GameSession {
  /**
   * app: {bus, bootstrap, settings, assistState, api, audio, speech, screens, els:{app, stage, canvas, labels, hud,
   *       touch, screens, fade}, tierInfo, progress:{best, sessionUnlocked:Set}, nav:{toLevelSelect(), isFullscreen(),
   *       toggleFullscreen(), applyAppClasses(settings)}}
   */
  constructor(app) {
    this.app = app;
    this.bus = app.bus;
    this.bootstrap = app.bootstrap || {};
    this.debug = !!this.bootstrap.debug;
    this.engine = null;
    this.input = null;
    // Per level
    this.level = null;
    this.levelIndex = -1;
    this.world = null;
    this.player = null;
    this.rig = null;
    this.rt = null;
    this.hud = null;
    this.debugView = null;
    this.assists = null;
    this.run = null;
    this.summary = null;
    this.started = false;
    this.completed = false;
    this.wallStart = 0;
    this.wallMs = 0;
    // Pause model
    this.reasons = new Set();
    this.paused = false;
    // Frame state
    this.inp = null;
    this._stepped = false;
    this._wantMenu = false;
    this._navArmed = false;
    this.nav = { up: false, down: false, left: false, right: false, confirm: false, back: false, digit: 0, act: false, pause: false };
    this._hudCtx = { cameraYaw: 0, playerPos: null, targetPos: null };
    this._anchors = null;
    this._busy = false;
    this._completeTimer = 0;
    this._pendingTier = null;
    this._tierRequests = 0;
    this._fadeTimers = [];
    this._loop = {
      beginFrame: (dt) => this._beginFrame(dt),
      fixedUpdate: (dt) => this._fixedUpdate(dt),
      update: (dt, alpha) => this._update(dt, alpha),
    };
    this._offs = [];
    this._bindBus();
    this._onVisibility = () => this._visibilityChanged();
    document.addEventListener('visibilitychange', this._onVisibility);
  }

  // -------------------------------------------------------------------------------------------
  // Bus wiring (session-long)
  // -------------------------------------------------------------------------------------------

  _bindBus() {
    const on = (t, fn) => this._offs.push(this.bus.on(t, fn));
    on(EV.GAME_PAUSE, (p) => this._setReason(p && p.reason, true));
    on(EV.GAME_RESUME, (p) => this._setReason(p && p.reason, false));
    on(EV.LEVEL_COMPLETE, (p) => this._onComplete(p));
    on(EV.PLAYER_FALL, () => this._fade(true));
    on(EV.PLAYER_RESPAWN, () => { this._fade(false); this._applyPendingTier(); });
    on(EV.ENGINE_TIER, (p) => { if (p && p.reason !== 'boot') this._tierFlash(); });
    on(EV.ENGINE_CONTEXT_LOST, () => {
      this.pause('context');
      if (this.toasts) this.toasts.show(S.contextLost, null, 'info');
    });
    on(EV.ENGINE_CONTEXT_RESTORED, () => this.resume('context'));
    on(EV.SETTINGS_CHANGED, (p) => this._settingsApplied(p));
    on(EV.INPUT_DEVICE, (p) => { if (p && p.device && this.app.els.app) toggleClass(this.app.els.app, 'is-touch', p.device === 'touch'); });
    on(EV.SCORE_CHANGED, (p) => {
      if (!p || !this.toasts || !p.delta || p.reason === 'start') return;
      const pos = Number.isFinite(p.x) ? { x: p.x, y: p.y, z: p.z } : null;
      this.toasts.show(signed(p.delta), pos, p.delta > 0 ? 'score' : 'minus');
    });
    on(EV.USAGER_PAID, (p) => {
      if (!p || !this.toasts || !p.amount) return;
      this.toasts.show('+' + formatMoney(p.amount), this._anchorPos(p.id), 'money');
    });
    on(EV.SATISFACTION_CHANGED, (p) => {
      if (!p || !p.delta || !this.toasts || !this.level || !(this.level.hud && this.level.hud.satisfaction)) return;
      const n = Math.abs(Math.round(p.delta));
      if (!n) return;
      this.toasts.show(fmt(S.satisfactionToast, { sign: p.delta > 0 ? '+' : '−', n }), null, p.delta > 0 ? 'satisfaction' : 'warn');
    });
    on(EV.CHECKPOINT_REACHED, () => { if (this.toasts) this.toasts.show(S.checkpoint, null, 'success'); });
  }

  _anchorPos(id) {
    const list = this._anchors || (this.rt ? this.rt.getLabelAnchors() : null);
    if (!list) return null;
    for (const a of list) if (a.id === id) return { x: a.x, y: a.y - 0.4, z: a.z };
    return null;
  }

  // -------------------------------------------------------------------------------------------
  // Engine + session-long UI
  // -------------------------------------------------------------------------------------------

  async _ensureEngine() {
    if (this.engine) return;
    const els = this.app.els;
    const settings = this.app.settings;
    const info = this.app.tierInfo || detectTier();
    const tier = settings.quality && settings.quality !== 'auto' && QUALITY_PRESETS[settings.quality] ? settings.quality : info.tier;
    const engine = new Engine({ canvas: els.canvas, container: els.stage, bus: this.bus, tier, settings, debug: this.debug });
    await engine.init();
    engine.onTierDownRequest = (t) => this._onTierDownRequest(t);
    this.engine = engine;

    this.input = new InputManager({ element: els.stage, touchLayer: els.touch, bus: this.bus, settings });
    this.input.setEnabled(false);
    this.input.setTouchVisible(false);
    toggleClass(els.app, 'is-touch', this.input.device === 'touch');

    const audio = this.app.audio;
    this.prompts = new Prompts({ root: els.hud, modalRoot: els.screens, bus: this.bus, engine, input: this.input, audio });
    this.prompts.setResolver((id, out) => this._resolveAnchor(id, out));
    this.labels = new WorldLabels({ root: els.labels, engine });
    this.toasts = new Toasts({ root: els.labels, engine });
    this.quiz = new QuizModal({ root: els.screens, bus: this.bus, api: this.app.api, input: this.input, speech: this.app.speech, strings: S, audio });
    this.dialogue = new Dialogue({ root: els.screens, bus: this.bus, input: this.input, strings: S, audio });
    this.pauseMenu = new PauseMenu({
      root: els.screens, bus: this.bus, strings: S, input: this.input, audio, speech: this.app.speech,
      getContext: () => ({
        settings: this.app.settings, assistState: this.app.assistState || { profile: 'debutant', overrides: {} },
        levelIndex: Math.max(0, this.levelIndex), levelTitle: this.level ? this.level.title : '',
      }),
      onRestart: () => { this.pauseMenu.forceClose(); this.restartLevel(); },
      onQuit: () => { this.pauseMenu.forceClose(); this.quit(true); },
      onSettings: (s, key) => this.applySettings(s, key),
      onAssists: (state) => this.applyAssistState(state),
    });
    if (this.debug) globalThis.__a3d = { session: this, engine, bus: this.bus };
  }

  _resolveAnchor(id, out) {
    const list = this._anchors;
    if (list) {
      for (const a of list) {
        if (a.id === id) { out.x = a.x; out.y = a.y + 0.3; out.z = a.z; return true; }
      }
    }
    const e = this.rt && this.rt.entities && this.rt.entities.byId ? this.rt.entities.byId.get(id) : null;
    if (e && e.pos) {
      const p = e.pos;
      out.x = Array.isArray(p) ? p[0] : p.x;
      out.y = (Array.isArray(p) ? p[1] : p.y) + 2;
      out.z = Array.isArray(p) ? p[2] : p.z;
      return Number.isFinite(out.x) && Number.isFinite(out.y) && Number.isFinite(out.z);
    }
    return false;
  }

  // -------------------------------------------------------------------------------------------
  // Load / start
  // -------------------------------------------------------------------------------------------

  /** Loads a level behind the loading screen (new server run, engine, world, player, camera, runtime). */
  async load(levelIndex, onProgress = null) {
    const level = getLevel(levelIndex);
    if (!level) throw new Error('niveau inconnu ' + levelIndex);
    const screens = this.app.screens;
    let offline = false;
    const progress = (p, label = null) => {
      screens.showLoading(p, label, { offline });
      if (onProgress) onProgress(p);
    };
    progress(0, S.loadingRun);
    this._teardownLevel();
    if (this.engine) this.engine.stop();

    // 1. Server run (or offline fallback questions).
    const res = await this.app.api.startRun(levelIndex, { onWait: (s) => progress(0.02, fmt(S.loadingWait, { s })) });
    if (res && res.ok && res.run_id) {
      this.run = { runId: res.run_id, mode: 'online', questions: bySlot(res.questions) };
    } else {
      offline = true;
      this.run = { runId: null, mode: 'offline', questions: this._fallbackQuestions(levelIndex) };
      if (res && res.sessionExpired) screens.addNotice(S.sessionExpired, 'warn');
      if (res && !res.offline) console.warn('[a3d] démarrage de partie refusé, mode hors ligne', res);
    }
    progress(0.05, S.loading);

    // 2. Engine (created once).
    await this._ensureEngine();
    this.engine.stop();
    progress(0.1, S.loading);

    // 3. World, player, camera, runtime.
    const settings = this.app.settings;
    this.level = level;
    this.levelIndex = levelIndex;
    this.assists = resolveAssists(this.app.assistState, levelIndex);
    this.world = new CollisionWorld();
    this.player = new Player({ engine: this.engine, world: this.world, bus: this.bus, assists: this.assists, abilities: level.abilities || {} });
    this.rig = new CameraRig({ engine: this.engine, world: this.world, bus: this.bus, settings });
    this.rig.setTarget(this.player);
    const builder = new LevelBuilder({ engine: this.engine, world: this.world, bus: this.bus, assists: this.assists, player: this.player });
    this.rt = await builder.build(level, (p) => progress(0.1 + Math.max(0, Math.min(1, p)) * 0.8));
    progress(0.9);

    // 4. Shader warm-up.
    await this.engine.compile();
    progress(1);

    // 5. Run wiring.
    this.quiz.setRun({ runId: this.run.runId, questionsBySlot: this.run.questions, mode: this.run.mode });
    this.rig.setZones(level.cameraZones || []);
    this.player.spawn(level.spawn.pos, level.spawn.yaw);
    this.rig.snapBehind();
    this.hud = new Hud({
      root: this.app.els.hud, bus: this.bus, strings: S, level, assists: this.assists, input: this.input,
      onPause: () => this.openMenu(), onFullscreen: () => this.app.nav.toggleFullscreen(),
      isFullscreen: () => this.app.nav.isFullscreen(), debug: this.debug, offline,
    });
    this.hud.setVisible(false);
    this.prompts.reset();
    this.prompts.setSuppressed(true);
    this.labels.setEnabled(true);
    if (this.debug) {
      try {
        this.debugView = createCollisionDebugView(this.world, { cameraZones: level.cameraZones || [], scene: this.engine.scene });
      } catch (e) { console.warn('[a3d] vue de debug', e); }
    }
    this.engine.setLoop(this._loop);
    this.started = false;
    this.completed = false;
  }

  _fallbackQuestions(levelIndex) {
    const b = this.bootstrap;
    const list = (b.fallback_questions && b.fallback_questions[String(levelIndex)]) || [];
    const meta = b.levels_meta && b.levels_meta[String(levelIndex)];
    const slots = (meta && Array.isArray(meta.slots) && meta.slots.length)
      ? meta.slots : ((this.level || getLevel(levelIndex) || {}).quizSlots || []).map((s) => s.slot);
    const out = {};
    if (!list.length) return out;
    slots.forEach((slot, i) => {
      const q = list[i % list.length];
      if (q) out[slot] = { ...q, slot };
    });
    return out;
  }

  /** Closes the loading screen and begins the run (LEVEL_START). */
  start() {
    if (!this.rt || !this.engine) return;
    const screens = this.app.screens;
    screens.hideAll();
    screens.setExternalNav(true);
    this.reasons.clear();
    this.paused = false;
    this.engine.setPaused(false);
    this.rt.setPaused(false);
    this.input.setEnabled(true);
    this.input.setTouchVisible(true);
    this.hud.setVisible(true);
    this.prompts.setSuppressed(false);
    this.completed = false;
    this.started = true;
    this.wallStart = nowMs();
    this.bus.emit(EV.LEVEL_START, { levelIndex: this.levelIndex });
    this.engine.start();
    const audio = this.app.audio;
    if (audio) { audio.setDuck(false); audio.setAmbience(true); }
  }

  /** load + start with error handling (used by « Niveau suivant », « Rejouer »). */
  async play(levelIndex) {
    if (this._busy) return;
    this._busy = true;
    try {
      await this.load(levelIndex);
      this.start();
    } catch (e) {
      console.error('[a3d] chargement du niveau', e);
      this._teardownLevel();
      this.app.screens.showFallback('error');
    } finally {
      this._busy = false;
    }
  }

  async restartLevel() {
    if (this._busy || this.levelIndex < 0) return;
    const idx = this.levelIndex;
    if (!this.completed) this._abandon();
    await this.play(idx);
  }

  /** Abandons the run (best effort, completed:false), disposes the level and shows the level select. */
  async quit(sendAbandon = true) {
    if (this._busy) return;
    if (sendAbandon && !this.completed) this._abandon();
    this._teardownLevel();
    this.levelIndex = -1;
    this.level = null;
    const audio = this.app.audio;
    if (audio) audio.setAmbience(false);
    this.app.screens.setExternalNav(false);
    this.app.nav.toLevelSelect();
  }

  _abandon() {
    if (!this.run || !this.run.runId || !this.rt) return;
    try {
      const payload = this._payload(false);
      this.app.api.submitResult(payload, { storePending: false }).catch(() => {});
    } catch (e) {
      console.warn('[a3d] abandon', e);
    }
  }

  _teardownLevel() {
    if (this._completeTimer) { clearTimeout(this._completeTimer); this._completeTimer = 0; }
    if (this.engine) {
      this.engine.stop();
      this.engine.setLoop(null);
      this.engine.setPaused(false);
    }
    if (this.debugView) {
      try {
        const o = this.debugView.object3d;
        if (o && o.parent) o.parent.remove(o);
        this.debugView.dispose();
      } catch (_) { /* ignore */ }
      this.debugView = null;
    }
    // Runtime first: its dispose releases P4's pending waits, then the modals are closed.
    if (this.rt) { try { this.rt.dispose(); } catch (e) { console.warn('[a3d] dispose niveau', e); } this.rt = null; }
    if (this.quiz) this.quiz.abort();
    if (this.dialogue) this.dialogue.abort();
    if (this.pauseMenu) this.pauseMenu.forceClose();
    if (this.prompts) { this.prompts.reset(); this.prompts.setSuppressed(true); }
    if (this.hud) { this.hud.dispose(); this.hud = null; }
    if (this.rig) { try { this.rig.dispose(); } catch (_) { /* ignore */ } this.rig = null; }
    if (this.player) { try { this.player.dispose(); } catch (_) { /* ignore */ } this.player = null; }
    this.world = null;
    if (this.toasts) this.toasts.clear();
    if (this.labels) this.labels.clear();
    if (this.input) { this.input.setEnabled(false); this.input.setTouchVisible(false); this.input.setActionHint(null); }
    if (this.app.els.hud) this.app.els.hud.hidden = true;
    this._fade(false);
    this.reasons.clear();
    this.paused = false;
    this.started = false;
    this.completed = false;
    this._anchors = null;
    this.summary = null;
  }

  // -------------------------------------------------------------------------------------------
  // Frame loop (§15.2 order)
  // -------------------------------------------------------------------------------------------

  _beginFrame() {
    const inp = this.input.poll();
    this.inp = inp;
    this._stepped = false;
    // Modals only receive navigation edges latched while they were already open (an Escape that opens the
    // menu must not close it in the same frame).
    this._navArmed = this.paused || this.completed;
    const L = this.input.latch || {};
    const n = this.nav;
    n.up = inp.uiUp; n.down = inp.uiDown; n.left = inp.uiLeft; n.right = inp.uiRight;
    n.confirm = inp.uiConfirm; n.back = inp.uiBack; n.digit = inp.digit;
    n.act = !!L.actPressed; n.pause = !!L.pausePressed;
  }

  _fixedUpdate(dt) {
    const rt = this.rt, player = this.player;
    if (!rt || !player) return;
    const inp = this.inp;
    rt.preFixedUpdate(dt);
    player.fixedUpdate(dt, inp, this.rig.moveYaw);
    rt.postFixedUpdate(dt, player, inp);
    if (!this._stepped) {
      this._stepped = true;
      if (inp.pausePressed && !this.completed && !this.paused) this._wantMenu = true;
      this.input.consumeEdges();
    }
  }

  _update(dt, alpha) {
    const rt = this.rt, player = this.player;
    if (!rt || !player) return;
    if (this._wantMenu) { this._wantMenu = false; this.openMenu(); }
    player.update(dt, alpha);
    rt.update(dt, alpha, player, this.rig.yaw);
    this.rig.update(dt, this.inp);
    this.engine.setFocus(player.renderPosition);
    this._anchors = rt.getLabelAnchors();
    const ctx = this._hudCtx;
    ctx.cameraYaw = this.rig.yaw;
    ctx.playerPos = player.renderPosition;
    ctx.targetPos = this.completed ? null : rt.getObjectiveTarget();
    if (this.hud) this.hud.update(dt, ctx);
    this.prompts.update(dt);
    const hint = this.prompts.hint;
    this.labels.update(this._anchors, player.renderPosition, hint ? hint.targetId : null);
    this.toasts.update(dt);
    this.dialogue.update(dt);
    if (this.debugView) this.debugView.update();
    if (this.paused || this.completed) {
      if (this._navArmed) this._dispatchNav();
      this.input.consumeEdges();
    }
  }

  _dispatchNav() {
    const n = this.nav;
    if (!(n.up || n.down || n.left || n.right || n.confirm || n.back || n.digit || n.act || n.pause)) return;
    if (this.pauseMenu.isOpen()) this.pauseMenu.handleNav(n);
    else if (this.quiz.isOpen()) this.quiz.handleNav(n);
    else if (this.dialogue.isOpen()) this.dialogue.handleNav(n);
    else if (this.prompts.isModalOpen()) this.prompts.handleNav(n);
    else if (this.completed && this.app.screens.isVisible()) this.app.screens.handleNav(n);
  }

  // -------------------------------------------------------------------------------------------
  // Pause model
  // -------------------------------------------------------------------------------------------

  pause(reason) {
    this.bus.emit(EV.GAME_PAUSE, { reason });
  }

  resume(reason) {
    this.bus.emit(EV.GAME_RESUME, { reason });
  }

  _setReason(reason, on) {
    if (!reason) return;
    if (on) {
      if (this.reasons.has(reason)) return;
      this.reasons.add(reason);
      if (reason === 'quiz') this._applyPendingTier();
    } else {
      if (!this.reasons.delete(reason)) return;
    }
    this._applyPause();
  }

  _applyPause() {
    const p = this.reasons.size > 0;
    if (p === this.paused) return;
    this.paused = p;
    if (this.engine) this.engine.setPaused(p);
    if (this.rt) this.rt.setPaused(p);
    if (this.input) {
      const play = !p && !this.completed && this.started;
      this.input.setEnabled(play);
      this.input.setTouchVisible(play);
    }
    // Hints and the action bubble never show under a modal (quiz, dialogue, pause, help offer).
    if (this.prompts && this.started && !this.completed) this.prompts.setSuppressed(p);
    if (this.app.audio) this.app.audio.setDuck(p);
  }

  openMenu() {
    if (!this.rt || !this.started || this.completed || this._busy || !this.pauseMenu) return;
    this.pauseMenu.open('main');
  }

  _visibilityChanged() {
    const audio = this.app.audio;
    if (document.hidden) {
      if (audio) audio.suspend();
      if (this.rt && this.started && !this.completed) {
        this.pause('hidden');
        if (!this.pauseMenu.isOpen()) this.pauseMenu.open('main');
      }
    } else {
      if (audio) audio.resume();
      this.resume('hidden');
    }
  }

  // -------------------------------------------------------------------------------------------
  // Settings / assists (from the pause menu)
  // -------------------------------------------------------------------------------------------

  applySettings(s, key = null) {
    const prevQuality = this.app.settings ? this.app.settings.quality : 'auto';
    this.app.settings = s;
    saveSettings(s);
    this.bus.emit(EV.SETTINGS_CHANGED, { settings: s, assists: resolveAssists(this.app.assistState, Math.max(0, this.levelIndex)) });
    if (key === 'quality' && s.quality !== prevQuality && this.engine) {
      const tier = s.quality === 'auto' ? detectTier().tier : s.quality;
      this._pendingTier = null;
      this._tierRequests = 0;
      this.engine.setTier(tier, 'user');
    }
  }

  applyAssistState(state) {
    this.app.assistState = state;
    saveAssistState(state);
    this.bus.emit(EV.SETTINGS_CHANGED, { settings: this.app.settings, assists: resolveAssists(state, Math.max(0, this.levelIndex)) });
  }

  _settingsApplied(p) {
    if (!p || !p.settings) return;
    const s = p.settings;
    if (this.input) this.input.applySettings(s);
    if (this.rig) this.rig.applySettings(s);
    if (this.app.speech && this.app.speech.setEnabled) this.app.speech.setEnabled(!!s.tts);
    if (this.app.nav && this.app.nav.applyAppClasses) this.app.nav.applyAppClasses(s);
  }

  onFullscreenChange(on) {
    if (this.hud) this.hud.setFullscreenState(on);
  }

  // -------------------------------------------------------------------------------------------
  // Quality tier changes requested by the governor
  // -------------------------------------------------------------------------------------------

  _onTierDownRequest(tier) {
    this._pendingTier = tier;
    this._tierRequests++;
    if (this._tierRequests >= TIER_REQUESTS_FORCE) this._applyPendingTier();
  }

  _applyPendingTier() {
    const t = this._pendingTier;
    if (!t || !this.engine) return;
    this._pendingTier = null;
    this._tierRequests = 0;
    this.engine.setTier(t, 'auto').then(() => {
      if (this.toasts && this.started) this.toasts.show(S.qualityLowered, null, 'info');
    }).catch((e) => console.warn('[a3d] changement de qualité', e));
  }

  _fade(on) {
    const el = this.app.els.fade;
    if (el) toggleClass(el, 'is-on', !!on);
  }

  _tierFlash() {
    const el = this.app.els.fade;
    if (!el) return;
    for (const t of this._fadeTimers) clearTimeout(t);
    this._fadeTimers.length = 0;
    toggleClass(el, 'is-tier', true);
    toggleClass(el, 'is-on', true);
    this._fadeTimers.push(setTimeout(() => {
      toggleClass(el, 'is-on', false);
      this._fadeTimers.push(setTimeout(() => toggleClass(el, 'is-tier', false), 320));
    }, 420));
  }

  // -------------------------------------------------------------------------------------------
  // Completion and result
  // -------------------------------------------------------------------------------------------

  _onComplete(p) {
    if (!this.rt || this.completed || !this.started) return;
    this.completed = true;
    this.wallMs = nowMs() - this.wallStart;
    this.summary = (p && p.summary) || this.rt.getRunSummary();
    this.input.setEnabled(false);
    this.input.setTouchVisible(false);
    this.prompts.setSuppressed(true);
    if (this._completeTimer) clearTimeout(this._completeTimer);
    this._completeTimer = setTimeout(() => { this._completeTimer = 0; this._showComplete(); }, COMPLETE_DELAY_MS);
  }

  _payload(completed) {
    const sm = completed && this.summary ? this.summary : this.rt.getRunSummary();
    const version = this.bootstrap.version || '1.0.0';
    return {
      run_id: this.run.runId,
      level: this.levelIndex,
      completed: !!completed,
      duration_ms: Math.max(0, Math.round(completed ? this.wallMs : nowMs() - this.wallStart)),   // A7: wall clock
      mission_ms: Math.max(0, Math.round(sm.durationMs || 0)),
      gouttes: sm.gouttes | 0,
      gouttes_total: sm.gouttesTotal | 0,
      answers: this.quiz.getAnswers(),
      events: sm.events || {},
      segments: Array.isArray(sm.segments) ? sm.segments : [],
      falls: sm.falls | 0,
      help_bridges: sm.helpBridges | 0,
      assists: assistsUsedList(this.assists),
      score_client: sm.scoreClient | 0,
      quality_tier: this.engine ? this.engine.tier : '',
      client_version: 'a3d-' + version,
    };
  }

  async _showComplete() {
    if (!this.completed || !this.rt) return;
    const idx = this.levelIndex;
    const level = this.level;
    const run = this.run;
    const progress = this.app.progress;
    const screens = this.app.screens;
    const prev = progress.best[String(idx)] || {};
    const nextIdx = idx + 1;
    const hasNext = nextIdx < LEVELS.length;
    if (this.hud) this.hud.setVisible(false);
    screens.setExternalNav(true);
    const handle = screens.showComplete({
      summary: this.summary, server: null, offline: run.mode === 'offline', level, prevBestMask: prev.stars_mask | 0, hasNext,
      onNext: () => this.play(nextIdx),
      onReplay: () => this.restartLevel(),
      onSelect: () => this.quit(false),
      onHome: () => {},
    });
    if (run.mode === 'offline' || !run.runId) {
      if (hasNext && this.summary && this.summary.completed !== false) progress.sessionUnlocked.add(nextIdx);
      return;
    }
    const payload = this._payload(true);
    let res;
    try {
      res = await this.app.api.submitResult(payload);
    } catch (e) {
      res = { ok: false, error: 'serveur' };
    }
    if (res && res.ok) {
      const state = res.statut === 'rejete' ? 'rejected' : (res.already_processed ? 'already' : 'ok');
      handle.update({ server: res, state, reason: res.rejected_reason || '' });
      if (res.best && (res.statut === 'termine' || res.already_processed)) this._storeBest(idx, res.best, true);
      if (typeof res.total_stars === 'number') progress.totalStars = res.total_stars;
    } else if (res && (res.offline || res.pendingStored)) {
      handle.update({ state: 'pending' });
      // Online run waiting in the pending slot: keep the client stars locally.
      this._storeClientBest(idx, payload);
      if (hasNext) progress.sessionUnlocked.add(nextIdx);
    } else {
      handle.update({ state: 'error', reason: (res && res.error) || 'serveur' });
    }
  }

  /** best: server shape {stars_mask, best_time_ms, best_score}. */
  _storeBest(idx, best, fromServer) {
    const progress = this.app.progress;
    const key = String(idx);
    const cur = progress.best[key] || {};
    const mask = (best.stars_mask | 0) | (fromServer ? 0 : (cur.stars_mask | 0));
    progress.best[key] = {
      stars_mask: fromServer ? (best.stars_mask | 0) : mask,
      best_time_ms: best.best_time_ms || cur.best_time_ms || null,
      best_score: Math.max(best.best_score | 0, fromServer ? 0 : (cur.best_score | 0)),
      completed: true,
    };
    const local = storage.get('best', {}) || {};
    const b = progress.best[key];
    local[key] = { m: b.stars_mask | 0, s: b.best_score | 0, t: b.best_time_ms || null };
    storage.set('best', local);
  }

  _storeClientBest(idx, payload) {
    const stars = (this.summary && this.summary.starsClient) || [true, false, false];
    let mask = 0;
    stars.forEach((on, i) => { if (on) mask |= 1 << i; });
    const cur = this.app.progress.best[String(idx)] || {};
    // Record = mission time (pauses excluded), as shown on the complete screen; bounded by the wall clock.
    const runMs = payload.mission_ms > 0 ? Math.min(payload.mission_ms, payload.duration_ms) : payload.duration_ms;
    const t = cur.best_time_ms ? Math.min(cur.best_time_ms, runMs) : runMs;
    this._storeBest(idx, { stars_mask: mask | (cur.stars_mask | 0), best_time_ms: t, best_score: payload.score_client }, false);
  }

  // -------------------------------------------------------------------------------------------
  // Dispose
  // -------------------------------------------------------------------------------------------

  dispose() {
    this._teardownLevel();
    document.removeEventListener('visibilitychange', this._onVisibility);
    for (const off of this._offs) off();
    this._offs.length = 0;
    for (const t of this._fadeTimers) clearTimeout(t);
    if (this.quiz) this.quiz.dispose();
    if (this.dialogue) this.dialogue.dispose();
    if (this.pauseMenu) this.pauseMenu.dispose();
    if (this.prompts) this.prompts.dispose();
    if (this.labels) this.labels.dispose();
    if (this.toasts) this.toasts.dispose();
    if (this.input) { this.input.dispose(); this.input = null; }
    if (this.engine) { this.engine.dispose(); this.engine = null; }
    if (this.debug && globalThis.__a3d && globalThis.__a3d.session === this) globalThis.__a3d = null;
  }
}
