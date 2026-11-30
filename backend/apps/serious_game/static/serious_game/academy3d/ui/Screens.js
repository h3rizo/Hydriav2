// ui/Screens.js — start, onboarding, level select, loading, level complete and fallback screens (spec §13.2).
// Three-free. Screens are rebuilt on each show (discrete); the loading bar and the save status update through
// text nodes and transforms. Keyboard arrows and a gamepad are supported when no game session drives navigation.
import { h, text, icon, clear, setHidden, setTransform, toggleClass, focusPrimary, navigate, isCoarsePointer,
  isReducedMotion, pulse } from 'a3d/ui/dom.js';
import { S, fmt, formatInt, formatPercent, formatDuration } from 'a3d/ui/strings.js';
import { deviceTip } from 'a3d/ui/glyphs.js';

const LEVEL_ICONS = ['faucet-drip', 'screwdriver-wrench', 'coins', 'building-columns'];
const STAR_DELAY_MS = 400;

function popcount(m) {
  let n = 0;
  for (let i = 0; i < 3; i++) if (m & (1 << i)) n++;
  return n;
}

export class Screens {
  /** @param {{root:HTMLElement, bus, bootstrap:object, strings?, audio?, speech?, levelsMeta:Array}} opts */
  constructor({ root, bus, bootstrap, strings = S, audio = null, speech = null, levelsMeta = [] }) {
    this.root = root;
    this.bus = bus;
    this.bootstrap = bootstrap || {};
    this.S = strings || S;
    this.audio = audio;
    this.speech = speech;
    this.levelsMeta = levelsMeta;
    this.host = h('div', { class: 'a3d-screen-host' });
    root.appendChild(this.host);
    this.current = null;        // {name, el, onBack}
    this.notices = [];
    this.externalNav = false;
    this._timers = [];
    this._loading = null;
    this._padPrev = new Map();
    this._padRaf = 0;
    this._onKey = (e) => this._keyNav(e);
    window.addEventListener('keydown', this._onKey);
  }

  // -------------------------------------------------------------------------------------------
  // Plumbing
  // -------------------------------------------------------------------------------------------

  _show(name, el, { onBack = null, focus = true } = {}) {
    this._clearTimers();
    clear(this.host);
    this._loading = null;
    el.setAttribute('data-a3d-ui', '');   // touches on menus never reach the joystick / camera
    this.host.appendChild(el);
    this.current = { name, el, onBack };
    toggleClass(this.root, 'has-screen', true);
    if (focus && !isCoarsePointer()) setTimeout(() => { if (this.current && this.current.el === el) focusPrimary(el); }, 30);
    this._ensurePadLoop();
    return el;
  }

  hideAll() {
    this._clearTimers();
    if (this.speech) this.speech.cancel();
    clear(this.host);
    this.current = null;
    this._loading = null;
    toggleClass(this.root, 'has-screen', false);
  }

  isVisible() {
    return !!this.current;
  }

  get name() {
    return this.current ? this.current.name : null;
  }

  _timer(fn, ms) {
    const id = setTimeout(() => {
      this._timers = this._timers.filter((t) => t !== id);
      fn();
    }, ms);
    this._timers.push(id);
    return id;
  }

  _clearTimers() {
    for (const id of this._timers) clearTimeout(id);
    this._timers.length = 0;
  }

  /** When a GameSession polls the InputManager, it drives handleNav() itself. */
  setExternalNav(on) {
    this.externalNav = !!on;
    if (!on) this._ensurePadLoop();
  }

  /** nav: {up, down, left, right, confirm, back}. */
  handleNav(nav) {
    if (!this.current || !nav) return;
    if (nav.back && this.current.onBack) { this.current.onBack(); return; }
    navigate(this.current.el, nav);
  }

  _keyNav(e) {
    if (this.externalNav || !this.current || e.defaultPrevented || e.ctrlKey || e.altKey || e.metaKey) return;
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    const nav = { up: e.key === 'ArrowUp', down: e.key === 'ArrowDown', left: e.key === 'ArrowLeft', right: e.key === 'ArrowRight',
      back: e.key === 'Escape', confirm: false };
    if (!(nav.up || nav.down || nav.left || nav.right || nav.back)) return;
    e.preventDefault();
    this.handleNav(nav);
  }

