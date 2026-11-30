// Interface en partie du mode Gestionnaire : assemble HUD, panneaux, mini-carte, conseiller et didacticiel,
// tient l'état d'interface (sélection, vitesse, pause, groupes) et fournit le gestionnaire d'intentions de RtsInput.
// Rafraîchissement des textes : au plus 10 fois par seconde ; la mini-carte aussi.
import { h, icon } from 'a3d/ui/dom.js';
import { MCONST } from 'a3d/manager/sim/constants.js';
import { MEV } from 'a3d/manager/sim/events.js';
import { contextAction } from 'a3d/manager/input/orders.js';
import { ManagerHud } from 'a3d/manager/ui/ManagerHud.js';
import { TaskPanel } from 'a3d/manager/ui/TaskPanel.js';
import { SelectionPanel } from 'a3d/manager/ui/SelectionPanel.js';
import { ShopPanel } from 'a3d/manager/ui/ShopPanel.js';
import { Dashboard } from 'a3d/manager/ui/Dashboard.js';
import { Minimap } from 'a3d/manager/ui/Minimap.js';
import { Advisor } from 'a3d/manager/ui/Advisor.js';
import { Tutorial } from 'a3d/manager/ui/Tutorial.js';
import { MS, TASK_LABEL, errorText } from 'a3d/manager/ui/strings_manager.js';

const SPEEDS = { 1: 1, 2: 2, 3: 4 };
const UI_HZ = 10;
const NIGHT_FACTOR = 4;
const CMD_TASK_TYPE = { cut: 'CUT', restore: 'RESTORE', preventive: 'PREVENTIVE' };

export class ManagerUi {
  /**
   * @param {object} o
   * @param {HTMLElement} o.root   couche HUD (els.hud)
   * @param {Simulation} o.sim
   * @param {object} o.map
   * @param {object} o.scenario
   * @param {RtsCamera} o.camera
   * @param {Picking} o.picking
   * @param {Engine} o.engine
   * @param {Overlays} o.overlays
   * @param {boolean} [o.tutorial]  didacticiel (S1)
   * @param {Function} [o.onMenu]   bouton menu (quitter, plein écran) fourni par la session
   */
  constructor({ root, sim, map, scenario, camera, picking, engine, overlays = null, tutorial = false, onMenu = null }) {
    this.sim = sim;
    this.map = map;
    this.scenario = scenario;
    this.cam = camera;
    this.picking = picking;
    this.engine = engine;
    this.overlays = overlays;
    this.selection = [];
    this.picked = null;
    this.groups = {};
    this.speed = 2;
    this.paused = false;
    this._autoPaused = false;
    this.bureauId = map.bureau.village;
    this._villages = new Map(map.villages.map((v) => [v.id, v]));
    this._ouvrages = new Map(map.ouvrages.map((o) => [o.id, o]));
    this._timer = 0;
    this._camStart = null;

    this.hud = new ManagerHud(this);
    this.tasks = new TaskPanel(this);
    this.selectionPanel = new SelectionPanel(this);
    this.shop = new ShopPanel(this);
    this.dashboard = new Dashboard(this);
    this.dashboard.onClose = () => this._autoResume();
    this.shop.onClose = () => this._autoResume();
    this.minimap = new Minimap(this, map);
    this.advisor = new Advisor(this);
    this.bubble = h('div', { class: 'a3d-m-bubble', hidden: true });
    this.bubble.addEventListener('pointerdown', (e) => e.stopPropagation());
    const menuBtn = onMenu ? h('button', { class: 'a3d-m-icon-btn a3d-m-menu', type: 'button', aria: { label: 'Menu' }, onclick: () => onMenu() }, icon('bars')) : null;
    if (menuBtn) menuBtn.addEventListener('pointerdown', (e) => e.stopPropagation());
    this.el = h('div', { class: `a3d-m-ui${onMenu ? ' has-menu' : ''}` },
      this.hud.el, menuBtn,
      h('div', { class: 'a3d-m-side' }, this.tasks.el, this.shop.el, this.dashboard.el),
      h('div', { class: 'a3d-m-left' }, this.selectionPanel.el),
      h('div', { class: 'a3d-m-corner' }, this.advisor.el, this.minimap.el),
      this.bubble);
    this.root = this.el;
    this.tutorial = new Tutorial(this, { enabled: tutorial });
    this.el.appendChild(this.tutorial.el);
    this._host = root;
    this._hostWasHidden = root.hidden;
    root.hidden = false;
    root.appendChild(this.el);

    this._offs = [
      sim.bus.on(MEV.MESSAGE, (m) => this.hud.message(m.text, m.level)),
      sim.bus.on(MEV.OUVRAGE_BROKEN, () => { this.tutorial.flags.brokenOnce = true; }),
    ];
  }

