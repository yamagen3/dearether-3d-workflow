#!/usr/bin/env node
/**
 * 共通ランドマークアセット (.glb) 生成器。Node 標準ライブラリのみ・決定論的（乱数は固定シード）。
 *
 *   node tools/generate_assets.mjs [scene_dir] [asset名 ...]   # 名前を渡すとその分だけ再生成
 *
 * 規約（scene_spec.json / 正規座標系に準拠）
 *  - 単位 m、右手系 Y-up、モデル前方 = -Z。実寸は landmarks[].dimensions_m と一致。
 *  - ピボットは XZ 中心・底面 y=0。例外は boardwalk_plank: grounding="deck" は position.y が
 *    歩行面 (ground_y) を指すため、踏板の「上面」が y=0（厚みは y=-0.08..0）。
 *  - マテリアルは glTF 2.0 metallic-roughness。テクスチャは PNG で GLB に内包。
 *    COLOR_0 は陰りと色むら（無視しても成立する）。灯りの強さは KHR_materials_emissive_strength。
 */
import { deflateSync, crc32 } from 'node:zlib';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const SCENE = resolve(process.argv[2] ?? join(ROOT, 'scenes/01_dawn_cape'));
const OUT = join(SCENE, 'assets');

/**
 * 外部 PBR（textures/textures_manifest.json）との共通規約:
 *  - .glb の材質名 = マニフェストの材質 ID。各エンジンは同名の CC0 PBR を割り当てる（.glb には同梱しない）。
 *  - それらの材質の TEXCOORD_0 は「1.0 = tiling_m メートル」。そのまま貼れば実寸になる。V は下向き（glTF）。
 *  - 内包 PNG は外部テクスチャが無い環境のための軽い代替で、UV は共通。
 */
const MANIFEST = join(SCENE, 'textures/textures_manifest.json');
const TILING = { weathered_wood: 1.8, lighthouse_plaster: 3, cairn_stone: 2 };
if (existsSync(MANIFEST)) for (const [id, m] of Object.entries(JSON.parse(readFileSync(MANIFEST, 'utf8')).materials)) if (id in TILING) TILING[id] = m.tiling_m;
/** weathered_wood (brown_planks_03) は V 方向に木目が走る9枚の板。板の中心 U と、目地に掛からない幅 */
const BOARDS = [125, 371, 606, 826, 1044, 1251, 1471, 1697, 1930].map((x) => x / 2048), BOARD_W = 0.088;

// ------------------------------------------------------------------ 数学・乱数

const { PI, sign, sin, cos, abs, min, max, floor, sqrt, hypot, pow } = Math;
const TAU = PI * 2;
const lerp = (a, b, t) => a + (b - a) * t;
const clamp = (x, a = 0, b = 1) => min(b, max(a, x));
const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t); };
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const mul = (a, s) => [a[0] * s, a[1] * s, a[2] * s];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const norm = (a) => { const l = hypot(...a) || 1; return [a[0] / l, a[1] / l, a[2] / l]; };
const rotY = (p, a) => [p[0] * cos(a) + p[2] * sin(a), p[1], -p[0] * sin(a) + p[2] * cos(a)];
const rotZ = (p, a) => [p[0] * cos(a) - p[1] * sin(a), p[0] * sin(a) + p[1] * cos(a), p[2]];
const rotX = (p, a) => [p[0], p[1] * cos(a) - p[2] * sin(a), p[1] * sin(a) + p[2] * cos(a)];

function rng(seed) { // mulberry32
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = Math.imul(s ^ (s >>> 15), s | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function hash(x, y, z, seed) {
  let h = Math.imul(x, 374761393) ^ Math.imul(y, 668265263) ^ Math.imul(z, 1440662683) ^ Math.imul(seed, 1274126177);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967295;
}
const fade = (t) => t * t * t * (t * (t * 6 - 15) + 10);
const wrap = (i, n) => (n ? ((i % n) + n) % n : i);

/** 値ノイズ [-1,1]。px,py を渡すとその周期でタイルする。 */
function noise(x, y, z, seed, px = 0, py = 0) {
  const X = floor(x), Y = floor(y), Z = floor(z), u = fade(x - X), v = fade(y - Y), w = fade(z - Z);
  const h = (i, j, k) => hash(wrap(X + i, px), wrap(Y + j, py), Z + k, seed);
  const layer = (k) => lerp(lerp(h(0, 0, k), h(1, 0, k), u), lerp(h(0, 1, k), h(1, 1, k), u), v);
  return (w ? lerp(layer(0), layer(1), w) : layer(0)) * 2 - 1;
}
function fbm(x, y, z, seed, oct = 4, px = 0, py = 0) {
  let a = 0.5, s = 0, f = 1;
  for (let i = 0; i < oct; i++) { s += a * noise(x * f, y * f, z * f, seed + i * 17, px * f, py * f); a *= 0.5; f *= 2; }
  return s;
}

// ------------------------------------------------------------------ テクスチャ (PNG)

function png(w, h, rgb) {
  const chunk = (tag, data) => {
    const body = Buffer.concat([Buffer.from(tag, 'latin1'), data]);
    const out = Buffer.alloc(body.length + 8);
    out.writeUInt32BE(data.length, 0); body.copy(out, 4); out.writeUInt32BE(crc32(body), body.length + 4);
    return out;
  };
  const head = Buffer.alloc(13);
  head.writeUInt32BE(w, 0); head.writeUInt32BE(h, 4); head.set([8, 2, 0, 0, 0], 8);
  const raw = Buffer.alloc((w * 3 + 1) * h);
  for (let y = 0; y < h; y++) { // Up フィルタ: 自然画像に近いので無圧縮フィルタより縮む
    const o = y * (w * 3 + 1);
    raw[o] = y ? 2 : 0;
    for (let i = 0; i < w * 3; i++) raw[o + 1 + i] = (rgb[y * w * 3 + i] - (y ? rgb[(y - 1) * w * 3 + i] : 0)) & 255;
  }
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', head), chunk('IDAT', deflateSync(raw, { level: 9 })), chunk('IEND', Buffer.alloc(0))]);
}

/** fn(u,v) -> { h: 高さ, c:[r,g,b] 0..1 sRGB, r: roughness } から baseColor / normal / ORM を作る。 */
function textureSet(w, h, fn, { bump = 1, orm = false } = {}) {
  const H = new Float32Array(w * h), base = Buffer.alloc(w * h * 3), rough = Buffer.alloc(w * h * 3);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const s = fn((x + 0.5) / w, (y + 0.5) / h), i = y * w + x;
    H[i] = s.h;
    for (let k = 0; k < 3; k++) base[i * 3 + k] = Math.round(clamp(s.c[k]) * 255);
    rough.set([255, Math.round(clamp(s.r ?? 0.8) * 255), 0], i * 3);
  }
  const nrm = Buffer.alloc(w * h * 3);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const dx = (H[y * w + (x + 1) % w] - H[y * w + (x + w - 1) % w]) * bump * w / 512;
    const dy = (H[((y + 1) % h) * w + x] - H[((y + h - 1) % h) * w + x]) * bump * w / 512;
    const n = norm([-dx, dy, 1]); // 画像の下方向 = -Y（glTF は緑が上）
    for (let k = 0; k < 3; k++) nrm[(y * w + x) * 3 + k] = Math.round((n[k] * 0.5 + 0.5) * 255);
  }
  return { base: png(w, h, base), normal: png(w, h, nrm), ...(orm && { orm: png(w, h, rough) }) };
}

const mixc = (a, b, t) => a.map((x, i) => lerp(x, b[i], t));
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

