// ui/Hud.js — in-game HUD (spec §13.3): pause button, objective chip and list, feed, process track, compass,
// counters (gouttes, score, satisfaction, receipts, carried item, mission timer), fullscreen button, debug stats.
// Three-free. Built once per level; updated from bus events (text nodes) and update() (transforms only).
import { EV } from 'a3d/core/events.js';
import { h, text, icon, setHidden, setTransform, setOpacity, toggleClass, bump, pulse, nowMs } from 'a3d/ui/dom.js';
import { S, fmt, formatInt, formatPercent, formatDuration } from 'a3d/ui/strings.js';

const FEED_MAX = 3;
const FEED_LIFE_MS = 5000;
const FEED_FADE_MS = 500;
const OBJLIST_AUTO_CLOSE_MS = 8000;
const ITEM_ICONS = Object.freeze({ caisse_materiel: 'box', recu: 'receipt' });

export class Hud {
  /**
   * @param {{root:HTMLElement, bus, strings?, level:object, assists:object, input?:object,
   *          onPause?:()=>void, onFullscreen?:()=>void, isFullscreen?:()=>boolean, debug?:boolean}} opts
   */
  constructor({ root, bus, strings = S, level, assists, input = null, onPause = null, onFullscreen = null,
    isFullscreen = null, debug = false, offline = false }) {
    this.root = root;
    this.bus = bus;
    this.S = strings || S;
    this.level = level;
    this.assists = { ...(assists || {}) };
    this.input = input;
    this.onPause = onPause;
    this.onFullscreen = onFullscreen;
    this.isFullscreen = isFullscreen;
    this.debug = !!debug;
    this.offline = !!offline;
    this.hudFlags = (level && level.hud) || {};
    this.objectives = (level && Array.isArray(level.objectives)) ? level.objectives : [];
    this.doneIds = new Set();
    this.currentIndex = -1;
    this.feed = [];
    this.receiptsTotal = (level && Array.isArray(level.usagers) && level.usagers.length) || 4;
    this.receiptsGot = 0;
    this._objListOpenAt = 0;
    this._compassShown = false;
    this._compassDistAt = 0;
    this._satBand = '';
    this._build();
    this._bind();
  }

  // -------------------------------------------------------------------------------------------
  // DOM
  // -------------------------------------------------------------------------------------------

