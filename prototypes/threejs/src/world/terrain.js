import { BufferAttribute, BufferGeometry, Color, DataTexture, Group, LinearFilter, LinearMipmapLinearFilter, Mesh, MeshStandardMaterial, RGBAFormat, Vector3 } from 'three';
import { applyAtmosphere } from '../glsl/atmosphere.js';
import { fbm } from '../core/random.js';

function dataTexture(data, n) {
  const t = new DataTexture(data, n, n, RGBAFormat);
  t.magFilter = LinearFilter; t.minFilter = LinearMipmapLinearFilter; t.generateMipmaps = true; t.anisotropy = 8; t.needsUpdate = true;
  return t;
}

const smooth = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };

const WALL = 0.84; // 法線の y がこれ未満なら岩壁とみなす

/** 急斜面の岩の凹凸量 (m)。歩行路 1.7m 以内・緩斜面・海面下では 0 */
function wallRelief(x, y, z, ny, routeDistance) {
  const mask = ny < WALL ? smooth(WALL, 0.55, ny) * smooth(1.7, 3.0, routeDistance(x, z)) * smooth(-2, 0.5, y) : 0;
  if (mask <= 0) return 0;
  // 層理に沿って棚状に割れる岩: 縦横で周波数を変えた尾根状ノイズ。
  // 頂点の縦間隔（細分後で約0.3m）より細かい波は縦筋に化けるので、最短波長を 0.6m に抑える。細部は法線マップの担当
  const u = x * 0.72 + z * 0.69, v = x * 0.69 - z * 0.72;
  // 尾根の折れ目は丸める（鋭いままだと格子の向きと食い違い、輪郭がのこぎり状になる）
  const ledge = 1 - Math.hypot(fbm(u * 0.32 + v * 0.12, y * 0.85 + 40, 61, 2) * 2 - 1, 0.18), block = fbm(u * 0.85 + 20, v * 0.85 + y * 0.6 + 20, 62, 2);
  return Math.max(-0.35, Math.min(0.35, mask * ((ledge - 0.72) * 0.9 + (block - 0.5) * 0.7)));
}

const unit = (v) => { const l = Math.hypot(...v) || 1; return v.map((q) => q / l); };

/** 細部を法線マップが担うとき、壁の頂点法線を崖の大きな向きへ均す */
function calmNormal(field, x, z, n) {
  const wide = field.normal(x, z, 1.4), k = 0.85 * smooth(0.86, 0.6, wide[1]);
  return k > 0 ? unit(wide.map((q, j) => q * k + n[j] * (1 - k))) : n;
}

/**
 * 共通ハイトマップの格子に、急斜面だけ法線方向の岩の凹凸（最大 ±0.35m）を足す。
 * 歩行面・緩斜面・ランドマークの足元には一切触れない（見た目だけの細部）。
 */
function displacedGrid(field, segments, routeDistance, smoothWalls) {
  const w = segments + 1, cell = field.size / segments, half = field.size / 2, pos = new Float32Array(w * w * 3), nor = new Float32Array(w * w * 3), moved = new Uint8Array(w * w), steep = new Uint8Array(w * w);
  for (let r = 0, i = 0; r < w; r++) for (let c = 0; c < w; c++, i++) {
    const x = c * cell - half, z = r * cell - half, y = field.height(x, z), n = field.normal(x, z, Math.max(field.cell, cell * 0.5)), a = wallRelief(x, y, z, n[1], routeDistance);
    steep[i] = n[1] < WALL && y > -1; moved[i] = a !== 0;
    pos.set([x + n[0] * a, y + n[1] * a, z + n[2] * a], i * 3); nor.set(n, i * 3);
  }
  for (let r = 1; r < w - 1; r++) for (let c = 1; c < w - 1; c++) {
    const i = r * w + c;
    if (!(moved[i] | moved[i - 1] | moved[i + 1] | moved[i - w] | moved[i + w])) continue;
    const e = (a, b, k) => pos[a * 3 + k] - pos[b * 3 + k], ax = [0, 1, 2].map((k) => e(i + 1, i - 1, k)), az = [0, 1, 2].map((k) => e(i + w, i - w, k));
    nor.set(unit([az[1] * ax[2] - az[2] * ax[1], az[2] * ax[0] - az[0] * ax[2], az[0] * ax[1] - az[1] * ax[0]]), i * 3);
  }
  if (smoothWalls) for (let r = 0, i = 0; r < w; r++) for (let c = 0; c < w; c++, i++) nor.set(calmNormal(field, c * cell - half, r * cell - half, [nor[i * 3], nor[i * 3 + 1], nor[i * 3 + 2]]), i * 3);
  return { pos, nor, w, cell, steep };
}

