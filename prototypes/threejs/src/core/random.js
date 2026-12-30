// 決定論的な乱数と、周期タイルするノイズ
export function rng(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = Math.imul(s ^ (s >>> 15), s | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export function hash2(x, y, seed) {
  let h = Math.imul(x, 374761393) ^ Math.imul(y, 668265263) ^ Math.imul(seed, 1274126177);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967295;
}
const mod = (a, n) => ((a % n) + n) % n;
/** 値ノイズ [0,1]。p で周期化（0 なら非周期） */
export function vnoise(x, y, seed, p = 0) {
  const X = Math.floor(x), Y = Math.floor(y), fx = x - X, fy = y - Y;
  const u = fx * fx * fx * (fx * (fx * 6 - 15) + 10), v = fy * fy * fy * (fy * (fy * 6 - 15) + 10);
  const x0 = p ? mod(X, p) : X, x1 = p ? mod(X + 1, p) : X + 1, y0 = p ? mod(Y, p) : Y, y1 = p ? mod(Y + 1, p) : Y + 1;
  const a = hash2(x0, y0, seed), b = hash2(x1, y0, seed), c = hash2(x0, y1, seed), d = hash2(x1, y1, seed);
  return a + (b - a) * u + (c - a + (a - b - c + d) * u) * v;
}
export function fbm(x, y, seed, octaves = 5, p = 0) {
  let a = 0.5, s = 0, n = 0;
  for (let i = 0; i < octaves; i++) { s += a * vnoise(x, y, seed + i * 13, p); n += a; a *= 0.5; x *= 2; y *= 2; p *= 2; }
  return s / n;
}
/** 周期ボロノイ。[最近距離, 2番目, セル乱数] */
export function voronoi(x, y, seed, p) {
  const X = Math.floor(x), Y = Math.floor(y);
  let d1 = 9, d2 = 9, id = 0;
  for (let j = -1; j <= 1; j++) for (let i = -1; i <= 1; i++) {
    const cx = mod(X + i, p), cy = mod(Y + j, p), dx = X + i + hash2(cx, cy, seed) - x, dy = Y + j + hash2(cx, cy, seed + 1) - y, d = dx * dx + dy * dy;
    if (d < d1) { d2 = d1; d1 = d; id = hash2(cx, cy, seed + 2); } else if (d < d2) d2 = d;
  }
  return [Math.sqrt(d1), Math.sqrt(d2), id];
}
