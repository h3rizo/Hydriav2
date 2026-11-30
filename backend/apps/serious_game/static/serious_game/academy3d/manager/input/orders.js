// Ordre contextuel (spec Gestionnaire §6.1) : traduit « unités choisies + cible » en commande de simulation. Sans three.
import { canDo } from 'a3d/manager/sim/tasks.js';

function openTask(sim, pred) { return sim.s.tasks.find((t) => !t.removed && pred(t)) || null; }

/**
 * Propose l'action pour une cible : {label, cmd} ou null.
 * cible : {kind:'ouvrage'|'village'|'unit'|'ground', id?, index?, x?, z?}
 */
export function contextAction(sim, unitIds, target, picking = null, view = null) {
  const s = sim.s;
  const units = unitIds.map((id) => s.units.find((u) => u.id === id && !u.removed)).filter(Boolean);
  if (!units.length || !target) return null;
  const can = (type) => units.filter((u) => canDo(u, type)).map((u) => u.id);
  const move = (village, label) => ({ label, cmd: { type: 'move', unitIds: units.map((u) => u.id), target: { village } } });

  if (target.kind === 'ouvrage') {
    const oi = target.index;
    const o = s.ouvrages[oi];
    const repair = openTask(sim, (t) => t.type === 'REPAIR' && t.ouvrage === oi);
    if (repair && can('REPAIR').length) return { label: 'Réparer', cmd: { type: 'assign', unitIds: can('REPAIR'), taskId: repair.id } };
    const validate = openTask(sim, (t) => t.type === 'VALIDATE' && t.ouvrage === oi);
    if (validate && can('VALIDATE').length) return { label: 'Valider sur place', cmd: { type: 'assign', unitIds: can('VALIDATE'), taskId: validate.id } };
    if (o.managed && o.state === 'ok' && can('PREVENTIVE').length) {
      return { label: 'Visite d’entretien', cmd: { type: 'preventive', ouvrageId: o.id, unitId: can('PREVENTIVE')[0] } };
    }
    return move(o.village, 'Se déplacer');
  }
  if (target.kind === 'village') {
    const vid = target.id;
    const restore = openTask(sim, (t) => t.type === 'RESTORE' && t.village === vid);
    if (restore && can('RESTORE').length) return { label: 'Remettre en eau', cmd: { type: 'assign', unitIds: can('RESTORE'), taskId: restore.id } };
    const collect = openTask(sim, (t) => t.type === 'COLLECT' && t.village === vid);
    if (collect && can('COLLECT').length) return { label: 'Encaisser', cmd: { type: 'assign', unitIds: can('COLLECT'), taskId: collect.id } };
    const cut = openTask(sim, (t) => t.type === 'CUT' && t.village === vid);
    if (cut && can('CUT').length) return { label: 'Couper les impayés', cmd: { type: 'assign', unitIds: can('CUT'), taskId: cut.id } };
    if (vid === s.bureau) return move(vid, 'Retour au bureau (dépôt)');
    return move(vid, 'Se déplacer');
  }
  if (target.kind === 'ground' && picking && view) {
    const v = picking.nearestVillage(target.x, target.z, view);
    return v ? move(v.id, `Aller à ${v.nom}`) : null;
  }
  return null;
}