  _ensurePadLoop() {
    if (this._padRaf || this.externalNav || !this.current) return;
    if (!globalThis.navigator || typeof navigator.getGamepads !== 'function') return;
    const loop = () => {
      this._padRaf = 0;
      if (this.externalNav || !this.current) return;
      this._pollPads();
      this._padRaf = requestAnimationFrame(loop);
    };
    this._padRaf = requestAnimationFrame(loop);
  }

  _pollPads() {
    let pads = [];
    try { pads = navigator.getGamepads() || []; } catch (_) { return; }
    const nav = { up: false, down: false, left: false, right: false, confirm: false, back: false };
    let any = false;
    for (const gp of pads) {
      if (!gp || !gp.connected) continue;
      const prev = this._padPrev.get(gp.index) || {};
      const b = (i) => !!(gp.buttons[i] && gp.buttons[i].pressed);
      const ay = gp.axes[1] || 0, ax = gp.axes[0] || 0;
      const cur = {
        up: b(12) || ay < -0.6, down: b(13) || ay > 0.6, left: b(14) || ax < -0.6, right: b(15) || ax > 0.6,
        confirm: b(0), back: b(1),
      };
      for (const k of Object.keys(cur)) if (cur[k] && !prev[k]) { nav[k] = true; any = true; }
      this._padPrev.set(gp.index, cur);
    }
    if (any) this.handleNav(nav);
  }

  // -------------------------------------------------------------------------------------------
  // Notices (start screen banners)
  // -------------------------------------------------------------------------------------------

  addNotice(message, tone = 'info') {
    if (this.notices.some((n) => n.text === message)) return;
    this.notices.push({ text: message, tone });
    if (this.current && this.current.name === 'start' && this._noticeBox) this._renderNotices();
  }

  _renderNotices() {
    clear(this._noticeBox);
    for (const n of this.notices) {
      this._noticeBox.appendChild(h('div', { class: 'a3d-notice is-' + n.tone, role: 'status' },
        icon(n.tone === 'warn' ? 'triangle-exclamation' : (n.tone === 'success' ? 'circle-check' : 'circle-info')), ' ', n.text));
    }
  }

  // -------------------------------------------------------------------------------------------
  // Start
  // -------------------------------------------------------------------------------------------