  // ------------------------------------------------------------------ accès pour les panneaux
  get view() { return this.sim.view(); }
  villageName(id) { const v = this._villages.get(id); return v ? v.nom : ''; }
  unitName(id) { const u = this.sim.s.units.find((x) => x.id === id); return u ? u.name : ''; }
  canBuild() { return this.sim.s.scenario === 'career' && (this.sim.s.rank || 1) >= 3; }
  confirm(msg) { try { return window.confirm(msg); } catch (_) { return false; } }

  taskLabel(t) {
    const base = TASK_LABEL[t.type] || t.type;
    if (t.ouvrage) { const o = this._ouvrages.get(t.ouvrage); return `${base} : ${o ? o.nom : t.ouvrage}`; }
    if (t.type === 'DEPOSIT' && t.unit) return `${base} (${this.unitName(t.unit)})`;
    const v = this.villageName(t.village);
    return v ? `${base} à ${v}` : base;
  }

  taskPos(t) {
    if (t.ouvrage) { const o = this._ouvrages.get(t.ouvrage); if (o) return o; }
    if (t.type === 'DEPOSIT' && t.unit) { const u = this.sim.s.units.find((x) => x.id === t.unit); if (u) return u; }
    return this._villages.get(t.village) || null;
  }

  // ------------------------------------------------------------------ actions
  /** Envoie une commande à la simulation ; affiche le refus éventuel. */
  command(cmd, label = null) {
    const r = this.sim.command({ source: 'player', ...cmd });
    if (r.ok) {
      if (label) this.hud.message(label, 'success');
      this._trackCommand(cmd);
      this._refreshSoon();
    } else {
      this.hud.message(errorText(r.error), 'warning');
    }
    return r;
  }

  _trackCommand(cmd) {
    const f = this.tutorial.flags;
    let type = CMD_TASK_TYPE[cmd.type] || null;
    if ((cmd.type === 'assign' || cmd.type === 'sendNearest') && cmd.taskId) {
      const t = this.sim.s.tasks.find((x) => x.id === cmd.taskId);
      if (t) type = t.type;
    }
    if (cmd.type === 'validate') f.validatedOnce = true;
    if (type) {
      f.cmdTypes.add(type);
      if (type === 'COLLECT' && this.sim.time.day >= 12) f.collectAfter12 = true;
    }
  }

  select(ids, focus = false) {
    this.selection = ids.filter((id) => this.sim.s.units.some((u) => u.id === id && !u.removed));
    if (this.selection.length) this.picked = null;
    if (this.overlays) this.overlays.setSelection(this.selection);
    for (const id of this.selection) {
      const u = this.sim.s.units.find((x) => x.id === id);
      if (u) this.tutorial.flags.selectedRoles.add(u.role);
    }
    if (focus && this.selection.length === 1) {
      const u = this.sim.s.units.find((x) => x.id === this.selection[0]);
      if (u) this.focus(u.x, u.z);
    }
    this._refreshSoon();
  }

  clearSelection() { this.selection = []; this.picked = null; if (this.overlays) this.overlays.setSelection([]); }

  pickOuvrage(id) {
    const index = this.sim.s.ouvrages.findIndex((o) => o.id === id);
    if (index >= 0) { this.clearSelection(); this.picked = { kind: 'ouvrage', id, index }; this._refreshSoon(); }
  }

  focus(x, z, dist = null, instant = false) {
    if (instant) { this.cam.goal.x = x; this.cam.goal.z = z; this.cam._clampGoal(); this.cam._focus = null; return; }
    this.cam.focus(x, z, dist);
  }

