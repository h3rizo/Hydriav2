// Boutique (spec §3.4 à §3.8) : recrutement, équipement, pièces, reprise d'ouvrages, règles de gestion.
import { h, icon } from 'a3d/ui/dom.js';
import { MCONST, ROLE_LABELS } from 'a3d/manager/sim/constants.js';
import { Panel, row, actionBtn } from 'a3d/manager/ui/panel.js';
import { fmtAr } from 'a3d/manager/ui/format.js';
import { MS, ITEM, PART, OUVRAGE_TYPE, ROLE_SHORT } from 'a3d/manager/ui/strings_manager.js';

const TABS = [
  ['equipe', MS.team, 'users'],
  ['equipement', MS.equipment, 'bicycle'],
  ['pieces', MS.parts, 'box-open'],
  ['ouvrages', MS.ouvrages, 'handshake'],
  ['regles', MS.policies, 'sliders'],
];

export class ShopPanel extends Panel {
  constructor(ui) {
    super('a3d-m-shop', MS.shop, { iconName: 'store' });
    this.ui = ui;
    this.tab = 'equipe';
    this.unitId = null;
    this.qty = { petit: 1, pieces: 1, gros: 1 };
    this.tabBtns = new Map();
    const tabs = h('div', { class: 'a3d-m-tabs', role: 'tablist' }, TABS.map(([key, label, ic]) => {
      const b = h('button', { class: 'a3d-m-tab', type: 'button', role: 'tab', onclick: () => this.setTab(key) }, icon(ic), h('span', null, label));
      this.tabBtns.set(key, b);
      return b;
    }));
    this.el.insertBefore(tabs, this.body);
    this.setTab('equipe');
  }

  setTab(key, opts = {}) {
    this.tab = key;
    if (opts.unitId) this.unitId = opts.unitId;
    for (const [k, b] of this.tabBtns) { b.classList.toggle('is-active', k === key); b.setAttribute('aria-selected', String(k === key)); }
    this.invalidate();
  }

  update(view) {
    if (!this.open) return;
    const s = this.ui.sim.s;
    const sig = `${this.tab}|${view.version}|${Math.round(view.cash / 1000)}|${this.unitId}|${JSON.stringify(this.qty)}|${view.calendar.day}`;
    this.render(sig, () => {
      switch (this.tab) {
        case 'equipe': return this._team(view);
        case 'equipement': return this._equipment(view);
        case 'pieces': return this._parts(view, s);
        case 'ouvrages': return this._ouvrages(view, s);
        default: return this._policies(s);
      }
    });
  }

  _team(view) {
    const ui = this.ui;
    const units = view.units.filter((u) => !u.removed);
    return [
      h('div', { class: 'a3d-m-cards' }, Object.keys(MCONST.ROLES).map((role) => {
        const r = MCONST.ROLES[role];
        return h('div', { class: 'a3d-m-card' },
          h('div', { class: 'a3d-m-card-head' }, h('span', { class: `a3d-m-dot is-${role}` }), h('strong', null, ROLE_LABELS[role])),
          row(MS.salary, `${fmtAr(r.salary)} ${MS.perMonth}`),
          row(MS.hireCost, fmtAr(r.hire)),
          actionBtn(MS.hire, () => ui.command({ type: 'hire', role }, `${MS.hire} : ${ROLE_SHORT[role]}`),
            { iconName: 'user-plus', variant: 'primary', disabled: view.cash < r.hire }));
      })),
      h('h4', null, `${MS.team} (${units.length})`),
      h('ul', { class: 'a3d-m-unit-list' }, units.map((u) => h('li', null,
        h('button', { class: 'a3d-m-unit-row', type: 'button', onclick: () => ui.select([u.id], true) },
          h('span', { class: `a3d-m-dot is-${u.role}` }), h('strong', null, u.name), ` ${ROLE_SHORT[u.role]}`,
          u.available ? null : h('span', { class: 'a3d-m-muted' }, ` · ${MS.arrivesTomorrow}`))))),
    ];
  }

  _equipment(view) {
    const ui = this.ui;
    const units = view.units.filter((u) => !u.removed);
    if (!units.some((u) => u.id === this.unitId)) this.unitId = (ui.selection[0] && units.some((u) => u.id === ui.selection[0])) ? ui.selection[0] : units[0]?.id;
    const unit = units.find((u) => u.id === this.unitId);
    const motoBonus = ui.sim.s.bonuses.includes('moto_remise');
    return [
      h('label', { class: 'a3d-m-field' }, `${MS.forUnit} `,
        h('select', { onchange: (e) => { this.unitId = e.target.value; this.invalidate(); } },
          units.map((u) => h('option', { value: u.id, selected: u.id === this.unitId }, `${u.name} (${ROLE_SHORT[u.role]})`)))),
      h('div', { class: 'a3d-m-cards' }, Object.keys(MCONST.ITEMS).map((key) => {
        const it = MCONST.ITEMS[key];
        const price = key === 'moto' && motoBonus ? Math.round(it.price * 0.7) : it.price;
        const owned = unit && unit.equipment.includes(key);
        return h('div', { class: `a3d-m-card${owned ? ' is-owned' : ''}` },
          h('div', { class: 'a3d-m-card-head' }, icon(ITEM[key].icon), h('strong', null, ITEM[key].label)),
          h('p', { class: 'a3d-m-muted' }, ITEM[key].desc),
          row('Prix', fmtAr(price)),
          it.monthly ? row('Entretien', `${fmtAr(it.monthly)} ${MS.perMonth}`) : null,
          owned ? h('span', { class: 'a3d-m-chip is-ok' }, icon('check'), MS.owned)
            : actionBtn(MS.buy, () => ui.command({ type: 'buy', item: key, unitId: unit.id }, `${MS.buy} : ${ITEM[key].label}`),
              { iconName: 'cart-shopping', variant: 'primary', disabled: !unit || view.cash < price }));
      })),
    ];
  }