/** 木目は U 方向。灰色に風化した木。 */
const woodSample = (seed, dark = 0) => (u, v) => {
  const warp = fbm(u * 3, v * 4, 0, seed, 3, 3, 4) * 0.9;
  const grain = fbm(u * 4, v * 44 + warp * 1.7, 0, seed + 5, 4, 4, 0) * smooth(0, 0.04, v) * smooth(1, 0.96, v);
  const fine = noise(u * 16, v * 220, 0, seed + 9, 16, 220);
  const crack = smooth(0.40, 0.56, abs(fbm(u * 3, v * 30 + warp * 1.2, 0, seed + 31, 3, 3, 0)) + 0.05);
  const tone = clamp(0.5 + grain * 0.9 + fine * 0.13);
  let c = mixc(rgb('#4a4039'), rgb('#8d857a'), tone);
  c = mixc(c, rgb('#5c6458'), clamp(fbm(u * 5, v * 5, 0, seed + 60, 4, 5, 5) * 1.4) * 0.5);
  c = mixc(c, rgb('#1d1917'), crack * 0.75).map((x) => x * (1 - dark));
  return { h: grain * 1.6 + fine * 0.25 - crack * 1.8, c, r: 0.72 - tone * 0.12 + crack * 0.2 };
};
const stoneSample = (seed) => (u, v) => {
  const a = fbm(u * 5, v * 5, 0, seed, 6, 5, 5), b = fbm(u * 24, v * 24, 0, seed + 40, 3, 24, 24);
  const pit = smooth(0.25, 0.5, fbm(u * 14, v * 14, 0, seed + 80, 3, 14, 14));
  let c = mixc(rgb('#4d5054'), rgb('#8b8a86'), clamp(0.5 + a * 0.9 + b * 0.35));
  c = mixc(c, rgb('#8f9276'), smooth(0.12, 0.42, fbm(u * 7, v * 7, 0, seed + 120, 5, 7, 7)) * 0.55); // 地衣
  return { h: a * 3 + b * 1.6 - pit * 1.5, c: mixc(c, rgb('#2c2e31'), pit * 0.5), r: 0.78 - pit * 0.1 };
};
const plasterSample = (seed) => (u, v) => {
  const a = fbm(u * 6, v * 6, 0, seed, 5, 6, 6), drip = fbm(u * 26, v * 2, 0, seed + 20, 4, 26, 2);
  const fleck = smooth(0.32, 0.48, fbm(u * 12, v * 12, 0, seed + 50, 5, 12, 12));
  let c = mixc(rgb('#d9d8d2'), rgb('#f0eee8'), clamp(0.5 + a));
  c = mixc(c, rgb('#a3a29a'), smooth(0.05, 0.5, drip) * 0.42);
  return { h: a * 1.2 - fleck * 0.8, c: mixc(c, rgb('#908d86'), fleck * 0.35), r: 0.7 };
};
const paperSample = (u, v) => {
  const f = fbm(u * 60, v * 14, 0, 7, 3, 60, 14), g = fbm(u * 9, v * 9, 0, 8, 5, 9, 9);
  return { h: f * 0.5 + g, c: mixc(rgb('#cfc6b4'), rgb('#eee7d8'), clamp(0.55 + g * 0.7 + f * 0.35)), r: 0.85 };
};
/** 紙越しの灯り。(0.5,0.62) を中心に減衰、和紙の繊維むらを足す。 */
const glowSample = (u, v) => {
  const d = hypot((u - 0.5) * 1.5, (v - 0.62) * 1.25);
  const e = pow(clamp(1 - d), 2.2) * (0.86 + 0.3 * fbm(u * 24, v * 10, 0, 91, 3, 24, 10));
  return { h: 0, c: [pow(e, 0.45), pow(e * 0.44, 0.45), pow(e * 0.12, 0.45)] };
};

const cache = {};
const TEX = {
  wood: () => (cache.wood ??= textureSet(512, 512, woodSample(11), { bump: 0.9, orm: true })),
  stone: () => (cache.stone ??= textureSet(512, 512, stoneSample(23), { bump: 0.7, orm: true })),
  plaster: () => (cache.plaster ??= textureSet(512, 512, plasterSample(37), { bump: 0.6 })),
  boards: () => (cache.boards ??= textureSet(512, 512, (u, v) => woodSample(11)(v, u), { bump: 0.9, orm: true })), // 木目が V 方向
  paper: () => (cache.paper ??= textureSet(256, 256, paperSample, { bump: 0.5 })),
  glow: () => (cache.glow ??= textureSet(128, 128, glowSample)),
};

const MATERIALS = {
  lighthouse_plaster: { tex: 'plaster', rough: 0.7 },
  cairn_stone: { tex: 'stone', rough: 1 },
  weathered_wood: { tex: 'boards', rough: 1, extras: { uv_board_centers: BOARDS.map((x) => +x.toFixed(5)) } }, // 並べて使うとき U をずらして板を替えられる
  wood: { tex: 'wood', rough: 1 }, // 灯籠の細い部材（外部 PBR の対象外）
  door_wood: { tex: 'wood', rough: 1, color: [0.42, 0.5, 0.55] },
  iron_dark: { color: [0.035, 0.04, 0.047], rough: 0.5, metal: 0.6 },
  roof_slate: { color: [0.075, 0.09, 0.115], rough: 0.42, metal: 0.25 },
  window_dark: { color: [0.012, 0.017, 0.026], rough: 0.12 },
  glass: { color: [0.75, 0.82, 0.86, 0.14], rough: 0.06, blend: true, double: true },
  wax: { color: [0.8, 0.72, 0.58], rough: 0.6 },
  paper: { tex: 'paper', rough: 0.9, double: true, glow: 1.0 },
  lamp_emissive: { color: [0.02, 0.02, 0.02], rough: 0.4, emissive: [1, 0.387, 0.095], strength: 14 }, // 2700K #ffa757
  flame_emissive: { color: [0.02, 0.02, 0.02], rough: 0.6, emissive: [1, 0.323, 0.069], strength: 9 }, // 2200K #ff9a4a
};

// ------------------------------------------------------------------ メッシュ構築（三角形スープ → クリース角で法線生成）

class Model {
  constructor() { this.parts = new Map(); this.xf = (p) => p; this.tint = () => 1; }
  corner(p, uv, c = 1) { const q = this.xf(p); return { p: q, uv, c: c * this.tint(q) }; }
  tri(mat, a, b, c) {
    if (!this.parts.has(mat)) this.parts.set(mat, []);
    this.parts.get(mat).push([a, b, c]);
  }
  quad(mat, a, b, c, d) { this.tri(mat, a, b, c); this.tri(mat, a, c, d); }
  /** xf をこのブロック内だけ合成する */
  at(xf, fn) { const old = this.xf; this.xf = (p) => old(xf(p)); fn(); this.xf = old; }

