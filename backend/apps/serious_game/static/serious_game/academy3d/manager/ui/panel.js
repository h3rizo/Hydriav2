// Panneau du mode Gestionnaire : contenu reconstruit seulement quand sa signature change (jamais à chaque image),
// et jamais pendant un appui (un clic commencé sur un bouton ne doit pas être perdu par une reconstruction).
import { h, icon } from 'a3d/ui/dom.js';

export class Panel {
  /**
   * @param {string} cls classe a3d-m-* du panneau
   * @param {string} title titre affiché
   * @param {{closable?:boolean, iconName?:string, onClose?:Function}} opts
   */
  constructor(cls, title, { closable = true, iconName = null, onClose = null } = {}) {
    this._sig = null;
    this._pressing = false;
    this.onClose = onClose;
    this.body = h('div', { class: 'a3d-m-panel-body' });
    this.titleEl = h('span', { class: 'a3d-m-panel-title' }, title);
    const head = h('div', { class: 'a3d-m-panel-head' },
      iconName ? icon(iconName) : null,
      this.titleEl,
      closable ? h('button', { class: 'a3d-m-icon-btn', type: 'button', aria: { label: 'Fermer' }, onclick: () => this.close() }, icon('xmark')) : null);
    this.el = h('section', { class: `a3d-m-panel ${cls}`, hidden: true, role: 'region', aria: { label: title } }, head, this.body);
    this.el.addEventListener('pointerdown', (e) => { e.stopPropagation(); this._pressing = true; });
    const release = () => { this._pressing = false; };
    this.el.addEventListener('pointerup', release);
    this.el.addEventListener('pointercancel', release);
    this.el.addEventListener('pointerleave', release);
    this.el.addEventListener('wheel', (e) => e.stopPropagation(), { passive: true });
    this.el.addEventListener('contextmenu', (e) => e.preventDefault());
  }

  get open() { return !this.el.hidden; }

  show() { if (this.el.hidden) { this.el.hidden = false; this._sig = null; } }

  close() {
    if (!this.el.hidden) {
      this.el.hidden = true;
      if (this.onClose) this.onClose();
    }
  }

  toggle() { if (this.open) this.close(); else this.show(); }

  setTitle(t) { if (this.titleEl.textContent !== t) this.titleEl.textContent = t; }

  /** Reconstruit le corps si `sig` a changé : `build()` renvoie un nœud ou un tableau de nœuds. */
  render(sig, build) {
    if (this.el.hidden || this._pressing || sig === this._sig) return false;
    this._sig = sig;
    const scroll = this.body.scrollTop;
    const out = build();
    this.body.replaceChildren(...(Array.isArray(out) ? out.filter(Boolean) : [out]));
    this.body.scrollTop = scroll;
    return true;
  }

  invalidate() { this._sig = null; }
}

/** Ligne « libellé : valeur ». */
export function row(label, value, cls = '') {
  return h('div', { class: `a3d-m-row ${cls}` }, h('span', { class: 'a3d-m-row-label' }, label), h('span', { class: 'a3d-m-row-value' }, value));
}

/** Petit bouton d'action. */
export function actionBtn(label, onclick, { iconName = null, disabled = false, variant = 'ghost', title = null } = {}) {
  return h('button', {
    class: `a3d-btn a3d-btn-sm a3d-btn-${variant} a3d-m-action`, type: 'button', disabled, title: title || undefined, onclick,
  }, iconName ? icon(iconName) : null, label);
}

/** Barre de progression 0..100. */
export function bar(value, cls = '') {
  const v = Math.max(0, Math.min(100, Math.round(value)));
  return h('span', { class: `a3d-m-bar ${cls}`, role: 'meter', aria: { valuenow: v, valuemin: 0, valuemax: 100 } },
    h('span', { class: 'a3d-m-bar-fill', style: { width: `${v}%` } }));
}