const WALL_CELL = 0.06, WALL_NEAR = 2.1, WALL_FAR = 20, WALL_FADE = 5; // m。外縁の WALL_FADE の間で元の粗い面へ戻す

/**
 * 歩行路から見える岩壁の格子だけを細分する。XZ 格子は壁で縦に 1m 以上伸び、斜めから見ると縦の段差になるため。
 * 細分しない格子に接する頂点は元の辺の上へ置くので、継ぎ目に隙間はできない。
 */
function refineWalls(field, grid, routeDistance, smoothWalls) {
  const { pos, nor, w, cell, steep } = grid, half = field.size / 2, n = w - 1, k = Math.min(8, Math.round(cell / WALL_CELL)), fw = n * k + 1;
  const fine = new Uint8Array(n * n), index = new Map(), P = [], N = [], quads = new Map();
  if (k < 2) return { fine, quads, P, N };
  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {
    const i = r * w + c;
    if (!(steep[i] | steep[i + 1] | steep[i + w] | steep[i + w + 1])) continue;
    const d = routeDistance((c + 0.5) * cell - half, (r + 0.5) * cell - half);
    fine[r * n + c] = d > WALL_NEAR + cell && d < WALL_FAR;
  }
  const isFine = (c, r) => c >= 0 && r >= 0 && c < n && r < n && fine[r * n + c], pinned = [];
  const lerpCoarse = (arr, c, r, fu, fv) => [0, 1, 2].map((q) => {
    const at = (a, b) => arr[(Math.min(r + b, n) * w + Math.min(c + a, n)) * 3 + q];
    return (at(0, 0) * (1 - fu) + at(1, 0) * fu) * (1 - fv) + (at(0, 1) * (1 - fu) + at(1, 1) * fu) * fv;
  });
  const vertex = (gc, gr) => {
    const key = gr * fw + gc;
    let id = index.get(key);
    if (id !== undefined) return id;
    id = P.length / 3; index.set(key, id);
    const c = Math.floor(gc / k), r = Math.floor(gr / k), fu = gc / k - c, fv = gr / k - r;
    const edge = !(isFine(c, r) && (fu || isFine(c - 1, r)) && (fv || isFine(c, r - 1)) && (fu || fv || isFine(c - 1, r - 1)));
    if (edge) { P.push(...lerpCoarse(pos, c, r, fu, fv)); pinned.push([id, unit(lerpCoarse(nor, c, r, fu, fv))]); }
    else {
      const x = gc / k * cell - half, z = gr / k * cell - half, m = field.normal(x, z), y0 = field.height(x, z), y = y0 + (field.heightSmooth(x, z) - y0) * smooth(WALL, 0.7, m[1]), a = wallRelief(x, y, z, m[1], routeDistance);
      const p = [x + m[0] * a, y + m[1] * a, z + m[2] * a], f = smooth(WALL_FAR - WALL_FADE, WALL_FAR - 0.5, routeDistance(x, z));
      const q = f > 0 ? lerpCoarse(pos, c, r, fu, fv) : p;
      P.push(...p.map((v, j) => v + (q[j] - v) * f));
    }
    N.push(0, 0, 0);
    return id;
  };
  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {
    if (!fine[r * n + c]) continue;
    const list = [];
    for (let j = 0; j < k; j++) for (let i = 0; i < k; i++) {
      const [a, b, d, e] = [vertex(c * k + i, r * k + j), vertex(c * k + i, r * k + j + 1), vertex(c * k + i + 1, r * k + j), vertex(c * k + i + 1, r * k + j + 1)];
      // 短い方の対角線で割り、縦長の三角形が斜めに走るのを防ぐ
      const len = (s, t) => (P[s * 3] - P[t * 3]) ** 2 + (P[s * 3 + 1] - P[t * 3 + 1]) ** 2 + (P[s * 3 + 2] - P[t * 3 + 2]) ** 2;
      if (len(a, e) < len(b, d)) list.push(a, b, e, a, e, d); else list.push(a, b, d, d, b, e);
    }
    quads.set(r * n + c, list);
    for (let t = 0; t < list.length; t += 3) { // 面積重みの面法線を集める
      const [a, b, d] = [list[t] * 3, list[t + 1] * 3, list[t + 2] * 3], ux = P[b] - P[a], uy = P[b + 1] - P[a + 1], uz = P[b + 2] - P[a + 2], vx = P[d] - P[a], vy = P[d + 1] - P[a + 1], vz = P[d + 2] - P[a + 2];
      const f = [uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx];
      for (const q of [a, b, d]) { N[q] += f[0]; N[q + 1] += f[1]; N[q + 2] += f[2]; }
    }
  }
  for (const [key, id] of index) {
    const v = unit([N[id * 3], N[id * 3 + 1], N[id * 3 + 2]]), m = smoothWalls ? calmNormal(field, (key % fw) / k * cell - half, Math.floor(key / fw) / k * cell - half, v) : v;
    for (let q = 0; q < 3; q++) N[id * 3 + q] = m[q];
  }
  for (const [id, m] of pinned) for (let q = 0; q < 3; q++) N[id * 3 + q] = m[q];
  return { fine, quads, P, N };
}