  /** パラメトリック曲面。f(u,v) -> pos。表は (du × dv) 側。 */
  grid(mat, nu, nv, f, { uv = (u, v) => [u, v], c = () => 1, skip = () => false, flip = false } = {}) {
    const P = (i, j) => { const u = i / nu, v = j / nv; return this.corner(f(u, v), uv(u, v), c(u, v)); };
    for (let i = 0; i < nu; i++) for (let j = 0; j < nv; j++) {
      if (skip(i, j)) continue;
      const q = [P(i, j), P(i + 1, j), P(i + 1, j + 1), P(i, j + 1)];
      this.quad(mat, ...(flip ? q.reverse() : q));
    }
  }
  /** 回転体。profile [[r,y],...] は外側を下→上に辿る順。 */
  lathe(mat, profile, seg, { tile = TILING[mat] ?? 1.2, c = () => 1, center = [0, 0, 0] } = {}) {
    const len = [profile[0][1]]; // 高さから始め、積み重ねた回転体どうしの V を連続させる
    for (let i = 1; i < profile.length; i++) len.push(len[i - 1] + hypot(profile[i][0] - profile[i - 1][0], profile[i][1] - profile[i - 1][1]));
    const R = max(...profile.map((q) => q[0])), wraps = max(1, Math.round(TAU * R / tile));
    for (let j = 0; j < profile.length - 1; j++) for (let i = 0; i < seg; i++) {
      const P = (k, l) => {
        const a = k / seg * TAU, [r, y] = profile[l];
        return this.corner(add(center, [r * sin(a), y, r * cos(a)]), [k / seg * wraps, -len[l] / tile], c(a, y));
      };
      const a = P(i, j), b = P(i + 1, j), d = P(i + 1, j + 1), e = P(i, j + 1);
      if (profile[j][0] > 1e-6) this.tri(mat, a, b, d);
      if (profile[j + 1][0] > 1e-6) this.tri(mat, a, d, e);
    }
  }
  /** 断面 [[a,b],...]（反時計回り）を stations {o, x, y, s} に沿って掃引し、両端を閉じる。grain は長さ方向 = U */
  sweep(mat, section, stations, { tile = TILING[mat] ?? 1, uv0 = [0, 0], c = () => 1, uvFn } = {}) {
    const n = section.length, girth = [0], along = [0];
    for (let i = 0; i < n; i++) { const a = section[i], b = section[(i + 1) % n]; girth.push(girth[i] + hypot(a[0] - b[0], a[1] - b[1])); }
    for (let i = 1; i < stations.length; i++) along.push(along[i - 1] + hypot(...sub(stations[i].o, stations[i - 1].o)));
    // 板材: 木目(V)=長さ方向。周方向は1枚の板の中を折り返して進み、目地をまたがず連続させる
    const wood = mat === 'weathered_wood', board = BOARDS[floor(abs(uv0[0] * 7.3 + uv0[1] * 3.1)) % BOARDS.length], across = [-BOARD_W / 2];
    for (let i = 0, dir = 1; i < n; i++) {
      const u = across[i], d = min((girth[i + 1] - girth[i]) / tile, BOARD_W), room = dir > 0 ? BOARD_W / 2 - u : u + BOARD_W / 2;
      if (room < d && room < BOARD_W / 2) dir = -dir;
      across.push(clamp(u + dir * d, -BOARD_W / 2, BOARD_W / 2));
    }
    const pos = (i, k) => { const s = stations[i], q = section[k % n], m = s.s ?? 1; return add(s.o, add(mul(s.x, q[0] * m), mul(s.y, q[1] * m))); };
    const P = (i, k) => { const p = pos(i, k); return this.corner(p, uvFn ? uvFn(p) : wood ? [board + across[k], uv0[0] + along[i] / tile] : [uv0[0] + along[i] / tile, uv0[1] + girth[k] / tile], c(along[i] / along.at(-1), k % n)); };
    // 向きは最初の区間の進行方向と断面の軸から決める
    const s0 = stations[0], flip = dot(cross(s0.x, s0.y), sub(stations[1].o, s0.o)) < 0;
    for (let i = 0; i < stations.length - 1; i++) for (let k = 0; k < n; k++) {
      const q = [P(i, k), P(i, k + 1), P(i + 1, k + 1), P(i + 1, k)];
      this.quad(mat, ...(flip ? q.reverse() : q));
    }
    for (const [i, end] of [[0, false], [stations.length - 1, true]]) {
      const C = this.corner(stations[i].o, uvFn ? uvFn(stations[i].o) : wood ? [board, uv0[0]] : [uv0[0], uv0[1]], 0.8);
      const E = (k) => { const q = section[k % n]; return this.corner(pos(i, k), uvFn ? uvFn(pos(i, k)) : wood ? [board + clamp(q[0] / tile, -BOARD_W / 2, BOARD_W / 2), uv0[0] + q[1] / tile] : [uv0[0] + q[0] / tile, uv0[1] + q[1] / tile], 0.8); };
      for (let k = 0; k < n; k++) end !== flip ? this.tri(mat, C, E(k), E(k + 1)) : this.tri(mat, C, E(k + 1), E(k));
    }
  }
  /** 面取りした直方体。長辺方向を木目(U)にする。 */
  box(mat, center, size, { bevel = 0.01, tile = TILING[mat] ?? 1, uv0 = [0, 0], c = 1 } = {}) {
    const ax = size.indexOf(max(...size)), [i1, i2] = [(ax + 1) % 3, (ax + 2) % 3];
    const e = (i) => [0, 1, 2].map((k) => +(k === i));
    const a = size[i1] / 2, b = size[i2] / 2, L = size[ax] / 2, t = min(bevel, a * 0.45, b * 0.45, L * 0.45);
    const sec = [[-a + t, -b], [a - t, -b], [a, -b + t], [a, b - t], [a - t, b], [-a + t, b], [-a, b - t], [-a, -b + t]];
    const st = (z, s) => ({ o: add(center, mul(e(ax), z)), x: e(i1), y: e(i2), s });
    const k = 1 - t / max(a, b);
    this.sweep(mat, sec, [st(-L, k), st(-L + t, 1), st(L - t, 1), st(L, k)], { tile, uv0, c: () => c });
  }
  /** 2点間の丸棒 */
  rod(mat, a, b, r, seg = 8, r2 = r) {
    const d = norm(sub(b, a)), x = norm(cross(abs(d[1]) > 0.9 ? [1, 0, 0] : [0, 1, 0], d)), y = cross(d, x);
    const sec = Array.from({ length: seg }, (_, i) => [r * cos(i / seg * TAU), r * sin(i / seg * TAU)]);
    this.sweep(mat, sec, [{ o: a, x, y }, { o: b, x, y, s: r2 / r }]);
  }
  ring(mat, R, y, r, seg = 48) {
    this.grid(mat, seg, 6, (u, v) => { const a = u * TAU, b = v * TAU, q = R + r * cos(b); return [q * sin(a), y + r * sin(b), q * cos(a)]; });
  }
  /** 不揃いな石。球 → 平面カットで角を立て → ノイズ。底は平らに潰す。 */
  rock(mat, center, radii, seed, { sub: level = 3, cuts = 11, rough = 0.05, yaw = 0, tilt = [0, 0], tone = 1 } = {}) {
    const r = rng(seed), planes = [];
    for (let i = 0; i < cuts; i++) { const y = r() * 2 - 1, a = r() * TAU, s = sqrt(1 - y * y); planes.push([[s * cos(a), y, s * sin(a)], 0.66 + r() * 0.24]); }
    const shape = (d) => {
      let p = d;
      for (const [n, w] of planes) { const e = dot(p, n) - w; if (e > 0) p = sub(p, mul(n, e * 0.9)); }
      p = mul(p, 1 + rough * fbm(d[0] * 2.4 + seed, d[1] * 2.4, d[2] * 2.4, seed, 4));
      p = [p[0] * radii[0], p[1] * radii[1], p[2] * radii[2]];
      return add(center, rotY(rotZ(rotX(p, tilt[0]), tilt[1]), yaw));
    };
    const off = [r() * 7, r() * 7];
    for (const t of icosphere(level)) {
      this.tri(mat, ...t.map((d) => {
        // 頂点を中心に底へ向けて広げる正距方位図法。継ぎ目は見えない底の1点だけ
        const h = hypot(d[0], d[2]) || 1, arc = Math.acos(clamp(d[1], -1, 1)) / TILING.cairn_stone, uv = [d[0] / h * arc * radii[0], d[2] / h * arc * radii[2]];
        return this.corner(shape(d), [uv[0] + off[0], uv[1] + off[1]], tone * (0.72 + 0.28 * smooth(-0.9, 0.3, d[1])));
      }));
    }
  }
}

function icosphere(level) {
  const g = (1 + sqrt(5)) / 2;
  const V = [[-1, g, 0], [1, g, 0], [-1, -g, 0], [1, -g, 0], [0, -1, g], [0, 1, g], [0, -1, -g], [0, 1, -g], [g, 0, -1], [g, 0, 1], [-g, 0, -1], [-g, 0, 1]].map(norm);
  let T = [[0, 11, 5], [0, 5, 1], [0, 1, 7], [0, 7, 10], [0, 10, 11], [1, 5, 9], [5, 11, 4], [11, 10, 2], [10, 7, 6], [7, 1, 8], [3, 9, 4], [3, 4, 2], [3, 2, 6], [3, 6, 8], [3, 8, 9], [4, 9, 5], [2, 4, 11], [6, 2, 10], [8, 6, 7], [9, 8, 1]].map((t) => t.map((i) => V[i]));
  for (let l = 0; l < level; l++) T = T.flatMap(([a, b, c]) => { const m = norm(add(a, b)), n = norm(add(b, c)), o = norm(add(c, a)); return [[a, m, o], [m, b, n], [o, n, c], [m, n, o]]; });
  return T;
}

