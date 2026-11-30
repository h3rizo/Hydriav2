// levels/index.js — three-free (TF). Level registry (spec §6) and the dev-only sanity check.
import L0 from 'a3d/levels/L0_premier_jour.js';
import L1 from 'a3d/levels/L1_pompe_panne.js';
import L2 from 'a3d/levels/L2_tournee.js';
import L3 from 'a3d/levels/L3_chateau.js';

export const LEVELS = Object.freeze([L0, L1, L2, L3]);

/** Level data by index, or null. */
export function getLevel(n) {
  const i = Number(n);
  return Number.isInteger(i) && i >= 0 && i < LEVELS.length ? LEVELS[i] : null;
}

export const LEVEL_META = Object.freeze(LEVELS.map((l) => Object.freeze({
  index: l.index, id: l.id, title: l.title, place: l.place, description: l.description,
  durationLabel: l.durationLabel, gouttes: l.gouttes.length, s3Label: l.stars.s3Label,
})));

// ---------------------------------------------------------------------------------------------
// Sanity check (dev only). Warns on: gouttes count / slots / times differing from the server
// `levels_meta` of the bootstrap, duplicated ids, and references (matchers, targets, effects,
// anchors, quiz slots) to unknown ids.
// ---------------------------------------------------------------------------------------------

const ENTITY_LISTS = ['movers', 'blocks', 'jumpPads', 'checkpoints', 'ouvrages', 'usagers', 'valves', 'npcs', 'triggers', 'helpBridges'];

/** Which id namespace a matcher's `where.id` refers to, per event. */
const EVENT_ID_KIND = {
  'trigger:enter': 'triggers', 'trigger:exit': 'triggers',
  'objective:done': 'objectives',
  'ouvrage:state': 'ouvrages', 'ouvrage:broken': 'ouvrages', 'ouvrage:repaired': 'ouvrages',
  'ouvrage:missed': 'ouvrages', 'ouvrage:resolved': 'ouvrages',
  'usager:state': 'usagers', 'usager:paid': 'usagers', 'usager:restored': 'usagers',
  'valve:opened': 'valves',
  'action:start': 'interactive', 'action:progress': 'interactive', 'action:cancel': 'interactive', 'action:done': 'interactive',
  'checkpoint:reached': 'checkpoints', 'goal:reached': 'goal',
};

