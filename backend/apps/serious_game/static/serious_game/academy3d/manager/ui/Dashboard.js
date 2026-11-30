// Tableau de bord mensuel (spec §9.1) : indicateurs, objectifs du scénario, grand livre et historique (canvas 2D).
import { h, icon } from 'a3d/ui/dom.js';
import { STAR_RULES, ruleOk, eventCounts } from 'a3d/manager/sim/objectives.js';
import { ledgerSummary } from 'a3d/manager/sim/economy.js';
import { Panel, row } from 'a3d/manager/ui/panel.js';
import { fmtAr, fmtArSigned, fmtPct, fmtDuree, fmtHeure, monthName } from 'a3d/manager/ui/format.js';
import { MS, LEDGER_CAT, RULE_LABEL } from 'a3d/manager/ui/strings_manager.js';

const LEDGER_ROWS = 60;

function kpiCard(iconName, label, value, cls = '') {
  return h('div', { class: `a3d-m-kpi ${cls}` }, icon(iconName), h('span', { class: 'a3d-m-kpi-label' }, label), h('strong', null, value));
}

/** Mini-graphique en lignes (recouvrement et satisfaction des mois clos). */
function historyChart(months) {
  const W = 320, H = 120, P = 22;
  const c = h('canvas', { class: 'a3d-m-chart', width: W * 2, height: H * 2, role: 'img', aria: { label: MS.history } });
  const g = c.getContext && c.getContext('2d');
  if (!g) return c;
  g.scale(2, 2);
  const css = getComputedStyle(document.documentElement);
  const muted = css.getPropertyValue('--a3d-muted').trim() || '#64748b';
  g.strokeStyle = 'rgba(100,116,139,0.35)'; g.lineWidth = 1;
  g.font = '10px system-ui, sans-serif'; g.fillStyle = muted;
  for (const v of [0, 50, 100]) {
    const y = H - P - (v / 100) * (H - 2 * P);
    g.beginPath(); g.moveTo(P, y); g.lineTo(W - 6, y); g.stroke();
    g.fillText(`${v}`, 2, y + 3);
  }
  const series = [['recouvrement_pct', '#0ea5e9'], ['satisfaction_pct', '#16a34a']];
  const n = months.length;
  const x = (i) => P + (n <= 1 ? (W - P - 6) / 2 : (i * (W - P - 6)) / (n - 1));
  for (const [key, color] of series) {
    g.strokeStyle = color; g.fillStyle = color; g.lineWidth = 2;
    g.beginPath();
    months.forEach((m, i) => {
      const y = H - P - ((m.kpis[key] || 0) / 100) * (H - 2 * P);
      if (i) g.lineTo(x(i), y); else g.moveTo(x(i), y);
    });
    g.stroke();
    months.forEach((m, i) => { const y = H - P - ((m.kpis[key] || 0) / 100) * (H - 2 * P); g.beginPath(); g.arc(x(i), y, 2.5, 0, Math.PI * 2); g.fill(); });
  }
  g.fillStyle = muted;
  months.forEach((m, i) => g.fillText(monthName(m.month).slice(0, 3), x(i) - 8, H - 6));
  return c;
}

export class Dashboard extends Panel {
  constructor(ui) {
    super('a3d-m-dashboard', MS.dashboard, { iconName: 'chart-line' });
    this.ui = ui;
    this.el.dataset.tut = 'dashboard';
  }

