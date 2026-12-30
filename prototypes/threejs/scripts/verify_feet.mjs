// 二足接地の検証（ブラウザ不要）: 軸足の固定・振り出しの連続性・接地面と surface_map / 木道の整合。新旧どちらのイベント形式でも同じ条件を課す
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { CameraPath } from '../src/core/cameraPath.js';
import { planBoardwalk } from '../src/world/boardwalk.js';
import { Heightfield } from '../src/world/heightfield.js';

const SCENE = join(resolve(dirname(fileURLToPath(import.meta.url)), '../../..'), 'scenes/01_dawn_cape');
const bytes = (f) => readFileSync(join(SCENE, f)), load = (f) => JSON.parse(bytes(f));
const camSpec = load('camera_path.json'), scene = load('scene_spec.json'), terrain = load('terrain/terrain_spec.json');
const field = new Heightfield(terrain, bytes('terrain/heightmap_16bit.png'), bytes('terrain/surface_map.png'));
const names = new Map(terrain.surface_materials.map((m) => [m.id, m.name])), deckSpec = scene.landmarks.find((l) => l.path_ref);
let failed = false;
const check = (ok, msg) => { failed ||= !ok; console.log(`${ok ? 'OK' : 'NG'} ${msg}`); };
const dist = (a, b) => Math.hypot(...a.map((v, i) => v - b[i])), other = (f) => (f === 'left' ? 'right' : 'left'), EPS = 1e-9;
const list = (bad) => (bad.length ? ` ${JSON.stringify(bad.slice(0, 5))}` : '');

/** 状態遷移の不変条件 */
function gait(label, spec) {
  const cam = new CameraPath(spec), { steps } = cam.gait, pos = (s, foot) => s[`${foot}FootPos`], bad = { pivot: [], land: [], next: [], predict: [] };
  for (let i = -1; i < steps.length; i++) {
    const a = i < 0 ? 0 : steps[i].t, next = steps[i + 1], b = next?.t ?? spec.duration_sec, s0 = cam.bipedalState(a);
    if (i >= 0 && (dist(pos(s0, steps[i].foot), steps[i].landing_pos) > EPS || s0.activeStep !== steps[i])) bad.land.push(steps[i].t);
    if (next ? s0.nextLanding?.t !== next.t || s0.nextLanding.surface_id !== next.surface_id || s0.swingFoot !== next.foot : s0.nextLanding !== null) bad.next.push(a);
    for (let k = 0; k <= 20; k++) {
      const s = cam.bipedalState(a + (b - a) * Math.min(k / 20, 1 - 1e-7));
      if (s.pivotFoot !== s0.pivotFoot || s.swingFoot !== other(s.pivotFoot) || dist(pos(s, s.pivotFoot), pos(s0, s.pivotFoot)) > 0) bad.pivot.push(a);
      if (!next && dist(pos(s, s.swingFoot), pos(s0, s.swingFoot)) > 0) bad.pivot.push(a);
    }
    if (next) { // 着地の直前まで予測した位置が、着地点に滑らかにつながる
      const before = cam.bipedalState(next.t - 1e-6), after = cam.bipedalState(next.t);
      if (dist(pos(before, next.foot), next.landing_pos) > 1e-4 || dist(pos(before, other(next.foot)), pos(after, other(next.foot))) > EPS) bad.predict.push(next.t);
    }
  }
  let jump = 0, prev = cam.bipedalState(0);
  for (let t = 0.001; t <= spec.duration_sec; t += 0.001) { const s = cam.bipedalState(t); jump = Math.max(jump, dist(s.leftFootPos, prev.leftFootPos), dist(s.rightFootPos, prev.rightFootPos)); prev = s; }
  check(!bad.pivot.length, `[${label}] 着地の間、軸足は動かない（${steps.length} 歩）${list(bad.pivot)}`);
  check(!bad.land.length, `[${label}] 着地した足だけが landing_pos へ移る${list(bad.land)}`);
  check(!bad.next.length, `[${label}] nextLanding は次のイベントと一致し、最後は null${list(bad.next)}`);
  check(!bad.predict.length && jump < 0.01, `[${label}] 振り出しは着地点へ連続（1ms あたり最大 ${(jump * 1000).toFixed(1)} mm）${list(bad.predict)}`);
  return cam;
}

/** 接地面と地形・木道の突き合わせ */
function ground(label, cam) {
  const { steps } = cam.gait, deck = planBoardwalk(deckSpec, cam), H = field.cell / 2, wrong = [], edge = [], wood = [], name = [], weight = [];
  for (const s of steps) {
    const [x, , z] = s.landing_pos, at = field.surfaceId(x, z);
    if (at !== s.surface_id) ([-H, 0, H].some((i) => [-H, 0, H].some((j) => field.surfaceId(x + i, z + j) === s.surface_id)) ? edge : wrong).push([s.t, s.surface_id, at]);
    if (s.on_boardwalk !== deck.contains(x, z) || s.on_boardwalk !== (s.surface_id === 4)) wood.push([s.t, s.on_boardwalk, s.surface_id]);
    if (s.surface !== names.get(s.surface_id)) name.push([s.t, s.surface]);
    const w = Object.entries(s.surface_weights), sum = w.reduce((a, [, v]) => a + v, 0);
    if (Math.abs(sum - 1) > 0.02 || !(s.surface_weights[s.surface_id] > 0)) weight.push([s.t, s.surface_weights]);
  }
  check(!wrong.length, `[${label}] landing_pos の surface_map がイベントの surface_id と一致（境界の半画素以内の差 ${edge.length} 歩）${list(wrong)}${list(edge)}`);
  check(!wood.length, `[${label}] on_boardwalk = 踏板の範囲内 = 地表 4（木道 ${steps.filter((s) => s.on_boardwalk).length} 歩）${list(wood)}`);
  check(!name.length && !weight.length, `[${label}] surface 名と surface_weights が整合${list(name)}${list(weight)}`);
}