// ------------------------------------------------------------------ GLB 書き出し

function finalize(model, { size, pivot = 'bottom', crease = 38 }) {
  // 実寸へ厳密に合わせ、XZ 中心・底面(または上面) y=0 に置く
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (const tris of model.parts.values()) for (const t of tris) for (const { p } of t) for (let k = 0; k < 3; k++) { lo[k] = min(lo[k], p[k]); hi[k] = max(hi[k], p[k]); }
  const s = size.map((d, k) => d / (hi[k] - lo[k]));
  const o = [(lo[0] + hi[0]) / 2, pivot === 'top' ? hi[1] : lo[1], (lo[2] + hi[2]) / 2];
  const place = (p) => p.map((x, k) => Math.fround((x - o[k]) * s[k]));

  const cosC = cos(crease * PI / 180), prims = [];
  for (const [mat, tris] of model.parts) {
    const key = (p) => p.map((x) => Math.round(x * 2e4)).join();
    const faces = [], byPos = new Map();
    for (const t of tris) {
      const q = t.map((c) => ({ ...c, p: place(c.p) }));
      const n = cross(sub(q[1].p, q[0].p), sub(q[2].p, q[0].p)), area = hypot(...n);
      if (area < 1e-9) continue;
      const f = { q, n, u: mul(n, 1 / area) };
      faces.push(f);
      for (const c of q) { const k = key(c.p); if (!byPos.has(k)) byPos.set(k, []); byPos.get(k).push(f); }
    }
    const pos = [], nor = [], uv = [], col = [], idx = [], seen = new Map();
    for (const f of faces) for (const c of f.q) {
      let n = [0, 0, 0];
      for (const g of byPos.get(key(c.p))) if (dot(g.u, f.u) >= cosC) n = add(n, g.n);
      n = norm(n);
      const tone = clamp(c.c), k = [...c.p.map((x) => x.toFixed(5)), ...n.map((x) => x.toFixed(3)), ...c.uv.map((x) => x.toFixed(4)), tone.toFixed(3)].join();
      if (!seen.has(k)) { seen.set(k, pos.length / 3); pos.push(...c.p); nor.push(...n); uv.push(...c.uv); col.push(tone, tone, tone, 1); }
      idx.push(seen.get(k));
    }
    prims.push({ mat, pos, nor, uv, col, idx });
  }
  return { prims, off: o, scale: s };
}

function writeGLB(name, model, opts) {
  const { prims, off, scale } = finalize(model, opts);
  const bins = [], views = [], accessors = [], images = [], textures = [], materials = [];
  let offset = 0;
  const view = (buf, target) => {
    const pad = (4 - buf.length % 4) % 4;
    views.push({ buffer: 0, byteOffset: offset, byteLength: buf.length, ...(target && { target }) });
    bins.push(buf, Buffer.alloc(pad)); offset += buf.length + pad;
    return views.length - 1;
  };
  const accessor = (arr, type, extra = {}) => {
    const comp = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 }[type], F = type === 'SCALAR' ? Uint32Array : Float32Array;
    const data = F.from(arr);
    accessors.push({ bufferView: view(Buffer.from(data.buffer), type === 'SCALAR' ? 34963 : 34962), componentType: type === 'SCALAR' ? 5125 : 5126, count: data.length / comp, type, ...extra });
    return accessors.length - 1;
  };
  const texIndex = {};
  const texture = (set, kind) => (texIndex[`${set}_${kind}`] ??= (() => {
    images.push({ name: `${set}_${kind}`, mimeType: 'image/png', bufferView: view(TEX[set]()[kind]) });
    textures.push({ sampler: 0, source: images.length - 1 });
    return textures.length - 1;
  })());
  let strengthUsed = false;
  const material = (id) => {
    const m = MATERIALS[id], c = m.color ?? [1, 1, 1];
    const out = { name: id, pbrMetallicRoughness: { baseColorFactor: [...c.slice(0, 3), c[3] ?? 1], metallicFactor: m.metal ?? 0, roughnessFactor: m.rough } };
    if (m.tex) {
      out.pbrMetallicRoughness.baseColorTexture = { index: texture(m.tex, 'base') };
      out.normalTexture = { index: texture(m.tex, 'normal'), scale: 1 };
      if (TEX[m.tex]().orm) out.pbrMetallicRoughness.metallicRoughnessTexture = { index: texture(m.tex, 'orm') };
    }
    if (m.glow) { out.emissiveTexture = { index: texture('glow', 'base') }; out.emissiveFactor = [1, 1, 1].map((x) => x * m.glow); }
    if (m.emissive) { out.emissiveFactor = m.emissive; out.extensions = { KHR_materials_emissive_strength: { emissiveStrength: m.strength } }; strengthUsed = true; }
    if (m.blend) out.alphaMode = 'BLEND';
    if (m.double) out.doubleSided = true;
    if (m.extras) out.extras = m.extras;
    materials.push(out);
    return materials.length - 1;
  };
  // extras に `pivot` という名前は使わない（three.js の GLTFLoader が座標として解釈し NaN になる）
  // 材質ごとに1ノード（各エンジンから名前で参照しやすい）
  const meshes = [], nodes = [{ name, children: [], extras: { size_m: opts.size, pivot_convention: opts.pivot === 'top' ? 'top_center_y0' : 'bottom_center_y0', forward: '-Z' } }];
  for (const p of prims) {
    const lo = [0, 1, 2].map((k) => p.pos.reduce((m, x, i) => (i % 3 === k ? min(m, x) : m), Infinity));
    const hi = [0, 1, 2].map((k) => p.pos.reduce((m, x, i) => (i % 3 === k ? max(m, x) : m), -Infinity));
    meshes.push({ name: `${name}_${p.mat}`, primitives: [{ attributes: { POSITION: accessor(p.pos, 'VEC3', { min: lo, max: hi }), NORMAL: accessor(p.nor, 'VEC3'), TEXCOORD_0: accessor(p.uv, 'VEC2'), COLOR_0: accessor(p.col, 'VEC4') }, indices: accessor(p.idx, 'SCALAR'), material: material(p.mat) }] });
    nodes[0].children.push(nodes.length);
    nodes.push({ name: `${name}_${p.mat}`, mesh: meshes.length - 1 });
  }
  for (const [id, p] of Object.entries(opts.anchors ?? {})) { nodes[0].children.push(nodes.length); nodes.push({ name: id, translation: p.map((x, k) => (x - off[k]) * scale[k]) }); }
  const gltf = {
    asset: { version: '2.0', generator: 'dawn-cape tools/generate_assets.mjs' }, scene: 0, scenes: [{ name, nodes: [0] }], nodes, meshes, materials, accessors, bufferViews: views, buffers: [{ byteLength: offset }],
    ...(textures.length && { samplers: [{ magFilter: 9729, minFilter: 9987, wrapS: 10497, wrapT: 10497 }], images, textures }),
    ...(strengthUsed && { extensionsUsed: ['KHR_materials_emissive_strength'] }),
  };
  let json = Buffer.from(JSON.stringify(gltf));
  json = Buffer.concat([json, Buffer.alloc((4 - json.length % 4) % 4, 0x20)]);
  const bin = Buffer.concat(bins), head = Buffer.alloc(20), mid = Buffer.alloc(8);
  head.writeUInt32LE(0x46546c67, 0); head.writeUInt32LE(2, 4); head.writeUInt32LE(28 + json.length + bin.length, 8);
  head.writeUInt32LE(json.length, 12); head.writeUInt32LE(0x4e4f534a, 16);
  mid.writeUInt32LE(bin.length, 0); mid.writeUInt32LE(0x004e4942, 4);
  const file = join(OUT, `${name}.glb`), data = Buffer.concat([head, json, mid, bin]);
  writeFileSync(file, data);
  const tris = prims.reduce((n, p) => n + p.idx.length / 3, 0);
  console.log(`${name}.glb  ${opts.size.join(' x ')} m  ${tris} tris  ${prims.length} materials  ${(data.length / 1024).toFixed(0)} KiB`);
}