/** 格子の1区画。細分した格子は walls の三角形に差し替える */
function chunkGeometry(grid, walls, c0, r0, n) {
  const pos = [], nor = [], idx = [], local = new Map(), { w } = grid;
  const use = (key, P, N, i) => {
    let id = local.get(key);
    if (id === undefined) { id = pos.length / 3; local.set(key, id); for (let q = 0; q < 3; q++) { pos.push(P[i * 3 + q]); nor.push(N[i * 3 + q]); } }
    return id;
  };
  const coarse = (i) => use(i, grid.pos, grid.nor, i), fine = (i) => use(-1 - i, walls.P, walls.N, i);
  for (let r = r0; r < r0 + n; r++) for (let c = c0; c < c0 + n; c++) {
    const list = walls?.quads.get(r * (w - 1) + c), a = r * w + c;
    if (list) for (const i of list) idx.push(fine(i));
    else idx.push(coarse(a), coarse(a + w), coarse(a + 1), coarse(a + 1), coarse(a + w), coarse(a + w + 1));
  }
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3)); g.setAttribute('normal', new BufferAttribute(new Float32Array(nor), 3)); g.setIndex(new BufferAttribute(new Uint32Array(idx), 1));
  return g;
}

function gridGeometry(cols, rows, position, normal) {
  const w = cols + 1, pos = new Float32Array(w * (rows + 1) * 3), nor = new Float32Array(pos.length), idx = new Uint32Array(cols * rows * 6);
  for (let r = 0, i = 0; r <= rows; r++) for (let c = 0; c <= cols; c++, i += 3) { const p = position(c, r); pos.set(p, i); nor.set(normal(p[0], p[2], c, r), i); }
  for (let r = 0, k = 0; r < rows; r++) for (let c = 0; c < cols; c++) { const a = r * w + c; idx.set([a, a + w, a + 1, a + 1, a + w, a + w + 1], k); k += 6; }
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(pos, 3)); g.setAttribute('normal', new BufferAttribute(nor, 3)); g.setIndex(new BufferAttribute(idx, 1));
  return g;
}

const srgb = (hex) => { const c = new Color(hex); return `vec3(${c.r.toFixed(5)}, ${c.g.toFixed(5)}, ${c.b.toFixed(5)})`; };

const COMMON_PARS = 'uniform sampler2D tWeights, tBake;\nuniform float uSize, uSurfaceProbe;\n'
  + '// 焼き込みは「画素 = 頂点」なので、0..1 の地形座標を画素の中心へ合わせる\nvec2 dcTexel(vec2 uv, sampler2D map) { vec2 n = vec2(textureSize(map, 0)); return (uv * (n - 1.0) + 0.5) / n; }\n';

