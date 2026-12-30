// 手続き生成のタイルテクスチャ。シェーダー内ノイズと違いミップマップが効くので、動画圧縮で荒れるチラつきが出ない。
import { DataTexture, LinearFilter, LinearMipmapLinearFilter, RepeatWrapping, RGBAFormat } from 'three';
import { fbm, hash2, rng, vnoise, voronoi } from '../core/random.js';

const clamp01 = (x) => Math.min(1, Math.max(0, x));
const smooth = (a, b, x) => { const t = clamp01((x - a) / (b - a)); return t * t * (3 - 2 * t); };

function texture(size, data) {
  const t = new DataTexture(data, size, size, RGBAFormat);
  t.wrapS = t.wrapT = RepeatWrapping;
  t.magFilter = LinearFilter; t.minFilter = LinearMipmapLinearFilter;
  t.generateMipmaps = true; t.anisotropy = 8; t.needsUpdate = true;
  return t;
}

/** RG = 高さの勾配（-1..1 を 0..1 へ）, B = 高さ, A = 補助値 */
function detail(size, strength, fn) {
  const h = new Float32Array(size * size), a = new Float32Array(size * size), out = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) { const r = fn(x / size, y / size); h[y * size + x] = r[0]; a[y * size + x] = r[1]; }
  const m = size - 1;
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    const i = y * size + x, dx = (h[y * size + ((x + 1) & m)] - h[y * size + ((x - 1) & m)]) * strength, dy = (h[((y + 1) & m) * size + x] - h[((y - 1) & m) * size + x]) * strength;
    out.set([255 * clamp01(dx * 0.5 + 0.5), 255 * clamp01(dy * 0.5 + 0.5), 255 * clamp01(h[i]), 255 * clamp01(a[i])], i * 4);
  }
  return texture(size, out);
}

export function createTextures() {
  // 汎用ノイズ: R=fbm, G=別fbm, B=尾根状, A=細かいfbm
  const N = 256, nd = new Uint8Array(N * N * 4);
  for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
    const u = x / N, v = y / N, i = (y * N + x) * 4;
    nd[i] = 255 * smooth(0.18, 0.82, fbm(u * 4, v * 4, 1, 6, 4));
    nd[i + 1] = 255 * smooth(0.18, 0.82, fbm(u * 5, v * 5, 101, 6, 5));
    nd[i + 2] = 255 * (1 - Math.abs(fbm(u * 6, v * 6, 201, 5, 6) * 2 - 1));
    nd[i + 3] = 255 * smooth(0.2, 0.8, fbm(u * 24, v * 24, 301, 3, 24));
  }

  const S = 512;
  const rock = detail(S, 6, (u, v) => { // 玄武岩: 割れて傾いた面の重なり＋尾根状の荒れ＋細粒
    const w = (s) => (fbm(u * 6, v * 6, s, 5, 6) - 0.5) * 1.1;
    const facet = (n, s) => { // セルごとに傾いた平面。境界は段差になり、線は引かない
      const x = u * n + w(s), y = v * n + w(s + 1), [d1, d2, id] = voronoi(x, y, s + 2, n), a = id * 40;
      return [id * 0.5 + 0.55 * (Math.cos(a) * ((x % 1 + 1) % 1 - 0.5) + Math.sin(a) * ((y % 1 + 1) % 1 - 0.5)) * smooth(0, 0.35, d2 - d1) + 0.25, smooth(0, 0.16, d2 - d1)];
    };
    const [a, ea] = facet(4, 11), [b, eb] = facet(11, 51), ridge = 1 - Math.abs(fbm(u * 7, v * 7, 14, 6, 7) * 2 - 1), g = fbm(u * 40, v * 40, 15, 4, 40), f = fbm(u * 5, v * 5, 16, 6, 5);
    const h = 0.20 * a + 0.13 * b + 0.30 * f + 0.22 * ridge + 0.13 * g;
    return [h, 0.45 * smooth(0.35, 0.75, f * 0.5 + ridge * 0.5) + 0.25 * g + 0.17 * ea + 0.13 * eb + 0.12];
  });
  const gravel = detail(S, 3.2, (u, v) => { // 大小2層の丸い小石。A=石ごとの明度
    const a = voronoi(u * 14, v * 14, 21, 14), b = voronoi(u * 34, v * 34, 22, 34);
    const ha = a[2] > 0.42 ? Math.sqrt(Math.max(0, 1 - (a[0] / 0.52) ** 2)) : 0, hb = Math.sqrt(Math.max(0, 1 - (b[0] / 0.56) ** 2)) * 0.45;
    return ha > hb ? [0.15 + ha * 0.6, 0.25 + a[2] * 0.75] : [0.15 + hb * 0.6, 0.2 + b[2] * 0.6];
  });
  const soil = detail(S, 4, (u, v) => { // 草の根株と湿った土。A=草の被り
    const f = fbm(u * 9, v * 9, 31, 6, 9), t = 1 - Math.abs(fbm(u * 40, v * 40, 32, 3, 40) * 2 - 1);
    return [f * 0.7 + t * 0.25, smooth(0.36, 0.62, f * 0.7 + vnoise(u * 60, v * 60, 33, 60) * 0.3)];
  });
  // さざ波: 整数波数の正弦波を重ねた周期スペクトル
  const r = rng(77), waves = Array.from({ length: 34 }, () => { const k = 3 + Math.floor(r() ** 1.6 * 26), a = r() * 6.2832; return [Math.round(k * Math.cos(a)), Math.round(k * Math.sin(a)), r() * 6.2832, 1 / (k + 2)]; });
  const ripple = detail(S, 9, (u, v) => { let h = 0; for (const [kx, ky, p, a] of waves) h += a * Math.sin(6.283185 * (kx * u + ky * v) + p); return [0.5 + h * 0.28, hash2(u * S, v * S, 5)]; });
  return { noise: texture(N, nd), rock, gravel, soil, ripple };
}
