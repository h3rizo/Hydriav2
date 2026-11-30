// Retours visuels de sélection (spec Gestionnaire §5.5) : anneaux sous les unités choisies, itinéraire restant, cible survolée.
import { PALETTE } from 'a3d/render/palette.js';

const MAX_RINGS = 16;

export class Overlays {
  constructor(engine, unitLayer, ouvrageLayer) {
    this.engine = engine;
    this.units = unitLayer;
    this.ouvrages = ouvrageLayer;
    this.rings = [];
    this.selection = [];
    this.targetRing = null;
    this._pts = [];
  }

  setSelection(unitIds) { this.selection = unitIds.slice(); }

  update(view) {
    const icons = this.engine.fx.icons;
    const sel = [];
    view.units.forEach((u, i) => { if (!u.removed && this.selection.includes(u.id)) sel.push(i); });
    while (this.rings.length < Math.min(MAX_RINGS, sel.length)) this.rings.push(null);
    for (let k = 0; k < this.rings.length; k++) {
      const i = sel[k];
      if (i === undefined) { if (this.rings[k]) this.rings[k].setVisible(false); continue; }
      const anchor = this.units.anchor(i);
      if (!this.rings[k] || this.rings[k].anchor !== anchor) {
        if (this.rings[k]) this.rings[k].remove();
        this.rings[k] = icons.addRing(anchor, 2.6, PALETTE.HYDRIA_CYAN);
      }
      this.rings[k].setVisible(true);
    }
    // Itinéraire restant de la première unité choisie en déplacement.
    const first = sel.map((i) => view.units[i]).find((u) => u.moving && u.path);
    if (first && first.pathTimes) {
      const pts = this._pts; pts.length = 0;
      pts.push([first.x, 0.3, first.z]);
      for (let k = 0; k < first.path.length; k++) if (first.pathTimes[k] > first.prog) pts.push([first.path[k][0], 0.3, first.path[k][1]]);
      this.engine.fx.guide.setPath(pts.length >= 2 ? pts : null);
    } else {
      this.engine.fx.guide.setPath(null);
    }
  }

  dispose() {
    for (const r of this.rings) if (r) r.remove();
    this.engine.fx.guide.setPath(null);
  }
}