  showStart({ onPlay, onFullscreen, device = 'kbm', totalStars = 0, maxStars = 12, canFullscreen = true } = {}) {
    const urls = this.bootstrap.urls || {};
    const name = this.bootstrap.user && this.bootstrap.user.display_name;
    this._noticeBox = h('div', { class: 'a3d-notices' });
    this._renderNotices();
    const play = h('button', { class: 'a3d-btn a3d-btn-primary a3d-btn-xl a3d-start-play', type: 'button', 'data-a3d-primary': '',
      onclick: () => onPlay && onPlay() }, icon('play'), ' ', this.S.play);
    const fs = canFullscreen ? h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-lg', type: 'button',
      onclick: () => onFullscreen && onFullscreen() }, icon('expand'), ' ', this.S.fullscreen) : null;
    const el = h('section', { class: 'a3d-screen is-scenic a3d-start', 'aria-labelledby': 'a3d-start-title' },
      scenic(),
      h('div', { class: 'a3d-start-card a3d-panel a3d-panel-hero' },
        h('div', { class: 'a3d-logo', 'aria-hidden': 'true' }, icon('droplet')),
        h('p', { class: 'a3d-kicker' }, this.S.appKicker),
        h('h1', { class: 'a3d-title-xl', id: 'a3d-start-title' }, this.S.appTitle),
        h('p', { class: 'a3d-subtitle' }, this.S.startSubtitle),
        h('div', { class: 'a3d-start-meta' },
          name ? h('span', { class: 'a3d-chip' }, icon('hand'), ' ', fmt(this.S.greeting, { name })) : null,
          h('span', { class: 'a3d-chip a3d-chip-star' }, icon('star'), ' ', fmt(this.S.starsTotal, { n: totalStars, max: maxStars }))),
        this._noticeBox,
        h('div', { class: 'a3d-actions a3d-actions-center' }, play, fs),
        h('p', { class: 'a3d-tip' }, icon(device === 'touch' ? 'hand-pointer' : (device === 'pad' ? 'gamepad' : 'keyboard')), ' ', deviceTip(device)),
        h('div', { class: 'a3d-links' },
          urls.simulation ? h('a', { class: 'a3d-link', href: urls.simulation }, icon('map'), ' ', this.S.version2d) : null,
          urls.home ? h('a', { class: 'a3d-link', href: urls.home }, icon('graduation-cap'), ' ', this.S.backAcademy) : null)));
    return this._show('start', el);
  }

  // -------------------------------------------------------------------------------------------
  // Onboarding
  // -------------------------------------------------------------------------------------------

  showOnboarding(onPick, suggested = null) {
    const choices = [
      { p: 'debutant', label: this.S.onbNever, sub: this.S.onbNeverSub, fa: 'seedling' },
      { p: 'occasionnel', label: this.S.onbSome, sub: this.S.onbSomeSub, fa: 'person-walking' },
      { p: 'joueur', label: this.S.onbOften, sub: this.S.onbOftenSub, fa: 'gamepad' },
    ];
    const grid = h('div', { class: 'a3d-choice-grid' });
    for (const c of choices) {
      grid.appendChild(h('button', {
        class: 'a3d-choice is-' + c.p, type: 'button', 'data-a3d-primary': c.p === (suggested || 'debutant') ? '' : null,
        onclick: () => { if (this.audio) this.audio.play('ui'); onPick && onPick(c.p); },
      },
      h('span', { class: 'a3d-choice-icon', 'aria-hidden': 'true' }, icon(c.fa)),
      h('span', { class: 'a3d-choice-label' }, c.label),
      h('span', { class: 'a3d-choice-sub' }, c.sub)));
    }
    const el = h('section', { class: 'a3d-screen is-scenic a3d-onboarding', 'aria-labelledby': 'a3d-onb-title' },
      scenic(),
      h('div', { class: 'a3d-panel a3d-panel-wide' },
        h('div', { class: 'a3d-onb-koto', 'aria-hidden': 'true' }, icon('user-gear')),
        h('h2', { class: 'a3d-title-lg', id: 'a3d-onb-title' }, this.S.onboardingTitle),
        grid,
        h('p', { class: 'a3d-note' }, icon('circle-info'), ' ', this.S.onboardingNote)));
    return this._show('onboarding', el);
  }

  // -------------------------------------------------------------------------------------------
  // Level select
  // -------------------------------------------------------------------------------------------

  /**
   * best: {"0": {stars_mask, best_time_ms, best_score, completed}}; sessionUnlocked: Set of indices unlocked by an
   * offline completion during this page session.
   */
  showLevelSelect({ best = {}, unlockAll = false, sessionUnlocked = null, onPick, onBack } = {}) {
    const metas = this.levelsMeta;
    let total = 0;
    for (const m of metas) total += popcount((best[String(m.index)] || {}).stars_mask | 0);
    const grid = h('div', { class: 'a3d-level-grid' });
    let firstPlayable = null;
    let lastUnlocked = null;
    metas.forEach((m) => {
      const b = best[String(m.index)] || {};
      const prev = best[String(m.index - 1)] || {};
      const sessionOk = !!(sessionUnlocked && sessionUnlocked.has(m.index));
      const unlocked = m.index === 0 || !!(prev.stars_mask & 1) || unlockAll || sessionOk;
      const mask = b.stars_mask | 0;
      const stars = h('div', { class: 'a3d-level-stars', 'aria-label': `${popcount(mask)}/3` });
      const labels = [this.S.star1Label, this.S.star2Label, m.s3Label];
      for (let i = 0; i < 3; i++) {
        const on = !!(mask & (1 << i));
        stars.appendChild(h('span', { class: 'a3d-star' + (on ? ' is-on' : ''), title: fmt(this.S.starOf, { n: i + 1, label: labels[i] }) },
          icon('star')));
      }
      const meta = h('div', { class: 'a3d-level-meta' },
        h('span', null, icon('clock'), ' ', m.durationLabel || ''),
        h('span', null, icon('droplet'), ' ', String(m.gouttes)),
        b.best_time_ms ? h('span', null, icon('stopwatch'), ' ', formatDuration(b.best_time_ms)) : null);
      const body = h('div', { class: 'a3d-level-body' },
        h('p', { class: 'a3d-level-kicker' }, fmt(this.S.levelLabel, { n: m.index + 1 }), m.place ? ` · ${m.place}` : ''),
        h('h3', { class: 'a3d-level-title' }, m.title),
        h('p', { class: 'a3d-level-desc' }, m.description || ''),
        meta,
        sessionOk && !unlockAll && !(prev.stars_mask & 1) && m.index > 0 ? h('p', { class: 'a3d-level-note' }, icon('wifi'), ' ', this.S.sessionUnlockNote) : null);
      const thumb = h('div', { class: 'a3d-level-thumb is-l' + m.index, 'aria-hidden': 'true' },
        h('span', { class: 'a3d-level-num' }, String(m.index + 1)), icon(LEVEL_ICONS[m.index] || 'droplet'));
      let card;
      if (unlocked) {
        card = h('button', { class: 'a3d-level-card', type: 'button', onclick: () => { if (this.audio) this.audio.play('ui'); onPick && onPick(m.index); } },
          thumb, body, h('div', { class: 'a3d-level-foot' }, stars,
            h('span', { class: 'a3d-level-go' }, mask & 1 ? this.S.levelReplay : this.S.levelPlay, ' ', icon('arrow-right'))));
        if (!firstPlayable && !(mask & 1)) firstPlayable = card;   // first level not finished yet
        lastUnlocked = card;
      } else {
        card = h('div', { class: 'a3d-level-card is-locked', 'aria-disabled': 'true' },
          thumb, body,
          h('div', { class: 'a3d-level-lock' }, icon('lock'), h('span', null, this.S.levelLocked)));
      }
      grid.appendChild(card);
    });
    const primary = firstPlayable || lastUnlocked;
    if (primary) primary.setAttribute('data-a3d-primary', '');
    const el = h('section', { class: 'a3d-screen is-scenic a3d-levels', 'aria-labelledby': 'a3d-levels-title' },
      scenic(),
      h('div', { class: 'a3d-levels-wrap' },
        h('header', { class: 'a3d-levels-head' },
          onBack ? h('button', { class: 'a3d-iconbtn', type: 'button', 'aria-label': this.S.back, onclick: () => onBack() }, icon('arrow-left')) : null,
          h('h2', { class: 'a3d-title-lg', id: 'a3d-levels-title' }, this.S.levelSelectTitle),
          h('span', { class: 'a3d-chip a3d-chip-star' }, icon('star'), ' ', fmt(this.S.starsTotal, { n: total, max: metas.length * 3 }))),
        grid));
    return this._show('levels', el, { onBack });
  }

  // -------------------------------------------------------------------------------------------
  // Loading
  // -------------------------------------------------------------------------------------------

  showLoading(progress01 = 0, label = null, { offline = false } = {}) {
    if (!this._loading) {
      const labelT = text(label || this.S.loading);
      const pctT = text('0 %');
      const fill = h('div', { class: 'a3d-bar-fill' });
      const offlineEl = h('p', { class: 'a3d-notice is-warn', hidden: true }, icon('wifi'), ' ', this.S.loadingOffline);
      const tips = this.S.loadingTips;
      const el = h('section', { class: 'a3d-screen is-scenic a3d-loading', 'aria-busy': 'true', 'aria-live': 'polite' },
        scenic(),
        h('div', { class: 'a3d-panel a3d-loading-card' },
          h('div', { class: 'a3d-loader', 'aria-hidden': 'true' }, h('span', { class: 'a3d-loader-drop' }), h('span', { class: 'a3d-loader-ring' })),
          h('h2', { class: 'a3d-title-md' }, labelT.node),
          h('div', { class: 'a3d-bar', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100' }, fill),
          h('span', { class: 'a3d-bar-pct' }, pctT.node),
          offlineEl,
          h('p', { class: 'a3d-tip' }, icon('lightbulb'), ' ', tips[Math.floor(Math.random() * tips.length)])));
      this._show('loading', el, { focus: false });
      this._loading = { el, labelT, pctT, fill, offlineEl, bar: el.querySelector('.a3d-bar') };
    }
    const L = this._loading;
    const p = Math.max(0, Math.min(1, Number(progress01) || 0));
    if (label) L.labelT.set(label);
    L.pctT.set(formatPercent(p * 100));
    setTransform(L.fill, `scaleX(${p.toFixed(3)})`);
    L.bar.setAttribute('aria-valuenow', String(Math.round(p * 100)));
    if (offline) setHidden(L.offlineEl, false);
  }

  // -------------------------------------------------------------------------------------------
  // Level complete
  // -------------------------------------------------------------------------------------------

  /**
   * Shows the complete screen in its « Enregistrement… » state and returns a handle:
   *   handle.update({server, state, reason})  state: 'saving'|'ok'|'already'|'offline'|'pending'|'rejected'|'error'
   * level: level data (title, ficheReflexe, stars.s3Label); prevBestMask: best stars before this run.
   */
  showComplete({ summary, server = null, offline = false, level, prevBestMask = 0, hasNext = false,
    onNext, onReplay, onSelect, onHome } = {}) {
    const S_ = this.S;
    const clientStars = (summary && summary.starsClient) || [true, false, false];
    let mask = 0;
    clientStars.forEach((b, i) => { if (b) mask |= 1 << i; });
    const state = { mask, newMask: 0, filled: 0, starsDone: false };

    // Stars
    const starLabels = [S_.star1Label, S_.star2Label, (level && level.stars && level.stars.s3Label) || ''];
    const starEls = [];
    const starRow = h('div', { class: 'a3d-bigstars' });
    for (let i = 0; i < 3; i++) {
      const badge = h('span', { class: 'a3d-bigstar-new', hidden: true }, S_.newStar);
      const el = h('div', { class: 'a3d-bigstar is-s' + (i + 1), title: starLabels[i] },
        h('span', { class: 'a3d-bigstar-icon' }, icon('star')), badge,
        h('span', { class: 'a3d-bigstar-label' }, starLabels[i]));
      starEls.push({ el, badge });
      starRow.appendChild(el);
    }

    // Stats
    const statTile = (fa, label, value) => h('div', { class: 'a3d-stattile' },
      h('span', { class: 'a3d-stattile-icon' }, icon(fa)),
      h('span', { class: 'a3d-stattile-value' }, value),
      h('span', { class: 'a3d-stattile-label' }, label));
    const sm = summary || {};
    const stats = h('div', { class: 'a3d-statgrid' },
      statTile('droplet', S_.statGouttes, fmt(S_.statGouttesValue, { g: sm.gouttes | 0, t: sm.gouttesTotal | 0 })),
      statTile('stopwatch', S_.statTime, formatDuration(sm.durationMs)),
      statTile('arrow-down', S_.statFalls, formatInt(sm.falls | 0)),
      statTile('star', S_.statScore, formatInt(sm.scoreClient | 0)));

    // XP card (filled on server response)
    const xpT = text('');
    const xpDetailT = text('');
    const lvlT = text('');
    const lvlPctT = text('');
    const lvlNextT = text('');
    const lvlFill = h('div', { class: 'a3d-bar-fill' });
    const xpCard = h('div', { class: 'a3d-xpcard', hidden: true },
      h('div', { class: 'a3d-xp-head' },
        h('span', { class: 'a3d-xp-gain' }, icon('bolt'), ' ', xpT.node),
        h('span', { class: 'a3d-xp-detail' }, xpDetailT.node)),
      h('div', { class: 'a3d-xp-level' },
        h('span', { class: 'a3d-xp-lvl' }, lvlT.node),
        h('div', { class: 'a3d-bar a3d-bar-sm' }, lvlFill),
        h('span', { class: 'a3d-xp-pct' }, lvlPctT.node)),
      h('p', { class: 'a3d-xp-next' }, lvlNextT.node));
    const badgesEl = h('div', { class: 'a3d-badges', hidden: true });

    // Save status
    const saveIcon = icon('spinner', 'fa-spin');
    const saveT = text(S_.saving);
    const saveEl = h('div', { class: 'a3d-save is-saving', role: 'status', 'aria-live': 'polite' }, saveIcon, ' ', saveT.node);

    // Fiche réflexe
    const rules = (level && Array.isArray(level.ficheReflexe)) ? level.ficheReflexe : [];
    const listenT = text(S_.ficheListen);
    const listen = (this.speech && this.speech.available() && rules.length) ? h('button', {
      class: 'a3d-btn a3d-btn-ghost a3d-btn-sm', type: 'button',
      onclick: () => {
        if (this.speech.speaking()) { this.speech.cancel(); listenT.set(S_.ficheListen); return; }
        listenT.set(S_.quizStop);
        this.speech.speak(`${S_.ficheTitle}. ` + rules.map((r, i) => `${i + 1}. ${r}`).join(' '), () => listenT.set(S_.ficheListen));
      },
    }, icon('volume-high'), ' ', listenT.node) : null;
    const fiche = h('div', { class: 'a3d-fiche' },
      h('div', { class: 'a3d-fiche-head' }, h('h3', { class: 'a3d-title-sm' }, icon('clipboard-check'), ' ', S_.ficheTitle), listen),
      h('ol', { class: 'a3d-fiche-list' }, rules.map((r) => h('li', null, r))));

    // Actions
    const next = hasNext ? h('button', { class: 'a3d-btn a3d-btn-primary a3d-btn-lg', type: 'button', 'data-a3d-primary': '',
      onclick: () => { if (this.audio) this.audio.play('ui'); onNext && onNext(); } }, S_.nextLevel, ' ', icon('arrow-right')) : null;
    const replay = h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-lg', type: 'button', 'data-a3d-primary': hasNext ? null : '',
      onclick: () => { if (this.audio) this.audio.play('ui'); onReplay && onReplay(); } }, icon('rotate-right'), ' ', S_.replay);
    const select = h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-lg', type: 'button',
      onclick: () => { if (this.audio) this.audio.play('ui'); onSelect && onSelect(); } }, icon('table-cells-large'), ' ', S_.chooseLevel);
    const homeUrl = this.bootstrap.urls && this.bootstrap.urls.home;
    const home = homeUrl ? h('a', { class: 'a3d-btn a3d-btn-link', href: homeUrl, onclick: () => { if (onHome) onHome(); } },
      icon('graduation-cap'), ' ', S_.backAcademy) : null;

    const el = h('section', { class: 'a3d-screen is-overlay a3d-complete', 'aria-labelledby': 'a3d-complete-title' },
      h('div', { class: 'a3d-panel a3d-complete-panel' },
        h('div', { class: 'a3d-complete-hero' },
          h('div', { class: 'a3d-complete-rays', 'aria-hidden': 'true' }),
          h('p', { class: 'a3d-kicker' }, (level && level.title) || ''),
          h('h2', { class: 'a3d-title-xl', id: 'a3d-complete-title' }, S_.completeTitle),
          starRow,
          !hasNext && level && level.index === this.levelsMeta.length - 1 ? h('p', { class: 'a3d-complete-final' }, icon('trophy'), ' ', S_.allLevelsDone) : null),
        h('div', { class: 'a3d-complete-grid' },
          h('div', { class: 'a3d-complete-col' }, stats, xpCard, badgesEl, saveEl),
          h('div', { class: 'a3d-complete-col' }, fiche)),
        h('div', { class: 'a3d-actions a3d-actions-center a3d-complete-actions' }, next, replay, select, home)));
    this._show('complete', el);

    // Star animation: one by one, 0.4 s each, with the star SFX.
    const reduced = isReducedMotion(this.root);
    const fill = (i) => {
      state.filled = i + 1;
      const on = !!(state.mask & (1 << i));
      toggleClass(starEls[i].el, 'is-on', on);
      if (on) {
        if (this.audio) this.audio.play('star', { index: i });
        pulse(starEls[i].el.firstChild, [{ transform: 'scale(.3) rotate(-40deg)', opacity: 0 }, { transform: 'scale(1.25) rotate(8deg)', opacity: 1 }, { transform: 'scale(1)' }], { duration: 420 });
      }
      syncNew(i);
      if (i === 2) state.starsDone = true;
    };
    const syncNew = (i) => {
      const isNew = !!(state.newMask & (1 << i)) && i < state.filled;
      if (isNew && starEls[i].badge.hidden) {
        setHidden(starEls[i].badge, false);
        pulse(starEls[i].badge, [{ transform: 'translateY(6px)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 300 });
      }
    };
    if (reduced) { for (let i = 0; i < 3; i++) fill(i); }
    else for (let i = 0; i < 3; i++) this._timer(() => fill(i), 350 + i * STAR_DELAY_MS);

    const handle = {
      update: ({ server: srv = null, state: st = 'saving', reason = '' } = {}) => {
        if (!this.current || this.current.el !== el) return;
        const status = {
          saving: ['spinner', S_.saving, 'is-saving'],
          ok: ['circle-check', S_.savedOk, 'is-ok'],
          already: ['circle-check', S_.savedAlready, 'is-ok'],
          offline: ['wifi', S_.savedOffline, 'is-warn'],
          pending: ['cloud-arrow-up', S_.savedPending, 'is-warn'],
          rejected: ['circle-xmark', fmt(S_.savedRejected, { reason: S_.rejectReasons[reason] || reason || '?' }), 'is-error'],
          error: ['triangle-exclamation', fmt(S_.savedError, { reason: S_.rejectReasons[reason] || reason || '?' }), 'is-error'],
        }[st] || ['circle-info', '', 'is-saving'];
        saveIcon.className = 'fas fa-' + status[0] + (st === 'saving' ? ' fa-spin' : '');
        saveT.set(status[1]);
        saveEl.className = 'a3d-save ' + status[2];
        if (srv && srv.ok) {
          if (srv.statut === 'termine' || srv.already_processed) {
            const smask = srv.stars_mask | 0;
            if (smask !== state.mask && srv.statut === 'termine') {
              state.mask = smask;
              for (let i = 0; i < state.filled; i++) toggleClass(starEls[i].el, 'is-on', !!(smask & (1 << i)));
            }
            state.newMask = srv.already_processed ? 0 : (srv.new_stars_mask | 0);
            for (let i = 0; i < 3; i++) syncNew(i);
          }
          this._fillXp(srv, { xpCard, xpT, xpDetailT, lvlT, lvlPctT, lvlNextT, lvlFill });
          this._fillBadges(srv.badges, badgesEl);
        }
      },
    };
    void prevBestMask;
    if (offline) handle.update({ state: 'offline' });
    else if (server) handle.update({ server, state: 'ok' });
    return handle;
  }

  _fillXp(srv, ui) {
    if (srv.statut !== 'termine' && !srv.already_processed) return;
    const xp = srv.xp_gagne | 0;
    ui.xpT.set(fmt(this.S.xpGain, { xp: formatInt(xp) }));
    const d = srv.xp_detail || {};
    const parts = [];
    if (d.etoiles) parts.push(`${this.S.starsXp} +${formatInt(d.etoiles)}`);
    if (d.pratique) parts.push(`${this.S.practiceXp} +${formatInt(d.pratique)}`);
    if (d.bonus) parts.push(`${this.S.bonusXp} +${formatInt(d.bonus)}`);
    ui.xpDetailT.set(parts.join(' · '));
    const lp = srv.level_progress || {};
    const pct = Math.max(0, Math.min(100, Number(lp.progress_percent) || 0));
    ui.lvlT.set(fmt(this.S.xpLevel, { n: lp.level || srv.level || 1 }));
    ui.lvlPctT.set(formatPercent(pct));
    ui.lvlNextT.set(lp.next_level_threshold ? fmt(this.S.xpToNext, { xp: formatInt(lp.xp_to_next_level | 0) }) : this.S.xpMax);
    setHidden(ui.xpCard, false);
    setTransform(ui.lvlFill, 'scaleX(0)');
    requestAnimationFrame(() => setTransform(ui.lvlFill, `scaleX(${(pct / 100).toFixed(3)})`));
    if (xp > 0) {
      if (this.audio) this.audio.play('xp');
      pulse(ui.xpCard, [{ transform: 'scale(.94)', opacity: 0 }, { transform: 'scale(1.03)', opacity: 1 }, { transform: 'scale(1)' }], { duration: 480 });
    }
  }

  _fillBadges(badges, box) {
    clear(box);
    if (!Array.isArray(badges) || !badges.length) { setHidden(box, true); return; }
    for (const b of badges) {
      const ic = String(b.icon || '');
      let iconEl;
      if (/^(fa[srb]?\s+)?fa-[a-z0-9-]+$/.test(ic)) {
        iconEl = document.createElement('i');
        iconEl.className = ic.startsWith('fa-') ? 'fas ' + ic : ic;
        iconEl.setAttribute('aria-hidden', 'true');
      } else {
        iconEl = h('span', { 'aria-hidden': 'true' }, ic || '🏅');
      }
      box.appendChild(h('div', { class: 'a3d-badge' }, h('span', { class: 'a3d-badge-icon' }, iconEl),
        h('span', null, h('small', null, this.S.badgesEarned), h('strong', null, b.nom || b.code || ''))));
    }
    setHidden(box, false);
  }

  // -------------------------------------------------------------------------------------------
  // Fallback
  // -------------------------------------------------------------------------------------------

  /** kind: 'webgl2' | 'cdn' | 'error'; links: {simulation, home} (defaults to the bootstrap URLs). */
  showFallback(kind, links = null) {
    const urls = links || this.bootstrap.urls || {};
    const msg = kind === 'webgl2' ? this.S.fallbackWebgl2 : (kind === 'cdn' ? this.S.fallbackCdn : this.S.fallbackError);
    const el = h('section', { class: 'a3d-screen is-scenic a3d-fallback-screen', role: 'alert' },
      scenic(),
      h('div', { class: 'a3d-panel' },
        h('div', { class: 'a3d-fallback-icon', 'aria-hidden': 'true' }, icon(kind === 'webgl2' ? 'display' : (kind === 'cdn' ? 'wifi' : 'triangle-exclamation'))),
        h('h2', { class: 'a3d-title-md' }, this.S.fallbackTitle),
        h('p', { class: 'a3d-text-lg' }, msg),
        h('div', { class: 'a3d-actions a3d-actions-center' },
          urls.simulation ? h('a', { class: 'a3d-btn a3d-btn-primary a3d-btn-lg', href: urls.simulation, 'data-a3d-primary': '' }, icon('map'), ' ', this.S.fallbackPlay2d) : null,
          kind !== 'webgl2' ? h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-lg', type: 'button', onclick: () => window.location.reload() }, icon('rotate-right'), ' ', this.S.reload) : null,
          urls.home ? h('a', { class: 'a3d-btn a3d-btn-link', href: urls.home }, icon('graduation-cap'), ' ', this.S.backAcademy) : null)));
    return this._show('fallback', el);
  }

  dispose() {
    this.hideAll();
    window.removeEventListener('keydown', this._onKey);
    if (this._padRaf) cancelAnimationFrame(this._padRaf);
    this._padRaf = 0;
    if (this.host.parentNode) this.host.parentNode.removeChild(this.host);
  }
}

/** Decorative CSS-only landscape behind menu screens (sun, hills, water, floating droplets). */
function scenic() {
  return h('div', { class: 'a3d-scenic', 'aria-hidden': 'true' },
    h('span', { class: 'a3d-scenic-sun' }),
    h('span', { class: 'a3d-scenic-cloud is-c1' }),
    h('span', { class: 'a3d-scenic-cloud is-c2' }),
    h('span', { class: 'a3d-scenic-hill is-back' }),
    h('span', { class: 'a3d-scenic-hill is-front' }),
    h('span', { class: 'a3d-scenic-water' }),
    h('span', { class: 'a3d-scenic-drop is-d1' }),
    h('span', { class: 'a3d-scenic-drop is-d2' }),
    h('span', { class: 'a3d-scenic-drop is-d3' }));
}
