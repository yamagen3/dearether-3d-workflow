// 16bit ハイトマップと地表 ID を実寸の場として扱う。three.js 非依存。
import { decodeGrayPNG } from '../core/png.js';
import { fbm } from '../core/random.js';

const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };

export class Heightfield {
  constructor(spec, heightPng, surfacePng) {
    const h = decodeGrayPNG(heightPng), s = decodeGrayPNG(surfacePng), { min_m: lo, max_m: hi } = spec.elevation;
    if (h.bitDepth !== 16) throw new Error('heightmap は 16bit PNG である必要があります');
    if (h.width !== spec.resolution || s.width !== spec.resolution) throw new Error('terrain_spec.resolution と画像の解像度が一致しません');
    this.res = h.width; this.size = spec.world_size_m; this.cell = this.size / (this.res - 1);
    this.ids = s.data;
    this.h = Float32Array.from(h.data, (v) => lo + v / 65535 * (hi - lo));
  }
  /** 格子点の標高。範囲外は端を保持 */
  at(col, row) { const m = this.res - 1; return this.h[clamp(row, 0, m) * this.res + clamp(col, 0, m)]; }
  height(x, z) {
    const m = this.res - 1, u = clamp((x + this.size / 2) / this.cell, 0, m), v = clamp((z + this.size / 2) / this.cell, 0, m);
    const c = Math.min(m - 1, Math.floor(u)), r = Math.min(m - 1, Math.floor(v)), fu = u - c, fv = v - r;
    return (this.at(c, r) * (1 - fu) + this.at(c + 1, r) * fu) * (1 - fv) + (this.at(c, r + 1) * (1 - fu) + this.at(c + 1, r + 1) * fu) * fv;
  }
  /** 格子点を必ず通る Catmull-Rom 補間。岩壁の見た目専用（歩行面は height を使う） */
  heightSmooth(x, z) {
    const m = this.res - 1, u = clamp((x + this.size / 2) / this.cell, 0, m), v = clamp((z + this.size / 2) / this.cell, 0, m);
    const c = Math.min(m - 1, Math.floor(u)), r = Math.min(m - 1, Math.floor(v)), fu = u - c, fv = v - r;
    const cr = (a, b, d, e, t) => b + 0.5 * t * (d - a + t * (2 * a - 5 * b + 4 * d - e + t * (3 * (b - d) + e - a)));
    const row = (k) => cr(this.at(c - 1, k), this.at(c, k), this.at(c + 1, k), this.at(c + 2, k), fu);
    return cr(row(r - 1), row(r), row(r + 1), row(r + 2), fv);
  }
  /** 地形の外側: 端の標高から沖へ緩やかに沈む延長（地形の四角い切断面を霧の奥へ隠す） */
  heightExtended(x, z) {
    const e = this.size / 2, out = Math.hypot(Math.max(0, Math.abs(x) - e), Math.max(0, Math.abs(z) - e)), h = this.height(x, z);
    if (out <= 0) return h;
    const rough = (fbm(x * 0.03, z * 0.03, 9, 4) - 0.5) * 9 * smooth(0, 40, out) * smooth(-1, 3, h);
    return h + rough + (-6 - h) * smooth(50, 230, out + (fbm(x * 0.012, z * 0.012, 19, 3) - 0.5) * 110 * smooth(0, 60, out));
  }
  normal(x, z, d = this.cell) {
    const nx = this.height(x - d, z) - this.height(x + d, z), nz = this.height(x, z - d) - this.height(x, z + d), l = Math.hypot(nx, 2 * d, nz);
    return [nx / l, 2 * d / l, nz / l];
  }
  surfaceId(x, z) {
    const m = this.res - 1, c = clamp(Math.round((x + this.size / 2) / this.cell), 0, m), r = clamp(Math.round((z + this.size / 2) / this.cell), 0, m);
    return this.ids[r * this.res + c];
  }

  /** ID → 連続な材質重み RGBA = (岩, 草土, 砂利, 木道) 。3x3 で境界だけ和らげる */
  surfaceWeights() {
    const n = this.res, out = new Uint8Array(n * n * 4), slot = [2, 0, 1, 2, 3]; // 水面下は砂利扱い
    for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {
      const w = [0, 0, 0, 0];
      for (let j = -1; j <= 1; j++) for (let i = -1; i <= 1; i++) w[slot[this.ids[clamp(r + j, 0, n - 1) * n + clamp(c + i, 0, n - 1)]]] += (2 - Math.abs(i)) * (2 - Math.abs(j)) / 16;
      out.set(w.map((x) => Math.round(x * 255)), (r * n + c) * 4);
    }
    return out;
  }

  /** 地平線角から焼く陰り: R=空の見え方(AO), G=東の薄明の見え方, B=歩行路からの距離/8m */
  bake(n, routeDistance) {
    const out = new Uint8Array(n * n * 4), step = (this.res - 1) / (n - 1), radii = [2, 4, 8, 15, 28, 52, 96, 170], D = 16;
    const dirs = Array.from({ length: D }, (_, i) => [Math.cos(i / D * 2 * Math.PI), Math.sin(i / D * 2 * Math.PI)]);
    for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {
      const C = Math.round(c * step), R = Math.round(r * step), h0 = this.at(C, R) + 0.05;
      let sky = 0, east = 0, eastW = 0;
      for (let d = 0; d < D; d++) {
        let t = 0;
        for (const q of radii) t = Math.max(t, (this.at(Math.round(C + dirs[d][0] * q), Math.round(R + dirs[d][1] * q)) - h0) / (q * this.cell));
        sky += 1 / (1 + t * t); // cos^2(地平線角)
        const w = Math.max(0, dirs[d][0]) ** 2;
        east += w * (1 - smooth(0.02, 0.6, t)); eastW += w;
      }
      const x = -this.size / 2 + C * this.cell, z = -this.size / 2 + R * this.cell;
      out.set([255 * sky / D, 255 * east / eastW, 255 * Math.min(1, routeDistance(x, z) / 8), 255], (r * n + c) * 4);
    }
    return out;
  }
}

/** カメラ経路の折れ線への距離 */
export function routeDistanceField(cam, tEnd = 95.5) {
  const pts = Array.from({ length: 192 }, (_, i) => { const t = i / 191 * tEnd; return [cam.sample('x', t), cam.sample('z', t), t]; });
  const nearest = (x, z) => {
    let best = Infinity, time = 0;
    for (let i = 0; i < pts.length; i++) { const dx = pts[i][0] - x, dz = pts[i][1] - z, d = dx * dx + dz * dz; if (d < best) { best = d; time = pts[i][2]; } }
    return [Math.sqrt(best), time];
  };
  return { nearest, distance: (x, z) => (x < -48 || x > 32 || z < -46 || z > 66 ? 99 : nearest(x, z)[0]) };
}
