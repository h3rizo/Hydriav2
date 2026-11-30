// ui/QuizModal.js — quiz modal with server grading (spec §13.4). Three-free.
// Every QUIZ_REQUEST is answered by QUIZ_DONE for the same slot (right, wrong or skipped): P4 waits for it.
// Online: each choice is POSTed to /api/repondre/ and graded by the server (expected answers never reach the
// client). Offline (fallback questions with `correct` flags) or after a network failure: graded locally.
import { EV } from 'a3d/core/events.js';
import { h, text, icon, setHidden, toggleClass, clear, focusEl, focusables, navigate, nowMs, pulse } from 'a3d/ui/dom.js';
import { S, fmt } from 'a3d/ui/strings.js';

const OPEN_GUARD_MS = 300;

export class QuizModal {
  constructor({ root, bus, api, input = null, speech = null, strings = S, audio = null }) {
    this.root = root;
    this.bus = bus;
    this.api = api;
    this.input = input;
    this.speech = speech;
    this.S = strings || S;
    this.audio = audio;
    this.runId = null;
    this.mode = 'offline';
    this.questions = {};
    this._answers = new Map();   // slot -> attempts[]
    this.st = null;              // open state
    this._queue = [];
    this._offs = [bus.on(EV.QUIZ_REQUEST, (p) => this._onRequest(p))];
    this._speechOff = speech && speech.onChange ? speech.onChange(() => this._syncListen()) : null;
  }

  /** questionsBySlot: {q1: Question}; mode 'online' | 'offline'. */
  setRun({ runId = null, questionsBySlot = {}, mode = 'offline' } = {}) {
    if (this.st) this.abort();
    this.runId = runId || null;
    this.mode = mode === 'online' && runId ? 'online' : 'offline';
    this.questions = questionsBySlot || {};
    this._answers = new Map();
    this._queue.length = 0;
  }

  /** [{slot, attempts}] for every slot answered during the run. */
  getAnswers() {
    const out = [];
    for (const [slot, attempts] of this._answers) if (attempts.length) out.push({ slot, attempts: attempts.slice() });
    return out;
  }

  isOpen() {
    return !!this.st;
  }

  _onRequest(p) {
    if (!p || !p.slot) return;
    const q = this.questions[p.slot];
    if (!q || !Array.isArray(q.options) || q.options.length < 2) {
      this.bus.emit(EV.QUIZ_DONE, { slot: p.slot, skipped: true, firstTryCorrect: false, attempts: [], solved: true, offlineGraded: false });
      return;
    }
    if (this.st) { this._queue.push(p); return; }
    this.open(p.slot, p.title || '');
  }

  // -------------------------------------------------------------------------------------------
  // Open / build
  // -------------------------------------------------------------------------------------------

