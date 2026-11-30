// ui/Dialogue.js — NPC dialogue panel (spec §13.5). Three-free.
// Opens on NPC_TALK, pauses with reason 'dialogue', shows one line at a time and always answers with
// DIALOGUE_CLOSED {npcId, stepId} (P4 waits for it).
import { EV } from 'a3d/core/events.js';
import { h, text, icon, setHidden, toggleClass, focusEl, isReducedMotion, nowMs } from 'a3d/ui/dom.js';
import { S } from 'a3d/ui/strings.js';

const CHARS_PER_S = 55;
const DEBOUNCE_MS = 180;
const ROLE_ICONS = Object.freeze({ cheffe: 'user-tie', magasinier: 'boxes-stacked', caissiere: 'cash-register' });

export class Dialogue {
  constructor({ root, bus, input = null, strings = S, audio = null }) {
    this.root = root;
    this.bus = bus;
    this.input = input;
    this.S = strings || S;
    this.audio = audio;
    this.cur = null;          // {npcId, stepId, name, role, lines}
    this.index = 0;
    this.shown = 0;           // characters revealed on the current line
    this._queue = [];
    this._lastAdvance = 0;
    this._build();
    this._offs = [bus.on(EV.NPC_TALK, (p) => this._onTalk(p))];
  }

  _build() {
    this.nameT = text('');
    this.roleT = text('');
    this.lineT = text('');
    this.countT = text('');
    this.btnT = text(this.S.dialogueContinue);
    this.avatarIcon = icon('user');
    this.avatar = h('div', { class: 'a3d-dialogue-avatar', 'aria-hidden': 'true' }, this.avatarIcon);
    this.btnIcon = icon('chevron-right');
    this.btn = h('button', { class: 'a3d-btn a3d-btn-primary a3d-dialogue-btn', type: 'button',
      onclick: (e) => { e.stopPropagation(); this.next(true); } }, h('span', null, this.btnT.node), ' ', this.btnIcon);
    this.lineEl = h('p', { class: 'a3d-dialogue-line', 'aria-live': 'polite' }, this.lineT.node);
    this.panel = h('div', { class: 'a3d-panel a3d-dialogue-panel' },
      this.avatar,
      h('div', { class: 'a3d-dialogue-body' },
        h('div', { class: 'a3d-dialogue-head' },
          h('span', { class: 'a3d-dialogue-name' }, this.nameT.node),
          h('span', { class: 'a3d-dialogue-role' }, this.roleT.node)),
        this.lineEl,
        h('div', { class: 'a3d-dialogue-foot' },
          h('span', { class: 'a3d-dialogue-count' }, this.countT.node),
          this.btn)));
    this.el = h('div', { class: 'a3d-modal a3d-dialogue', role: 'dialog', 'aria-modal': 'true', hidden: true, 'data-a3d-ui': '',
      onclick: () => this.next(true) }, this.panel);
    this.root.appendChild(this.el);
  }

  _onTalk(p) {
    if (!p || !p.npcId) return;
    const lines = Array.isArray(p.lines) ? p.lines.filter((l) => typeof l === 'string' && l.trim()) : [];
    if (!lines.length) {
      this.bus.emit(EV.DIALOGUE_CLOSED, { npcId: p.npcId, stepId: p.stepId });
      return;
    }
    const entry = { npcId: p.npcId, stepId: p.stepId, name: p.name || '', role: p.role || '', lines };
    if (this.cur) { this._queue.push(entry); return; }
    this._open(entry);
  }

  _open(entry) {
    this.cur = entry;
    this.index = 0;
    this.bus.emit(EV.GAME_PAUSE, { reason: 'dialogue' });
    this.nameT.set(entry.name);
    this.roleT.set(this.S.roles[entry.role] || '');
    const fa = 'fas fa-' + (ROLE_ICONS[entry.role] || 'user');
    if (this.avatarIcon.className !== fa) this.avatarIcon.className = fa;
    for (const r of Object.keys(ROLE_ICONS)) toggleClass(this.avatar, 'is-' + r, r === entry.role);
    this._lastAdvance = nowMs();
    this._showLine();
    setHidden(this.el, false);
    // Focus the button after a short delay so a held Space / Enter cannot click it by accident.
    setTimeout(() => { if (this.cur === entry) focusEl(this.btn); }, 260);
  }

  _showLine() {
    const c = this.cur;
    const line = c.lines[this.index];
    const last = this.index >= c.lines.length - 1;
    this.btnT.set(last ? this.S.dialogueClose : this.S.dialogueContinue);
    const fa = 'fas fa-' + (last ? 'check' : 'chevron-right');
    if (this.btnIcon.className !== fa) this.btnIcon.className = fa;
    this.countT.set(c.lines.length > 1 ? `${this.index + 1}/${c.lines.length}` : '');
    if (isReducedMotion(this.root)) {
      this.shown = line.length;
      this.lineT.set(line);
    } else {
      this.shown = 0;
      this.lineT.set('');
    }
  }

  /** Continue: completes the typing first, then the next line, then closes. */
  next(fromPointer = false) {
    if (!this.cur) return;
    const now = nowMs();
    if (now - this._lastAdvance < DEBOUNCE_MS) return;
    this._lastAdvance = now;
    const line = this.cur.lines[this.index];
    if (this.shown < line.length) {
      this.shown = line.length;
      this.lineT.set(line);
      return;
    }
    if (this.audio) this.audio.play('ui');
    if (this.index < this.cur.lines.length - 1) {
      this.index++;
      this._showLine();
      return;
    }
    void fromPointer;
    this.close();
  }

  close() {
    const c = this.cur;
    if (!c) return;
    this.cur = null;
    setHidden(this.el, true);
    this.bus.emit(EV.DIALOGUE_CLOSED, { npcId: c.npcId, stepId: c.stepId });
    this.bus.emit(EV.GAME_RESUME, { reason: 'dialogue' });
    if (this._queue.length) {
      const nextEntry = this._queue.shift();
      setTimeout(() => { if (!this.cur) this._open(nextEntry); }, 120);
    }
  }

  /** Typewriter. */
  update(dt) {
    const c = this.cur;
    if (!c) return;
    const line = c.lines[this.index];
    if (this.shown >= line.length) return;
    const prev = Math.floor(this.shown);
    this.shown = Math.min(line.length, this.shown + dt * CHARS_PER_S);
    const n = Math.floor(this.shown);
    if (n !== prev) this.lineT.set(line.slice(0, n));
  }

  isOpen() {
    return !!this.cur;
  }

  /** nav: {confirm, act, back, ...} (Agir / Entrée / A). */
  handleNav(nav) {
    if (!this.cur || !nav) return;
    if (nav.confirm || nav.act) this.next(false);
  }

  /** Ends any open dialogue (level teardown): P4 is always answered. */
  abort() {
    this._queue.length = 0;
    if (this.cur) this.close();
  }

  dispose() {
    this.abort();
    for (const off of this._offs) off();
    this._offs.length = 0;
    if (this.el.parentNode) this.el.parentNode.removeChild(this.el);
  }
}
