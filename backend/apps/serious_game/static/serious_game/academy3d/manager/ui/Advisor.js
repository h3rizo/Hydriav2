// Bulle « Conseil » (spec §3.9) : une suggestion à la fois, boutons « Appliquer » et « Ignorer ».
import { h, icon, text } from 'a3d/ui/dom.js';
import { MS } from 'a3d/manager/ui/strings_manager.js';

export class Advisor {
  constructor(ui) {
    this.ui = ui;
    this.current = null;
    this.dismissed = null;
    this.msg = text('');
    this.el = h('div', { class: 'a3d-m-advice', hidden: true, role: 'status', aria: { live: 'polite' } },
      h('div', { class: 'a3d-m-advice-head' }, icon('lightbulb'), h('strong', null, MS.advisor)),
      h('p', null, this.msg.node),
      h('div', { class: 'a3d-m-actions' },
        h('button', { class: 'a3d-btn a3d-btn-sm a3d-btn-primary', type: 'button', onclick: () => this.apply() }, icon('check'), `${MS.apply} (G)`),
        h('button', { class: 'a3d-btn a3d-btn-sm a3d-btn-ghost', type: 'button', onclick: () => this.dismiss() }, MS.ignore)));
    this.el.addEventListener('pointerdown', (e) => e.stopPropagation());
  }

  apply() {
    const a = this.current;
    if (!a) return;
    this.dismissed = a.id;
    this.el.hidden = true;
    this.ui.command({ ...a.cmd, source: 'advisor' }, MS.advisor);
  }

  dismiss() {
    if (this.current) this.dismissed = this.current.id;
    this.el.hidden = true;
  }

  update(view) {
    const a = view.advice;
    const tutoOn = this.ui.tutorial && !this.ui.tutorial.el.hidden; // une seule bulle à la fois
    const showable = a && a.id !== this.dismissed && this.ui.sim.s.advisor === 'suggest' && !view.finished && !tutoOn;
    if (!showable) { if (!this.el.hidden) this.el.hidden = true; return; }
    if (!this.current || this.current.id !== a.id) { this.current = a; this.msg.set(a.text); }
    if (this.el.hidden) this.el.hidden = false;
  }
}