// ------------------------------------------------------------------ 各アセット

function lighthouse() {
  const m = new Model(), r = rng(101);
  // 石の基礎: 2段の切石積み（下段 r2.5 / 上段 r2.15、そのまま踏み段になる）
  for (const [ro, ri, y0, y1, n, ph] of [[2.5, 1.5, 0, 0.52, 18, 0], [2.14, 1.4, 0.5, 1.0, 15, 0.13]]) for (let i = 0; i < n; i++) {
    const a0 = (i + ph) / n * TAU, w = TAU / n, gap = 0.006, dr = r() * 0.035, dy = r() * 0.02, b = 0.028, off = [r() * 5, r() * 5], tone = 0.8 + r() * 0.2;
    const sec = [[ri, y0], [ro - dr - b, y0], [ro - dr, y0 + b], [ro - dr, y1 - dy - b], [ro - dr - b, y1 - dy], [ri, y1 - dy]];
    const st = Array.from({ length: 7 }, (_, k) => {
      const a = a0 + gap + (w - 2 * gap) * [0, 0.05, 0.3, 0.5, 0.7, 0.95, 1][k];
      return { o: [0, 0, 0], a, inset: k === 0 || k === 6 ? b * 0.7 : 0 };
    });
    const P = (k, q) => { const [R, y] = sec[q % 6], s = st[k], rr = R > ri ? R - s.inset : R; return m.corner([rr * sin(s.a), y, rr * cos(s.a)], [off[0] + sec.slice(0, q).reduce((l, p, i) => l + hypot(p[0] - sec[(i + 1) % 6][0], p[1] - sec[(i + 1) % 6][1]), 0) / TILING.cairn_stone, off[1] + s.a * ro / TILING.cairn_stone], tone * (0.75 + 0.25 * smooth(0, 0.5, y - y0 + 0.1))); };
    for (let k = 0; k < 6; k++) for (let q = 0; q < 6; q++) m.quad('cairn_stone', P(k, q), P(k + 1, q), P(k + 1, q + 1), P(k, q + 1));
    for (const [k, rev] of [[0, false], [6, true]]) for (let q = 1; q < 5; q++) { const t = [P(k, 0), P(k, q), P(k, q + 1)]; m.tri('cairn_stone', ...(rev ? t.reverse() : t)); }
  }
  // 塔身: 緩い反りのテーパー
  const R = (y) => { const t = (y - 0.98) / (12.2 - 0.98); return lerp(1.86, 1.16, 1 - pow(1 - t, 1.35)); };
  const shaft = [[1.98, 0.98], [1.98, 1.2], [1.9, 1.28]];
  for (let i = 0; i <= 26; i++) { const y = lerp(1.3, 12.2, i / 26); shaft.push([R(y), y]); }
  const grime = (a, y) => 0.8 + 0.2 * smooth(1, 4.5, y + fbm(a * 3, y, 0, 5) * 2) - 0.13 * smooth(10.6, 12.3, y + fbm(a * 5, 0, 0, 9) * 1.2)
    - 0.30 * smooth(0.02, 0.34, fbm(sin(a) * 4.5, y * 0.22, cos(a) * 4.5, 13)); // 雨だれの筋
  m.lathe('lighthouse_plaster', shaft, 64, { c: grime });
  for (const y of [4.6, 8.4]) m.lathe('lighthouse_plaster', [[R(y - 0.07), y - 0.07], [R(y) + 0.045, y - 0.05], [R(y) + 0.045, y + 0.05], [R(y + 0.07), y + 0.07]], 64, { c: () => 0.9 });
  // 見張りギャラリー: 迫り出し・持送り・床・手すり
  m.lathe('lighthouse_plaster', [[1.16, 12.18], [1.24, 12.3], [1.24, 12.42], [1.34, 12.5], [1.52, 12.72], [1.6, 12.8]], 64, { c: (a, y) => lerp(0.62, 0.8, smooth(12.8, 12.2, y)) });
  m.lathe('cairn_stone', [[1.2, 12.78], [1.94, 12.78], [1.98, 12.82], [1.98, 12.92], [1.94, 12.96], [0.9, 12.96]], 64);
  for (let i = 0; i < 14; i++) m.at((p) => rotY(p, i / 14 * TAU), () => {
    m.sweep('lighthouse_plaster', [[-0.06, 0], [0.06, 0], [0.06, 0.16], [-0.06, 0.16]], [{ o: [0, 12.24, 1.22], x: [1, 0, 0], y: [0, 1, 0], s: 0.7 }, { o: [0, 12.42, 1.45], x: [1, 0, 0], y: [0, 1, 0] }, { o: [0, 12.62, 1.8], x: [1, 0, 0], y: [0, 1, 0] }], { c: () => 0.78 });
  });
  for (let i = 0; i < 20; i++) m.at((p) => rotY(p, i / 20 * TAU), () => { m.rod('iron_dark', [0, 12.94, 1.88], [0, 13.92, 1.88], 0.018, 6); });
  for (const [y, q] of [[13.2, 0.011], [13.56, 0.011], [13.92, 0.024]]) m.ring('iron_dark', 1.88, y, q, 60);
  // ランタン室: 腰壁・ガラス・桟・灯芯（光源中心 y=14.2 = scene_spec light.position.y - position.y）
  m.lathe('lighthouse_plaster', [[1.02, 12.95], [1.02, 13.42], [1.08, 13.45], [1.08, 13.52], [0.8, 13.52]], 48, { c: () => 0.86 });
  const N = 10, G = 0.96;
  for (let i = 0; i < N; i++) {
    const a = i / N * TAU, b = (i + 1) / N * TAU, p = (t, y, q = G) => [q * sin(t), y, q * cos(t)];
    m.quad('glass', m.corner(p(a, 13.5), [0, 0]), m.corner(p(b, 13.5), [1, 0]), m.corner(p(b, 14.92), [1, 1]), m.corner(p(a, 14.92), [0, 1]));
    m.rod('iron_dark', p(a, 13.5), p(a, 14.94), 0.026, 6);
    for (const y of [13.97, 14.44]) m.rod('iron_dark', p(a, y), p(b, y), 0.012, 6);
  }
  m.lathe('iron_dark', [[0.34, 13.5], [0.3, 13.62], [0.12, 13.7], [0.12, 13.82], [0.27, 13.86], [0, 13.9]], 24);
  m.lathe('lamp_emissive', [[0.16, 13.86], [0.27, 13.98], [0.33, 14.12], [0.34, 14.2], [0.33, 14.28], [0.27, 14.42], [0.16, 14.54], [0, 14.56]], 28);
  // 屋根・換気球・避雷針
  m.lathe('roof_slate', [[0.9, 14.9], [1.26, 14.88], [1.3, 14.92], [1.27, 14.97], [1.04, 15.12], [0.72, 15.34], [0.4, 15.5], [0.16, 15.57], [0.13, 15.62], [0.19, 15.68], [0.2, 15.74], [0.14, 15.81], [0.03, 15.85], [0.012, 16], [0, 16]], 40);
  for (let i = 0; i < N; i++) m.at((p) => rotY(p, i / N * TAU), () => { m.rod('roof_slate', [0, 15.0, 1.25], [0, 15.36, 0.72], 0.018, 5); m.rod('roof_slate', [0, 15.36, 0.72], [0, 15.58, 0.18], 0.018, 5); });
  // 控えめな窓と扉（正面 = -Z）
  const opening = (az, y, w, h, door) => m.at((p) => rotY([p[0], p[1], p[2]], az), () => {
    const z = (yy) => -R(clamp(yy, 1.3, 12.2)), o = 0.05, zc = z(y), lean = (z(y + h / 2) - z(y - h / 2)) / h;
    m.at((p) => [p[0], p[1], p[2] + zc + (p[1] - y) * lean], () => {
      const mat = door ? 'cairn_stone' : 'lighthouse_plaster';
      for (const s of [-1, 1]) m.box(mat, [s * (w / 2 + 0.05), y, 0], [0.12, h + 0.02, 0.24], { bevel: 0.012, c: 0.82 });
      m.box(mat, [0, y + h / 2 + 0.06, -0.01], [w + 0.3, 0.14, 0.28], { bevel: 0.015, c: 0.9 });
      m.box('cairn_stone', [0, y - h / 2 - 0.04, -0.03], [w + 0.28, 0.1, 0.32], { bevel: 0.015, c: 0.85 });
      if (door) {
        for (let i = 0; i < 5; i++) m.box('door_wood', [(i - 2) * w / 5, y, -o], [w / 5 - 0.006, h, 0.06], { bevel: 0.008, uv0: [i * 0.31, i * 0.23] });
        for (const q of [-0.6, 0.55]) m.box('iron_dark', [0, y + q, -o - 0.034], [w * 0.92, 0.055, 0.014], { bevel: 0.004 });
        m.rod('iron_dark', [w * 0.33, y - 0.08, -o - 0.03], [w * 0.33, y - 0.08, -o - 0.09], 0.03, 8);
      } else {
        m.box('window_dark', [0, y, -0.02], [w, h, 0.05], { bevel: 0.002 });
        m.box('lighthouse_plaster', [0, y, -0.05], [0.03, h, 0.03], { bevel: 0.004, c: 0.8 });
        m.box('lighthouse_plaster', [0, y + h * 0.08, -0.05], [w, 0.03, 0.03], { bevel: 0.004, c: 0.8 });
      }
    });
  });
  opening(0, 2.22, 0.86, 1.98, true);
  opening(0.06, 5.75, 0.44, 0.78); opening(-0.75, 9.6, 0.4, 0.7); opening(2.4, 4.0, 0.44, 0.78); opening(3.6, 7.6, 0.4, 0.7);
  writeGLB('lighthouse', m, { size: [5, 16, 5], anchors: { light_anchor: [0, 14.2, 0] } });
}

