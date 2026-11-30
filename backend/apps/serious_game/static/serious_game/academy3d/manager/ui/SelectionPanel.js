// Fiche de la sélection (spec §9.1) : unité(s), ouvrage ou village, avec les actions possibles.
import { h, icon } from 'a3d/ui/dom.js';
import { MCONST, ROLE_LABELS } from 'a3d/manager/sim/constants.js';
import { Panel, row, actionBtn, bar } from 'a3d/manager/ui/panel.js';
import { fmtAr, fmtPct } from 'a3d/manager/ui/format.js';
import {
  MS, ROLE_SHORT, UNIT_STATE, ITEM, OUVRAGE_TYPE, OUVRAGE_STATE, SEVERITY, REPAIR_STATUS, GROUP_KIND, BILLING,
} from 'a3d/manager/ui/strings_manager.js';

export class SelectionPanel extends Panel {
  constructor(ui) {
    super('a3d-m-selection', MS.noSelection, { iconName: 'circle-info', onClose: () => ui.clearSelection() });
    this.ui = ui;
    this.el.dataset.tut = 'selection';
  }

  update(view) {
    const ui = this.ui;
    const units = ui.selection.map((id) => view.units.find((u) => u.id === id && !u.removed)).filter(Boolean);
    const picked = ui.picked;
    if (!units.length && !(picked && (picked.kind === 'ouvrage' || picked.kind === 'village'))) {
      if (this.open) this.el.hidden = true;
      return;
    }
    if (this.el.hidden) this.show();
    if (units.length === 1) this._unit(view, units[0]);
    else if (units.length > 1) this._units(view, units);
    else if (picked.kind === 'ouvrage') this._ouvrage(view, view.ouvrages[picked.index]);
    else this._village(view, view.villages[picked.index]);
  }

  // ---------------------------------------------------------------- unités
  _unit(view, u) {
    const ui = this.ui;
    this.setTitle(u.name);
    const task = u.task ? view.tasks.find((t) => t.id === u.task) : null;
    const sig = `u|${view.version}|${u.id}|${u.state}|${u.task}|${u.place}|${Math.round(u.cash)}|${u.carry}|${u.overtime}|${u.available}`;
    this.render(sig, () => [
      h('p', { class: 'a3d-m-sub' }, icon(u.role === 'agent' ? 'coins' : 'wrench'), ` ${ROLE_LABELS[u.role]}`),
      row('État', u.available ? (UNIT_STATE[u.state] || u.state) : MS.arrivesTomorrow),
      task ? row('Tâche', ui.taskLabel(task)) : null,
      u.place ? row('Lieu', ui.villageName(u.place)) : null,
      u.cash > 0 ? row(MS.carrying, fmtAr(u.cash), u.cash >= MCONST.CASH_ALERT ? 'is-warn' : '') : null,
      u.carry > 0 ? row(MS.parts, `${u.carry} lot(s)`) : null,
      row(MS.skills, `${MS.skillRec} ${u.skills.rec} · ${MS.skillRep} ${u.skills.rep}`),
      h('div', { class: 'a3d-m-chips' }, u.equipment.length
        ? u.equipment.map((it) => h('span', { class: 'a3d-m-chip', title: ITEM[it]?.desc || '' }, icon(ITEM[it]?.icon || 'box'), ITEM[it]?.label || it))
        : h('span', { class: 'a3d-m-muted' }, 'Aucun équipement')),
      h('label', { class: 'a3d-m-toggle' },
        h('input', { type: 'checkbox', checked: u.overtime, onchange: (e) => ui.command({ type: 'setOvertime', unitId: u.id, on: e.target.checked }) }),
        ` ${MS.overtime} (${fmtAr(MCONST.OVERTIME_AR_H)} / h)`),
      h('div', { class: 'a3d-m-actions' },
        task ? actionBtn(MS.cancelTask, () => ui.command({ type: 'cancel', unitId: u.id }, MS.cancelTask), { iconName: 'ban' }) : null,
        actionBtn(MS.equipment, () => ui.openPanel('shop', { tab: 'equipement', unitId: u.id }), { iconName: 'store' }),
        actionBtn(MS.focus, () => ui.focus(u.x, u.z), { iconName: 'crosshairs' }),
        actionBtn(MS.fire, () => {
          const amount = fmtAr(Math.round(MCONST.ROLES[u.role].salary * MCONST.FIRE_INDEMNITY));
          if (ui.confirm(MS.fireConfirm(u.name, amount))) ui.command({ type: 'fire', unitId: u.id }, MS.fire);
        }, { iconName: 'user-xmark', variant: 'danger-soft' })),
    ]);
  }

