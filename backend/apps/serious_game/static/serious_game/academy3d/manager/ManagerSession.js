// Orchestration du mode Gestionnaire (spec §9.1, lot G5) : moteur, simulation, rendu, entrées, interface, écrans,
// envoi des résultats de scénario, carrière (sauvegarde serveur + secours local, clôtures de mois, changements de commune).
import { Engine } from 'a3d/engine/Engine.js';
import { detectTier } from 'a3d/engine/quality.js';
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { Simulation } from 'a3d/manager/sim/Simulation.js';
import { STATE_VERSION } from 'a3d/manager/sim/World.js';
import { getScenario, SCENARIO_ORDER } from 'a3d/manager/data/scenarios/index.js';
import { CAREER_MAPS, terrainBonuses, careerScenario, relocateCareer } from 'a3d/manager/career.js';
import { RtsCamera } from 'a3d/manager/camera/RtsCamera.js';
import { MapWorld } from 'a3d/manager/render/MapWorld.js';
import { OuvrageLayer } from 'a3d/manager/render/OuvrageLayer.js';
import { UnitLayer } from 'a3d/manager/render/UnitLayer.js';
import { TaskMarkers } from 'a3d/manager/render/TaskMarkers.js';
import { Overlays } from 'a3d/manager/render/Overlays.js';
import { Picking } from 'a3d/manager/render/Picking.js';
import { RtsInput } from 'a3d/manager/input/RtsInput.js';
import { ManagerUi } from 'a3d/manager/ui/ManagerUi.js';
import { ManagerScreens } from 'a3d/manager/ui/ManagerScreens.js';
import { ManagerApi } from 'a3d/manager/net/ManagerApi.js';
import { MS, errorText } from 'a3d/manager/ui/strings_manager.js';

function randomSeed() {
  try { const a = new Uint32Array(1); crypto.getRandomValues(a); return a[0] >>> 0; } catch (_) { return (Math.random() * 2 ** 32) >>> 0; }
}

function nowMs() { return typeof performance !== 'undefined' ? performance.now() : Date.now(); }

export class ManagerSession {
  /**
   * @param {object} app      contexte de main.js (bootstrap, els, screens, nav, tierInfo, assistState, settings, bus)
   * @param {object} opts
   * @param {Function} opts.onExit        retour à l'écran de choix du mode
   * @param {Function} [opts.terrainStars] nombre d'étoiles Terrain (bonus de carrière)
   */
  constructor(app, { onExit, terrainStars = () => 0 } = {}) {
    this.app = app;
    this.onExit = onExit;
    this.terrainStars = terrainStars;
    this.mgr = (app.bootstrap && app.bootstrap.manager) || {};
    this.api = new ManagerApi({
      urls: this.mgr.urls || {}, csrf: app.bootstrap.csrf || '',
      onSessionExpired: () => app.screens.addNotice(MS.sessionExpired || 'Session expirée : reconnectez-vous.', 'warn'),
    });
    this.ms = new ManagerScreens(app.screens);
    this.maps = new Map();
    this.engine = null;
    this.game = null;
    this.career = null;
    this.advisor = null;
    this._busy = false;
  }

  // ------------------------------------------------------------------ écrans
  showScenarios() {
    this._teardownGame();
    const app = this.app;
    this.ms.showScenarioSelect({
      best: this.mgr.best || {}, unlockAll: !!app.bootstrap.unlock_all, careerExists: !!this.mgr.career_exists,
      profile: (app.assistState || {}).profile, advisor: this.advisor,
      onPick: (code, advisor) => { this.advisor = advisor; this.startScenario(code); },
      onCareer: (advisor) => { this.advisor = advisor; this.openCareer(); },
      onBack: () => { this._teardownGame(); this.onExit && this.onExit(); },
    });
  }