// 材質の引き方は2通り。どちらも SURFACE の @SAMPLE・@ROCK などの差し込み口 を埋める。
const PROCEDURAL = { FIELD: /* glsl */`
  vec4 bake = texture2D(tBake, dcTexel(dcUv, tBake));
  vec4 n1 = texture2D(uNoise, P.xz * 0.021), n2 = texture2D(uNoise, P.xz * 0.13 + 0.3), n3 = texture2D(uNoise, P.xz * 0.9);`,
  pars: /* glsl */`
uniform sampler2D tRock, tGravel, tSoil;
vec2 dcGrad(vec4 s) { return s.rg * 2.0 - 1.0; }
// 三平面投影の岩。xyz=勾配(世界), w=高さ, cav=割れ目
vec4 dcRock(vec3 p, vec3 w, float scale, out float cav) {
  vec4 a = texture2D(tRock, p.zy * scale), b = texture2D(tRock, p.xz * scale + 0.37), c = texture2D(tRock, p.xy * scale + 0.71);
  vec2 ga = dcGrad(a), gb = dcGrad(b), gc = dcGrad(c);
  cav = a.a * w.x + b.a * w.y + c.a * w.z;
  return vec4(w.x * vec3(0.0, ga.y, ga.x) + w.y * vec3(gb.x, 0.0, gb.y) + w.z * vec3(gc.x, gc.y, 0.0), a.b * w.x + b.b * w.y + c.b * w.z);
}
`,
  SAMPLE: /* glsl */`
  float cav1, cav2;
  vec4 r1 = dcRock(P, tw, 0.26, cav1), r2 = dcRock(P.yzx, tw.yzx, 1.05, cav2);
  r2.xyz = r2.zxy;
  vec4 gs = texture2D(tGravel, P.xz * 0.62), gl = texture2D(tGravel, P.xz * 0.23 + 0.4), ss = texture2D(tSoil, P.xz * 0.42), sl = texture2D(tSoil, P.xz * 0.09 + 0.2);

  float hRock = r1.w * 0.5 + r2.w * 0.2, hSoil = ss.b, hGravel = gs.b, hFilm = r1.w;`,
  ROCK: /* glsl */`
  vec3 rock = mix(${srgb('#23252a')}, ${srgb('#75746f')}, clamp((r1.w - 0.45) * 2.4 + (r2.w - 0.45) * 2.2 + 0.40 + (n1.r - 0.5) * 0.4, 0.0, 1.0));`,
  CAVITY: /* glsl */`
  rock *= mix(0.34, 1.12, smoothstep(0.34, 0.66, cav1)) * mix(0.45, 1.12, smoothstep(0.34, 0.64, cav2));`,
  GROUND: /* glsl */`
  vec3 grass = mix(${srgb('#343d30')}, ${srgb('#6a6d4d')}, clamp(n1.r * 0.6 + n2.r * 0.5 + (ss.b - 0.5) * 0.5 - 0.1, 0.0, 1.0));
  grass = mix(grass, ${srgb('#6a6a50')}, smoothstep(0.52, 0.86, n1.g * 0.65 + n2.g * 0.4) * 0.5);
  vec3 soil = mix(${srgb('#2f2a24')}, ${srgb('#6d6151')}, clamp((ss.b - 0.5) * 1.7 + (sl.b - 0.5) * 0.9 + 0.45, 0.0, 1.0));
  grass = mix(soil, grass, clamp(ss.a * 0.55 + 0.55 - trodden * 0.85, 0.0, 1.0)) * mix(0.72, 1.0, ss.b);`,
  GRAVEL: /* glsl */`
  vec3 gravel = mix(${srgb('#2e3136')}, ${srgb('#84827e')}, clamp(gs.a * 0.75 + (gl.a - 0.5) * 0.3, 0.0, 1.0)) * mix(0.4, 1.0, smoothstep(0.12, 0.5, gs.b));`,
  GRAD: /* glsl */`
  vec3 grad = (r1.xyz * 1.5 + r2.xyz * 1.35 * smoothstep(45.0, 8.0, dist)) * B.x + vec3(dcGrad(ss).x, 0.0, dcGrad(ss).y) * 1.1 * B.y + (vec3(dcGrad(gs).x, 0.0, dcGrad(gs).y) * 0.85 + vec3(dcGrad(gl).x, 0.0, dcGrad(gl).y) * 0.35) * B.z;`,
  AO: /* glsl */`
  dcAO = bake.r * mix(0.55, 1.0, smoothstep(0.2, 0.6, mix(cav1 * 0.6 + cav2 * 0.4, 1.0, 1.0 - B.x)));`,
  ROUGH: /* glsl */`
  float dcRough = mix(0.36 + 0.34 * n3.a, 0.30, max(tide, seep * 0.8)) * B.x + (0.92 - 0.12 * n3.a) * B.y + mix(0.52, 0.74, gs.a) * B.z + 0.9 * B.w;`,
};

