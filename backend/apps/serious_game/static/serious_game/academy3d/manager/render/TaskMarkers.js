// Icônes de tâches (spec Gestionnaire §5.3) via IconLayer : une icône par tâche ouverte, au plus 64.
import * as THREE from 'three';
import { STATE_COLORS, PALETTE } from 'a3d/render/palette.js';

const MAX = 64;
const ICON = {
  REPAIR: ['wrench', STATE_COLORS.broken], VALIDATE: ['check', PALETTE.HYDRIA_CYAN], PREVENTIVE: ['valve', 0x86efac],
  COLLECT: ['coins', PALETTE.HYDRIA_YELLOW], CUT: ['faucet_off', STATE_COLORS.overdue], RESTORE: ['droplet', STATE_COLORS.restore_pending],
  DEPOSIT: ['receipt', 0xffffff], PICKUP: ['box', 0xffffff],
};

export class TaskMarkers {
  constructor(engine, map) {
    this.engine = engine;
    this.icons = engine.fx.icons;
    this.group = new THREE.Group();
    this.group.name = 'manager-tasks';
    this.villages = new Map(map.villages.map((v) => [v.id, v]));
    this.ouvrages = new Map(map.ouvrages.map((o) => [o.id, o]));
    this.slots = [];
    for (let i = 0; i < MAX; i++) {
      const anchor = new THREE.Object3D();
      anchor.visible = false;
      this.group.add(anchor);
      const handle = this.icons.add(anchor, 0, 'wrench', 0xffffff);
      handle.setVisible(false);
      this.slots.push({ anchor, handle, taskId: null });
    }
    this._version = -1;
    engine.scene.add(this.group);
  }

  _pos(task, view) {
    if (task.ouvrage) { const o = this.ouvrages.get(task.ouvrage); if (o) return [o.x, 14, o.z]; }
    if (task.type === 'DEPOSIT' && task.unit) {
      const u = view.units.find((x) => x.id === task.unit);
      if (u) return [u.x, 9, u.z];
    }
    if (task.group) {
      const g = view.groups.find((x) => x.id === task.group);
      const v = g && this.villages.get(g.villageId);
      if (v) return [v.x + 3, 10, v.z + 3];
    }
    const v = this.villages.get(task.village);
    return v ? [v.x, 10, v.z] : null;
  }

  update(view) {
    const open = view.tasks.filter((t) => !t.removed).sort((a, b) => b.priority - a.priority).slice(0, MAX);
    for (let i = 0; i < MAX; i++) {
      const slot = this.slots[i];
      const task = open[i];
      if (!task) { slot.anchor.visible = false; slot.handle.setVisible(false); slot.taskId = null; continue; }
      const p = this._pos(task, view);
      if (!p) { slot.anchor.visible = false; slot.handle.setVisible(false); continue; }
      slot.anchor.position.set(p[0], p[1], p[2]);
      slot.anchor.visible = true;
      if (slot.taskId !== task.id) {
        const [icon, tint] = ICON[task.type] || ['question', 0xffffff];
        slot.handle.set(icon, task.assigned.length ? 0xffffff : tint);
        slot.taskId = task.id;
        slot.assigned = task.assigned.length;
      } else if (slot.assigned !== task.assigned.length) {
        const [icon, tint] = ICON[task.type] || ['question', 0xffffff];
        slot.handle.set(icon, task.assigned.length ? 0xffffff : tint);
        slot.assigned = task.assigned.length;
      }
      slot.handle.setVisible(true);
    }
  }

  /** Tâche affichée la plus proche d'un point écran (pour le picking). */
  taskSlots() { return this.slots; }

  dispose() {
    for (const s of this.slots) s.handle.remove();
    this.engine.scene.remove(this.group);
  }
}
