// 実ブラウザでの検証: 決定論（描画順に依らず同じ画素）・木道の埋没なし・UI 操作・コンソール警告なし・描画速度
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { curve } from '../src/core/cameraPath.js';
import { ROOT, launch } from './browser.mjs';

const b = await launch(), results = [];
const check = (ok, msg) => { results.push(ok); console.log(`${ok ? 'OK' : 'NG'} ${msg}`); };
const offline = async () => {
  const { page, errors } = await b.open('/index.html?offline=1&w=960&h=540', { width: 960, height: 540 });
  const hash = async (f) => createHash('sha256').update(await page.evaluate((n) => window.__DAWN_CAPE__.captureFrame(n), f)).digest('hex');
  const A = []; for (const f of [300, 1200, 2160, 2760]) A.push(await hash(f));
  return { page, errors, hash, A };
};
const [one, two] = await Promise.all([offline(), offline()]);
const back = []; for (const f of [2760, 2160, 1200, 300]) back.unshift(await one.hash(f));
check(one.A.join() === back.join(), '同じフレームは描く順序に依らず画素一致');
check(one.A.join() === two.A.join(), 'ページを開き直しても画素一致');
check(new Set(one.A).size === 4, '4幕のフレームはそれぞれ異なる');

const hidden = await one.page.evaluate(() => { // terrain_spec.verification: 灯台は 0-55s 不可視 / 70-105s 可視
  const A = window.__DAWN_CAPE__; let before = 0, after = 1;
  for (let t = 0; t <= 55; t += 2.5) before = Math.max(before, A.setTime(t).lighthouseReveal);
  for (let t = 70; t <= 105; t += 2.5) after = Math.min(after, A.setTime(t).lighthouseReveal);
  return [before, after];
});
check(hidden[0] < 0.01 && hidden[1] > 0.99, `灯台の灯: 0-55s 最大 ${hidden[0].toFixed(3)} / 70-105s 最小 ${hidden[1].toFixed(3)}`);
for (const segments of [512, 1024]) {
  const gap = await one.page.evaluate((n) => { // 踏板の上面に対する地形メッシュ（三角形の補間含む）の最大突出
    const { cam, field } = window.__DAWN_CAPE__.stage, cell = field.size / n, half = field.size / 2, H = (c, r) => field.height(c * cell - half, r * cell - half);
    let worst = -Infinity;
    for (let t = 70.2; t < 95; t += 0.05) { const vx = cam.rate('x', t), vz = cam.rate('z', t), l = Math.hypot(vx, vz) || 1;
      if (l < 0.02) continue;
      for (let s = -0.9; s <= 0.9; s += 0.1) {
        const x = cam.sample('x', t) - vz / l * s, z = cam.sample('z', t) + vx / l * s, u = (x + half) / cell, v = (z + half) / cell, c = Math.floor(u), r = Math.floor(v), fu = u - c, fv = v - r;
        const y = fu + fv < 1 ? H(c, r) + (H(c + 1, r) - H(c, r)) * fu + (H(c, r + 1) - H(c, r)) * fv : H(c + 1, r + 1) + (H(c, r + 1) - H(c + 1, r + 1)) * (1 - fu) + (H(c + 1, r) - H(c + 1, r + 1)) * (1 - fv);
        worst = Math.max(worst, y - cam.sample('ground_y', t));
      } }
    return worst;
  }, segments);
  check(gap < 0, `地形 ${segments} 分割: 木道の上面より地形が ${(-gap * 100).toFixed(1)} cm 以上低い`);
}
const drop = JSON.parse(readFileSync(join(ROOT, 'scenes/01_dawn_cape/terrain/terrain_spec.json'), 'utf8')).route.deck_drop_by_time;
const drops = Array.from({ length: 3150 }, (_, f) => curve(drop, f / 30));
const ground = await one.page.evaluate((drops) => { // 描画メッシュを真下に突き、踏板の高さを足して歩行面の標高と比べる（generate_terrain.py と同じ定義）
  const { cam, field, terrain } = window.__DAWN_CAPE__.stage, buckets = new Map(), key = (x, z) => `${Math.floor(x)},${Math.floor(z)}`;
  const pts = []; for (let f = 0; f < 3150; f++) { const t = f / 30; pts.push([cam.sample('x', t), cam.sample('z', t), cam.sample('ground_y', t) - drops[f]]); }
  const near = new Set(pts.flatMap(([x, z]) => [-1, 0, 1].flatMap((i) => [-1, 0, 1].map((j) => key(x + i, z + j)))));
  for (const { geometry: g } of terrain.children.slice(0, 64)) { const p = g.attributes.position.array, q = g.index.array;
    for (let i = 0; i < q.length; i += 3) { const v = [q[i] * 3, q[i + 1] * 3, q[i + 2] * 3], k = key(p[v[0]], p[v[0] + 2]); if (near.has(k)) { if (!buckets.has(k)) buckets.set(k, []); buckets.get(k).push(v.flatMap((a) => [p[a], p[a + 1], p[a + 2]])); } } }
  let mesh = 0, map = 0, miss = 0;
  for (const [x, z, y] of pts) {
    let top = -Infinity;
    for (const i of [-1, 0, 1]) for (const j of [-1, 0, 1]) for (const [ax, ay, az, bx, by, bz, cx, cy, cz] of buckets.get(key(x + i, z + j)) ?? []) {
      const d = (bz - cz) * (ax - cx) + (cx - bx) * (az - cz), u = ((bz - cz) * (x - cx) + (cx - bx) * (z - cz)) / d, v = ((cz - az) * (x - cx) + (ax - cx) * (z - cz)) / d;
      if (u >= -1e-6 && v >= -1e-6 && u + v <= 1 + 1e-6) top = Math.max(top, u * ay + v * by + (1 - u - v) * cy);
    }
    if (top === -Infinity) miss++; else mesh = Math.max(mesh, Math.abs(top - y));
    map = Math.max(map, Math.abs(field.height(x, z) - y));
  }
  return { n: pts.length, mesh, map, miss };
}, drops);
// 経路とハイトマップの差は元から最大 3.2cm（小数1桁の公称値）。描画メッシュがそれを広げないこと
check(!ground.miss && ground.mesh < 0.0325 && ground.mesh - ground.map < 0.001, `歩行面の標高: ${ground.n} フレームで描画メッシュとの差 最大 ${(ground.mesh * 100).toFixed(2)} cm（ハイトマップとの差 ${(ground.map * 100).toFixed(2)} cm）`);
const visible = await one.page.evaluate(async () => { // 真上から描いた材質と、足音の地表 / surface_map を比べる
  const { visibleSurfaces } = await import('/scripts/surface_probe.js'), { stage } = window.__DAWN_CAPE__, { cam, field } = stage, { steps } = cam.gait;
  const seen = visibleSurfaces(stage, steps.map((s) => [s.landing_pos[0], s.landing_pos[2]])), grid = [];
  for (let t = 0.2; t < 94; t += 0.2) { const vx = cam.rate('x', t), vz = cam.rate('z', t), v = Math.hypot(vx, vz); for (let a = -0.8; a < 0.9; a += 0.2) grid.push([cam.sample('x', t) - vz / v * a, cam.sample('z', t) + vx / v * a]); }
  const got = visibleSurfaces(stage, grid);
  return { steps: steps.length, bad: steps.flatMap((s, i) => (seen[i] === s.surface_id ? [] : [[s.t, s.surface_id, seen[i]]])), n: grid.length, off: grid.filter(([x, z], i) => field.surfaceId(x, z) !== got[i]).length };
});
check(!visible.bad.length, `踏んだ点に見えている材質 = 足音の地表（${visible.steps} 歩）${visible.bad.length ? ` ${JSON.stringify(visible.bad.slice(0, 5))}` : ''}`);
check(visible.off / visible.n < 0.01, `歩行路 ±0.8m の見た目と surface_map の不一致 ${visible.off} / ${visible.n} 点（境界線上のみ許容）`);
check(!one.errors.length && !two.errors.length, `オフライン描画のコンソール警告なし ${one.errors.slice(0, 2)}`);
const { stats } = await one.page.evaluate(() => window.__DAWN_CAPE__.getState());
check(stats.terrainPbr && stats.assetPbr.join() === 'cairn_stone,lighthouse_plaster,weathered_wood', `CC0 PBR: 地形=${stats.terrainPbr} / 資産=${stats.assetPbr}（地形分の読み込み ${stats.textureMs} ms）`);
await two.page.close(); await one.page.close();
for (const [name, glob] of [['マニフェスト', '**/textures_manifest.json'], ['画像の一部', '**/{wet_rock,weathered_wood}/albedo.jpg']]) { // 欠けていても手続きテクスチャで描ける
  const { page: p, errors: e } = await b.open('/index.html?offline=1&w=480&h=270&terrain=256&t=72', { width: 480, height: 270 }, glob), s = (await p.evaluate(() => window.__DAWN_CAPE__?.getState()))?.stats;
  const rest = e.filter((m) => !m.includes('404'));
  check(s && !s.terrainPbr && !s.assetPbr.includes('weathered_wood') && !rest.length, `${name}が無くても描画できる（資産の PBR: ${s?.assetPbr.join() || 'なし'}） ${rest.slice(0, 2)}`);
  await p.close();
}