  _build() {
    const S_ = this.S;
    // Top-left: pause + objective + list + feed
    this.pauseBtn = h('button', { class: 'a3d-iconbtn a3d-iconbtn-lg a3d-hud-pause', type: 'button', 'aria-label': S_.pause,
      'data-a3d-ui': '', onclick: () => { if (this.onPause) this.onPause(); } }, icon('pause'));
    this.objIndexT = text('');
    this.objTextT = text('');
    this.objCaret = icon('chevron-down', 'a3d-objective-caret');
    this.objChip = h('button', { class: 'a3d-objective', type: 'button', 'data-a3d-ui': '', 'aria-expanded': 'false',
      'aria-label': S_.objectivesToggle, onclick: () => this.toggleObjectives() },
    h('span', { class: 'a3d-objective-head' },
      h('span', { class: 'a3d-objective-kicker' }, icon('flag'), ' ', S_.objective),
      h('span', { class: 'a3d-objective-index' }, this.objIndexT.node),
      this.objCaret),
    h('span', { class: 'a3d-objective-text' }, this.objTextT.node));

    this.objItems = [];
    const list = h('ol', { class: 'a3d-objlist-items' });
    this.objectives.forEach((o, i) => {
      const t = text(this._staticObjectiveText(o));
      const mark = h('span', { class: 'a3d-objlist-mark', 'aria-hidden': 'true' }, String(i + 1));
      const li = h('li', { class: 'a3d-objlist-item' }, mark, h('span', null, t.node));
      this.objItems.push({ li, mark, t, id: o.id });
      list.appendChild(li);
    });
    this.objList = h('div', { class: 'a3d-objlist a3d-glass', hidden: true },
      h('div', { class: 'a3d-objlist-title' }, S_.objectivesTitle), list);

    this.feedEls = [];
    const feedBox = h('div', { class: 'a3d-feed', 'aria-live': 'polite' });
    for (let i = 0; i < FEED_MAX; i++) {
      const t = text('');
      const ic = icon('circle-info');
      const el = h('div', { class: 'a3d-feed-item is-info', hidden: true }, h('span', { class: 'a3d-feed-icon' }, ic), h('span', null, t.node));
      this.feedEls.push({ el, t, ic, tone: 'info' });
      feedBox.appendChild(el);
    }
    const tl = h('div', { class: 'a3d-hud-tl' },
      h('div', { class: 'a3d-hud-row' }, this.pauseBtn, this.objChip),
      this.objList, feedBox);

    // Top-centre: process track + compass
    this.procTitleT = text('');
    this.procChips = h('ol', { class: 'a3d-process-chips' });
    this.procEl = h('div', { class: 'a3d-process a3d-glass', hidden: true },
      h('div', { class: 'a3d-process-title' }, icon('screwdriver-wrench'), ' ', this.procTitleT.node), this.procChips);
    this.procSteps = [];
    this.compassArrow = h('div', { class: 'a3d-compass-arrow', 'aria-hidden': 'true' });
    this.compassDistT = text('');
    this.compass = h('div', { class: 'a3d-compass a3d-glass', hidden: true },
      h('div', { class: 'a3d-compass-dial' }, this.compassArrow),
      h('span', { class: 'a3d-compass-dist' }, this.compassDistT.node));
    const tc = h('div', { class: 'a3d-hud-tc' }, this.procEl, this.compass);

    // Top-right: counters
    const gTotal = (this.level && Array.isArray(this.level.gouttes)) ? this.level.gouttes.length : 0;
    this.gouttesT = text(`0/${gTotal}`);
    this.gouttesEl = this._stat('a3d-stat-gouttes', 'droplet', this.S.gouttes, this.gouttesT);
    this.scoreT = text('0');
    this.scoreEl = this._stat('a3d-stat-score', 'star', this.S.score, this.scoreT);
    this.satT = text(formatPercent((this.level && this.level.satisfactionStart) || 80));
    this.satFill = h('div', { class: 'a3d-satbar-fill' });
    this.satEl = h('div', { class: 'a3d-stat a3d-stat-sat', hidden: !this.hudFlags.satisfaction, title: this.S.satisfaction },
      h('span', { class: 'a3d-stat-icon' }, icon('face-smile')),
      h('div', { class: 'a3d-satbar', 'aria-hidden': 'true' }, this.satFill),
      h('span', { class: 'a3d-stat-value' }, this.satT.node));
    this.receiptsT = text(fmt(this.S.receipts, { n: 0, t: this.receiptsTotal }));
    this.receiptsEl = this._stat('a3d-stat-receipts', 'receipt', null, this.receiptsT);
    setHidden(this.receiptsEl, !this.hudFlags.receipts);
    this.itemT = text('');
    this.itemIcon = icon('box');
    this.itemEl = h('div', { class: 'a3d-stat a3d-stat-item', hidden: true },
      h('span', { class: 'a3d-stat-icon' }, this.itemIcon), h('span', { class: 'a3d-stat-value' }, this.itemT.node));
    this.timeT = text('00:00');
    this.brokenT = text(fmt(this.S.brokenNow, { k: 0 }));
    this.missionEl = h('div', { class: 'a3d-stat a3d-stat-mission', hidden: !this.hudFlags.missionTimer },
      h('span', { class: 'a3d-stat-icon' }, icon('stopwatch')),
      h('span', { class: 'a3d-stat-value' }, this.timeT.node));
    this.brokenEl = h('div', { class: 'a3d-stat a3d-stat-broken', hidden: !this.hudFlags.missionTimer },
      h('span', { class: 'a3d-stat-icon' }, icon('triangle-exclamation')),
      h('span', { class: 'a3d-stat-value' }, this.brokenT.node));
    this.fsIcon = icon('expand');
    this.fsBtn = h('button', { class: 'a3d-iconbtn a3d-hud-fs', type: 'button', 'aria-label': this.S.fullscreen, 'data-a3d-ui': '',
      onclick: () => { if (this.onFullscreen) this.onFullscreen(); } }, this.fsIcon);
    this.offlineEl = h('div', { class: 'a3d-stat a3d-stat-offline', hidden: !this.offline, title: this.S.savedOffline },
      h('span', { class: 'a3d-stat-icon' }, icon('wifi')), h('span', { class: 'a3d-stat-value' }, this.S.offlineChip));
    const tr = h('div', { class: 'a3d-hud-tr' },
      h('div', { class: 'a3d-stats' }, this.offlineEl, this.gouttesEl, this.scoreEl, this.satEl, this.receiptsEl, this.itemEl, this.missionEl, this.brokenEl),
      this.fsBtn);

    this.debugT = text('');
    this.debugEl = h('div', { class: 'a3d-debug', hidden: !this.debug }, this.debugT.node);

    this.el = h('div', { class: 'a3d-hud-inner' }, tl, tc, tr, this.debugEl);
    this.root.insertBefore(this.el, this.root.firstChild);
    this.setFullscreenState(this.isFullscreen ? this.isFullscreen() : false);
  }

