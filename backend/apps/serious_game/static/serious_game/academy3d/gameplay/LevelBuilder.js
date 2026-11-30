// gameplay/LevelBuilder.js — builds a LevelRuntime from level data: collision, static visuals, dynamic entities,
// collectibles, icons, spawn and environment (spec §11.1 build order).
import { EV } from 'a3d/core/events.js';
import { StaticWorld } from 'a3d/render/StaticWorld.js';
import * as props from 'a3d/render/props/index.js';
import { addLevelColliders, createLevelEntities } from 'a3d/gameplay/entities.js';
import { LevelRuntime } from 'a3d/gameplay/LevelRuntime.js';

const clamp01 = (v) => (v < 0 ? 0 : v > 1 ? 1 : v);

export class LevelBuilder {
  /** @param {{engine, world, bus, assists, player}} opts  world = a new CollisionWorld per level */
  constructor({ engine, world, bus, assists, player }) {
    this.engine = engine;
    this.world = world;
    this.bus = bus;
    this.assists = assists || {};
    this.player = player;
  }

  /**
   * @param {object} level  LevelData (levels/Lx_*.js)
   * @param {(p:number) => void} [onProgress]  0..1
   * @returns {Promise<LevelRuntime>}
   */
  async build(level, onProgress) {
    const { engine, world, bus, player } = this;
    let last = -1;
    const report = (p) => {
      const v = clamp01(p);
      if (v <= last || !onProgress) return;
      last = v;
      try { onProgress(v); } catch (e) { console.error('[a3d] onProgress', e); }
    };
    report(0);

    // 1–4: bounds, kill height, statics, waters, decor colliders (collision) + the matching static visuals.
    addLevelColliders(world, level);
    const staticWorld = new StaticWorld(engine, level.id);
    for (const s of level.statics || []) staticWorld.addPlatform(s);
    for (const w of level.waters || []) staticWorld.addWater(w);
    for (const d of level.decor || []) staticWorld.addDecor(d);

    // 5: static broadphase
    world.build();

    // 6: merged static meshes (time-sliced)
    try {
      await staticWorld.build((p) => report(p * 0.7));
    } catch (e) {
      staticWorld.dispose();
      throw e;
    }

    // 7–9: dynamic entities (views + default colliders), collectible field, icons
    let entities;
    try {
      entities = createLevelEntities(level, {
        world, views: props, scene: engine.scene, fx: engine.fx, onProgress: (p) => report(0.7 + p * 0.25),
      });
    } catch (e) {
      staticWorld.dispose();
      throw e;
    }
    world.build();   // idempotent; entity colliders are already indexed, this only tightens the grid bounds

    const runtime = new LevelRuntime({
      level, bus, engine, world, assists: this.assists, player, entities, views: props, scene: engine.scene, staticWorld,
    });

    // 10: player spawn
    if (player && player.spawn) player.spawn(level.spawn.pos, level.spawn.yaw);

    // 11: environment
    const theme = level.theme || {};
    if (engine.setEnvironment) engine.setEnvironment({ sky: theme.sky || 'matin', fogNear: theme.fogNear ?? null, fogFar: theme.fogFar ?? null });

    report(1);
    // 12
    bus.emit(EV.LEVEL_READY, { levelIndex: level.index, title: level.title });
    return runtime;
  }
}
