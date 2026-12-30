// textures_manifest.json 駆動の PBR テクスチャローダー。シーン固有の名前を持たず、マニフェストにある材質なら何でも読める。
import { DataTexture, LinearFilter, LinearMipmapLinearFilter, NoColorSpace, RepeatWrapping, RGBAFormat, SRGBColorSpace, Texture, Vector3 } from 'three';

const DIR = 'textures/';
const configure = (t, colorSpace) => {
  t.wrapS = t.wrapT = RepeatWrapping;
  t.magFilter = LinearFilter; t.minFilter = LinearMipmapLinearFilter; t.generateMipmaps = true; t.anisotropy = 8;
  t.colorSpace = colorSpace; t.flipY = false; t.needsUpdate = true; // 画像の上端 = v0（glTF と同じ）
  return t;
};
const toLinear = Float32Array.from({ length: 256 }, (_, i) => { const c = i / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });

function pixels(image, size = image.width) {
  const c = new OffscreenCanvas(size, size).getContext('2d', { willReadFrequently: true });
  c.drawImage(image, 0, 0, size, size);
  return c.getImageData(0, 0, size, size).data;
}
/** 線形空間の平均色。画面の色調を保ったまま模様だけを借りる（albedo / 平均）ために使う */
function meanColor(data) {
  const s = [0, 0, 0], n = data.length / 4;
  for (let i = 0; i < data.length; i += 4) for (let k = 0; k < 3; k++) s[k] += toLinear[data[i + k]];
  return new Vector3(...s.map((x) => Math.max(x / n, 1e-3)));
}

export class PbrLibrary {
  constructor(base, materials) { this.base = base; this.materials = materials; this.cache = new Map(); }
  has(id) { return Object.hasOwn(this.materials, id); }

  async image(id, map) {
    const { path } = this.materials[id].maps[map], r = await fetch(this.base + path);
    if (!r.ok) throw new Error(`${path} (${r.status})`);
    return createImageBitmap(await r.blob(), { premultiplyAlpha: 'none', colorSpaceConversion: 'none' });
  }
  /** マップごとに1枚のテクスチャ（albedo だけ sRGB）。{ albedo, normal_gl, ..., mean, tiling } */
  load(id, maps = Object.keys(this.materials[id].maps)) {
    const key = `${id}:${maps}`;
    if (!this.cache.has(key)) this.cache.set(key, (async () => {
      const images = await Promise.all(maps.map((m) => this.image(id, m))), out = { tiling: this.materials[id].tiling_m };
      maps.forEach((m, i) => {
        if (m === 'albedo') out.mean = meanColor(pixels(images[i], 256));
        out[m] = configure(new Texture(images[i]), m === 'albedo' ? SRGBColorSpace : NoColorSpace);
        out[m].onUpdate = () => images[i].close(); // GPU へ渡したら展開済みの画素を手放す
      });
      return out;
    })());
    return this.cache.get(key);
  }
  /**
   * 5マップを2枚へ詰める（地形は3材質を同時に引くため、テクスチャ単位の上限16とサンプル数を抑える）。
   *   color  = albedo.rgb (sRGB) + 高さ（平均0.5・標準偏差1/6 に正規化）
   *   detail = 法線 xy + 粗さ + AO。行を上下反転して格納するので +v = 画像の上 = 法線の +Y
   */
  async pack(id) {
    const [A, N, R, O, H] = (await Promise.all(['albedo', 'normal_gl', 'roughness', 'ao', 'displacement'].map((m) => this.image(id, m)))).map((im) => { const d = pixels(im); im.close(); return d; });
    const total = A.length / 4, n = Math.sqrt(total), color = new Uint8Array(A.length), detail = new Uint8Array(A.length);
    if ([N, R, O, H].some((d) => d.length !== A.length)) throw new Error(`${id}: マップの解像度が揃っていません`);
    let sum = 0, sq = 0, rough = 0;
    for (let i = 0; i < A.length; i += 4) { sum += H[i]; sq += H[i] * H[i]; rough += R[i]; }
    const mid = sum / total, gain = 255 / 6 / Math.max(1, Math.sqrt(sq / total - mid * mid));
    for (let y = 0; y < n; y++) for (let x = 0, i = y * n * 4, o = (n - 1 - y) * n * 4; x < n; x++, i += 4, o += 4) {
      color[o] = A[i]; color[o + 1] = A[i + 1]; color[o + 2] = A[i + 2]; color[o + 3] = Math.min(255, Math.max(0, 127.5 + (H[i] - mid) * gain));
      detail[o] = N[i]; detail[o + 1] = N[i + 1]; detail[o + 2] = R[i]; detail[o + 3] = O[i];
    }
    const tex = (d, space) => configure(new DataTexture(d, n, n, RGBAFormat), space);
    return { color: tex(color, SRGBColorSpace), detail: tex(detail, NoColorSpace), mean: meanColor(A), rough: rough / total / 255, tiling: this.materials[id].tiling_m };
  }
}

/** マニフェストが無い・壊れているときは null（呼び出し側は手続きテクスチャのまま動く） */
export async function loadPbrLibrary(base) {
  try {
    const r = await fetch(`${base}${DIR}textures_manifest.json`);
    if (!r.ok) return null;
    const { materials } = await r.json();
    return materials ? new PbrLibrary(base + DIR, materials) : null;
  } catch { return null; }
}

/** 読めなければ理由を残して null を返す */
export const orNull = (promise) => promise.catch((e) => { console.info(`PBR テクスチャを使わず続行します: ${e.message}`); return null; });