  _stat(cls, fa, title, t) {
    return h('div', { class: 'a3d-stat ' + cls, title: title || null },
      h('span', { class: 'a3d-stat-icon' }, icon(fa)), h('span', { class: 'a3d-stat-value' }, t.node));
  }

  _staticObjectiveText(o) {
    const total = (o.done && (o.done.total || o.done.count)) || 1;
    return String(o.text || '').replace('{done}', '0').replace('{total}', String(total));
  }

  // -------------------------------------------------------------------------------------------
  // Events
  // -------------------------------------------------------------------------------------------

  _bind() {
    this._offs = [];
    const on = (t, fn) => this._offs.push(this.bus.on(t, fn));
    on(EV.OBJECTIVE_CHANGED, (p) => this._objective(p));
    on(EV.OBJECTIVE_DONE, (p) => {
      if (!p) return;
      this.doneIds.add(p.id);
      this._refreshObjList();
    });
    on(EV.LEVEL_COMPLETE, () => {
      for (const o of this.objectives) this.doneIds.add(o.id);
      this.objIndexT.set('');
      this.objTextT.set(this.S.objectiveDone);
      toggleClass(this.objChip, 'is-done', true);
      this._refreshObjList();
    });
    on(EV.PROCESS_CHANGED, (p) => this._process(p));
    on(EV.GOUTTE_COLLECTED, (p) => {
      if (!p) return;
      this.gouttesT.set(`${p.count}/${p.total}`);
      bump(this.gouttesEl);
    });
    on(EV.SCORE_CHANGED, (p) => {
      if (!p) return;
      this.scoreT.set(formatInt(p.score));
      if (p.delta > 0 && p.reason !== 'start') bump(this.scoreEl);
    });
    on(EV.SATISFACTION_CHANGED, (p) => { if (p) this._satisfaction(p.value, p.delta); });
    on(EV.INVENTORY_CHANGED, (p) => this._inventory(p && p.items));
    on(EV.ITEM_RECEIVED, (p) => {
      if (!p || p.kind !== 'recu') return;
      this.receiptsGot += Math.max(1, p.count | 0);
      this.receiptsT.set(fmt(this.S.receipts, { n: Math.min(this.receiptsGot, this.receiptsTotal), t: this.receiptsTotal }));
      bump(this.receiptsEl);
    });
    on(EV.ITEM_DELIVERED, (p) => {
      if (p && p.kind === 'recu') { toggleClass(this.receiptsEl, 'is-done', true); bump(this.receiptsEl); }
    });
    on(EV.MISSION_TICK, (p) => {
      if (!p) return;
      this.timeT.set(formatDuration((p.elapsedS || 0) * 1000));
      const k = p.brokenCount | 0;
      this.brokenT.set(fmt(this.S.brokenNow, { k }));
      toggleClass(this.brokenEl, 'is-alert', k > 0);
    });
    on(EV.FEED, (p) => { if (p && p.text) this._pushFeed(p.text, p.tone || 'info'); });
    on(EV.SETTINGS_CHANGED, (p) => {
      if (p && p.assists) this.assists.objectiveArrow = !!p.assists.objectiveArrow;   // HUD-only assist: immediate
    });
    on(EV.ENGINE_STATS, (p) => {
      if (!this.debug || !p) return;
      this.debugT.set(`${p.fps} fps · ${formatInt(p.drawCalls)} appels · ${formatInt(p.triangles)} tri · ${p.tier} · ×${p.pixelRatio}`);
    });
  }

