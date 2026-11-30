// ui/Prompts.js — world action bubble, bottom action line, action progress, hint bubbles and the help-bridge
// offer (spec §13.3). Three-free. Text through pre-created Text nodes; glyph DOM rebuilt only on HINT_SHOW and
// INPUT_DEVICE.
import { EV } from 'a3d/core/events.js';
import { h, text, icon, setHidden, setTransform, toggleClass, clear, focusPrimary, navigate, nowMs, pulse } from 'a3d/ui/dom.js';
import { renderGlyphs, renderParts, glyphParts } from 'a3d/ui/glyphs.js';
import { S } from 'a3d/ui/strings.js';

export const ICON_FA = Object.freeze({
  wrench: 'wrench', hourglass: 'hourglass-half', check: 'check', coins: 'coins', faucet_off: 'faucet-drip',
  droplet: 'droplet', valve: 'gear', box: 'box', receipt: 'receipt', speech: 'comment', flag: 'flag',
  star: 'star', question: 'circle-question', lock: 'lock',
});

export class Prompts {
  /**
   * @param {{root:HTMLElement /* #a3d-hud *\/, modalRoot?:HTMLElement /* #a3d-screens *\/, bus, engine, input,
   *          glyphs?:object, audio?:object}} opts
   */
  constructor({ root, modalRoot = null, bus, engine, input, audio = null }) {
    this.root = root;
    this.modalRoot = modalRoot || root;
    this.bus = bus;
    this.engine = engine;
    this.input = input;
    this.audio = audio;
    this.device = input ? input.device : 'kbm';
    this.hint = null;            // InteractionHint
    this.hintMsg = null;         // {id, text, anchorId}
    this.resolver = null;        // (id, out) => boolean
    this.suppressed = false;
    this._proj = { x: 0, y: 0, visible: false };
    this._anchor = { x: 0, y: 0, z: 0 };
    this._helpQueue = [];
    this._helpOpen = null;
    this._helpOpenedAt = 0;
    this._bubbleShown = false;
    this._build();
    this._rebuildGlyphs();
    this._offs = [];
    const on = (t, fn) => this._offs.push(bus.on(t, fn));
    on(EV.INTERACTION_CHANGED, (p) => this._setHint(p ? p.hint : null));
    on(EV.ACTION_START, (p) => this._actionStart(p));
    on(EV.ACTION_PROGRESS, (p) => this._actionProgress(p));
    on(EV.ACTION_CANCEL, () => this._actionEnd());
    on(EV.ACTION_DONE, () => this._actionEnd());
    on(EV.HINT_SHOW, (p) => this._hintShow(p));
    on(EV.HINT_HIDE, (p) => { if (this.hintMsg && p && p.id === this.hintMsg.id) this._hintHide(); });
    on(EV.INPUT_DEVICE, (p) => { if (p && p.device && p.device !== this.device) { this.device = p.device; this._rebuildGlyphs(); } });
    on(EV.HELP_OFFER, (p) => this._helpOffer(p));
  }