  async _withLoading(label, fn) {
    if (this._busy) return null;
    this._busy = true;
    this.app.screens.showLoading(0, label);
    try {
      return await fn();
    } catch (e) {
      console.error('[a3d] mode Gestionnaire', e);
      this.app.screens.showFallback('error');
      return null;
    } finally {
      this._busy = false;
    }
  }

  async _loadMap(code) {
    if (this.maps.has(code)) return this.maps.get(code);
    const url = (this.mgr.maps || {})[code];
    if (!url) throw new Error(`carte ${code} absente de l'amorçage`);
    const res = await fetch(url, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`carte ${code} : HTTP ${res.status}`);
    const map = await res.json();
    this.maps.set(code, map);
    return map;
  }

  async _ensureEngine() {
    if (this.engine) return this.engine;
    const app = this.app;
    const info = app.tierInfo || detectTier();
    const engine = new Engine({ canvas: app.els.canvas, container: app.els.stage, bus: app.bus, tier: info.tier, settings: app.settings, debug: !!app.bootstrap.debug });
    await engine.init();
    engine.setEnvironment({ sky: 'midi' });
    this.engine = engine;
    return engine;
  }

  // ------------------------------------------------------------------ partie (scénario ou carrière)
  async _buildGame({ map, sim, scenario, isCareer }) {
    this._teardownGame();
    const engine = await this._ensureEngine();
    const app = this.app;
    const tier = engine.tier;
    const world = new MapWorld(engine, map, { tier });
    const ouvrages = new OuvrageLayer(engine, map, { tier });
    const units = new UnitLayer(engine, { tier });
    const tasks = new TaskMarkers(engine, map);
    const overlays = new Overlays(engine, units, ouvrages);
    const picking = new Picking(engine);
    const cam = new RtsCamera(engine, map.bounds);
    const bureau = map.villages.find((v) => v.id === map.bureau.village) || map.villages[0];
    cam.focus(bureau.x, bureau.z, 160);
    const ui = new ManagerUi({
      root: app.els.hud, sim, map, scenario, camera: cam, picking, engine, overlays,
      tutorial: scenario.code === 'S1_premier_mois', onMenu: () => this._openMenu(),
    });
    // Les intentions sont ignorées tant qu'un écran (menu, bilan, fin) est affiché.
    const blocked = () => app.screens.isVisible();
    const raw = ui.handler;
    const handler = {};
    for (const k of Object.keys(raw)) handler[k] = (...args) => { if (!blocked()) raw[k](...args); };
    const input = new RtsInput({ element: app.els.canvas, stage: app.els.stage, camera: cam, picking, getView: () => sim.view(), handler });

    const game = { map, sim, scenario, isCareer, world, ouvrages, units, tasks, overlays, picking, cam, ui, input, offs: [], pendingEnd: false, pendingMonth: null, t0: nowMs(), cutVersion: -1 };
    game.offs.push(sim.bus.on(MEV.SCENARIO_END, () => { game.pendingEnd = true; }));
    game.offs.push(sim.bus.on(MEV.MONTH_CLOSE, (p) => { game.pendingMonth = p; }));
    if (isCareer) game.offs.push(sim.bus.on(MEV.DAY_START, () => this._backupCareer()));
    this.game = game;

    engine.setLoop({
      beginFrame() {},
      fixedUpdate: (dt) => {
        if (blocked()) return;
        const k = ui.timeScale();
        if (k) sim.advance(dt * MCONST.TIME_RATE * k);
      },
      update: (dt) => {
        input.update(dt);
        cam.update(dt);
        const view = sim.view();
        ouvrages.update(view, dt, cam.target);
        units.update(view, dt, cam.target);
        tasks.update(view);
        overlays.update(view);
        if (view.version !== game.cutVersion) { game.cutVersion = view.version; world.setCutEdges(view.roads.cutEdgeIds); }
        ui.update(dt);
        if (game.pendingMonth && !blocked()) { const p = game.pendingMonth; game.pendingMonth = null; this._closeMonth(p); }
        if (game.pendingEnd && !blocked()) { game.pendingEnd = false; this._finishScenario(); }
      },
    });
    await engine.compile();
    app.screens.hideAll();
    engine.start();
    if (app.bootstrap.debug) globalThis.__a3dm = { session: this, sim, engine, ui, cam };
    return game;
  }