  update(view, kpis) {
    if (!this.open) return;
    const s = this.ui.sim.s;
    const sig = `${view.calendar.dayIndex}|${view.calendar.hour}|${view.version}`;
    this.render(sig, () => {
      const ledger = ledgerSummary(s.month);
      const events = eventCounts(s);
      const rules = STAR_RULES[s.scenario] || [];
      const scen = this.ui.scenario;
      return [
        h('div', { class: 'a3d-m-kpis' },
          kpiCard('coins', MS.recovery, fmtPct(kpis.recouvrement_pct), kpis.recouvrement_pct < 60 ? 'is-warn' : ''),
          kpiCard('face-smile', MS.satisfaction, fmtPct(kpis.satisfaction_pct), kpis.satisfaction_pct < 50 ? 'is-warn' : ''),
          kpiCard('faucet', MS.availability, fmtPct(kpis.disponibilite_pct)),
          kpiCard('stopwatch', MS.repairDelay, kpis.delai_reparation_h ? fmtDuree(kpis.delai_reparation_h * 3600) : '—'),
          kpiCard('file-invoice-dollar', MS.unpaid, fmtAr(kpis.impayes)),
          kpiCard('faucet', MS.managed, String(kpis.ouvrages_geres))),
        kpis.recouvrement_kiosque_j5_pct !== undefined || kpis.recouvrement_volume_j15_pct !== undefined
          ? h('p', { class: 'a3d-m-muted' },
            `Kiosques encaissés au 5 : ${fmtPct(kpis.recouvrement_kiosque_j5_pct ?? 0)} · branchements au 15 : ${fmtPct(kpis.recouvrement_volume_j15_pct ?? 0)}`)
          : null,
        rules.length ? h('div', { class: 'a3d-m-objectives' },
          h('h4', null, MS.objectives),
          h('ul', null,
            h('li', { class: 'is-info' }, icon('star'), ` ${MS.starComplete}${scen && scen.days ? ` (${MS.days(scen.days)})` : ''}`),
            rules.map((r) => {
              const ok = ruleOk(r, kpis, events);
              return h('li', { class: ok ? 'is-ok' : '' }, icon(ok ? 'circle-check' : 'circle'), ` ${RULE_LABEL[r] || r}`);
            })),
          h('p', { class: 'a3d-m-muted' }, `Il faut aussi au moins 10 ordres donnés vous-même (actuellement ${s.playerCommands}).`)) : null,
        h('h4', null, MS.ledger),
        h('div', { class: 'a3d-m-ledger-sum' },
          row(MS.receipts, fmtAr(ledger.recettes), 'is-ok'),
          row(MS.charges, fmtAr(ledger.charges - ledger.investissements)),
          row(MS.invest, fmtAr(ledger.investissements)),
          row(MS.operating, fmtArSigned(ledger.solde), ledger.solde < 0 ? 'is-danger' : 'is-ok'),
          row(MS.cash, fmtAr(view.cash), view.cash < 0 ? 'is-danger' : '')),
        h('div', { class: 'a3d-m-cats' }, Object.entries(ledger.byCat).sort((a, b) => a[1] - b[1]).map(([cat, amount]) =>
          h('span', { class: `a3d-m-chip ${amount >= 0 ? 'is-ok' : ''}` }, `${LEDGER_CAT[cat] || cat} ${fmtArSigned(amount)}`))),
        h('details', { class: 'a3d-m-ledger' },
          h('summary', null, `Détail (${s.month.ledger.length} lignes)`),
          h('table', null, h('tbody', null, s.month.ledger.slice(-LEDGER_ROWS).reverse().map(([t, label, amount]) => {
            const day = Math.floor(t / 86400) % 30 + 1;
            return h('tr', null, h('td', null, `${day} · ${fmtHeure(Math.floor((t % 86400) / 60))}`), h('td', null, label),
              h('td', { class: amount < 0 ? 'is-neg' : 'is-pos' }, fmtArSigned(amount)));
          })))),
        s.closedMonths.length ? [h('h4', null, MS.history), historyChart(s.closedMonths.slice(-12)),
          h('p', { class: 'a3d-m-legend' }, h('span', { class: 'is-rec' }, MS.recovery), ' ', h('span', { class: 'is-sat' }, MS.satisfaction))] : null,
        scen && scen.fiche && scen.fiche.length ? h('div', { class: 'a3d-m-fiche' }, h('h4', null, MS.fiche), h('ul', null, scen.fiche.map((f) => h('li', null, f)))) : null,
      ].flat();
    });
  }
}