/** CC0 PBR（pbr.js の pack 形式）。albedo は平均色で割り、画の色調は手続き版と同じ払暁の配色に従わせる。 */
const PBR = { FIELD: /* glsl */`
  // XZ 投影の焼き込みとノイズは崖で縦に伸びて縦筋になる。壁では焼き込みを広くぼかし、ノイズは高さでも変化させる
  float upright = smoothstep(0.85, 0.55, geoN.y);
  vec4 bake = mix(texture2D(tBake, dcTexel(dcUv, tBake)), textureLod(tBake, dcTexel(dcUv, tBake), 3.0), upright);
  vec2 Q = P.xz + vec2(0.83, -0.61) * P.y * upright;
  vec4 n1 = texture2D(uNoise, Q * 0.021), n2 = texture2D(uNoise, Q * 0.13 + 0.3), n3 = texture2D(uNoise, Q * 0.9);`,
  pars: /* glsl */`
uniform sampler2D tRockC, tRockD, tSoilC, tSoilD, tGravelC, tGravelD;
uniform vec3 uRockMean, uSoilMean, uGravelMean, uTile, uRoughMean;
// c = 平均色に対する比（平均1）, g = 高さの勾配 (d/du, d/dv), h = 高さ, r = 粗さ, o = AO
struct DcTex { vec3 c; vec2 g; float h, r, o; };
DcTex dcMix(DcTex a, DcTex b, float k) { return DcTex(mix(a.c, b.c, k), mix(a.g, b.g, k), mix(a.h, b.h, k), mix(a.r, b.r, k), mix(a.o, b.o, k)); }
/** rot = (cos, sin)。貼る向きを回し、勾配は元の軸へ戻す */
DcTex dcFetch(sampler2D C, sampler2D D, vec3 mean, vec2 uv, vec2 rot) {
  uv = vec2(rot.x * uv.x - rot.y * uv.y, rot.y * uv.x + rot.x * uv.y);
  vec4 a = texture2D(C, uv), b = texture2D(D, uv);
  vec2 n = b.xy * 2.0 - 1.0, g = -n / max(sqrt(max(1.0 - dot(n, n), 0.0)), 0.25);
  return DcTex(min(a.rgb / mean, vec3(4.0)), vec2(rot.x * g.x + rot.y * g.y, rot.x * g.y - rot.y * g.x), a.a, b.b, b.a);
}
/**
 * 三平面投影の岩。各面の法線を「世界座標での高さの勾配」に直して重み合成する。
 * 最後に N = normalize(geoN - 接平面成分) とするので、面の向き・鏡像に依らず正しい世界法線になる。
 */
DcTex dcTriplanar(vec3 p, vec3 w, float scale, vec2 rot, float shift, out vec3 grad) {
  DcTex a = dcFetch(tRockC, tRockD, uRockMean, p.zy * scale + shift, rot), b = dcFetch(tRockC, tRockD, uRockMean, p.xz * scale + shift + 0.37, rot), c = dcFetch(tRockC, tRockD, uRockMean, p.xy * scale + shift + 0.71, rot);
  grad = w.x * vec3(0.0, a.g.y, a.g.x) + w.y * vec3(b.g.x, 0.0, b.g.y) + w.z * vec3(c.g, 0.0);
  return DcTex(a.c * w.x + b.c * w.y + c.c * w.z, vec2(0.0), a.h * w.x + b.h * w.y + c.h * w.z, a.r * w.x + b.r * w.y + c.r * w.z, a.o * w.x + b.o * w.y + c.o * w.z);
}
// 水平面。向きと縮尺の違う2枚をまだらに混ぜて繰り返しを隠す
DcTex dcFlat(sampler2D C, sampler2D D, vec3 mean, vec2 p, float scale, float k) {
  return dcMix(dcFetch(C, D, mean, p * scale, vec2(1.0, 0.0)), dcFetch(C, D, mean, p * scale * 0.83 + 0.37, vec2(-0.545, 0.839)), k);
}
vec3 dcTone(vec3 c, float sat) { return mix(vec3(dot(c, vec3(0.2126, 0.7152, 0.0722))), c, sat); }
`,
  SAMPLE: /* glsl */`
  vec3 g1, g2;
  DcTex r1 = dcTriplanar(P, tw, uTile.x, vec2(1.0, 0.0), 0.0, g1), r2 = dcTriplanar(P, tw, uTile.x * 0.23, vec2(0.819, 0.574), 0.21, g2); // 等倍と、岩塊の大きさの起伏
  float patchy = smoothstep(0.38, 0.62, n2.b * 0.5 + n1.a * 0.5);
  DcTex ss = dcFlat(tSoilC, tSoilD, uSoilMean, P.xz, uTile.y, patchy), gs = dcFlat(tGravelC, tGravelD, uGravelMean, P.xz, uTile.z, patchy);
  float hRock = r1.h * 0.6 + r2.h * 0.1, hSoil = ss.h, hGravel = gs.h, hFilm = r1.h * 0.85 + r2.h * 0.15;`,
  ROCK: /* glsl */`
  vec3 rock = mix(${srgb('#46484d')}, ${srgb('#7c7b76')}, clamp(0.45 + (r2.h - 0.5) * 0.25 + (n1.r - 0.5) * 0.9, 0.0, 1.0)) * dcTone(r1.c, 0.35) * mix(vec3(1.0), dcTone(r2.c, 0.35), 0.65);`,
  CAVITY: /* glsl */`
  rock *= mix(0.35, 1.05, smoothstep(0.35, 0.95, r1.o)) * mix(0.88, 1.02, smoothstep(0.2, 0.6, r2.h)) * mix(0.75, 1.08, smoothstep(0.25, 0.6, r1.h));`,
  GROUND: /* glsl */`
  vec3 blade = dcTone(ss.c, 0.4);
  vec3 grass = mix(${srgb('#343d30')}, ${srgb('#6a6d4d')}, clamp(n1.r * 0.6 + n2.r * 0.5 + (ss.h - 0.5) * 0.5 - 0.1, 0.0, 1.0));
  grass = mix(grass, ${srgb('#6a6a50')}, smoothstep(0.52, 0.86, n1.g * 0.65 + n2.g * 0.4) * 0.5) * blade;
  vec3 soil = mix(${srgb('#2f2a24')}, ${srgb('#615748')}, clamp((ss.h - 0.5) * 1.3 + (n2.g - 0.5) * 0.5 + 0.45, 0.0, 1.0)) * blade;
  grass = mix(soil, grass, clamp(0.8 + (ss.c.g - ss.c.r) * 0.45 - trodden * 0.85, 0.0, 1.0)) * mix(0.8, 1.1, smoothstep(0.2, 0.9, ss.o));`,
  GRAVEL: /* glsl */`
  vec3 gravel = ${srgb('#55565a')} * dcTone(gs.c, 0.4) * mix(0.35, 1.05, smoothstep(0.2, 0.9, gs.o));`,
  GRAD: /* glsl */`
  vec3 grad = (g1 * 1.25 + g2 * 0.8) * B.x + vec3(ss.g.x, 0.0, ss.g.y) * 0.8 * B.y + vec3(gs.g.x, 0.0, gs.g.y) * 0.9 * B.z;`,
  AO: /* glsl */`
  dcAO = bake.r * mix(1.0, r1.o * mix(0.7, 1.0, r2.o), B.x) * mix(1.0, ss.o, 0.7 * B.y) * mix(1.0, gs.o, 0.8 * B.z);`,
  ROUGH: /* glsl */`
  float dcRough = mix(0.54 + (r1.r - uRoughMean.x) * 1.4 + 0.16 * (n3.a - 0.5), 0.32, max(tide, seep * 0.8)) * B.x + (0.88 + (ss.r - uRoughMean.y)) * B.y + (0.60 + (gs.r - uRoughMean.z) * 1.2) * B.z + 0.9 * B.w;`,
};