  _teardownGame() {
    const g = this.game;
    if (!g) return;
    this.game = null;
    if (this.engine) { this.engine.stop(); this.engine.setLoop(null); }
    for (const off of g.offs) { try { off(); } catch (_) { /* ignore */ } }
    for (const part of [g.input, g.ui, g.overlays, g.tasks, g.units, g.ouvrages, g.world]) {
      try { if (part && part.dispose) part.dispose(); } catch (e) { console.warn('[a3d] libération Gestionnaire', e); }
    }
  }

  _openMenu() {
    const g = this.game;
    if (!g) return;
    const wasPaused = g.ui.paused;
    g.ui.paused = true;
    const nav = this.app.nav;
    const resume = () => { this.app.screens.hideAll(); if (this.game) this.game.ui.paused = wasPaused; };
    this.ms.showMenu({
      isCareer: g.isCareer,
      onResume: resume,
      onFullscreen: nav && nav.toggleFullscreen ? () => { nav.toggleFullscreen(); resume(); } : null,
      isFullscreen: !!(nav && nav.isFullscreen && nav.isFullscreen()),
      onSaveQuit: () => this._saveAndQuit(),
      onQuit: () => this.showScenarios(),
    });
  }

  onFullscreenChange() { /* le moteur suit la taille du conteneur (ResizeObserver) */ }

  // ------------------------------------------------------------------ scénarios
  async startScenario(code) {
    const scenario = getScenario(code);
    if (!scenario) return;
    await this._withLoading('Préparation du scénario…', async () => {
      const [start, map] = await Promise.all([this.api.startScenario(code), this._loadMap(scenario.map)]);
      const online = !!(start && start.ok && start.run_id);
      if (!online && start && !start.offline && start.error) this.app.screens.addNotice(errorText(start.error), 'warn');
      const seed = online ? (start.seed >>> 0) : randomSeed();
      const sim = new Simulation({ map, scenario, seed, advisor: this.advisor || 'suggest' });
      const game = await this._buildGame({ map, sim, scenario, isCareer: false });
      game.runId = online ? start.run_id : null;
      game.t0 = nowMs();
    });
  }

  async _finishScenario() {
    const g = this.game;
    if (!g || g.isCareer) return;
    g.ui.paused = true;
    const result = g.sim.result();
    const code = g.scenario.code;
    let server = null, offline = false, error = null;
    if (g.runId) {
      const payload = {
        run_id: g.runId, scenario: code, completed: result.completed, duration_ms: Math.round(nowMs() - g.t0), sim_days: result.sim_days,
        advisor: result.advisor, player_commands: result.player_commands, kpis: result.kpis, events: result.events,
        commands: result.commands, score_client: result.score, quality_tier: this.engine ? this.engine.tier : '', client_version: MCONST.VERSION,
      };
      this.app.screens.showLoading(0.9, 'Envoi du résultat…');
      const res = await this.api.submitResult(payload);
      if (res.ok) {
        server = res;
        if (res.statut === 'rejete') error = `Résultat refusé par le serveur (${res.rejected_reason || 'contrôle'}) : pas d’XP.`;
        if (res.best) this.mgr.best = { ...(this.mgr.best || {}), [code]: { ...res.best, completed: !!(res.best.stars_mask & 1) } };
        if (typeof res.total_stars === 'number') this.mgr.total_stars = res.total_stars;
      } else if (res.pendingStored || res.offline) {
        offline = true;
      } else {
        error = errorText(res.error);
      }
    } else {
      offline = true;
    }
    if (!server && result.completed) {
      // Hors ligne : déblocage local du scénario suivant pour la session, sans XP.
      const cur = (this.mgr.best || {})[code] || { stars_mask: 0, best_score: 0 };
      this.mgr.best = { ...(this.mgr.best || {}), [code]: { ...cur, stars_mask: cur.stars_mask | 1, completed: true } };
    }
    const i = SCENARIO_ORDER.indexOf(code);
    const next = i >= 0 && i < SCENARIO_ORDER.length - 1 && result.completed ? SCENARIO_ORDER[i + 1] : null;
    this.ms.showScenarioEnd({
      result, scenario: g.scenario, server, offline, error,
      onReplay: () => this.startScenario(code),
      onNext: next ? () => this.startScenario(next) : null,
      onBack: () => this.showScenarios(),
    });
  }

