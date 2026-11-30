// Écrans du mode Gestionnaire (spec §9.1) : choix du mode, choix du scénario, carrière, fin de scénario, bilan mensuel.
// S'appuie sur ui/Screens.js (hôte, navigation clavier/manette, focus) via screens._show().
import { h, icon } from 'a3d/ui/dom.js';
import { STAR_RULES } from 'a3d/manager/sim/objectives.js';
import { SCENARIOS, SCENARIO_ORDER } from 'a3d/manager/data/scenarios/index.js';
import { fmtAr, fmtArSigned, fmtPct, fmtDuree } from 'a3d/manager/ui/format.js';
import { MS, RULE_LABEL, RANK_TITLE } from 'a3d/manager/ui/strings_manager.js';

const popcount = (m) => ((m & 1) + ((m >> 1) & 1) + ((m >> 2) & 1));
const SCEN_ICON = { S1_premier_mois: 'coins', S2_saison_pannes: 'wrench', S3_pluies_pistes: 'cloud-showers-heavy', S4_secteur_grandit: 'chart-line' };
const ADVISOR_FROM_PROFILE = { debutant: 'auto', occasionnel: 'suggest', joueur: 'off' };

function stars(mask, labels = []) {
  return h('div', { class: 'a3d-level-stars', aria: { label: `${popcount(mask)}/3` } },
    [0, 1, 2].map((i) => h('span', { class: `a3d-star${mask & (1 << i) ? ' is-on' : ''}`, title: labels[i] || '' }, icon('star'))));
}

function header(title, onBack, extra = null) {
  return h('header', { class: 'a3d-levels-head' },
    onBack ? h('button', { class: 'a3d-iconbtn', type: 'button', aria: { label: MS.back }, onclick: () => onBack() }, icon('arrow-left')) : null,
    h('h2', { class: 'a3d-title-lg' }, title), extra);
}

function kpiLine(label, value, cls = '') {
  return h('div', { class: `a3d-m-row ${cls}` }, h('span', { class: 'a3d-m-row-label' }, label), h('strong', { class: 'a3d-m-row-value' }, value));
}

function kpiBlock(k) {
  return h('div', { class: 'a3d-m-end-kpis' },
    kpiLine(MS.recovery, fmtPct(k.recouvrement_pct)),
    kpiLine(MS.satisfaction, fmtPct(k.satisfaction_pct)),
    kpiLine(MS.availability, fmtPct(k.disponibilite_pct)),
    k.delai_reparation_h ? kpiLine(MS.repairDelay, fmtDuree(k.delai_reparation_h * 3600)) : null,
    kpiLine(MS.operating, fmtArSigned(k.solde_mois), k.solde_mois < 0 ? 'is-danger' : 'is-ok'),
    kpiLine(MS.cash, `${fmtAr(k.tresorerie_debut)} → ${fmtAr(k.tresorerie_fin)}`),
    kpiLine(MS.unpaid, fmtAr(k.impayes)));
}

export class ManagerScreens {
  constructor(screens) {
    this.screens = screens;
  }

  _show(name, body, onBack) {
    const el = h('section', { class: 'a3d-screen a3d-levels a3d-m-screen' }, h('div', { class: 'a3d-levels-wrap' }, body));
    return this.screens._show(name, el, { onBack });
  }

  hide() { this.screens.hideAll(); }

  /** Choix du mode : Terrain (plateforme) ou Gestionnaire. */
  showModeChoice({ onTerrain, onManager, onBack = null, terrainStars = 0, terrainMax = 12, managerStars = 0, managerMax = 12 }) {
    const card = (cls, ic, title, desc, starsTxt, onclick, primary) => {
      const b = h('button', { class: `a3d-level-card a3d-m-mode ${cls}`, type: 'button', onclick },
        h('div', { class: 'a3d-level-thumb', aria: { hidden: 'true' } }, icon(ic)),
        h('div', { class: 'a3d-level-body' }, h('h3', { class: 'a3d-level-title' }, title), h('p', { class: 'a3d-level-desc' }, desc)),
        h('div', { class: 'a3d-level-foot' }, h('span', { class: 'a3d-chip a3d-chip-star' }, icon('star'), ` ${starsTxt}`),
          h('span', { class: 'a3d-level-go' }, MS.play, ' ', icon('arrow-right'))));
      if (primary) b.setAttribute('data-a3d-primary', '');
      return b;
    };
    return this._show('mgr-mode', [
      header(MS.modeTitle, onBack),
      h('div', { class: 'a3d-level-grid a3d-m-mode-grid' },
        card('is-terrain', 'person-hiking', MS.modeTerrain, MS.modeTerrainDesc, `${terrainStars} / ${terrainMax}`, onTerrain, true),
        card('is-manager', 'users', MS.modeManager, MS.modeManagerDesc, `${managerStars} / ${managerMax}`, onManager, false)),
    ], onBack);
  }

