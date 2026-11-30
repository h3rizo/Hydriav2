// Didacticiel progressif (spec §6.4) : bulle courte, élément mis en évidence, case « Ne plus afficher ».
import { h, icon, text } from 'a3d/ui/dom.js';
import { storage } from 'a3d/core/storage.js';
import { MS } from 'a3d/manager/ui/strings_manager.js';
import { TUTORIAL_STEPS, newTutorialFlags, tutorialStep } from 'a3d/manager/ui/tutorial_steps.js';

const STORAGE_KEY = 'mgr_tuto_off';

export class Tutorial {
  constructor(ui, { enabled = true } = {}) {
    this.ui = ui;
    this.flags = newTutorialFlags();
    this.progress = { done: new Set() };
    let off = false;
    try { off = !!storage.get(STORAGE_KEY, false); } catch (_) { off = false; }
    this.enabled = enabled && !off;
    this.index = -1;
    this.glowEl = null;
    this.msg = text('');
    this.counter = text('');
    this.el = h('div', { class: 'a3d-m-tuto', hidden: true, role: 'dialog', aria: { label: MS.tutorial } },
      h('div', { class: 'a3d-m-advice-head' }, icon('graduation-cap'), h('strong', null, MS.tutorial), h('span', { class: 'a3d-m-muted' }, this.counter.node)),
      h('p', null, this.msg.node),
      h('label', { class: 'a3d-m-toggle' },
        h('input', { type: 'checkbox', onchange: (e) => { if (e.target.checked) this.disable(); } }), ` ${MS.dontShow}`));
    this.el.addEventListener('pointerdown', (e) => e.stopPropagation());
  }

  disable() {
    this.enabled = false;
    try { storage.set(STORAGE_KEY, true); } catch (_) { /* stockage indisponible */ }
    this._show(-1);
  }

  _show(i) {
    if (i === this.index) return;
    this.index = i;
    if (this.glowEl) { this.glowEl.classList.remove('a3d-m-glow'); this.glowEl = null; }
    if (i < 0) { this.el.hidden = true; return; }
    const st = TUTORIAL_STEPS[i];
    this.msg.set(st.text);
    this.counter.set(` ${i + 1} / ${TUTORIAL_STEPS.length}`);
    this.el.hidden = false;
    const target = st.target !== 'stage' ? this.ui.root.querySelector(`[data-tut="${st.target}"]`) : null;
    if (target && !target.hidden) { target.classList.add('a3d-m-glow'); this.glowEl = target; }
  }

  update(view) {
    if (!this.enabled) return;
    this._show(tutorialStep(this.progress, this.flags, view));
  }
}