  _parts(view, s) {
    const ui = this.ui;
    const stock = view.stock || {};
    return [
      h('p', { class: 'a3d-m-muted' }, 'Les pièces commandées arrivent au magasin du bureau ; un mpikojakoja vient les retirer avant de réparer.'),
      h('div', { class: 'a3d-m-cards' }, Object.keys(MCONST.PART_PRICE).map((kind) => {
        const pending = s.orders.filter((o) => o.kind === kind).reduce((a, o) => a + o.qty, 0);
        const q = this.qty[kind];
        return h('div', { class: 'a3d-m-card' },
          h('div', { class: 'a3d-m-card-head' }, icon(kind === 'gros' ? 'cubes' : 'box'), h('strong', null, PART[kind])),
          row(MS.stock, String(stock[kind] || 0)),
          pending ? row(MS.onOrder, `${pending} (${MS.delivery(MCONST.PART_DELIVERY_DAYS[kind])})`) : null,
          row('Prix unitaire', fmtAr(MCONST.PART_PRICE[kind])),
          h('div', { class: 'a3d-m-qty' },
            h('button', { class: 'a3d-m-icon-btn', type: 'button', aria: { label: 'Moins' }, onclick: () => { this.qty[kind] = Math.max(1, q - 1); } }, icon('minus')),
            h('strong', null, String(q)),
            h('button', { class: 'a3d-m-icon-btn', type: 'button', aria: { label: 'Plus' }, onclick: () => { this.qty[kind] = Math.min(20, q + 1); } }, icon('plus'))),
          actionBtn(`${MS.order} (${fmtAr(MCONST.PART_PRICE[kind] * q)})`, () => ui.command({ type: 'orderParts', kind, qty: q }, `${MS.order} : ${PART[kind]}`),
            { iconName: 'truck', variant: 'primary', disabled: view.cash < MCONST.PART_PRICE[kind] * q }));
      })),
    ];
  }

  _ouvrages(view, s) {
    const ui = this.ui;
    const list = view.ouvrages.filter((o) => o.acquirable || (o.type === 'site' && ui.canBuild()));
    return [
      s.acquireFromDay1 ? null : h('p', { class: 'a3d-m-muted' }, MS.acquireCond(MCONST.ACQUIRE_MIN_SAT, MCONST.ACQUIRE_MIN_RECOVERY)),
      h('p', { class: 'a3d-m-muted' }, MS.acquireRisk),
      list.length ? h('ul', { class: 'a3d-m-ouv-list' }, list.map((o) => {
        const site = o.type === 'site';
        const price = site ? MCONST.BUILD_PRICE : (MCONST.ACQUIRE_PRICE[o.type] || 0);
        return h('li', { class: 'a3d-m-ouv' },
          h('button', { class: 'a3d-m-ouv-main', type: 'button', onclick: () => { ui.focus(o.x, o.z); ui.pickOuvrage(o.id); } },
            h('strong', null, o.nom), h('span', { class: 'a3d-m-muted' }, ` ${OUVRAGE_TYPE[o.type] || o.type} · ${ui.villageName(o.village)}`)),
          actionBtn(`${site ? MS.build : MS.acquire} (${fmtAr(price)})`,
            () => ui.command(site ? { type: 'build', ouvrageId: o.id } : { type: 'acquire', ouvrageId: o.id }, site ? MS.build : MS.acquire),
            { iconName: site ? 'hammer' : 'handshake', variant: 'primary', disabled: view.cash < price }));
      })) : h('p', { class: 'a3d-m-empty' }, 'Aucun ouvrage à reprendre dans ce scénario.'),
    ];
  }

  _policies(s) {
    const ui = this.ui;
    const toggle = (label, checked, key) => h('label', { class: 'a3d-m-toggle' },
      h('input', { type: 'checkbox', checked, onchange: (e) => ui.command({ type: 'setPolicy', [key]: e.target.checked }) }), ` ${label}`);
    return [
      toggle(MS.smsPolicy, !!s.policies.sms, 'smsRappels'),
      toggle(MS.nightPolicy, !!s.policies.nuitRapide, 'nuitRapide'),
      h('h4', null, 'Charges fixes mensuelles'),
      row('Caissière', fmtAr(MCONST.FIXED_CHARGES.caissiere)),
      row('Frais de bureau', fmtAr(MCONST.FIXED_CHARGES.bureau)),
    ];
  }
}