  _build() {
    // World bubble (clickable / tappable: calls input.injectAct()).
    this.bubbleIcon = icon('hand');
    this.bubbleLabel = text('');
    this.bubbleReason = text('');
    this.bubbleReasonEl = h('span', { class: 'a3d-bubble-reason', hidden: true }, this.bubbleReason.node);
    this.bubble = h('button', {
      class: 'a3d-bubble', type: 'button', hidden: true, 'data-a3d-ui': '', tabindex: '-1',
      onclick: (e) => { e.preventDefault(); this._bubbleClick(); },
    },
    h('span', { class: 'a3d-bubble-inner' },
      h('span', { class: 'a3d-bubble-icon' }, this.bubbleIcon),
      h('span', { class: 'a3d-bubble-text' }, h('span', { class: 'a3d-bubble-label' }, this.bubbleLabel.node), this.bubbleReasonEl),
      h('span', { class: 'a3d-bubble-tail', 'aria-hidden': 'true' })));

    // Bottom action line « {act} {label} ».
    this.lineGlyph = h('span', { class: 'a3d-actionline-glyph' });
    this.lineLabel = text('');
    this.line = h('div', { class: 'a3d-actionline', hidden: true, role: 'status', 'aria-live': 'polite' },
      this.lineGlyph, h('span', { class: 'a3d-actionline-label' }, this.lineLabel.node));

    // Timed action progress.
    this.progLabel = text('');
    this.progFill = h('div', { class: 'a3d-progress-fill' });
    this.prog = h('div', { class: 'a3d-progress', hidden: true, role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100' },
      h('div', { class: 'a3d-progress-label' }, this.progLabel.node),
      h('div', { class: 'a3d-progress-track' }, this.progFill));

    // Hint bubble.
    this.hintBody = h('span', { class: 'a3d-hint-text' });
    this.hintEl = h('div', { class: 'a3d-hint is-docked', hidden: true, role: 'status', 'aria-live': 'polite' },
      h('span', { class: 'a3d-hint-icon' }, icon('lightbulb')), this.hintBody);
    this._hintDocked = true;

    this.el = h('div', { class: 'a3d-prompts' }, this.bubble, this.hintEl, this.prog, this.line);
    this.root.appendChild(this.el);
  }

  /** (id, out{x,y,z}) => boolean: world position of a hint anchor (entity id). */
  setResolver(fn) {
    this.resolver = typeof fn === 'function' ? fn : null;
  }

  /** Hides everything (level complete, loading). */
  setSuppressed(on) {
    this.suppressed = !!on;
    if (on) {
      setHidden(this.bubble, true);
      setHidden(this.line, true);
      setHidden(this.prog, true);
      setHidden(this.hintEl, true);
      this._bubbleShown = false;
    } else {
      this._refreshLine();
      if (this.hintMsg) setHidden(this.hintEl, false);
    }
  }

  /** Clears level-scoped state (new level). */
  reset() {
    this.hint = null;
    this.hintMsg = null;
    this._helpQueue.length = 0;
    if (this._helpOpen) this._closeHelp(null);
    setHidden(this.bubble, true);
    setHidden(this.line, true);
    setHidden(this.prog, true);
    setHidden(this.hintEl, true);
    if (this.input) this.input.setActionHint(null);
  }

  // -------------------------------------------------------------------------------------------
  // Interaction hint
  // -------------------------------------------------------------------------------------------

  _setHint(hint) {
    this.hint = hint || null;
    if (this.input) this.input.setActionHint(hint ? { icon: hint.icon, label: hint.label, enabled: hint.enabled !== false } : null);
    if (!hint) {
      setHidden(this.bubble, true);
      this._bubbleShown = false;
      this._refreshLine();
      return;
    }
    const fa = 'fas fa-' + (ICON_FA[hint.icon] || 'hand');
    if (this.bubbleIcon.className !== fa) this.bubbleIcon.className = fa;
    const enabled = hint.enabled !== false;
    toggleClass(this.bubble, 'is-disabled', !enabled);
    toggleClass(this.bubble, 'is-' + (hint.kind || 'repair'), true);
    for (const k of ['repair', 'collect', 'restore', 'valve', 'talk', 'blocked']) {
      if (k !== hint.kind) toggleClass(this.bubble, 'is-' + k, false);
    }
    this.bubbleLabel.set(hint.label || '');
    const reason = !enabled && hint.reason && hint.reason !== hint.label ? hint.reason : '';
    this.bubbleReason.set(reason);
    setHidden(this.bubbleReasonEl, !reason);
    this.bubble.setAttribute('aria-label', hint.label || '');
    this.bubble.setAttribute('aria-disabled', enabled ? 'false' : 'true');
    this._refreshLine();
    if (enabled && this._bubbleShown) pulse(this.bubble.firstChild, [{ transform: 'scale(0.85)' }, { transform: 'scale(1)' }], { duration: 220 });
  }

  _bubbleClick() {
    if (!this.hint || this.hint.enabled === false || !this.input || !this.input.enabled) return;
    this.input.injectAct();
    if (this.audio) this.audio.play('ui');
  }

  _refreshLine() {
    const hint = this.hint;
    if (this.suppressed || !hint || !this.prog.hidden) { setHidden(this.line, true); return; }
    const enabled = hint.enabled !== false;
    toggleClass(this.line, 'is-disabled', !enabled);
    if (enabled) {
      this.lineLabel.set(hint.label || '');
      setHidden(this.lineGlyph, false);
    } else {
      this.lineLabel.set(hint.reason || hint.label || '');
      setHidden(this.lineGlyph, true);
    }
    setHidden(this.line, false);
  }

  _rebuildGlyphs() {
    clear(this.lineGlyph);
    this.lineGlyph.appendChild(renderParts(glyphParts('act', this.device)));
    if (this.hintMsg) {
      clear(this.hintBody);
      this.hintBody.appendChild(renderGlyphs(this.hintMsg.text, this.device));
    }
  }

  // -------------------------------------------------------------------------------------------
  // Action progress
  // -------------------------------------------------------------------------------------------

  _actionStart(p) {
    if (!p) return;
    this.progLabel.set((p.label || '') + '…');
    setTransform(this.progFill, 'scaleX(0)');
    this.prog.setAttribute('aria-valuenow', '0');
    setHidden(this.prog, this.suppressed);
    setHidden(this.line, true);
  }

  _actionProgress(p) {
    if (!p || this.prog.hidden) return;
    const t = Math.max(0, Math.min(1, Number(p.t) || 0));
    setTransform(this.progFill, `scaleX(${t.toFixed(3)})`);
  }

  _actionEnd() {
    setHidden(this.prog, true);
    this._refreshLine();
  }

  // -------------------------------------------------------------------------------------------
  // Hints
  // -------------------------------------------------------------------------------------------

  _hintShow(p) {
    if (!p || !p.text) return;
    this.hintMsg = { id: p.id, text: p.text, anchorId: p.anchorId || null };
    clear(this.hintBody);
    this.hintBody.appendChild(renderGlyphs(p.text, this.device));
    setHidden(this.hintEl, this.suppressed);
    pulse(this.hintEl, [{ opacity: 0 }, { opacity: 1 }], { duration: 260, easing: 'ease-out' });
  }

  _hintHide() {
    this.hintMsg = null;
    setHidden(this.hintEl, true);
  }

  // -------------------------------------------------------------------------------------------
  // Per-frame placement
  // -------------------------------------------------------------------------------------------

  update(/* dt */) {
    if (this.suppressed || !this.engine) return;
    const hint = this.hint;
    let bubbleVisible = false;
    if (hint && hint.anchor) {
      const p = this.engine.project(hint.anchor, this._proj);
      if (p.visible) {
        bubbleVisible = true;
        setTransform(this.bubble, `translate3d(${Math.round(p.x)}px, ${Math.round(p.y)}px, 0) translate(-50%, -100%)`);
      }
    }
    if (bubbleVisible !== this._bubbleShown) {
      this._bubbleShown = bubbleVisible;
      setHidden(this.bubble, !bubbleVisible);
    }

    const msg = this.hintMsg;
    if (!msg) return;
    let anchored = false;
    if (msg.anchorId && this.resolver && !(bubbleVisible && hint && hint.targetId === msg.anchorId)) {
      if (this.resolver(msg.anchorId, this._anchor)) {
        const p = this.engine.project(this._anchor, this._proj);
        if (p.visible) {
          anchored = true;
          setTransform(this.hintEl, `translate3d(${Math.round(p.x)}px, ${Math.round(p.y - 8)}px, 0) translate(-50%, -100%)`);
        }
      }
    }
    if (anchored === this._hintDocked) {
      this._hintDocked = !anchored;
      toggleClass(this.hintEl, 'is-docked', !anchored);
      if (!anchored) setTransform(this.hintEl, '');
    }
  }

  // -------------------------------------------------------------------------------------------
  // Help-bridge offer (pauses with reason 'help')
  // -------------------------------------------------------------------------------------------

  _helpOffer(p) {
    if (!p || !p.bridgeId) return;
    if (this._helpOpen) { this._helpQueue.push(p.bridgeId); return; }
    this._openHelp(p.bridgeId);
  }

  _openHelp(bridgeId) {
    this._helpOpen = bridgeId;
    this._helpOpenedAt = nowMs();
    this.bus.emit(EV.GAME_PAUSE, { reason: 'help' });
    const accept = h('button', { class: 'a3d-btn a3d-btn-primary a3d-btn-lg', type: 'button', 'data-a3d-primary': '',
      onclick: () => this._choose(true) }, icon('route'), ' ', S.helpAccept);
    const decline = h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-lg', type: 'button',
      onclick: () => this._choose(false) }, S.helpDecline);
    this.helpEl = h('div', { class: 'a3d-modal a3d-help', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'a3d-help-title', 'data-a3d-ui': '' },
      h('div', { class: 'a3d-panel a3d-help-panel' },
        h('div', { class: 'a3d-help-badge', 'aria-hidden': 'true' }, icon('life-ring')),
        h('h2', { class: 'a3d-title-md', id: 'a3d-help-title' }, S.helpTitle),
        h('p', { class: 'a3d-text-muted' }, S.helpText),
        h('div', { class: 'a3d-actions a3d-actions-stack' }, accept, decline)));
    this.modalRoot.appendChild(this.helpEl);
    setTimeout(() => { if (this.helpEl) focusPrimary(this.helpEl); }, 120);
  }

  _choose(accepted) {
    const id = this._helpOpen;
    if (!id || nowMs() - this._helpOpenedAt < 250) return;
    if (this.audio) this.audio.play('ui');
    this._closeHelp(accepted);
  }

  _closeHelp(accepted) {
    const id = this._helpOpen;
    this._helpOpen = null;
    if (this.helpEl && this.helpEl.parentNode) this.helpEl.parentNode.removeChild(this.helpEl);
    this.helpEl = null;
    if (accepted !== null && id) this.bus.emit(accepted ? EV.HELP_ACCEPTED : EV.HELP_DECLINED, { bridgeId: id });
    this.bus.emit(EV.GAME_RESUME, { reason: 'help' });
    if (accepted !== null && this._helpQueue.length) {
      const next = this._helpQueue.shift();
      setTimeout(() => { if (!this._helpOpen) this._openHelp(next); }, 400);
    }
  }

  isModalOpen() {
    return !!this._helpOpen;
  }

  handleNav(nav) {
    if (!this._helpOpen || !this.helpEl) return;
    if (nav.back) { this._choose(false); return; }
    navigate(this.helpEl, nav);
  }

  dispose() {
    for (const off of this._offs) off();
    this._offs.length = 0;
    if (this._helpOpen) {
      // Never leave P4 waiting: a dispose answers the pending offer.
      const id = this._helpOpen;
      this._helpOpen = null;
      if (this.helpEl && this.helpEl.parentNode) this.helpEl.parentNode.removeChild(this.helpEl);
      this.bus.emit(EV.HELP_DECLINED, { bridgeId: id });
    }
    if (this.el.parentNode) this.el.parentNode.removeChild(this.el);
  }
}