function boardwalkPlank() {
  const m = new Model(), D = 0.18, H = 0.08, b = 0.007, L = 0.9;
  const top = [0.09 - b, 0.055, 0.02, -0.02, -0.055, -0.09 + b]; // 上面は細かく分割し、中央をわずかに磨り減らす
  const sec = [[-D / 2 + b, -H], [D / 2 - b, -H], [D / 2, -H + b], [D / 2, -b], ...top.map((z, i) => [z, i === 0 || i === 5 ? 0 : -0.0012]), [-D / 2, -b], [-D / 2, -H + b]];
  const xs = [-L, -L + b, -0.72, -0.5, -0.25, 0, 0.25, 0.5, 0.72, L - b, L];
  const st = xs.map((x) => ({ o: [x, 0, 0], x: [0, 0, 1], y: [0, 1, 0] }));
  // 端の面取りは断面を縮める代わりに頂点側で処理する（上面 y=0 を保つ）
  m.xf = (p) => {
    const e = max(0, abs(p[0]) - (L - b)), yMid = -H / 2, wear = 0.0022 * smooth(0.75, 0, abs(p[0])) * smooth(-0.01, 0, p[1]) * smooth(0.08, 0.03, abs(p[2]));
    return [p[0], lerp(p[1], yMid, e / (H / 2)) - wear, p[2] * (1 - e / (D / 2)) + 0.0009 * sin(p[0] * 7 + 1) * smooth(L, 0.5, abs(p[0]))];
  };
  m.sweep('weathered_wood', sec, st, { uvFn: (p) => [BOARDS[0] + (p[2] - sign(p[2]) * max(0, -p[1] - b) * 0.6) / D * BOARD_W, p[0] / TILING.weathered_wood + 0.5], c: (_, k) => (k < 4 || k > 9 ? 0.72 : 1) });
  // 釘の頭: 磨り減った面にわずかに浮く円盤（上端は y=0 を超えない）
  const old = m.xf; m.xf = (p) => p;
  for (const x of [-0.747, 0.747]) for (const z of [-0.041, 0.041]) m.lathe('iron_dark', [[0.0062, -0.004], [0.0056, -0.0006], [0, -0.0004]], 10, { center: [x, 0, z] });
  m.xf = old;
  writeGLB('boardwalk_plank', m, { size: [1.8, 0.08, 0.18], pivot: 'top', crease: 30 });
}