const SURFACE = /* glsl */`@
  vec3 P = vWorldPos;
  vec2 dcUv = P.xz / uSize + 0.5;
  float dist = distance(P, cameraPosition);
  vec3 geoN = normalize((vec4(normalize(vNormal), 0.0) * viewMatrix).xyz);
  @FIELD

  // 境界をノイズで揺らしてから ID 重みを引く。急斜面は ID によらず岩へ。
  // 足が着く範囲 (wild = 0) では揺らさず境界も締め、見える材質を surface_map（＝足音の地表）に一致させる
  float wild = smoothstep(1.1, 3.0, bake.b * 8.0);
  vec4 W = texture2D(tWeights, dcTexel(dcUv, tWeights) + ((vec2(n2.r, n2.g) - 0.5) * 1.1 + (n3.rg - 0.5) * 0.9) * wild / uSize);
  vec4 W4 = W * W * W * W;
  W = mix(W4 / max(W4.x + W4.y + W4.z + W4.w, 1e-4), W, wild);
  float steep = smoothstep(0.86, 0.68, geoN.y + (n2.a - 0.5) * 0.12) * wild;
  W.rgb = mix(W.rgb, vec3(1.0, 0.0, 0.0), steep * (1.0 - W.a));

  vec3 tw = pow(abs(geoN), vec3(5.0)); tw /= tw.x + tw.y + tw.z;
  @SAMPLE
  // 高さブレンド: 石の頭が土や砂利から覗く
  vec4 H = W + vec4(hRock, hSoil * 0.5, hGravel * 0.55, 0.3) * mix(0.25, 1.0, wild) * step(0.002, W);
  float top = max(max(H.x, H.y), max(H.z, H.w)) - 0.22;
  vec4 B = max(H - top, 0.0) * step(0.002, W);
  B /= max(B.x + B.y + B.z + B.w, 1e-4);

  // 濡れた玄武岩。上向き面には苔、割れ目は暗く沈む
  @ROCK
  rock = mix(rock, ${srgb('#4b4a49')}, smoothstep(0.45, 0.8, n2.g) * 0.4);
  rock = mix(rock, ${srgb('#37452f')}, smoothstep(0.45, 0.95, geoN.y) * smoothstep(0.42, 0.74, n2.r + (n1.g - 0.5) * 0.5) * 0.62);
  // 急斜面に走る水平の層理
  float bed = texture2D(uNoise, vec2(P.y * 0.115 + (n1.g - 0.5) * 0.22 + (n2.r - 0.5) * 0.05, 0.31 + (P.x + P.z) * 0.004)).r, seam = texture2D(uNoise, vec2(P.y * 0.42 + (n2.g - 0.5) * 0.12, 0.77 + (P.x - P.z) * 0.006)).b;
  float wall = smoothstep(0.75, 0.35, geoN.y);
  rock *= mix(1.0, (0.62 + 0.8 * bed) * mix(1.0, 0.62, smoothstep(0.72, 0.95, seam)), wall * 0.85);
  // 岩肌を伝う水の筋
  float seep = wall * smoothstep(0.55, 0.8, texture2D(uNoise, vec2((P.x * 0.7 + P.z) * 0.06, P.y * 0.012)).g);
  rock *= 1.0 - 0.35 * seep;
  @CAVITY
  float tide = smoothstep(2.6, 0.5, P.y + (n2.r - 0.5) * 1.6);
  rock = mix(rock, ${srgb('#1b2022')}, tide * 0.65);
  // 朝露の草土。踏み跡は土が出る
  float trodden = smoothstep(1.35, 0.35, bake.b * 8.0 + (n2.a - 0.5) * 0.9);
  @GROUND
  // 濡れた小石
  @GRAVEL
  gravel = mix(gravel, soil, smoothstep(0.55, 0.8, n2.r) * mix(0.15, 0.45, wild));
  vec3 under = soil * 0.6; // 踏板の下

  diffuseColor.rgb = rock * B.x + grass * B.y + gravel * B.z + under * B.w;

  // 岩の窪みに残る薄い水膜
  float film = B.x * smoothstep(0.93, 0.985, geoN.y) * smoothstep(0.52, 0.40, hFilm + (n2.r - 0.5) * 0.5) + B.y * trodden * smoothstep(0.62, 0.78, n2.g) * 0.5;
  film = clamp(film, 0.0, 1.0);
  diffuseColor.rgb *= 1.0 - 0.45 * film;

  @GRAD
  grad *= 1.0 - 0.92 * film;
  grad -= geoN * dot(grad, geoN);
  dcN = normalize(geoN - grad);
  @AO
  dcKeyVis = bake.g;
  @ROUGH
  // ミップで失われた法線の揺らぎを粗さへ移し、遠景のギラつきを抑える
  dcRough = mix(dcRough, 0.09, film) + 0.16 * smoothstep(8.0, 60.0, dist) * (1.0 - B.y);
`;