  open(slot, title) {
    const q = this.questions[slot];
    if (!q) return;
    this.bus.emit(EV.GAME_PAUSE, { reason: 'quiz' });
    const isVf = q.type === 'vrai_faux' || q.options.length === 2;
    const st = {
      slot, q, isVf, attempts: [], firstCorrect: false, solved: false, busy: false, done: false,
      offlineGraded: false, openedAt: nowMs(), buttons: new Map(),
    };
    this.st = st;

    this.feedbackMsg = text('');
    this.feedbackExpl = text('');
    this.feedbackIcon = icon('circle-check');
    this.feedbackExplEl = h('p', { class: 'a3d-quiz-expl' }, this.feedbackExpl.node);
    this.feedback = h('div', { class: 'a3d-quiz-feedback', hidden: true, role: 'status', 'aria-live': 'assertive' },
      h('span', { class: 'a3d-quiz-feedback-icon', 'aria-hidden': 'true' }, this.feedbackIcon),
      h('div', { class: 'a3d-quiz-feedback-body' }, h('strong', null, this.feedbackMsg.node), this.feedbackExplEl));

    this.checkingEl = h('span', { class: 'a3d-quiz-checking', hidden: true }, icon('spinner', 'fa-spin'), ' ', this.S.quizChecking);
    this.continueT = text(this.S.quizContinue);
    this.continueBtn = h('button', { class: 'a3d-btn a3d-btn-primary a3d-btn-lg a3d-quiz-continue', type: 'button', hidden: true,
      'data-a3d-primary': '', onclick: () => this._finish() }, this.continueT.node, ' ', icon('arrow-right'));

    const optionsEl = h('div', { class: 'a3d-quiz-options ' + (isVf ? 'is-vf' : 'is-qcm'), role: 'group' });
    q.options.slice(0, 4).forEach((opt, i) => {
      const stateIcon = h('span', { class: 'a3d-quiz-opt-state', 'aria-hidden': 'true' });
      const btn = h('button', {
        class: 'a3d-quiz-opt', type: 'button', data: { choice: opt.id },
        onclick: () => this._choose(opt.id),
      },
      h('span', { class: 'a3d-quiz-key', 'aria-hidden': 'true' }, String(i + 1)),
      h('span', { class: 'a3d-quiz-opt-text' }, isVf ? vfIcon(opt.text) : null, String(opt.text || '')),
      stateIcon);
      st.buttons.set(opt.id, { btn, stateIcon });
      optionsEl.appendChild(btn);
    });

    this.listenT = text(this.S.quizListen);
    this.listenBtn = h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-sm a3d-quiz-listen', type: 'button',
      onclick: () => this._toggleListen() }, icon('volume-high'), ' ', this.listenT.node);

    const n = Math.min(4, q.options.length);
    this.keysHint = h('span', { class: 'a3d-quiz-keys' }, fmt(this.S.quizKeysHint, { n }));
    const head = h('div', { class: 'a3d-quiz-head' },
      h('span', { class: 'a3d-quiz-kicker' }, icon('circle-question'), ' ', this.S.quizKicker,
        this.mode === 'offline' ? h('span', { class: 'a3d-chip a3d-chip-warn' }, icon('wifi'), ' ', 'Hors ligne') : null),
      this.listenBtn);

    this.panel = h('div', { class: 'a3d-panel a3d-quiz-panel', tabindex: '-1' },
      head,
      title ? h('p', { class: 'a3d-quiz-title' }, title) : null,
      h('h2', { class: 'a3d-quiz-question', id: 'a3d-quiz-q' }, String(q.text || '')),
      optionsEl,
      this.feedback,
      h('div', { class: 'a3d-quiz-foot' }, this.keysHint, this.checkingEl, this.continueBtn));
    this.el = h('div', { class: 'a3d-modal a3d-quiz', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'a3d-quiz-q', 'data-a3d-ui': '' },
      this.panel);
    this.root.appendChild(this.el);
    this._syncListen();
    this._syncKeysHint();
    // Do not focus an answer: a held Space / Enter must never answer by accident.
    focusEl(this.panel);
    pulse(this.panel, [{ transform: 'translateY(18px) scale(.97)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 320, easing: 'cubic-bezier(.2,.9,.3,1.1)' });
  }

  _syncListen() {
    if (!this.listenBtn) return;
    setHidden(this.listenBtn, !(this.speech && this.speech.available()));
  }

  _syncKeysHint() {
    if (!this.keysHint) return;
    setHidden(this.keysHint, !(this.input && this.input.device === 'kbm') || (this.st && this.st.done));
  }

  _toggleListen() {
    const sp = this.speech;
    if (!sp || !this.st) return;
    if (sp.speaking()) { sp.cancel(); this.listenT.set(this.S.quizListen); return; }
    const q = this.st.q;
    const parts = [q.text];
    q.options.slice(0, 4).forEach((o, i) => parts.push(`Réponse ${i + 1} : ${o.text}.`));
    if (this.st.done && this.feedbackExpl.value) parts.push(this.feedbackExpl.value);
    this.listenT.set(this.S.quizStop);
    sp.speak(parts.join(' '), () => { if (this.listenT) this.listenT.set(this.S.quizListen); });
  }

  // -------------------------------------------------------------------------------------------
  // Answering
  // -------------------------------------------------------------------------------------------

  _setButtonsDisabled(disabled) {
    const st = this.st;
    for (const [, b] of st.buttons) {
      const locked = b.btn.classList.contains('is-wrong') || b.btn.classList.contains('is-correct') || b.btn.classList.contains('is-dim');
      b.btn.disabled = disabled || locked;
    }
  }

  async _choose(choiceId) {
    const st = this.st;
    if (!st || st.busy || st.done) return;
    if (nowMs() - st.openedAt < OPEN_GUARD_MS) return;
    const b = st.buttons.get(choiceId);
    if (!b || b.btn.disabled) return;
    st.busy = true;
    st.attempts.push(choiceId);
    this._record(st.slot, choiceId);
    this._setButtonsDisabled(true);
    toggleClass(b.btn, 'is-picked', true);
    setHidden(this.feedback, true);

    let result = null;
    if (this.mode === 'online' && this.runId && this.api) {
      setHidden(this.checkingEl, false);
      const res = await this.api.answer(this.runId, st.slot, choiceId);
      if (this.st !== st) return;            // aborted meanwhile
      setHidden(this.checkingEl, true);
      if (res && res.ok) {
        result = {
          correct: !!res.correct, solved: !!res.solved, firstTryCorrect: !!res.first_try_correct,
          eliminated: res.eliminated || [], reveal: res.reveal_choice_ids || [], explication: res.explication || '',
        };
      }
    }
    if (!result) {
      const local = this._gradeLocally(st, choiceId);
      if (local) {
        result = local;
        st.offlineGraded = true;
      } else {
        // No answer key available (online question, network down): note the attempt, treat it as solved.
        st.offlineGraded = true;
        this._showNoted(st, choiceId);
        return;
      }
    }
    this._apply(st, choiceId, result);
  }

  _record(slot, choiceId) {
    let list = this._answers.get(slot);
    if (!list) { list = []; this._answers.set(slot, list); }
    list.push(choiceId);
  }

  /** Mirrors the server rules (game3d_services._is_solved). Returns null without an answer key. */
  _gradeLocally(st, choiceId) {
    const opts = st.q.options;
    if (!opts.some((o) => o.correct === true || o.correct === false)) return null;
    const expected = new Set(opts.filter((o) => o.correct === true).map((o) => o.id));
    const correct = expected.has(choiceId);
    const unique = new Set(st.attempts);
    const solved = st.attempts.some((a) => expected.has(a)) || st.isVf || unique.size >= opts.length - 1;
    return {
      correct, solved,
      firstTryCorrect: st.attempts.length === 1 && correct,
      eliminated: [...unique].filter((a) => !expected.has(a)),
      reveal: solved ? [...expected] : [],
      explication: solved ? (st.q.explication || '') : '',
    };
  }

  _mark(id, cls, fa) {
    const b = this.st.buttons.get(id);
    if (!b) return;
    toggleClass(b.btn, 'is-picked', false);
    toggleClass(b.btn, cls, true);
    clear(b.stateIcon);
    if (fa) b.stateIcon.appendChild(icon(fa));
  }

  _apply(st, choiceId, r) {
    st.busy = false;
    if (st.attempts.length === 1) st.firstCorrect = !!r.firstTryCorrect;
    for (const id of r.eliminated) this._mark(id, 'is-wrong', 'xmark');
    if (r.correct) {
      this._mark(choiceId, 'is-correct', 'check');
      st.solved = true;
      this._showFeedback('success', this.S.quizCorrect, r.explication, this.S.quizContinue, 'circle-check');
      if (this.audio) this.audio.play('quiz_ok');
      if (this.input) this.input.vibrate(40, 0.4);
      return;
    }
    this._mark(choiceId, 'is-wrong', 'xmark');
    if (this.audio) this.audio.play('quiz_ko');
    if (r.solved) {
      for (const id of r.reveal) this._mark(id, 'is-correct', 'check');
      for (const [id, b] of st.buttons) {
        if (!b.btn.classList.contains('is-correct') && !b.btn.classList.contains('is-wrong')) this._mark(id, 'is-dim', null);
      }
      st.solved = true;
      this._showFeedback('reveal', this.S.quizWrongSolved, r.explication, this.S.quizUnderstood, 'lightbulb');
      return;
    }
    // Wrong and not solved (QCM): try again with the remaining options.
    this._showFeedback('retry', this.S.quizTryAgain, '', null, 'rotate-left');
    this._setButtonsDisabled(false);
    const first = focusables(this.panel).find((el) => el.classList.contains('a3d-quiz-opt'));
    if (first && this.input && this.input.device !== 'touch') focusEl(first);
  }

  _showNoted(st, choiceId) {
    st.busy = false;
    st.solved = true;
    this._mark(choiceId, 'is-noted', 'check');
    for (const [id, b] of st.buttons) if (id !== choiceId) this._mark(id, 'is-dim', null);
    this._showFeedback('noted', this.S.quizNoted, '', this.S.quizContinue, 'cloud-arrow-up');
  }

  _showFeedback(kind, msg, expl, continueLabel, fa) {
    const st = this.st;
    this.feedbackMsg.set(msg);
    this.feedbackExpl.set(expl || '');
    setHidden(this.feedbackExplEl, !expl);
    this.feedbackIcon.className = 'fas fa-' + fa;
    for (const k of ['success', 'reveal', 'retry', 'noted']) toggleClass(this.feedback, 'is-' + k, k === kind);
    setHidden(this.feedback, false);
    pulse(this.feedback, [{ opacity: 0, transform: 'translateY(6px)' }, { opacity: 1, transform: 'none' }], { duration: 240, easing: 'ease-out' });
    if (continueLabel) {
      st.done = true;
      this._setButtonsDisabled(true);
      this.continueT.set(continueLabel);
      setHidden(this.continueBtn, false);
      this._syncKeysHint();
      // Short delay before focusing: a key still held from the answer must not skip the explanation.
      const btn = this.continueBtn;
      setTimeout(() => { if (this.st === st && this.input && this.input.device !== 'touch') focusEl(btn); }, 350);
      st.doneAt = nowMs();
    }
  }

  _finish() {
    const st = this.st;
    if (!st || !st.done) return;
    if (st.doneAt && nowMs() - st.doneAt < 250) return;
    if (this.audio) this.audio.play('ui');
    this.close();
  }

  /** Closes and answers P4 with QUIZ_DONE, then releases the 'quiz' pause. */
  close() {
    const st = this.st;
    if (!st) return;
    this.st = null;
    if (this.speech) this.speech.cancel();
    if (this.el && this.el.parentNode) this.el.parentNode.removeChild(this.el);
    this.el = null;
    this.panel = null;
    this.listenBtn = null;
    this.keysHint = null;
    const firstTryCorrect = st.attempts.length >= 1 && st.firstCorrect && st.attempts.length === 1;
    this.bus.emit(EV.QUIZ_DONE, {
      slot: st.slot, skipped: false, firstTryCorrect, attempts: st.attempts.slice(), solved: true,
      offlineGraded: !!st.offlineGraded,
    });
    this.bus.emit(EV.GAME_RESUME, { reason: 'quiz' });
    if (this._queue.length) {
      const next = this._queue.shift();
      setTimeout(() => { if (!this.st) this._onRequest(next); }, 150);
    }
  }

  /** Teardown while open (restart / quit): P4 still receives QUIZ_DONE. */
  abort() {
    this._queue.length = 0;
    if (this.st) {
      this.st.done = true;
      this.close();
    }
  }

  /** nav: {up, down, left, right, confirm, back, digit}. Keys 1–4 answer, arrows move, confirm validates. */
  handleNav(nav) {
    const st = this.st;
    if (!st || !nav || !this.panel) return;
    if (!st.done && !st.busy && nav.digit >= 1 && nav.digit <= 4) {
      const opt = st.q.options[nav.digit - 1];
      if (opt) this._choose(opt.id);
      return;
    }
    if (st.done && nav.confirm && document.activeElement !== this.continueBtn) {
      this._finish();
      return;
    }
    navigate(this.panel, nav);
  }

  dispose() {
    this.abort();
    for (const off of this._offs) off();
    this._offs.length = 0;
    if (this._speechOff) this._speechOff();
  }
}

function vfIcon(label) {
  const t = String(label || '').trim().toLowerCase();
  if (t === 'vrai') return icon('check', 'a3d-quiz-vf-icon');
  if (t === 'faux') return icon('xmark', 'a3d-quiz-vf-icon');
  return null;
}