function checkOne(level, meta, warn) {
  const tag = `[a3d] niveau ${level.index} (${level.id})`;
  const ids = new Map();      // entity id -> list name
  const byList = {};
  for (const list of ENTITY_LISTS) {
    byList[list] = new Set();
    for (const e of level[list] || []) {
      if (!e || !e.id) { warn(`${tag}: entité sans id dans ${list}`); continue; }
      if (ids.has(e.id)) warn(`${tag}: id dupliqué « ${e.id} » (${ids.get(e.id)} / ${list})`);
      ids.set(e.id, list);
      byList[list].add(e.id);
    }
  }
  for (const s of level.statics || []) {
    if (s && s.id) {
      if (ids.has(s.id)) warn(`${tag}: id dupliqué « ${s.id} » (statics)`);
      ids.set(s.id, 'statics');
    }
  }
  byList.goal = new Set();
  if (level.goal) {
    if (ids.has(level.goal.id)) warn(`${tag}: id dupliqué « ${level.goal.id} » (goal)`);
    ids.set(level.goal.id, 'goal');
    byList.goal.add(level.goal.id);
  }
  byList.interactive = new Set([...byList.ouvrages, ...byList.usagers, ...byList.valves]);
  const dupIn = (list, label) => {
    const seen = new Set();
    for (const e of list || []) {
      if (!e || !e.id) { warn(`${tag}: ${label} sans id`); continue; }
      if (seen.has(e.id)) warn(`${tag}: id dupliqué « ${e.id} » (${label})`);
      seen.add(e.id);
    }
    return seen;
  };
  byList.objectives = dupIn(level.objectives, 'objectives');
  dupIn(level.hints, 'hints');
  dupIn(level.cameraZones, 'cameraZones');
  const slots = new Set((level.quizSlots || []).map((q) => q.slot));
  const npcSteps = new Map();
  for (const n of level.npcs || []) npcSteps.set(n.id, dupIn(n.script, `script de ${n.id}`));

  const checkMatcher = (m, where) => {
    if (!m) return;
    if (typeof m.event !== 'string' || !m.event.includes(':')) { warn(`${tag}: ${where}: événement invalide « ${m.event} »`); return; }
    const w = m.where || {};
    if (w.id !== undefined) {
      const kind = EVENT_ID_KIND[m.event];
      if (kind && !byList[kind].has(w.id)) warn(`${tag}: ${where}: id inconnu « ${w.id} » pour ${m.event}`);
    }
    if (w.npcId !== undefined) {
      if (!npcSteps.has(w.npcId)) warn(`${tag}: ${where}: PNJ inconnu « ${w.npcId} »`);
      else if (w.stepId !== undefined && !npcSteps.get(w.npcId).has(w.stepId)) warn(`${tag}: ${where}: étape inconnue « ${w.stepId} » (${w.npcId})`);
    }
  };
  const checkEffects = (effects, where) => {
    for (const ef of effects || []) {
      if (ef.op === 'setSolid' && !byList.blocks.has(ef.id)) warn(`${tag}: ${where}: bloc inconnu « ${ef.id} »`);
      if (ef.op === 'setLevel' && !byList.ouvrages.has(ef.id)) warn(`${tag}: ${where}: ouvrage inconnu « ${ef.id} »`);
      if (ef.op === 'restore' && !byList.usagers.has(ef.id)) warn(`${tag}: ${where}: usager inconnu « ${ef.id} »`);
    }
  };
  for (const o of level.objectives || []) {
    checkMatcher(o.done, `objectif ${o.id}`);
    if (o.target && o.target !== '@urgent' && !ids.has(o.target)) warn(`${tag}: objectif ${o.id}: cible inconnue « ${o.target} »`);
    checkEffects(o.onDone, `objectif ${o.id}`);
  }
  for (const h of level.hints || []) {
    if (h.trigger && !byList.triggers.has(h.trigger)) warn(`${tag}: indice ${h.id}: zone inconnue « ${h.trigger} »`);
    if (h.anchorId && !ids.has(h.anchorId)) warn(`${tag}: indice ${h.id}: ancre inconnue « ${h.anchorId} »`);
    checkMatcher(h.showOn, `indice ${h.id} (showOn)`);
    checkMatcher(h.doneWhen, `indice ${h.id} (doneWhen)`);
  }
  if (level.process) {
    if ((level.process.when || []).length !== (level.process.steps || []).length) warn(`${tag}: process: when et steps de longueurs différentes`);
    (level.process.when || []).forEach((m, i) => checkMatcher(m, `process[${i}]`));
  }
  for (const v of level.valves || []) checkEffects(v.effects, `vanne ${v.id}`);
  for (const n of level.npcs || []) {
    for (const st of n.script || []) {
      checkEffects(st.effects, `PNJ ${n.id}/${st.id}`);
      if (st.when && typeof st.when === 'object' && st.when.objective && !byList.objectives.has(st.when.objective)) {
        warn(`${tag}: PNJ ${n.id}/${st.id}: objectif inconnu « ${st.when.objective} »`);
      }
      if (st.quizSlot && !slots.has(st.quizSlot)) warn(`${tag}: PNJ ${n.id}/${st.id}: quiz inconnu « ${st.quizSlot} »`);
    }
  }
  for (const list of ['ouvrages', 'usagers', 'valves']) {
    for (const e of level[list] || []) if (e.quizSlot && !slots.has(e.quizSlot)) warn(`${tag}: ${e.id}: quiz inconnu « ${e.quizSlot} »`);
  }
  for (const p of level.jumpPads || []) {
    if (p.activeAfter && !byList.objectives.has(p.activeAfter)) warn(`${tag}: tremplin ${p.id}: objectif inconnu « ${p.activeAfter} »`);
  }

  if (meta) {
    if (Number(meta.gouttes) !== level.gouttes.length) warn(`${tag}: ${level.gouttes.length} gouttes, le serveur en attend ${meta.gouttes}`);
    if (Array.isArray(meta.slots)) {
      const mine = (level.quizSlots || []).map((q) => q.slot).join(',');
      if (meta.slots.join(',') !== mine) warn(`${tag}: quiz [${mine}], le serveur attend [${meta.slots.join(',')}]`);
    }
    if (meta.min_s !== undefined && Number(meta.min_s) !== level.minTimeS) warn(`${tag}: minTimeS ${level.minTimeS} ≠ serveur ${meta.min_s}`);
    if (meta.par_s !== undefined && Number(meta.par_s) !== level.parTimeS) warn(`${tag}: parTimeS ${level.parTimeS} ≠ serveur ${meta.par_s}`);
  }
}

/**
 * Dev-only sanity check. `levelsMeta` is the bootstrap `levels_meta` ({"0": {gouttes, slots, par_s, min_s}, ...})
 * or null to check only the structure. Returns the warnings (also printed with console.warn unless `silent`).
 */
export function checkLevels(levelsMeta = null, { silent = false } = {}) {
  const out = [];
  const warn = (msg) => { out.push(msg); if (!silent) console.warn(msg); };
  LEVELS.forEach((level, i) => {
    if (level.index !== i) warn(`[a3d] niveau ${i}: index ${level.index} incohérent`);
    const meta = levelsMeta ? (levelsMeta[String(i)] || levelsMeta[i] || null) : null;
    if (levelsMeta && !meta) warn(`[a3d] niveau ${i}: absent de levels_meta`);
    checkOne(level, meta, warn);
  });
  return out;
}

// Structural checks run at load time in debug mode only (?debug=1). P5 calls checkLevels(bootstrap.levels_meta)
// to compare the counts with the server.
try {
  const search = globalThis.location && typeof globalThis.location.search === 'string' ? globalThis.location.search : '';
  if (/[?&]debug=1(?:&|$)/.test(search)) checkLevels(null);
} catch (_) { /* never block the game for a dev check */ }