  focusTask(t) { const p = this.taskPos(t); if (p) this.focus(p.x, p.z); }

  setSpeed(n) { this.speed = SPEEDS[n] || 2; if (this.paused) this.paused = false; this._autoPaused = false; this._refreshSoon(); }

  togglePause() {
    this.paused = !this.paused;
    this._autoPaused = false;
    if (this.paused) this.tutorial.flags.pausedOnce = true;
    this._refreshSoon();
  }

  _autoPause() { if (!this.paused) { this.paused = true; this._autoPaused = true; } }
  _autoResume() { if (this._autoPaused && !this.dashboard.open && !this.shop.open) { this.paused = false; this._autoPaused = false; } }

  openPanel(name, opts = {}) {
    const panels = { tasks: this.tasks, shop: this.shop, dashboard: this.dashboard };
    const p = panels[name];
    if (!p) return;
    if (name === 'shop' && opts.tab) { this.shop.setTab(opts.tab, opts); this.shop.show(); }
    else p.toggle();
    for (const [k, other] of Object.entries(panels)) if (k !== name && other.open) other.el.hidden = true;
    if (p.open && (name === 'dashboard' || name === 'shop')) this._autoPause();
    if (!p.open) this._autoResume();
    if (name === 'dashboard' && p.open) this.tutorial.flags.dashboardOpened = true;
    this._refreshSoon();
  }

  /** F : tâche choisie dans la fiche, sinon la plus prioritaire non assignée. */
  sendNearestTop() {
    const open = this.sim.view().tasks.filter((t) => !t.removed && !t.assigned.length && t.type !== 'DEPOSIT');
    if (!open.length) { this.hud.message(MS.noTasks, 'info'); return; }
    let t = null;
    if (this.picked && this.picked.kind === 'ouvrage') t = open.find((x) => x.ouvrage === this.picked.id) || null;
    if (!t && this.picked && this.picked.kind === 'village') t = open.find((x) => x.village === this.picked.id) || null;
    if (!t) t = open.sort((a, b) => b.priority - a.priority)[0];
    this.command({ type: 'sendNearest', taskId: t.id }, `${MS.nearest} : ${this.taskLabel(t)}`);
  }

  _showBubble(action, x, y) {
    this.bubble.replaceChildren(
      h('button', { class: 'a3d-btn a3d-btn-sm a3d-btn-primary', type: 'button', onclick: () => { this.bubble.hidden = true; this.command(action.cmd, action.label); } },
        icon('check'), ` ${action.label}`),
      h('button', { class: 'a3d-m-icon-btn', type: 'button', aria: { label: MS.close }, onclick: () => { this.bubble.hidden = true; } }, icon('xmark')));
    const W = this.engine.width, H = this.engine.height;
    this.bubble.style.transform = `translate(${Math.round(Math.min(Math.max(8, x - 80), W - 220))}px, ${Math.round(Math.min(Math.max(60, y - 70), H - 120))}px)`;
    this.bubble.hidden = false;
  }