  /**
   * Choix du scénario + accès à la carrière + niveau du conseiller.
   * best : {code: {stars_mask, best_score, completed}} ; profile : profil d'aide du joueur (debutant/occasionnel/joueur).
   */
  showScenarioSelect({ best = {}, unlockAll = false, careerExists = false, profile = 'occasionnel', advisor = null, onPick, onCareer, onBack }) {
    let level = advisor || ADVISOR_FROM_PROFILE[profile] || 'suggest';
    const segBtns = [];
    const seg = h('div', { class: 'a3d-m-seg', role: 'radiogroup', aria: { label: MS.advisor } },
      ['auto', 'suggest', 'off'].map((k) => {
        const b = h('button', { class: `a3d-m-seg-btn${k === level ? ' is-active' : ''}`, type: 'button', role: 'radio', aria: { checked: String(k === level) },
          onclick: () => { level = k; segBtns.forEach((x) => { const on = x.dataset.k === k; x.classList.toggle('is-active', on); x.setAttribute('aria-checked', String(on)); }); } },
        MS.advisorLevels[k]);
        b.dataset.k = k;
        segBtns.push(b);
        return b;
      }));
    let total = 0;
    let primary = null;
    const cards = SCENARIO_ORDER.map((code, i) => {
      const sc = SCENARIOS[code];
      const b = best[code] || {};
      const mask = b.stars_mask | 0;
      total += popcount(mask);
      const prev = i ? (best[SCENARIO_ORDER[i - 1]] || {}) : { stars_mask: 1 };
      const unlocked = unlockAll || i === 0 || !!(prev.stars_mask & 1) || !!prev.completed;
      const labels = [MS.starComplete, ...(STAR_RULES[code] || []).map((r) => RULE_LABEL[r] || r)];
      const body = h('div', { class: 'a3d-level-body' },
        h('p', { class: 'a3d-level-kicker' }, `Scénario ${i + 1} · ${MS.days(sc.days)}`),
        h('h3', { class: 'a3d-level-title' }, sc.titre),
        h('p', { class: 'a3d-level-desc' }, sc.intro || ''),
        b.best_score ? h('div', { class: 'a3d-level-meta' }, h('span', null, icon('trophy'), ` ${MS.bestScore} ${b.best_score}`)) : null);
      const thumb = h('div', { class: `a3d-level-thumb is-l${i}`, aria: { hidden: 'true' } }, h('span', { class: 'a3d-level-num' }, String(i + 1)), icon(SCEN_ICON[code] || 'faucet'));
      if (!unlocked) {
        return h('div', { class: 'a3d-level-card is-locked', aria: { disabled: 'true' } }, thumb, body,
          h('div', { class: 'a3d-level-lock' }, icon('lock'), h('span', null, 'Terminez le scénario précédent')));
      }
      const card = h('button', { class: 'a3d-level-card', type: 'button', onclick: () => onPick && onPick(code, level) }, thumb, body,
        h('div', { class: 'a3d-level-foot' }, stars(mask, labels), h('span', { class: 'a3d-level-go' }, mask & 1 ? MS.replay : MS.play, ' ', icon('arrow-right'))));
      if (!primary && !(mask & 1)) primary = card;
      return card;
    });
    if (primary) primary.setAttribute('data-a3d-primary', '');
    const career = h('button', { class: 'a3d-level-card a3d-m-career-card', type: 'button', onclick: () => onCareer && onCareer(level) },
      h('div', { class: 'a3d-level-thumb', aria: { hidden: 'true' } }, icon('briefcase')),
      h('div', { class: 'a3d-level-body' }, h('p', { class: 'a3d-level-kicker' }, MS.career), h('h3', { class: 'a3d-level-title' }, careerExists ? MS.careerContinue : MS.careerNew),
        h('p', { class: 'a3d-level-desc' }, MS.careerDesc)),
      h('div', { class: 'a3d-level-foot' }, h('span', { class: 'a3d-level-go' }, MS.play, ' ', icon('arrow-right'))));
    return this._show('mgr-scenarios', [
      header(MS.scenarios, onBack, h('span', { class: 'a3d-chip a3d-chip-star' }, icon('star'), ` ${total} / ${SCENARIO_ORDER.length * 3}`)),
      h('div', { class: 'a3d-m-advisor-pick' }, h('span', null, icon('lightbulb'), ` ${MS.advisor} :`), seg,
        h('span', { class: 'a3d-m-muted' }, 'Le mode automatique n’empêche pas les étoiles mais réduit le score de 10 %.')),
      h('div', { class: 'a3d-level-grid' }, cards, career),
    ], onBack);
  }