const { page, errors } = await b.open('/index.html', { width: 1440, height: 810 });
const state = () => page.evaluate(() => window.__DAWN_CAPE__.getState());
const s = await page.evaluate(() => window.__DAWN_CAPE__.setTime(40));
check(s.time === 40 && s.act === 2 && s.surfaceId === 2 && s.fogVisibility === 45, `setTime(40) → 第${s.act}幕 / 地表${s.surfaceId} / 視程${s.fogVisibility}m`);
const r = await page.evaluate(() => window.__DAWN_CAPE__.renderFrame(2160));
check(r.time === 72 && r.frame === 2160, `renderFrame(2160) → t=${r.time}`);
const LABEL = { wet_rock: '濡れた岩', damp_grass_soil: '朝露の草土', wet_gravel: '濡れた砂利', weathered_wood: '木道' };
const hud = await page.evaluate(() => { // 各着地の直後と、最初の着地の前
  const A = window.__DAWN_CAPE__, read = (t) => { const { surface, surfaceId, surfaceFoot, activeStep, pivotFoot, leftFoot, rightFoot, nextLanding } = A.setTime(t); return { surface, surfaceId, surfaceFoot, activeStep, pivotFoot, leftFoot, rightFoot, nextLanding, text: document.querySelector('#surface').textContent }; };
  A.stage.setSize(160, 90);
  const out = { start: read(0), steps: A.stage.cam.gait.steps.map((step) => ({ step, s: read(step.t + 0.001) })) };
  dispatchEvent(new Event('resize'));
  return out;
});
const wrong = hud.steps.filter(({ step, s }) => s.surfaceId !== step.surface_id || s.activeStep.t !== step.t || s.text !== `${step.foot === 'left' ? 'L' : 'R'} ${LABEL[step.surface]}`);
check(!wrong.length, `HUD と getState() の地表 = 着地した足の接地面（${hud.steps.length} 歩、例「${hud.steps[0].s.text}」「${hud.steps.at(-1).s.text}」）${wrong.length ? ` ${JSON.stringify(wrong[0])}` : ''}`);
check(hud.start.activeStep === null && hud.start.surfaceId === 1 && hud.start.leftFoot.length === 3 && hud.start.rightFoot.length === 3 && hud.start.nextLanding.t > 0, `最初の着地前は立っている場所の地表（「${hud.start.text}」）`);
await page.click('#acts button:nth-child(3)');
check((await state()).time === 55, '第3幕へジャンプ');
if (process.argv[2]) await page.screenshot({ path: process.argv[2] });
await page.keyboard.press('KeyH');
check(await page.evaluate(() => getComputedStyle(document.querySelector('#panel')).visibility) === 'hidden', 'H キーで UI 非表示');
await page.keyboard.press('KeyH');
await page.evaluate(() => document.activeElement.blur());
await page.keyboard.press('Space');
await page.waitForTimeout(1500);
await page.keyboard.press('Space');
const t1 = (await state()).time; await page.waitForTimeout(300);
check(t1 > 55.5 && (await state()).time === t1, `Space で再生 (→ ${t1.toFixed(2)}s) / 一時停止`);
check(!errors.length, `プレビューのコンソール警告なし ${errors.slice(0, 2)}`);
const ms = await page.evaluate(() => { // GPU 完了まで待って計測
  const A = window.__DAWN_CAPE__, g = A.stage.renderer.getContext(), px = new Uint8Array(4), out = {};
  A.stage.setSize(1920, 1080);
  for (const t of [10, 40, 72, 92]) { const run = (n) => { for (let i = 0; i < n; i++) { A.stage.render(t + i / 30); g.readPixels(0, 0, 1, 1, g.RGBA, g.UNSIGNED_BYTE, px); } }; run(3); const s0 = performance.now(); run(30); out[t] = +((performance.now() - s0) / 30).toFixed(1); }
  return out;
});
console.log(`1920x1080 の1フレーム (ms): ${JSON.stringify(ms)}`);
await b.close();
const ok = results.every(Boolean);
console.log(ok ? '検証成功' : '検証失敗');
process.exit(ok ? 0 : 1);