  // ------------------------------------------------------------------ intentions de RtsInput
  get handler() {
    if (this._handler) return this._handler;
    this._handler = {
      onSelect: (ids, add) => this.select(add ? [...new Set([...this.selection, ...ids])] : ids),
      onPick: (target) => {
        this.bubble.hidden = true;
        if (!target || target.kind === 'ground') { this.clearSelection(); return; }
        this.selection = [];
        if (this.overlays) this.overlays.setSelection([]);
        this.picked = target;
        this._refreshSoon();
      },
      onOrder: (target, opts = {}) => {
        if (!this.selection.length) { this._handler.onPick(target); return; }
        const action = contextAction(this.sim, this.selection, target, this.picking, this.sim.view());
        if (!action) return;
        if (opts.touch) { this._showBubble(action, opts.x || 0, opts.y || 0); return; }
        this.command({ ...action.cmd, queue: !!opts.queue }, action.label);
      },
      onLongPress: (target) => { this.bubble.hidden = true; if (target && target.kind !== 'ground') { this.selection = []; this.picked = target; this._refreshSoon(); } },
      onSpeed: (n) => this.setSpeed(n),
      onPause: () => this.togglePause(),
      onBureau: () => { const b = this._villages.get(this.bureauId); if (b) this.focus(b.x, b.z, 140); },
      onGroupStore: (n) => { this.groups[n] = this.selection.slice(); this.hud.message(`Groupe ${n} mémorisé`, 'info'); },
      onGroupRecall: (n) => { if (this.groups[n]) this.select(this.groups[n], true); },
      onKey: (code, e) => {
        switch (code) {
          case 'Escape':
            if (this.dashboard.open || this.shop.open || this.tasks.open) { this.dashboard.close(); this.shop.close(); this.tasks.close(); }
            else this.clearSelection();
            this.bubble.hidden = true;
            break;
          case 'Tab': if (e) e.preventDefault(); this.openPanel('dashboard'); break;
          case 'KeyT': this.openPanel('tasks'); break;
          case 'KeyB': this.openPanel('shop'); break;
          case 'KeyF': this.sendNearestTop(); break;
          case 'KeyG': this.advisor.apply(); break;
          default: break;
        }
      },
    };
    return this._handler;
  }

  // ------------------------------------------------------------------ temps
  /** Facteur de temps de la simulation pour cette image (0 en pause). */
  timeScale() {
    if (this.paused || this.sim.isFinished()) return 0;
    let k = this.speed;
    const s = this.sim.s;
    if (s.policies.nuitRapide) {
      const hr = this.sim.time.hour;
      if (hr < MCONST.WORK_START_H || hr >= MCONST.WORK_END_H) {
        let busy = false;
        for (const u of s.units) if (!u.removed && (u.path || u.state === 'working')) { busy = true; break; }
        if (!busy) k = Math.max(k, NIGHT_FACTOR);
      }
    }
    return k;
  }

  _refreshSoon() { this._timer = 0; }

  _cameraFrame() {
    const W = this.engine.width, H = this.engine.height;
    const out = [];
    for (const [x, y] of [[0, 0], [W, 0], [W, H], [0, H]]) {
      const g = this.picking.ground(x, y);
      if (!g) return null;
      out.push([g.x, g.z]);
    }
    return out;
  }

  /** À appeler à chaque image (temps réel). */
  update(dt) {
    if (!this._camStart) this._camStart = { x: this.cam.goal.x, z: this.cam.goal.z, dist: this.cam.goal.dist };
    this._timer -= dt;
    if (this._timer > 0) return;
    const elapsed = 1 / UI_HZ - this._timer;
    this._timer = 1 / UI_HZ;
    const view = this.sim.view();
    const kpis = this.sim.kpis();
    const f = this.tutorial.flags;
    const c0 = this._camStart, g = this.cam.goal;
    if (Math.hypot(g.x - c0.x, g.z - c0.z) > 20) f.camMoved = true;
    if (Math.abs(g.dist - c0.dist) > 15) f.camZoomed = true;
    if (!f.collectedOnce && this.sim.s.units.some((u) => !u.removed && u.cash > 0)) f.collectedOnce = true;
    if (!f.depositedOnce && this.sim.s.stats.deposits > 0) f.depositedOnce = true;
    if (!f.validatedOnce && this.sim.s.stats.validated > 0) f.validatedOnce = true;

    this.hud.update(view, kpis, Math.min(1, elapsed));
    this.tasks.update(view);
    this.selectionPanel.update(view);
    this.shop.update(view);
    this.dashboard.update(view, kpis);
    this.advisor.update(view);
    const anyPanel = this.tasks.open || this.shop.open || this.dashboard.open || this.selectionPanel.open;
    if (anyPanel !== this._anyPanel) { this._anyPanel = anyPanel; this.el.classList.toggle('has-panel', anyPanel); }
    this.minimap.update(view, this._cameraFrame());
    this.tutorial.update(view);
  }

  dispose() {
    for (const off of this._offs) if (typeof off === 'function') off();
    this.el.remove();
    if (this._host) this._host.hidden = this._hostWasHidden;
  }
}
