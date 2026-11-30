// Liste des tâches triée par priorité, avec « Le plus proche » et « Envoyer la sélection » (spec §3.9, §6.3).
import { h, icon } from 'a3d/ui/dom.js';
import { Panel, actionBtn, bar } from 'a3d/manager/ui/panel.js';
import { MS, TASK_ICON } from 'a3d/manager/ui/strings_manager.js';

const MAX_ROWS = 40;

export class TaskPanel extends Panel {
  constructor(ui) {
    super('a3d-m-tasks', MS.tasks, { iconName: 'list-check' });
    this.ui = ui;
    this.el.dataset.tut = 'tasks';
  }

  update(view) {
    if (!this.open) return;
    const ui = this.ui;
    const list = view.tasks.filter((t) => !t.removed).sort((a, b) => (a.assigned.length ? 1 : 0) - (b.assigned.length ? 1 : 0)
      || b.priority - a.priority || (a.id < b.id ? -1 : 1)).slice(0, MAX_ROWS);
    const sel = ui.selection.join(',');
    const sig = `${view.version}|${sel}|${list.map((t) => `${t.id}:${t.priority}:${t.assigned.join('+')}`).join(';')}`;
    this.render(sig, () => {
      if (!list.length) return h('p', { class: 'a3d-m-empty' }, MS.noTasks);
      return h('ul', { class: 'a3d-m-task-list' }, list.map((t) => this._row(view, t)));
    });
  }

  _row(view, t) {
    const ui = this.ui;
    const names = t.assigned.map((id) => ui.unitName(id)).filter(Boolean);
    const urgent = t.priority >= 70;
    return h('li', { class: `a3d-m-task${t.assigned.length ? ' is-assigned' : ''}${urgent ? ' is-urgent' : ''}` },
      h('button', { class: 'a3d-m-task-main', type: 'button', title: MS.focus, onclick: () => ui.focusTask(t) },
        h('span', { class: `a3d-m-task-icon is-${t.type.toLowerCase()}` }, icon(TASK_ICON[t.type] || 'circle')),
        h('span', { class: 'a3d-m-task-text' },
          h('span', { class: 'a3d-m-task-label' }, ui.taskLabel(t)),
          h('span', { class: 'a3d-m-task-sub' }, names.length ? `→ ${names.join(', ')}` : ui.villageName(t.village))),
        bar(t.priority, urgent ? 'is-danger' : '')),
      t.assigned.length ? null : h('span', { class: 'a3d-m-task-actions' },
        actionBtn(MS.nearest, () => ui.command({ type: 'sendNearest', taskId: t.id }, `${MS.nearest} : ${ui.taskLabel(t)}`),
          { iconName: 'location-arrow', variant: 'primary', title: MS.nearestHint }),
        ui.selection.length ? actionBtn(MS.assignSel, () => ui.command({ type: 'assign', unitIds: ui.selection.slice(), taskId: t.id }, MS.assignSel),
          { iconName: 'user-check' }) : null,
        t.type === 'VALIDATE' ? actionBtn(MS.validateRemote, () => ui.command({ type: 'validate', taskId: t.id }, MS.validateRemote),
          { iconName: 'phone' }) : null));
  }
}