  _objective(p) {
    if (!p) return;
    const changed = p.index !== this.currentIndex;
    this.currentIndex = p.index;
    this.objIndexT.set(p.total > 1 ? `${p.index + 1}/${p.total}` : '');
    this.objTextT.set(p.text || '');
    toggleClass(this.objChip, 'is-done', false);
    const item = this.objItems[p.index];
    if (item) item.t.set(p.text || '');
    this._refreshObjList();
    if (changed) pulse(this.objChip, [{ transform: 'scale(1)', boxShadow: '0 0 0 0 rgba(56,189,248,.7)' },
      { transform: 'scale(1.06)', boxShadow: '0 0 0 10px rgba(56,189,248,0)' }, { transform: 'scale(1)' }], { duration: 650 });
  }

  _refreshObjList() {
    this.objItems.forEach((it, i) => {
      const done = this.doneIds.has(it.id);
      toggleClass(it.li, 'is-done', done);
      toggleClass(it.li, 'is-current', !done && i === this.currentIndex);
      const mark = done ? '✓' : String(i + 1);
      if (it.mark.firstChild && it.mark.firstChild.nodeValue !== mark) it.mark.firstChild.nodeValue = mark;
    });
  }

  toggleObjectives(force = null) {
    const open = force === null ? this.objList.hidden : !!force;
    setHidden(this.objList, !open);
    this.objChip.setAttribute('aria-expanded', open ? 'true' : 'false');
    toggleClass(this.objChip, 'is-open', open);
    this._objListOpenAt = open ? nowMs() : 0;
  }

  _process(p) {
    if (!p || !Array.isArray(p.steps)) return;
    if (this.procSteps.length !== p.steps.length || this.procTitleT.value !== (p.title || '')) {
      this.procTitleT.set(p.title || '');
      while (this.procChips.firstChild) this.procChips.removeChild(this.procChips.firstChild);
      this.procSteps = p.steps.map((label, i) => {
        const li = h('li', { class: 'a3d-process-chip' }, h('span', { class: 'a3d-process-dot', 'aria-hidden': 'true' }, String(i + 1)), h('span', null, label));
        this.procChips.appendChild(li);
        return li;
      });
    }
    const cur = p.current | 0;
    this.procSteps.forEach((li, i) => {
      const wasCurrent = li.classList.contains('is-current');
      toggleClass(li, 'is-done', i < cur);
      toggleClass(li, 'is-current', i === cur);
      if (i === cur && !wasCurrent) bump(li);
    });
    setHidden(this.procEl, false);
  }

  _satisfaction(value, delta) {
    const v = Math.max(0, Math.min(100, Number(value) || 0));
    this.satT.set(formatPercent(v));
    setTransform(this.satFill, `scaleX(${(v / 100).toFixed(3)})`);
    const band = v >= 60 ? 'good' : (v >= 30 ? 'mid' : 'low');
    if (band !== this._satBand) {
      for (const b of ['good', 'mid', 'low']) toggleClass(this.satEl, 'is-' + b, b === band);
      this._satBand = band;
    }
    if (delta && this.hudFlags.satisfaction) bump(this.satEl);
  }

  _inventory(items) {
    const entries = items ? Object.keys(items).filter((k) => items[k] > 0 && !(k === 'recu' && this.hudFlags.receipts)) : [];
    if (!entries.length) { setHidden(this.itemEl, true); return; }
    const kind = entries[0];
    const count = items[kind];
    const fa = 'fas fa-' + (ITEM_ICONS[kind] || 'box');
    if (this.itemIcon.className !== fa) this.itemIcon.className = fa;
    const name = this.S.items[kind] || kind;
    this.itemT.set(count > 1 ? `${name} ×${count}` : name);
    this.itemEl.title = fmt(this.S.carrying, { item: name });
    if (this.itemEl.hidden) { setHidden(this.itemEl, false); bump(this.itemEl); }
  }