  /** Carrière existante : continuer ou recommencer. career : réponse de load_career().career. */
  showCareer({ career, onContinue, onNew, onReset, onBack }) {
    const exists = !!career;
    const hist = exists ? (career.kpi_history || []) : [];
    const last = hist[hist.length - 1] || null;
    let confirmReset = false;
    const resetBtn = h('button', { class: 'a3d-btn a3d-btn-ghost a3d-btn-danger-soft', type: 'button', onclick: () => {
      if (!confirmReset) { confirmReset = true; resetBtn.lastChild.nodeValue = ` ${MS.careerReset} : confirmer`; note.hidden = false; return; }
      onReset && onReset();
    } }, icon('rotate-left'), ` ${MS.careerReset}`);
    const note = h('p', { class: 'a3d-m-warn', hidden: true }, MS.careerResetConfirm);
    return this._show('mgr-career', [
      header(MS.career, onBack),
      h('div', { class: 'a3d-m-card a3d-m-career' },
        exists ? [
          h('h3', null, icon('id-badge'), ` ${career.rank_title || RANK_TITLE[career.rank] || ''}`),
          kpiLine('Mois joués', String(career.month_index || 0)),
          kpiLine(MS.cash, fmtAr(career.cash || 0)),
          last ? kpiLine(`${MS.recovery} (dernier mois)`, fmtPct(last.recouvrement || 0)) : null,
          last ? kpiLine(`${MS.satisfaction} (dernier mois)`, fmtPct(last.satisfaction || 0)) : null,
        ] : h('p', null, MS.careerDesc),
        h('div', { class: 'a3d-m-actions' },
          exists ? h('button', { class: 'a3d-btn a3d-btn-primary', type: 'button', 'data-a3d-primary': '', onclick: () => onContinue && onContinue() }, icon('play'), ` ${MS.careerContinue}`)
            : h('button', { class: 'a3d-btn a3d-btn-primary', type: 'button', 'data-a3d-primary': '', onclick: () => onNew && onNew() }, icon('play'), ` ${MS.careerNew}`),
          exists ? resetBtn : null),
        note),
    ], onBack);
  }

  /**
   * Fin de scénario. result : sim.result() ; server : réponse de finalize (ou null) ; offline : résultat en attente.
   */
  showScenarioEnd({ result, scenario, server = null, offline = false, error = null, onReplay, onNext = null, onBack }) {
    const mask = server && typeof server.stars_mask === 'number' ? server.stars_mask : result.stars_mask;
    const labels = [MS.starComplete, ...(STAR_RULES[result.scenario] || []).map((r) => RULE_LABEL[r] || r)];
    const rules = h('ul', { class: 'a3d-m-objectives-list' }, labels.map((l, i) => h('li', { class: mask & (1 << i) ? 'is-ok' : '' },
      icon(mask & (1 << i) ? 'circle-check' : 'circle'), ` ${l}`)));
    const fiche = scenario && scenario.fiche && scenario.fiche.length
      ? h('div', { class: 'a3d-m-fiche' }, h('h4', null, MS.fiche), h('ul', null, scenario.fiche.map((f) => h('li', null, f)))) : null;
    const xp = server && server.xp_gagne ? h('p', { class: 'a3d-m-xp' }, icon('bolt'), ` ${MS.xpGained(server.xp_gagne)}`) : null;
    const notice = offline ? h('p', { class: 'a3d-m-warn' }, icon('wifi'), ` ${MS.offlineResult}`)
      : (error ? h('p', { class: 'a3d-m-warn' }, icon('triangle-exclamation'), ` ${error}`) : null);
    const few = (result.player_commands || 0) < 10
      ? h('p', { class: 'a3d-m-muted' }, 'Moins de 10 ordres donnés vous-même : seules les étoiles « terminer » comptent.') : null;
    return this._show('mgr-end', [
      header(`${MS.scenarioEnd} : ${scenario ? scenario.titre : ''}`, onBack),
      h('div', { class: 'a3d-m-end' },
        h('div', { class: 'a3d-m-end-head' }, stars(mask, labels), h('strong', { class: 'a3d-m-score' }, `${MS.score} ${server && server.score !== undefined ? server.score : result.score}`), xp),
        notice, rules, few, kpiBlock(result.kpis), fiche,
        h('div', { class: 'a3d-m-actions' },
          onNext ? h('button', { class: 'a3d-btn a3d-btn-primary', type: 'button', 'data-a3d-primary': '', onclick: () => onNext() }, MS.next, ' ', icon('arrow-right')) : null,
          h('button', { class: `a3d-btn ${onNext ? 'a3d-btn-ghost' : 'a3d-btn-primary'}`, type: 'button', onclick: () => onReplay && onReplay() }, icon('rotate-right'), ` ${MS.replay}`),
          h('button', { class: 'a3d-btn a3d-btn-ghost', type: 'button', onclick: () => onBack && onBack() }, MS.back))),
    ], onBack);
  }