  _units(view, units) {
    const ui = this.ui;
    this.setTitle(`${units.length} personnes`);
    const sig = `us|${view.version}|${units.map((u) => `${u.id}:${u.state}:${u.task}`).join(';')}`;
    this.render(sig, () => h('ul', { class: 'a3d-m-unit-list' }, units.map((u) => h('li', null,
      h('button', { class: 'a3d-m-unit-row', type: 'button', onclick: () => ui.select([u.id]) },
        h('span', { class: `a3d-m-dot is-${u.role}` }), h('strong', null, u.name), ` ${ROLE_SHORT[u.role]} · ${UNIT_STATE[u.state] || u.state}`)))));
  }

  // ---------------------------------------------------------------- ouvrage
  _ouvrage(view, o) {
    const ui = this.ui;
    if (!o) return;
    this.setTitle(o.nom);
    const groups = view.groups.filter((g) => g.ouvrageId === o.id);
    const repairTask = view.tasks.find((t) => !t.removed && t.ouvrage === o.id && t.type === 'REPAIR');
    const validateTask = view.tasks.find((t) => !t.removed && t.ouvrage === o.id && t.type === 'VALIDATE');
    const sig = `o|${view.version}|${o.id}|${Math.round((o.progress || 0) * 20)}|${Math.round(view.cash / 10000)}`;
    this.render(sig, () => {
      const state = o.repairStatus === 'en_cours' ? 'repairing' : o.state;
      const price = MCONST.ACQUIRE_PRICE[o.type] || 0;
      return [
        h('p', { class: 'a3d-m-sub' }, `${OUVRAGE_TYPE[o.type] || o.type} · ${ui.villageName(o.village)}`),
        row('État', o.managed ? (OUVRAGE_STATE[state] || state) : 'Non géré par Hydria', o.state === 'broken' ? 'is-danger' : ''),
        o.severity !== null && o.severity !== undefined ? row('Panne', `${SEVERITY[o.severity]} · ${REPAIR_STATUS[o.repairStatus] || o.repairStatus}`) : null,
        o.progress !== null && o.progress !== undefined && o.repairStatus === 'en_cours' ? h('div', { class: 'a3d-m-row' }, h('span', { class: 'a3d-m-row-label' }, 'Avancement'), bar(o.progress * 100)) : null,
        groups.length ? this._groups(view, groups) : null,
        h('div', { class: 'a3d-m-actions' },
          repairTask && !repairTask.assigned.length ? actionBtn(MS.repairNearest, () => ui.command({ type: 'sendNearest', taskId: repairTask.id }, MS.repairNearest),
            { iconName: 'wrench', variant: 'primary' }) : null,
          validateTask ? actionBtn(MS.validateRemote, () => ui.command({ type: 'validate', taskId: validateTask.id }, MS.validateRemote), { iconName: 'phone' }) : null,
          o.managed && o.state === 'ok' ? actionBtn(MS.visitCare, () => ui.command({ type: 'preventive', ouvrageId: o.id }, MS.visitCare), { iconName: 'screwdriver-wrench' }) : null,
          o.acquirable ? actionBtn(`${MS.acquire} (${fmtAr(price)})`, () => ui.command({ type: 'acquire', ouvrageId: o.id }, MS.acquire),
            { iconName: 'handshake', variant: 'primary', disabled: view.cash < price }) : null,
          o.type === 'site' && ui.canBuild() ? actionBtn(`${MS.build} (${fmtAr(MCONST.BUILD_PRICE)})`, () => ui.command({ type: 'build', ouvrageId: o.id }, MS.build),
            { iconName: 'hammer', disabled: view.cash < MCONST.BUILD_PRICE }) : null,
          actionBtn(MS.focus, () => ui.focus(o.x, o.z), { iconName: 'crosshairs' })),
      ];
    });
  }

