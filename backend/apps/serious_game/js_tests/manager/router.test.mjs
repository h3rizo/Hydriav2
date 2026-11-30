import test from 'node:test';
import assert from 'node:assert/strict';
import { Router } from 'a3d/manager/sim/Router.js';
import { loadMap, MAP_CODES } from './helpers.mjs';

for (const code of MAP_CODES) {
  test(`routeur ${code} : contrôles serveur à ±3 %`, () => {
    const map = loadMap(code);
    const router = new Router(map);
    assert.equal(map.checks.length, 20);
    for (const c of map.checks) {
      for (const profile of ['moto', 'pied']) {
        const s = router.seconds({ village: c.from }, { village: c.to }, { profile });
        const r = router.route({ village: c.from }, { village: c.to }, { profile });
        const ref = c[`${profile}_s`];
        assert.ok(Math.abs(s / ref - 1) < 0.03, `${c.from}->${c.to} ${profile} ${s} vs ${ref}`);
        assert.ok(Math.abs(r.seconds - s) < 1e-6);
        assert.equal(r.pts.length, r.times.length);
        for (let i = 1; i < r.times.length; i++) assert.ok(r.times[i] >= r.times[i - 1] - 1e-9);
      }
    }
  });
}

test('saison des pluies : piste plus lente, bottes moins pénalisantes', () => {
  const map = loadMap('vavatenina');
  const router = new Router(map);
  const i = map.edges.findIndex((e) => e.cat === 'piste' && !e.kmh && e.len_m > 100);
  const dry = router.edgeSeconds(i, 'moto', 0, false);
  const wet = router.edgeSeconds(i, 'moto', 1, false);
  const boots = router.edgeSeconds(i, 'moto', 1, true);
  assert.ok(Math.abs(wet / dry - 1 / 0.6) < 1e-9);
  assert.ok(Math.abs(boots / dry - 1 / 0.8) < 1e-9);
});

test('tronçon coupé : détour plus long ou chemin impossible', () => {
  const map = loadMap('anjahambe');
  const router = new Router(map);
  const c = map.checks[0];
  const before = router.seconds({ village: c.from }, { village: c.to }, { profile: 'moto' });
  const longest = map.edges.filter((e) => e.len_m > 300).map((e) => e.id);
  router.setCuts([longest[0]]);
  const one = router.seconds({ village: c.from }, { village: c.to }, { profile: 'moto' });
  assert.ok(one >= before - 1e-9);
  router.setCuts(map.edges.map((e) => e.id));
  assert.equal(router.seconds({ village: c.from }, { village: c.to }, { profile: 'moto' }), Infinity);
  router.setCuts([]);
  assert.ok(Number.isFinite(router.seconds({ village: c.from }, { village: c.to }, { profile: 'moto' })));
});