  /** Bilan d'un mois de carrière. data : {month, kpis, ledger} (MEV.MONTH_CLOSE) ; server : réponse de close_career_month. */
  showMonthReport({ data, server = null, offline = false, onContinue, onQuit }) {
    const k = data.kpis, l = data.ledger;
    return this._show('mgr-month', [
      header(`${MS.monthReport}`, null),
      h('div', { class: 'a3d-m-end' },
        server && server.new_rank ? h('p', { class: 'a3d-m-rankup' }, icon('medal'), ` Promotion : ${server.rank_title || RANK_TITLE[server.rank]}`) : null,
        server && server.exemplary ? h('p', { class: 'a3d-m-xp' }, icon('award'), ' Mois exemplaire') : null,
        server && server.xp_gagne ? h('p', { class: 'a3d-m-xp' }, icon('bolt'), ` ${MS.xpGained(server.xp_gagne)}`) : null,
        offline ? h('p', { class: 'a3d-m-warn' }, icon('wifi'), ` ${MS.offlineResult}`) : null,
        kpiBlock(k),
        h('div', { class: 'a3d-m-ledger-sum' },
          kpiLine(MS.receipts, fmtAr(l.recettes), 'is-ok'),
          kpiLine(MS.charges, fmtAr(l.charges - l.investissements)),
          kpiLine(MS.invest, fmtAr(l.investissements)),
          kpiLine(MS.operating, fmtArSigned(l.solde), l.solde < 0 ? 'is-danger' : 'is-ok')),
        h('div', { class: 'a3d-m-actions' },
          h('button', { class: 'a3d-btn a3d-btn-primary', type: 'button', 'data-a3d-primary': '', onclick: () => onContinue && onContinue() }, MS.next, ' ', icon('arrow-right')),
          h('button', { class: 'a3d-btn a3d-btn-ghost', type: 'button', onclick: () => onQuit && onQuit() }, 'Enregistrer et quitter'))),
    ], null);
  }

  /** Menu en partie (la simulation est en pause pendant qu'il est affiché). */
  showMenu({ isCareer = false, onResume, onSaveQuit, onQuit, onFullscreen = null, isFullscreen = false }) {
    const btn = (cls, ic, label, fn, primary = false) => {
      const b = h('button', { class: `a3d-btn ${cls}`, type: 'button', onclick: () => fn && fn() }, icon(ic), ` ${label}`);
      if (primary) b.setAttribute('data-a3d-primary', '');
      return b;
    };
    const el = h('section', { class: 'a3d-screen is-overlay a3d-m-screen-menu' },
      h('div', { class: 'a3d-panel a3d-m-menu-panel' },
        h('h2', { class: 'a3d-title-lg' }, MS.paused),
        h('div', { class: 'a3d-m-menu-list' },
          btn('a3d-btn-primary', 'play', 'Reprendre', onResume, true),
          onFullscreen ? btn('a3d-btn-ghost', isFullscreen ? 'compress' : 'expand', isFullscreen ? 'Quitter le plein écran' : 'Plein écran', onFullscreen) : null,
          isCareer ? btn('a3d-btn-ghost', 'floppy-disk', 'Enregistrer et quitter', onSaveQuit)
            : btn('a3d-btn-ghost a3d-btn-danger-soft', 'door-open', 'Abandonner le scénario', onQuit))));
    return this.screens._show('mgr-menu', el, { onBack: onResume });
  }
}
