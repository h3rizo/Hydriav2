// main.js — Hydria Quest 3D entry point (spec §15.1). Three-free: every static import below is three-free;
// app/GameSession.js (engine, three) is imported lazily, only after the WebGL2 check.
import { EventBus } from 'a3d/core/EventBus.js';
import { storage } from 'a3d/core/storage.js';
import { loadSettings, loadAssistState, saveAssistState } from 'a3d/core/assists.js';
import { hasWebGL2, detectTier } from 'a3d/engine/quality.js';
import { LEVEL_META, checkLevels } from 'a3d/levels/index.js';
import { ApiClient } from 'a3d/net/ApiClient.js';
import { ManagerApi } from 'a3d/manager/net/ManagerApi.js';
import { ManagerScreens } from 'a3d/manager/ui/ManagerScreens.js';
import { Audio } from 'a3d/audio/Audio.js';
import { Speech } from 'a3d/audio/Speech.js';
import { Screens } from 'a3d/ui/Screens.js';
import { S } from 'a3d/ui/strings.js';
import { detectKeyboardLayout } from 'a3d/ui/glyphs.js';
import { h, toggleClass, isCoarsePointer, canFullscreen, requestFullscreen, exitFullscreen, fullscreenElement } from 'a3d/ui/dom.js';

const THREE_TIMEOUT_MS = 12000;

function readBootstrap() {
  try {
    const el = document.getElementById('a3d-bootstrap');
    const data = el ? JSON.parse(el.textContent || '{}') : {};
    return data && typeof data === 'object' ? data : {};
  } catch (e) {
    console.error('[a3d] bootstrap illisible', e);
    return {};
  }
}

function timeout(ms) {
  return new Promise((_, reject) => setTimeout(() => reject(new Error('timeout')), ms));
}

function popcount(m) {
  let n = 0;
  for (let i = 0; i < 3; i++) if (m & (1 << i)) n++;
  return n;
}

/** Bootstrap bests merged with the local bests of online runs (storage 'best' {"0":{m,s,t}}). */
function mergeBests(serverBest) {
  const out = {};
  for (const k of Object.keys(serverBest || {})) out[k] = { ...serverBest[k] };
  const local = storage.get('best', {}) || {};
  for (const k of Object.keys(local)) {
    const l = local[k] || {};
    const cur = out[k] || { stars_mask: 0, best_time_ms: null, best_score: 0, completed: false };
    cur.stars_mask = (cur.stars_mask | 0) | (l.m | 0);
    cur.best_score = Math.max(cur.best_score | 0, l.s | 0);
    if (l.t && (!cur.best_time_ms || l.t < cur.best_time_ms)) cur.best_time_ms = l.t;
    cur.completed = !!(cur.completed || (cur.stars_mask & 1));
    out[k] = cur;
  }
  return out;
}

function currentDevice() {
  try {
    const pads = navigator.getGamepads ? navigator.getGamepads() : [];
    for (const p of pads || []) if (p && p.connected) return 'pad';
  } catch (_) { /* ignore */ }
  return isCoarsePointer() ? 'touch' : 'kbm';
}