  // ------------------------------------------------------------------ carrière
  async openCareer() {
    await this._withLoading('Chargement de la carrière…', async () => {
      const res = await this.api.loadCareer();
      let career = null;
      if (res.ok) {
        career = res.exists ? res.career : null;
        this.mgr.career_exists = !!res.exists;
      } else {
        const backup = this.api.getCareerBackup();
        if (backup) {
          career = { ...backup, offline: true };
          this.app.screens.addNotice('Serveur injoignable : reprise depuis la sauvegarde locale de ce navigateur.', 'warn');
        } else if (res.offline) {
          this.app.screens.addNotice('Serveur injoignable : la carrière ne peut pas être chargée.', 'warn');
        } else {
          this.app.screens.addNotice(errorText(res.error), 'warn');
        }
      }
      this.ms.showCareer({
        career,
        onContinue: () => this._playCareer(career),
        onNew: () => this._playCareer(null),
        onReset: async () => {
          const r = await this.api.resetCareer();
          if (!r.ok) { this.app.screens.addNotice(errorText(r.error), 'warn'); return; }
          this.api.clearCareerBackup();
          this._playCareer(r.career, true);
        },
        onBack: () => this.showScenarios(),
      });
    });
  }

  async _playCareer(career, fresh = false) {
    await this._withLoading('Chargement du secteur…', async () => {
      const rank = (career && career.rank) || 1;
      const state = career && career.state && career.state.v === STATE_VERSION ? career.state : null;
      const mapCode = (state && state.mapCode) || (career && career.map_code) || CAREER_MAPS[rank];
      const map = await this._loadMap(mapCode);
      let sim;
      if (state && !fresh) {
        sim = Simulation.deserialize(map, state, { scenario: careerScenario(mapCode) });
      } else {
        sim = new Simulation({
          map, scenario: careerScenario(mapCode), seed: randomSeed(), advisor: this.advisor || 'suggest',
          bonuses: terrainBonuses(this.terrainStars()), career: { rank },
        });
      }
      sim.s.rank = Math.max(sim.s.rank || 1, rank);
      this.career = {
        revision: (career && career.revision) | 0, monthIndex: (career && career.month_index) | 0, rank: sim.s.rank,
        offline: !!(career && career.offline), conflict: false,
      };
      await this._buildGame({ map, sim, scenario: careerScenario(mapCode), isCareer: true });
      if (!state || fresh) await this._saveCareer('creation');
    });
  }

  _summary() {
    const g = this.game;
    const d = g.sim.date();
    return { cash: Math.round(g.sim.s.cash), map_code: g.map.code, game_date: `${d.year}-${d.month}-${d.day}` };
  }

  _backupCareer() {
    const g = this.game;
    if (!g || !g.isCareer || !this.career) return;
    this.api.backupCareer({
      state: g.sim.serialize(), revision: this.career.revision, map_code: g.map.code, rank: this.career.rank,
      month_index: this.career.monthIndex, cash: Math.round(g.sim.s.cash),
    });
  }

