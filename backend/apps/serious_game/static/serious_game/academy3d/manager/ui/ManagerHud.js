// Barre du haut et barre d'actions du mode Gestionnaire (spec §9.1, §6.2) : trésorerie, date et heure, vitesse,
// satisfaction, recouvrement, disponibilité, alertes ; textes mis à jour par nœuds Text (pas d'innerHTML par image).
import { h, icon, text, toggleClass } from 'a3d/ui/dom.js';
import { fmtAr, fmtPct, fmtHeure, fmtDate } from 'a3d/manager/ui/format.js';
import { MS } from 'a3d/manager/ui/strings_manager.js';

const MAX_MESSAGES = 4;
const MESSAGE_S = 7;

function stat(iconName, label, handle, cls = '') {
  return h('div', { class: `a3d-m-stat ${cls}`, title: label },
    icon(iconName), h('span', { class: 'a3d-m-stat-label' }, label), h('strong', { class: 'a3d-m-stat-value' }, handle.node));
}

export class ManagerHud {
  /** ui : ManagerUi (setSpeed, togglePause, openPanel, sendNearestTop, speed, paused). */
  constructor(ui) {
    this.ui = ui;
    this.t = {
      cash: text(''), date: text(''), hour: text(''), sat: text(''), rec: text(''), avail: text(''), speed: text('x2'), alerts: text(''),
    };
    this.cashStat = stat('wallet', MS.cash, this.t.cash, 'is-cash');
    this.satStat = stat('face-smile', MS.satisfaction, this.t.sat);
    this.recStat = stat('coins', MS.recovery, this.t.rec);
    this.availStat = stat('faucet', MS.availability, this.t.avail);
    this.pauseBtn = h('button', { class: 'a3d-m-icon-btn a3d-m-pause', type: 'button', aria: { label: `${MS.paused} (Espace)` }, data: { tut: 'pause' },
      onclick: () => ui.togglePause() }, icon('pause'));
    this.speedBtns = [1, 2, 3].map((n) => h('button', {
      class: 'a3d-m-speed', type: 'button', aria: { label: `${MS.speed} ${['x1', 'x2', 'x4'][n - 1]} (${n})` }, onclick: () => ui.setSpeed(n),
    }, ['x1', 'x2', 'x4'][n - 1]));
    this.alertEl = h('div', { class: 'a3d-m-alert', hidden: true, role: 'status' }, icon('triangle-exclamation'), this.t.alerts.node);
    this.top = h('div', { class: 'a3d-m-top' },
      h('div', { class: 'a3d-m-clock' },
        h('strong', null, this.t.hour.node), h('span', null, this.t.date.node)),
      h('div', { class: 'a3d-m-time' }, this.pauseBtn, ...this.speedBtns),
      this.cashStat, this.recStat, this.satStat, this.availStat);
    this.top.dataset.tut = 'cash';

    const barBtn = (iconName, label, key, onclick, tut) => h('button', {
      class: 'a3d-m-bar-btn', type: 'button', aria: { label: `${label} (${key})` }, title: `${label} (${key})`, data: { tut }, onclick,
    }, icon(iconName), h('span', null, label));
    this.taskCount = text('');
    this.tasksBtn = barBtn('list-check', MS.tasks, 'T', () => ui.openPanel('tasks'), 'tasks');
    this.tasksBtn.appendChild(h('span', { class: 'a3d-m-badge' }, this.taskCount.node));
    this.bottom = h('div', { class: 'a3d-m-bottom' },
      this.tasksBtn,
      barBtn('location-arrow', MS.nearest, 'F', () => ui.sendNearestTop(), 'nearest'),
      barBtn('store', MS.shop, 'B', () => ui.openPanel('shop'), 'shop'),
      barBtn('chart-line', MS.dashboard, 'Tab', () => ui.openPanel('dashboard'), 'dashboard'));
    this.feed = h('div', { class: 'a3d-m-feed', aria: { live: 'polite' } });
    this._messages = [];
    this.el = h('div', { class: 'a3d-m-hud' }, this.top, this.alertEl, this.feed, this.bottom);
    for (const el of [this.top, this.bottom, this.alertEl]) el.addEventListener('pointerdown', (e) => e.stopPropagation());
    this._state = { speed: 0, paused: null, overdraft: null, cut: null };
  }

  message(textValue, level = 'info') {
    const el = h('div', { class: `a3d-m-msg is-${level}` }, textValue);
    this.feed.prepend(el);
    this._messages.unshift({ el, ttl: MESSAGE_S });
    while (this._messages.length > MAX_MESSAGES) this._messages.pop().el.remove();
  }

  /** Appelé au plus 10 fois par seconde. */
  update(view, kpis, dt) {
    const c = view.calendar;
    this.t.hour.set(fmtHeure(c));
    this.t.date.set(fmtDate(c, true));
    this.t.cash.set(fmtAr(view.cash));
    this.t.sat.set(fmtPct(kpis.satisfaction_pct));
    this.t.rec.set(fmtPct(kpis.recouvrement_pct));
    this.t.avail.set(fmtPct(kpis.disponibilite_pct));
    let open = 0;
    for (const t of view.tasks) if (!t.removed && !t.assigned.length) open++;
    this.taskCount.set(open ? String(open) : '');

    const st = this._state, ui = this.ui;
    if (st.speed !== ui.speed || st.paused !== ui.paused) {
      st.speed = ui.speed; st.paused = ui.paused;
      this.speedBtns.forEach((b, i) => toggleClass(b, 'is-active', !ui.paused && [1, 2, 4][i] === ui.speed));
      toggleClass(this.pauseBtn, 'is-active', ui.paused);
      toggleClass(this.el, 'is-paused', ui.paused);
      this.pauseBtn.replaceChildren(icon(ui.paused ? 'play' : 'pause'));
    }
    const overdraft = view.cash < 0;
    const cut = view.roads.cutEdgeIds.size > 0;
    if (st.overdraft !== overdraft || st.cut !== cut) {
      st.overdraft = overdraft; st.cut = cut;
      toggleClass(this.cashStat, 'is-danger', overdraft);
      const parts = [];
      if (overdraft) parts.push(MS.overdraft);
      if (cut) parts.push(`${MS.roadCut} (${view.roads.cutEdgeIds.size})`);
      this.t.alerts.set(parts.join(' · '));
      this.alertEl.hidden = !parts.length;
    }
    toggleClass(this.satStat, 'is-warn', kpis.satisfaction_pct < 50);
    for (let i = this._messages.length - 1; i >= 0; i--) {
      const m = this._messages[i];
      m.ttl -= dt;
      if (m.ttl <= 0) { m.el.remove(); this._messages.splice(i, 1); }
    }
  }
}