function rottenBoat() {
  const m = new Model(), r = rng(303), L = 2.1;
  // s: -1 = 船首(-Z), +1 = 船尾(トランサム)
  const beam = (s) => 0.7 * pow(max(0, 1 - pow(abs(min(s, 0)), 2.3)), 0.75) * (s > 0 ? 1 - 0.38 * pow(s, 2.2) : 1) + 0.028;
  const sheer = (s) => 0.6 + 0.24 * pow(max(0, -s), 2) + 0.08 * pow(max(0, s), 2);
  const keel = (s) => 0.06 + 0.2 * pow(max(0, -s), 5) + 0.05 * pow(max(0, s), 3);
  /** 船殻の点。g: 0=竜骨 1=舷縁, side ±1, off: 外向きの厚み */
  const hull = (s, g, side, off = 0) => {
    const a = g * PI / 2, full = lerp(0.62, 0.95, smooth(-1, -0.2, s));
    const x = beam(s) * pow(sin(a), full), y = lerp(keel(s), sheer(s), pow(1 - cos(a), 0.86));
    const n = norm([sin(a) * 0.95 + 0.15, -cos(a), 0]);
    return [side * (x + n[0] * off), y + n[1] * off, s * L + (s < 0 ? -0.0 : 0)];
  };
  m.tint = (p) => 0.62 + 0.38 * smooth(0.0, 0.5, p[1] + 0.16 * fbm(p[0] * 3, p[1] * 3, p[2] * 3, 8));
  const NS = 7, NZ = 30;
  for (const side of [-1, 1]) for (let k = 0; k < NS; k++) {
    // 朽ちて失われた区間（決め打ち＋ぎざぎざ）
    const gaps = side > 0 ? { 3: [0.16, 0.44], 4: [0.05, 0.52], 5: [0.24, 0.62], 6: [0.34, 0.7] } : { 5: [-0.52, -0.2], 6: [-0.62, -0.05] };
    const g0 = max(0, (k - 0.16) / NS), g1 = (k + 1) / NS, th = 0.019, uv0 = [r() * 3, r() * 3], board = BOARDS[floor(uv0[1] * 3)], tone = 0.78 + r() * 0.22;
    const runs = gaps[k] ? [[-1, gaps[k][0]], [gaps[k][1], 1]] : [[-1, 1]];
    for (const [a, b] of runs) {
      const n = max(4, Math.round((b - a) / 2 * NZ)), j0 = r() * 0.05, j1 = r() * 0.05, droop = gaps[k] ? 0.03 : 0;
      const at = (i, q, off) => {
        let s = lerp(a, b, i / n);
        if (i === 0 && a > -1) s += q * j0 * 2 - j0; if (i === n && b < 1) s += j1 - q * j1 * 2.4;
        const free = (b < 1 ? smooth(b - 0.35, b, s) : 0) + (a > -1 ? smooth(a + 0.35, a, s) : 0);
        // 重ね張り: 下端が外へ張り出す
        const p = hull(clamp(s, -1, 1), lerp(g0, g1, q), side, off + 0.017 * (1 - q) + free * droop);
        return [p[0], p[1] - free * droop * 0.7, p[2]];
      };
      const P = (i, q, off) => m.corner(at(i, q, off), [board + (q - 0.5) * BOARD_W + (off ? 0 : 0.004), uv0[0] + lerp(a, b, i / n) * L / TILING.weathered_wood], tone * (off ? 1 : 0.85));
      for (let i = 0; i < n; i++) {
        const f = (...c) => m.quad('weathered_wood', ...(side > 0 ? c.reverse() : c));
        for (const [q0, q1] of [[0, 0.5], [0.5, 1]]) {
          f(P(i, q0, th), P(i + 1, q0, th), P(i + 1, q1, th), P(i, q1, th));
          f(P(i, q0, 0), P(i, q1, 0), P(i + 1, q1, 0), P(i + 1, q0, 0));
        }
        f(P(i, 0, 0), P(i + 1, 0, 0), P(i + 1, 0, th), P(i, 0, th));
        f(P(i, 1, th), P(i + 1, 1, th), P(i + 1, 1, 0), P(i, 1, 0));
      }
      for (const [i, rev] of [[0, false], [n, true]]) { const c = [P(i, 0, 0), P(i, 0, th), P(i, 1, th), P(i, 1, 0)]; m.quad('weathered_wood', ...((side > 0) !== rev ? c.reverse() : c)); }
    }
  }
  // 肋材: 外板の内側に沿う。右舷の破損部では折れて先端が残る
  const rect = (w, h) => [[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]];
  for (let i = 0; i < 9; i++) {
    const s = -0.72 + i * 0.19, z = s * L;
    for (const side of [-1, 1]) {
      const top = side > 0 && s > 0.1 && s < 0.62 ? [0.72, 0.9, 0.62][i % 3] : 0.985 + r() * 0.03, n = 12;
      const st = Array.from({ length: n + 1 }, (_, j) => {
        const g = lerp(0.02, top, j / n), p = hull(s, min(1, g), side, -0.028), q = hull(s, min(1, g + 0.02), side, -0.028), o = hull(s, max(0, g - 0.02), side, -0.028);
        const d = norm(sub(q, o));
        return { o: [p[0], p[1] + (g > 1 ? (g - 1) * 0.8 : 0), z], x: [0, 0, 1], y: norm(cross([0, 0, 1], d)), s: j === n ? 0.7 : 1 };
      });
      m.sweep('weathered_wood', rect(0.05, 0.042), st, { uv0: [r() * 3, r() * 3], c: () => 0.85 });
    }
    m.box('weathered_wood', [0, hull(s, 0.04, 1)[1] + 0.045, z], [beam(s) * 0.8, 0.045, 0.05], { bevel: 0.006, uv0: [r() * 3, r()], c: 0.8 });
  }
  // 竜骨と船首材
  const spine = [];
  for (let i = 0; i <= 26; i++) { const s = lerp(1, -1, i / 26); spine.push([0, keel(s) - 0.025, s * L]); }
  spine.push([0, 0.42, -L - 0.035], [0, 0.62, -L - 0.05], [0, sheer(-1) + 0.1, -L - 0.055]);
  m.sweep('weathered_wood', rect(0.055, 0.075), spine.map((o, i) => { const d = norm(sub(spine[min(i + 1, spine.length - 1)], spine[max(0, i - 1)])); return { o, x: [1, 0, 0], y: norm(cross(d, [1, 0, 0])) }; }), { c: () => 0.8 });
  // トランサム（縦に裂けた板4枚）
  for (let i = 0; i < 4; i++) {
    const y0 = lerp(keel(1), sheer(1), i / 4), y1 = lerp(keel(1), sheer(1), (i + 1) / 4) - 0.008, w = (y) => { let g = 0; while (g < 1 && hull(1, g, 1)[1] < y) g += 0.02; return hull(1, min(g, 1), 1)[0]; };
    if (i === 3) { m.sweep('weathered_wood', [[-0.012, y0], [0.012, y0], [0.012, y1], [-0.012, y1]], [-1, -0.45, 0.12, 0.2].map((t) => ({ o: [t * w(y0), 0, L - 0.012], x: [0, 0, 1], y: [0, 1, 0] })), {}); continue; }
    m.quad('weathered_wood', ...[[-w(y0), y0], [w(y0), y0], [w(y1), y1], [-w(y1), y1]].map(([x, y]) => m.corner([x, y, L + 0.006], [BOARDS[i + 2] + ((y - y0) / (y1 - y0) - 0.5) * BOARD_W, x / TILING.weathered_wood])));
    m.quad('weathered_wood', ...[[-w(y1), y1], [w(y1), y1], [w(y0), y0], [-w(y0), y0]].map(([x, y]) => m.corner([x, y, L - 0.02], [BOARDS[i + 2] + ((y - y0) / (y1 - y0) - 0.5) * BOARD_W, x / TILING.weathered_wood], 0.8)));
    m.quad('weathered_wood', ...[[-w(y1), L + 0.006], [w(y1), L + 0.006], [w(y1), L - 0.02], [-w(y1), L - 0.02]].map(([x, z]) => m.corner([x, y1, z], [BOARDS[i + 2] + (z - L) / TILING.weathered_wood, x / TILING.weathered_wood])));
  }
  // 舷縁（左舷は通し、右舷は折損）と腰掛け板。1枚は落ちて斜めに転がる
  for (const [side, a, b] of [[-1, -0.97, -0.6], [-1, -0.04, 0.99], [1, -0.97, 0.31], [1, 0.73, 0.99]]) {
    const n = 14, st = Array.from({ length: n + 1 }, (_, i) => { const s = lerp(a, b, i / n), p = hull(s, 1, side, 0.012), e = side > 0 && b < 0.5 ? smooth(0.1, 0.31, s) * 0.05 : 0; return { o: [p[0], p[1] + 0.012 - e, p[2]], x: [1, 0, 0], y: [0, 1, 0] }; });
    m.sweep('weathered_wood', rect(0.065, 0.036), st, { uv0: [r(), r()] });
  }
  m.box('weathered_wood', [0, 0.45, -0.72], [beam(-0.34) * 1.88, 0.034, 0.22], { bevel: 0.006 });
  m.box('weathered_wood', [0, 0.45, 1.3], [beam(0.62) * 1.8, 0.034, 0.24], { bevel: 0.006, uv0: [0.4, 0.3] });
  m.at((p) => add(rotY(rotZ(p, -0.42), 0.35), [0.05, 0.3, 0.32]), () => m.box('weathered_wood', [0, 0, 0], [1.02, 0.032, 0.2], { bevel: 0.006, uv0: [0.8, 0.6] }));
  // わずかに右へ傾いて座礁
  const list = new Model();
  for (const [mat, tris] of m.parts) list.parts.set(mat, tris.map((t) => t.map((c) => ({ ...c, p: rotZ(c.p, -0.13) }))));
  writeGLB('rotten_boat', list, { size: [1.5, 0.9, 4.2], crease: 32 });
}

function cairn() {
  const m = new Model(), r = rng(404);
  // [段の高さ, 個数, 配置半径, 石の半径xz, 石の半径y]
  const layers = [[0.12, 6, 0.27, 0.185, 0.15], [0.33, 5, 0.215, 0.175, 0.13], [0.53, 4, 0.16, 0.165, 0.12], [0.71, 3, 0.12, 0.155, 0.11], [0.87, 2, 0.075, 0.15, 0.1]];
  let seed = 1;
  for (const [y, n, R, rx, ry] of layers) {
    const ph = r() * TAU;
    for (let i = 0; i < n; i++) {
      const a = ph + (i + (r() - 0.5) * 0.25) / n * TAU, k = 0.88 + r() * 0.26;
      m.rock('cairn_stone', [R * cos(a), y + (r() - 0.5) * 0.03, R * sin(a)], [rx * k * (1 + r() * 0.25), ry * (0.85 + r() * 0.3), rx * k], 500 + seed++, { yaw: r() * TAU, tilt: [(r() - 0.5) * 0.3, (r() - 0.5) * 0.3], tone: 0.78 + r() * 0.22 });
    }
    m.rock('cairn_stone', [0, y - 0.03, 0], [R * 0.9, ry, R * 0.9], 700 + seed++, { sub: 2, tone: 0.5 }); // 芯（隙間から向こうを見せない）
  }
  m.rock('cairn_stone', [0.015, 1.01, -0.01], [0.17, 0.075, 0.14], 811, { yaw: 0.6, tilt: [0.05, 0.08] });
  m.rock('cairn_stone', [-0.01, 1.125, 0.01], [0.115, 0.07, 0.1], 812, { yaw: 1.9, tilt: [-0.06, 0.04], tone: 0.9 });
  m.rock('cairn_stone', [0.008, 1.235, 0], [0.062, 0.062, 0.055], 813, { yaw: 0.3, tone: 0.95 });
  writeGLB('cairn', m, { size: [0.9, 1.3, 0.9], crease: 26 });
}