const surface = (kind) => SURFACE.replace(/@([A-Z]+)/g, (_, k) => kind[k].trim());

/** pbr: { rock, soil, gravel }（PbrLibrary.pack の結果）。null なら手続きテクスチャで描く */
export function createTerrain(field, textures, bake, bakeSize, uniforms, segments, routeDistance, pbr = null, wallDetail = true) {
  const kind = pbr ? PBR : PROCEDURAL, set = pbr && [pbr.rock, pbr.soil, pbr.gravel], u = (value) => ({ value });
  const maps = pbr ? {
    tRockC: u(pbr.rock.color), tRockD: u(pbr.rock.detail), tSoilC: u(pbr.soil.color), tSoilD: u(pbr.soil.detail), tGravelC: u(pbr.gravel.color), tGravelD: u(pbr.gravel.detail),
    uRockMean: u(pbr.rock.mean), uSoilMean: u(pbr.soil.mean), uGravelMean: u(pbr.gravel.mean), uTile: u(new Vector3(...set.map((m) => 1 / m.tiling))), uRoughMean: u(new Vector3(...set.map((m) => m.rough))),
  } : { tRock: u(textures.rock), tGravel: u(textures.gravel), tSoil: u(textures.soil) };
  const probe = u(0); // 1 = 色の代わりに材質の割合 RGBA = (岩, 草土, 砂利, 木道) を出す（検証用。scripts/surface_probe.js）
  const material = applyAtmosphere(new MeshStandardMaterial({ color: 0xffffff, metalness: 0 }), uniforms, {
    key: pbr ? 'terrain-pbr' : 'terrain',
    uniforms: {
      tWeights: { value: dataTexture(field.surfaceWeights(), field.res) }, tBake: { value: dataTexture(bake, bakeSize) },
      uSize: { value: field.size }, uSurfaceProbe: probe, ...maps,
    },
    fragmentPars: COMMON_PARS + kind.pars,
    fragment: {
      map_fragment: surface(kind),
      roughnessmap_fragment: 'float roughnessFactor = clamp(dcRough, 0.06, 1.0);',
      dithering_fragment: '@\nif (uSurfaceProbe > 0.5) gl_FragColor = B;',
      normal_fragment_maps: 'normal = normalize((viewMatrix * vec4(dcN, 0.0)).xyz);',
    },
  });

  const group = new Group();
  group.userData.surfaceProbe = probe;
  const chunks = 8, n = segments / chunks, half = field.size / 2;
  const grid = displacedGrid(field, segments, routeDistance, !!pbr), walls = wallDetail ? refineWalls(field, grid, routeDistance, !!pbr) : null;
  for (let j = 0; j < chunks; j++) for (let i = 0; i < chunks; i++) group.add(new Mesh(chunkGeometry(grid, walls, i * n, j * n, n), material));
  // 沖へ延びる外縁
  const step = 6, ring = 300, ext = (x, z) => field.heightExtended(x, z);
  const outer = (x0, z0, w, d) => group.add(new Mesh(gridGeometry(w / step, d / step, (c, r) => {
    const x = x0 + c * step, z = z0 + r * step, inside = Math.max(Math.abs(x), Math.abs(z)) < half - 0.01;
    return [x, ext(x, z) - (inside ? 0.6 : 0), z];
  }, (x, z) => { const a = ext(x - 3, z) - ext(x + 3, z), b = ext(x, z - 3) - ext(x, z + 3), l = Math.hypot(a, 6, b); return [a / l, 6 / l, b / l]; }), material));
  const lap = step * 2;
  outer(half - lap, -half, ring + lap, 2 * half); outer(-half - ring, -half, ring + lap, 2 * half);
  outer(-half - ring, -half - ring, 2 * (half + ring), ring + lap); outer(-half - ring, half - lap, 2 * (half + ring), ring + lap);
  group.traverse((o) => { o.matrixAutoUpdate = false; });
  return group;
}