  async _saveCareer(reason = 'manuel') {
    const g = this.game;
    if (!g || !g.isCareer || this.career.conflict) return { ok: false };
    const state = g.sim.serialize();
    this._backupCareer();
    const res = await this.api.saveCareer(state, this.career.revision, this._summary());
    if (res.ok) {
      this.career.revision = res.revision;
      this.mgr.career_exists = true;
    } else if (res.status === 409) {
      this.career.conflict = true;
      g.ui.hud.message('Carrière modifiée dans un autre onglet : sauvegarde serveur arrêtée (copie locale conservée).', 'danger');
    } else if (res.offline) {
      g.ui.hud.message('Hors ligne : carrière gardée dans ce navigateur, envoi à la prochaine sauvegarde.', 'warning');
    } else {
      g.ui.hud.message(errorText(res.error), 'warning');
    }
    if (reason === 'manuel' && res.ok) g.ui.hud.message('Carrière enregistrée', 'success');
    return res;
  }

  async _saveAndQuit() {
    this.app.screens.showLoading(0.5, 'Enregistrement…');
    await this._saveCareer('manuel');
    this.showScenarios();
  }

  async _closeMonth(payload) {
    const g = this.game;
    if (!g || !g.isCareer) return;
    const wasPaused = g.ui.paused;
    g.ui.paused = true;
    this.app.screens.showLoading(0.6, 'Clôture du mois…');
    const state = g.sim.serialize();
    this._backupCareer();
    let server = null, offline = false;
    if (!this.career.conflict) {
      const res = await this.api.closeMonth({
        monthIndex: this.career.monthIndex + 1, kpis: payload.kpis, state, revision: this.career.revision, summary: this._summary(),
      }, (s) => this.app.screens.showLoading(0.6, `Clôture du mois… (attente ${s} s)`));
      if (res.ok) {
        server = res;
        this.career.revision = res.revision;
        this.career.monthIndex = res.month_index;
        this.mgr.career_exists = true;
        if (res.rank > this.career.rank) { this.career.rank = res.rank; g.sim.s.rank = res.rank; g.sim.touch(); }
      } else if (res.status === 409 && res.error === 'conflit') {
        this.career.conflict = true;
        g.ui.hud.message('Carrière modifiée dans un autre onglet : sauvegarde serveur arrêtée.', 'danger');
      } else if (res.status === 409 && res.error === 'mois_invalide' && typeof res.month_index === 'number') {
        // Un mois a été clôturé hors ligne : on se recale sur le compteur du serveur pour le mois suivant.
        this.career.monthIndex = res.month_index;
        g.ui.hud.message('Ce mois n’a pas pu être compté (compteur du serveur différent) ; le suivant le sera.', 'warning');
      } else {
        offline = !!res.offline;
        if (!offline) g.ui.hud.message(errorText(res.error), 'warning');
      }
    }
    const relocateTo = server && server.new_rank ? CAREER_MAPS[server.rank] : null;
    this.ms.showMonthReport({
      data: payload, server, offline,
      onContinue: async () => {
        if (relocateTo && this.game && relocateTo !== this.game.map.code) { await this._relocate(relocateTo, server.rank); return; }
        this.app.screens.hideAll();
        if (this.game) this.game.ui.paused = wasPaused;
      },
      onQuit: () => this._saveAndQuit(),
    });
  }

  async _relocate(mapCode, rank) {
    const old = this.game;
    await this._withLoading('Nouvelle commune…', async () => {
      const map = await this._loadMap(mapCode);
      const sim = relocateCareer(old.sim, map, rank);
      await this._buildGame({ map, sim, scenario: careerScenario(mapCode), isCareer: true });
      this.game.ui.hud.message(`Promotion : votre équipe s’installe à ${map.titre || mapCode}. La moitié de la trésorerie suit.`, 'success');
      await this._saveCareer('commune');
    });
  }

  dispose() {
    this._teardownGame();
    if (this.engine) { this.engine.dispose(); this.engine = null; }
    this.app.screens.hideAll();
  }
}