  _pushFeed(msg, tone) {
    this.feed.unshift({ text: msg, tone, t: nowMs() });
    if (this.feed.length > FEED_MAX) this.feed.length = FEED_MAX;
    this._renderFeed();
    const first = this.feedEls[0];
    pulse(first.el, [{ opacity: 0, transform: 'translateX(-12px)' }, { opacity: 1, transform: 'none' }], { duration: 260, easing: 'ease-out' });
  }

  _renderFeed() {
    this.feedEls.forEach((slot, i) => {
      const m = this.feed[i];
      if (!m) { setHidden(slot.el, true); return; }
      slot.t.set(m.text);
      if (slot.tone !== m.tone) {
        slot.tone = m.tone;
        slot.el.className = 'a3d-feed-item is-' + m.tone;
        slot.ic.className = 'fas fa-' + (m.tone === 'warn' ? 'triangle-exclamation' : (m.tone === 'success' ? 'circle-check' : 'circle-info'));
      }
      setOpacity(slot.el, 1);
      setHidden(slot.el, false);
    });
  }

  setFullscreenState(on) {
    const fa = 'fas fa-' + (on ? 'compress' : 'expand');
    if (this.fsIcon.className !== fa) this.fsIcon.className = fa;
    this.fsBtn.setAttribute('aria-label', on ? this.S.exitFullscreen : this.S.fullscreen);
    this.fsBtn.title = on ? this.S.exitFullscreen : this.S.fullscreen;
  }

  // -------------------------------------------------------------------------------------------
  // Per frame
  // -------------------------------------------------------------------------------------------

  /** ctx: {cameraYaw (rad), playerPos {x,y,z}, targetPos {x,y,z}|null} */
  update(dt, ctx) {
    const now = nowMs();
    // Tab / d-pad up (frame-scoped edge, read here in update()).
    const st = this.input && this.input.state;
    if (st && st.objectivesPressed) this.toggleObjectives();
    if (this._objListOpenAt && now - this._objListOpenAt > OBJLIST_AUTO_CLOSE_MS) this.toggleObjectives(false);

    // Feed ageing.
    let expired = false;
    for (let i = 0; i < this.feed.length; i++) {
      const age = now - this.feed[i].t;
      if (age >= FEED_LIFE_MS) { expired = true; continue; }
      if (age > FEED_LIFE_MS - FEED_FADE_MS) setOpacity(this.feedEls[i].el, (FEED_LIFE_MS - age) / FEED_FADE_MS);
    }
    if (expired) {
      this.feed = this.feed.filter((m) => now - m.t < FEED_LIFE_MS);
      this._renderFeed();
    }

    // Compass.
    let show = false;
    if (this.assists.objectiveArrow && ctx && ctx.targetPos && ctx.playerPos) {
      const dx = ctx.targetPos.x - ctx.playerPos.x;
      const dz = ctx.targetPos.z - ctx.playerPos.z;
      const dist = Math.sqrt(dx * dx + dz * dz);
      if (dist > 2.5) {
        show = true;
        const yaw = ctx.cameraYaw || 0;
        const fwd = -Math.sin(yaw) * dx - Math.cos(yaw) * dz;     // d · (−sin ψ, 0, −cos ψ)
        const right = Math.cos(yaw) * dx - Math.sin(yaw) * dz;    // d · (cos ψ, 0, −sin ψ)
        const deg = Math.round(Math.atan2(right, fwd) * 180 / Math.PI);
        setTransform(this.compassArrow, `rotate(${deg}deg)`);
        if (now - this._compassDistAt > 200) {
          this._compassDistAt = now;
          this.compassDistT.set(fmt(this.S.distance, { d: formatInt(dist) }));
        }
      }
    }
    if (show !== this._compassShown) {
      this._compassShown = show;
      setHidden(this.compass, !show);
    }
  }

  setVisible(visible) {
    setHidden(this.root, !visible);
  }

  dispose() {
    for (const off of this._offs) off();
    this._offs.length = 0;
    if (this.el.parentNode) this.el.parentNode.removeChild(this.el);
  }
}