function paperBoat() {
  const m = new Model();
  const T = 0.0016;
  /** 折り紙の面: 表裏を厚み T で離して張る。uv は z-y 平面（中央が発光中心） */
  const sheet = (...pts) => {
    const n = norm(cross(sub(pts[1], pts[0]), sub(pts[2], pts[0])));
    const c = (p, s) => m.corner(add(p, mul(n, s * T / 2)), [p[2] / 0.6 + 0.5, 0.95 - p[1] / 0.3 * 0.9]);
    for (let i = 1; i < pts.length - 1; i++) { m.tri('paper', c(pts[0], 1), c(pts[i], 1), c(pts[i + 1], 1)); m.tri('paper', c(pts[i + 1], -1), c(pts[i], -1), c(pts[0], -1)); }
  };
  const bow = [0, 0.205, -0.3], stern = [0, 0.205, 0.3];
  for (const s of [-1, 1]) {
    const kb = [0, 0, -0.15], ks = [0, 0, 0.15], mid = [s * 0.052, 0, 0], rim = [s * 0.175, 0.15, 0], rb = [s * 0.107, 0.168, -0.13], rs = [s * 0.107, 0.168, 0.13];
    sheet(kb, bow, rb); sheet(kb, rb, rim, mid); sheet(mid, rim, rs, ks); sheet(ks, rs, stern); // 船腹
    sheet(kb, mid, ks); // 底
    // 折り返し（舷側上部の外側に重なる帯）
    const out = (p, d, y = 0) => [p[0] + s * d, p[1] + y, p[2]];
    const low = (p, q, t) => p.map((x, i) => lerp(x, q[i], t));
    sheet(out(low(rb, kb, 0.38), 0.004), out(rb, 0.004, 0.002), out(rim, 0.004, 0.002), out(low(rim, mid, 0.38), 0.004));
    sheet(out(low(rim, mid, 0.38), 0.004), out(rim, 0.004, 0.002), out(rs, 0.004, 0.002), out(low(rs, ks, 0.38), 0.004));
    // 中央の三角帆（2枚重ね。裾で開く）
    sheet([s * 0.022, 0.03, -0.135], [s * 0.003, 0.3, 0], [s * 0.022, 0.03, 0.135]);
    // 灯り: 帆の両脇に小さな蝋燭
    m.lathe('wax', [[0.0135, 0.004], [0.0135, 0.042], [0.011, 0.046], [0, 0.044]], 16, { center: [s * 0.043, 0.024, 0] });
    m.lathe('flame_emissive', [[0.004, 0.046], [0.0095, 0.056], [0.0105, 0.065], [0.007, 0.081], [0.002, 0.096], [0, 0.099]], 12, { center: [s * 0.043, 0.024, 0] });
  }
  writeGLB('paper_boat', m, { size: [0.35, 0.3, 0.6], crease: 12, anchors: { light_anchor: [0, 0.09, 0] } });
}

function lantern() {
  const m = new Model(), W = 0.115;
  m.box('wood', [0, 0.0225, 0], [0.35, 0.045, 0.35], { bevel: 0.008, c: 0.8 }); // 浮き台
  m.box('wood', [0, 0.056, 0], [0.27, 0.024, 0.27], { bevel: 0.005 });
  for (const sx of [-1, 1]) for (const sz of [-1, 1]) m.box('wood', [sx * W, 0.2, sz * W], [0.018, 0.27, 0.018], { bevel: 0.003, uv0: [sx, sz * 0.3] });
  for (const y of [0.078, 0.326]) for (const s of [-1, 1]) { m.box('wood', [0, y, s * W], [0.23, 0.018, 0.016], { bevel: 0.003 }); m.box('wood', [s * W, y, 0], [0.016, 0.018, 0.23], { bevel: 0.003 }); }
  for (const s of [-1, 1]) { m.box('wood', [0, 0.205, s * (W + 0.001)], [0.007, 0.24, 0.007], { bevel: 0.001 }); m.box('wood', [0, 0.22, s * (W + 0.001)], [0.22, 0.007, 0.007], { bevel: 0.001 }); m.box('wood', [s * (W + 0.001), 0.205, 0], [0.007, 0.24, 0.007], { bevel: 0.001 }); m.box('wood', [s * (W + 0.001), 0.22, 0], [0.007, 0.007, 0.22], { bevel: 0.001 }); }
  for (let i = 0; i < 4; i++) m.at((p) => rotY(p, i * PI / 2), () => { // 和紙（中央がわずかに膨らむ）
    m.grid('paper', 8, 10, (u, v) => [lerp(-W, W, u), lerp(0.084, 0.322, v), W - 0.004 + 0.003 * sin(u * PI) * sin(v * PI)], { uv: (u, v) => [u, 1 - v] });
  });
  m.lathe('wax', [[0.03, 0.066], [0.03, 0.11], [0.026, 0.114], [0, 0.112]], 18);
  m.lathe('flame_emissive', [[0.006, 0.114], [0.016, 0.13], [0.018, 0.146], [0.012, 0.172], [0.003, 0.196], [0, 0.2]], 14);
  // 屋根（四角錐台・上は煙抜き）と吊り手
  const ringPts = (h, y) => [[-h, y, h], [h, y, h], [h, y, -h], [-h, y, -h]];
  const levels = [[0.1, 0.333], [0.155, 0.335], [0.157, 0.345], [0.075, 0.393], [0.045, 0.4], [0.045, 0.388]];
  for (let l = 0; l < levels.length - 1; l++) { const a = ringPts(...levels[l]), b = ringPts(...levels[l + 1]); for (let i = 0; i < 4; i++) { const j = (i + 1) % 4, d = levels[l][0], e = levels[l + 1][0]; m.quad('wood', m.corner(a[i], [-d, l * 0.2], 0.85), m.corner(a[j], [d, l * 0.2], 0.85), m.corner(b[j], [e, l * 0.2 + 0.1], 0.85), m.corner(b[i], [-e, l * 0.2 + 0.1], 0.85)); } }
  const arc = Array.from({ length: 13 }, (_, i) => { const a = i / 12 * PI; return { o: [0.05 * cos(a), 0.394 + 0.053 * sin(a), 0], x: [0, 0, 1], y: [cos(a), sin(a), 0] }; });
  m.sweep('iron_dark', Array.from({ length: 6 }, (_, i) => [0.0032 * cos(i / 6 * TAU), 0.0032 * sin(i / 6 * TAU)]), arc);
  writeGLB('lantern', m, { size: [0.35, 0.45, 0.35], crease: 30, anchors: { light_anchor: [0, 0.16, 0] } });
}

// ------------------------------------------------------------------ 実行

const spec = JSON.parse(readFileSync(join(SCENE, 'scene_spec.json'), 'utf8'));
const builders = { lighthouse, boardwalk_plank: boardwalkPlank, rotten_boat: rottenBoat, cairn, paper_boat: paperBoat, lantern };
const wanted = [...new Set(spec.landmarks.map((l) => l.asset.replace(/^assets\/|\.glb$/g, '')))];
const missing = wanted.filter((n) => !builders[n]);
if (missing.length) throw new Error(`生成器のないアセット: ${missing}`);
mkdirSync(OUT, { recursive: true });
const only = process.argv.slice(3);
for (const n of wanted) if (!only.length || only.includes(n)) builders[n]();