export async function boot(rootEl) {
  window.__a3dBooted = true;
  const root = rootEl || document.getElementById('a3d-app');
  if (!root) return;
  const q = (id) => document.getElementById(id);
  const els = {
    app: root, stage: q('a3d-stage'), canvas: q('a3d-canvas'), labels: q('a3d-labels'), hud: q('a3d-hud'),
    touch: q('a3d-touch'), screens: q('a3d-screens'), fade: q('a3d-fade'), rotate: q('a3d-rotate'), fallback: q('a3d-fallback'),
  };

  // 1. Bootstrap, bus, settings, assist state, API client.
  const bootstrap = readBootstrap();
  const bus = new EventBus();
  const settings = loadSettings();
  let screens = null;
  const api = new ApiClient({
    urls: bootstrap.urls || {}, csrf: bootstrap.csrf || '',
    onSessionExpired: () => { if (screens) screens.addNotice(S.sessionExpired, 'warn'); },
  });
  const audio = new Audio({ bus, settings });
  Speech.setEnabled(!!settings.tts);
  screens = new Screens({ root: els.screens, bus, bootstrap, strings: S, audio, speech: Speech, levelsMeta: LEVEL_META });

  const progress = { best: mergeBests(bootstrap.best), sessionUnlocked: new Set(), totalStars: bootstrap.total_stars | 0 };
  const app = {
    bus, bootstrap, settings, assistState: loadAssistState(bootstrap.assist_default), api, audio, speech: Speech, screens,
    els, tierInfo: null, progress, nav: null,
  };
  let session = null;
  let sessionModule = null;
  let managerSession = null;
  const managerEnabled = !!(bootstrap.manager && bootstrap.manager.urls);
  let wantManager = managerEnabled && new URLSearchParams(location.search).get('mode') === 'gestion';
  const managerScreens = new ManagerScreens(screens);

  const applyAppClasses = (s) => {
    toggleClass(root, 'is-big-text', !!s.bigText);
    toggleClass(root, 'is-reduced-motion', !!s.reducedMotion);
  };
  applyAppClasses(settings);
  toggleClass(root, 'is-touch', isCoarsePointer());

  if (bootstrap.debug) {
    try { checkLevels(bootstrap.levels_meta || null); } catch (e) { console.warn('[a3d] checkLevels', e); }
  }

  // Immersive / fullscreen.
  let viaFullscreen = false;
  const isImmersive = () => root.classList.contains('is-immersive');
  const notifyFs = () => {
    if (session) session.onFullscreenChange(isImmersive());
    if (managerSession) managerSession.onFullscreenChange(isImmersive());
  };
  async function enterImmersive() {
    if (isImmersive()) return;
    toggleClass(root, 'is-immersive', true);
    toggleClass(document.documentElement, 'a3d-noscroll', true);
    viaFullscreen = false;
    if (canFullscreen(root)) {
      viaFullscreen = await requestFullscreen(root);
      if (viaFullscreen) {
        try { if (screen.orientation && screen.orientation.lock) await screen.orientation.lock('landscape'); } catch (_) { /* not allowed */ }
      }
    }
    notifyFs();
  }
  async function exitImmersive() {
    toggleClass(root, 'is-immersive', false);
    toggleClass(document.documentElement, 'a3d-noscroll', false);
    if (fullscreenElement()) await exitFullscreen();
    viaFullscreen = false;
    notifyFs();
  }
  const onFsChange = () => {
    if (!fullscreenElement() && viaFullscreen) {
      viaFullscreen = false;
      toggleClass(root, 'is-immersive', false);
      toggleClass(document.documentElement, 'a3d-noscroll', false);
    }
    notifyFs();
  };
  document.addEventListener('fullscreenchange', onFsChange);
  document.addEventListener('webkitfullscreenchange', onFsChange);
  app.nav = {
    toLevelSelect: () => showLevelSelect(),
    isFullscreen: isImmersive,
    toggleFullscreen: () => (isImmersive() ? exitImmersive() : enterImmersive()),
    applyAppClasses,
  };

  // 2. Rotate overlay watcher (coarse pointer + portrait), dismissable for the session.
  let rotateDismissed = false;
  const coarse = isCoarsePointer();
  let mqPortrait = null;
  try { mqPortrait = window.matchMedia('(orientation: portrait)'); } catch (_) { mqPortrait = null; }
  const updateRotate = () => {
    if (!els.rotate) return;
    const show = coarse && !!(mqPortrait && mqPortrait.matches) && !rotateDismissed;
    if (els.rotate.hidden === show) els.rotate.hidden = !show;
  };
  if (els.rotate && coarse) {
    els.rotate.appendChild(h('button', { class: 'a3d-rotate-btn', type: 'button',
      onclick: () => { rotateDismissed = true; updateRotate(); } }, S.rotateContinue));
    if (mqPortrait) {
      if (mqPortrait.addEventListener) mqPortrait.addEventListener('change', updateRotate);
      else if (mqPortrait.addListener) mqPortrait.addListener(updateRotate);
    }
    updateRotate();
  }

  // 3. WebGL2 is required.
  if (!hasWebGL2()) {
    screens.showFallback('webgl2');
    return;
  }
  try {
    app.tierInfo = detectTier();
    if (app.tierInfo.reason === 'software' || app.tierInfo.software) screens.addNotice(S.softwareRender, 'warn');
  } catch (e) {
    app.tierInfo = null;
  }

  // 4. Preload three (CDN) then the game session module.
  let loadFailed = null;
  const threePromise = Promise.race([import('three'), timeout(THREE_TIMEOUT_MS)]);
  const sessionPromise = threePromise
    .then(() => import('a3d/app/GameSession.js'))
    .then((mod) => { sessionModule = mod; return mod; });
  threePromise.catch((e) => {
    loadFailed = 'cdn';
    console.error('[a3d] chargement de three.js', e);
    if (!session) screens.showFallback('cdn');
  });
  sessionPromise.catch((e) => {
    if (loadFailed) return;
    loadFailed = 'error';
    console.error('[a3d] chargement du jeu', e);
    if (!session) screens.showFallback('error');
  });

  // Pending result slot.
  api.flushPending().then((r) => {
    if (r && r.flushed && r.response && r.response.ok) {
      screens.addNotice(S.pendingFlushed, 'success');
      const lvl = r.payload ? String(r.payload.level) : null;
      if (lvl !== null && r.response.best) {
        const b = r.response.best;
        progress.best[lvl] = { stars_mask: b.stars_mask | 0, best_time_ms: b.best_time_ms || null, best_score: b.best_score | 0, completed: !!(b.stars_mask & 1) };
      }
    } else if (r && !r.flushed && r.payload) {
      screens.addNotice(S.pendingWaiting, 'warn');
    }
  }).catch(() => {});

  if (managerEnabled) {
    new ManagerApi({ urls: bootstrap.manager.urls, csrf: bootstrap.csrf || '' }).flushPending().then((r) => {
      if (r && r.flushed && r.response && r.response.ok) {
        screens.addNotice(S.pendingFlushed, 'success');
        const b = r.response.best;
        if (b && r.payload) bootstrap.manager.best = { ...(bootstrap.manager.best || {}), [r.payload.scenario]: { ...b, completed: !!(b.stars_mask & 1) } };
      }
    }).catch(() => {});
  }

  // Screens.
  function totalStars() {
    let n = 0;
    for (const m of LEVEL_META) n += popcount((progress.best[String(m.index)] || {}).stars_mask | 0);
    return n;
  }

  function showStartScreen() {
    if (session) screens.setExternalNav(false);
    screens.showStart({
      device: currentDevice(),
      totalStars: totalStars(),
      maxStars: LEVEL_META.length * 3,
      canFullscreen: true,
      onPlay,
      onFullscreen: () => enterImmersive(),
    });
  }

  function onPlay() {
    if (loadFailed) { screens.showFallback(loadFailed); return; }
    audio.unlock();
    if (coarse) enterImmersive();
    if (!app.assistState) {
      screens.showOnboarding((profile) => {
        app.assistState = { profile, overrides: {} };
        saveAssistState(app.assistState);
        afterOnboarding();
      }, bootstrap.assist_default || 'debutant');
      return;
    }
    afterOnboarding();
  }

  function afterOnboarding() {
    if (!managerEnabled) { showLevelSelect(); return; }
    if (wantManager) { wantManager = false; openManager(); return; }
    showModeChoice();
  }

  // Mode Gestionnaire (spec Gestionnaire §9.1, G5) : écran de choix du mode, session chargée à la demande.
  function managerStars() {
    let n = 0;
    for (const b of Object.values((bootstrap.manager || {}).best || {})) n += popcount((b || {}).stars_mask | 0);
    return n;
  }

  function showModeChoice() {
    screens.setExternalNav(false);
    managerScreens.showModeChoice({
      terrainStars: totalStars(), terrainMax: LEVEL_META.length * 3,
      managerStars: managerStars(), managerMax: (bootstrap.manager || {}).max_stars || 12,
      onTerrain: () => { closeManager(); showLevelSelect(); },
      onManager: () => openManager(),
      onBack: () => showStartScreen(),
    });
  }

  /** Le moteur force la perte du contexte WebGL à sa libération : un nouveau moteur a besoin d'un canevas neuf. */
  function freshCanvas() {
    const old = els.canvas;
    if (!old || !old.parentNode) return;
    const c = old.cloneNode(false);
    old.parentNode.replaceChild(c, old);
    els.canvas = c;
  }

  function closeManager() {
    if (!managerSession) return;
    managerSession.dispose();
    managerSession = null;
    freshCanvas();
  }

  let openingManager = false;
  async function openManager() {
    if (openingManager) return;
    if (loadFailed) { screens.showFallback(loadFailed); return; }
    openingManager = true;
    audio.unlock();
    if (coarse) enterImmersive();
    screens.showLoading(0, S.loadingEngine);
    try {
      if (session) { session.dispose(); session = null; freshCanvas(); }
      await threePromise;
      const mod = await import('a3d/manager/ManagerSession.js');
      if (!managerSession) {
        managerSession = new mod.ManagerSession(app, { onExit: () => showModeChoice(), terrainStars: () => totalStars() });
      }
      managerSession.showScenarios();
    } catch (e) {
      console.error('[a3d] mode Gestionnaire', e);
      screens.showFallback(loadFailed || 'error');
    } finally {
      openingManager = false;
    }
  }

  function showLevelSelect() {
    screens.setExternalNav(false);
    screens.showLevelSelect({
      best: progress.best,
      unlockAll: !!bootstrap.unlock_all,
      sessionUnlocked: progress.sessionUnlocked,
      onPick: (i) => pickLevel(i),
      onBack: () => (managerEnabled ? showModeChoice() : showStartScreen()),
    });
  }

  let picking = false;
  async function pickLevel(index) {
    if (picking) return;
    picking = true;
    audio.unlock();
    screens.showLoading(0, sessionModule ? S.loadingRun : S.loadingEngine);
    try {
      let mod;
      try {
        mod = await sessionPromise;
      } catch (e) {
        screens.showFallback(loadFailed || 'cdn');
        return;
      }
      closeManager();
      if (!session) {
        session = new mod.GameSession(app);
        if (bootstrap.debug) globalThis.__a3dApp = app;
      }
      await session.play(index);
    } catch (e) {
      console.error('[a3d] démarrage du niveau', e);
      screens.showFallback('error');
    } finally {
      picking = false;
    }
  }

  showStartScreen();
  detectKeyboardLayout().then((changed) => {
    if (changed && screens.name === 'start') showStartScreen();
  }).catch(() => {});
}