/** 踏板の始端・終端・幅が仕様と surface_map に合うか */
function boardwalk(cam) {
  const deck = planBoardwalk(deckSpec, cam), { t_start, t_end, width_m } = deckSpec.path_ref, first = deck.planks[0], last = deck.planks.at(-1), start = cam.eye(t_start), stop = cam.eye(t_end);
  const lead = Math.hypot(last[0] - stop[0], last[2] - stop[2]) + deck.pitch / 2, head = Math.hypot(first[0] - start[0], first[2] - start[2]) - deck.pitch / 2;
  check(t_start === 70 && t_end === 95 && width_m === 1.8 && deckSpec.dimensions_m.width === width_m, `木道: t=${t_start}..${t_end}、幅 ${width_m} m、踏板 ${deck.planks.length} 枚（間隔 ${(deck.pitch * 1000).toFixed(1)} mm）`);
  check(Math.abs(head) < 0.01 && Math.abs(lead - 0.9) < 0.01, `木道: 始端のずれ ${(head * 1000).toFixed(1)} mm、停止位置から先へ ${lead.toFixed(3)} m`);
  const off = []; let n = 0; // 画素の丸め（半画素 ≒ 12cm）を除き、踏板の範囲と surface_map の木道が重なること
  for (let t = t_start - 3; t < 94; t += 0.1) for (let a = -1.4; a <= 1.4001; a += 0.1) {
    const vx = cam.rate('x', t), vz = cam.rate('z', t), v = Math.hypot(vx, vz), x = cam.sample('x', t) - vz / v * a, z = cam.sample('z', t) + vx / v * a, on = deck.contains(x, z), r = 0.17;
    if ([[-r, 0], [r, 0], [0, -r], [0, r]].some(([i, j]) => deck.contains(x + i, z + j) !== on)) continue;
    n++; if ((field.surfaceId(x, z) === 4) !== on) off.push([+t.toFixed(1), +a.toFixed(1)]);
  }
  check(n > 1000 && !off.length, `木道: 踏板の範囲と surface_map の地表 4 が一致（縁を除く ${n} 点）${list(off)}`);
}

const NEW = ['pivot_foot', 'landing_pos', 'pivot_pos', 'left_foot_pos', 'right_foot_pos', 'surface', 'surface_weights', 'on_boardwalk'], events = camSpec.footsteps.events;
const extended = events.filter((e) => NEW.every((k) => k in e)).length;
console.log(`camera_path.json: ${events.length} 歩、${extended === events.length ? '二足接地形式' : extended ? '新旧混在' : '旧形式（position のみ）'}`);
check(extended === 0 || extended === events.length, 'イベントの形式が揃っている');
const cam = gait('camera_path.json', camSpec);
ground('camera_path.json', cam); boardwalk(cam);
if (extended) { // データ側の両足の位置が、着地の積み重ねと食い違わないこと
  const bad = events.flatMap((e, i) => { const p = cam.planted[i + 1]; return e.pivot_foot !== other(e.foot) || dist(e[`${e.foot}_foot_pos`], e.landing_pos) > 0.002 || dist(e[`${e.pivot_foot}_foot_pos`], e.pivot_pos) > 0.002 || dist(e.pivot_pos, p[e.pivot_foot]) > 0.002 ? [e.t] : []; });
  check(!bad.length, `イベントの pivot_pos / left_foot_pos / right_foot_pos が直前までの着地と一致${list(bad)}`);
}

// もう一方の形式でも同じ動きになるか。契約どおりのイベントを組み立てて読ませる
const spec = (list) => ({ ...camSpec, footsteps: { ...camSpec.footsteps, events: list } }), { steps } = cam.gait;
const legacy = gait('旧形式', spec(steps.map((s) => ({ t: s.t, foot: s.foot, intensity: s.intensity, surface_id: s.surface_id, position: s.landing_pos }))));
const modern = gait('新形式', spec(steps.map((s, i) => {
  const p = cam.planted[i + 1], pivot = other(s.foot);
  return { t: s.t, foot: s.foot, pivot_foot: pivot, landing_pos: s.landing_pos, pivot_pos: p[pivot], left_foot_pos: p.left, right_foot_pos: p.right, surface_id: s.surface_id, surface: s.surface, surface_weights: { 3: 0.15, [s.surface_id]: s.surface_id === 3 ? 1 : 0.85 }, on_boardwalk: s.on_boardwalk, intensity: s.intensity, stride_m: 0.68 };
})));
let worst = 0; // 最初の着地より前の立ち位置は旧形式では推定なので、2 歩目以降で比べる
for (let t = steps[1].t; t <= camSpec.duration_sec; t += 0.05) { const a = legacy.bipedalState(t), b = modern.bipedalState(t); worst = Math.max(worst, dist(a.leftFootPos, b.leftFootPos), dist(a.rightFootPos, b.rightFootPos), a.activeStep.surface_id === b.activeStep.surface_id ? 0 : Infinity); }
check(worst < EPS, `新旧の形式で同じ二足状態（最大差 ${worst.toExponential(1)} m）`);
check(modern.gait.steps[0].surface_weights[3] === (steps[0].surface_id === 3 ? 1 : 0.15), '新形式の surface_weights を保持');
const none = new CameraPath(spec([]));
check(none.bipedalState(10).activeStep === null && none.bipedalState(10).pivotFoot === null, '着地イベントが空でも落ちない');
console.log(failed ? '検証失敗' : '検証成功');
process.exit(failed ? 1 : 0);