  // ---------------------------------------------------------------- village
  _village(view, v) {
    const ui = this.ui;
    if (!v) return;
    this.setTitle(v.nom);
    const groups = view.groups.filter((g) => g.villageId === v.id);
    const collect = view.tasks.find((t) => !t.removed && t.type === 'COLLECT' && t.village === v.id);
    const sig = `v|${view.version}|${v.id}`;
    this.render(sig, () => [
      h('p', { class: 'a3d-m-sub' }, v.pop ? `${v.pop.toLocaleString('fr-FR')} habitants` : ''),
      h('div', { class: 'a3d-m-row' }, h('span', { class: 'a3d-m-row-label' }, MS.satisfaction),
        h('span', { class: 'a3d-m-row-value' }, fmtPct(v.satisfaction)), bar(v.satisfaction, v.satisfaction < 50 ? 'is-danger' : '')),
      v.id === ui.bureauId ? row('Bureau', 'Caisse, magasin de pièces, recrutement') : null,
      groups.length ? this._groups(view, groups) : h('p', { class: 'a3d-m-muted' }, 'Aucun point de distribution géré.'),
      h('div', { class: 'a3d-m-actions' },
        collect && !collect.assigned.length ? actionBtn(MS.collect, () => ui.command({ type: 'sendNearest', taskId: collect.id }, MS.collect),
          { iconName: 'coins', variant: 'primary' }) : null,
        actionBtn(MS.focus, () => ui.focus(v.x, v.z), { iconName: 'crosshairs' })),
    ]);
  }

  _groups(view, groups) {
    const ui = this.ui;
    return h('div', { class: 'a3d-m-groups' },
      h('h4', null, MS.groupsTitle),
      groups.map((g) => {
        const parts = [];
        if (g.paid) parts.push(`${g.paid} payé(s)`);
        if (g.due) parts.push(`${g.due} à payer`);
        if (g.overdue) parts.push(`${g.overdue} en retard`);
        if (g.cutoff) parts.push(`${g.cutoff} coupé(s)`);
        if (g.restorePending) parts.push(`${g.restorePending} à remettre en eau`);
        const cutTask = view.tasks.find((t) => !t.removed && t.type === 'CUT' && t.group === g.id);
        const restoreTask = view.tasks.find((t) => !t.removed && t.type === 'RESTORE' && t.group === g.id);
        return h('div', { class: `a3d-m-group${g.restorePending ? ' is-danger' : ''}` },
          h('div', { class: 'a3d-m-group-head' },
            h('strong', null, `${GROUP_KIND[g.kind] || g.kind} (${g.count})`),
            h('span', { class: 'a3d-m-muted' }, ` ${BILLING[g.billing] || ''} · échéance le ${MCONST.GROUP_DEADLINE[g.kind]}`)),
          h('div', { class: 'a3d-m-group-sub' }, parts.join(' · ') || '—'),
          (cutTask || restoreTask) ? h('div', { class: 'a3d-m-actions' },
            restoreTask && !restoreTask.assigned.length ? actionBtn(MS.restore, () => ui.command({ type: 'restore', groupId: g.id }, MS.restore),
              { iconName: 'droplet', variant: 'primary' }) : null,
            cutTask && !cutTask.assigned.length ? actionBtn(MS.cut, () => ui.command({ type: 'cut', groupId: g.id }, MS.cut), { iconName: 'scissors' }) : null) : null);
      }));
  }
}
