// .glb 6種の検証: glTF 2.0 バイナリの構造・全アクセサの値・法線・実寸・ピボット・埋め込み PNG
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const SCENE = resolve(dirname(fileURLToPath(import.meta.url)), '../../../scenes/01_dawn_cape');
const spec = JSON.parse(readFileSync(join(SCENE, 'scene_spec.json'), 'utf8'));
const byAsset = new Map();
for (const l of spec.landmarks) if (!byAsset.has(l.asset)) byAsset.set(l.asset, l); // 最初の配置が基準寸法
const PBR = { 'assets/lighthouse.glb': ['lighthouse_plaster', 'cairn_stone'], 'assets/boardwalk_plank.glb': ['weathered_wood'], 'assets/rotten_boat.glb': ['weathered_wood'], 'assets/cairn.glb': ['cairn_stone'] }; // 外部 PBR と結ぶ材質名
let failed = false;

for (const [asset, l] of byAsset) {
  const errors = [], check = (ok, msg) => { if (!ok) errors.push(msg); };
  const buf = readFileSync(join(SCENE, asset));
  check(buf.readUInt32LE(0) === 0x46546c67 && buf.readUInt32LE(4) === 2, 'GLB ヘッダー');
  check(buf.readUInt32LE(8) === buf.length && buf.length % 4 === 0, '全長');
  const jl = buf.readUInt32LE(12);
  check(buf.readUInt32LE(16) === 0x4e4f534a && buf.readUInt32LE(24 + jl) === 0x004e4942, 'チャンク種別');
  const g = JSON.parse(buf.subarray(20, 20 + jl)), bin = buf.subarray(28 + jl);
  check(g.asset.version === '2.0' && g.buffers[0].byteLength === bin.length, 'asset.version / buffer 長');
  for (const v of g.bufferViews) check(v.byteOffset % 4 === 0 && v.byteOffset + v.byteLength <= bin.length, 'bufferView 範囲');
  const read = (i) => { const a = g.accessors[i], v = g.bufferViews[a.bufferView], n = a.count * { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 }[a.type]; check(v.byteLength === n * 4, 'アクセサ長'); const T = a.componentType === 5126 ? Float32Array : Uint32Array; return new T(new Uint8Array(bin.subarray(v.byteOffset, v.byteOffset + n * 4)).buffer); };
  const lo = [1e9, 1e9, 1e9], hi = [-1e9, -1e9, -1e9];
  let tris = 0, agree = 0;
  for (const m of g.meshes) for (const p of m.primitives) {
    const P = read(p.attributes.POSITION), N = read(p.attributes.NORMAL), I = read(p.indices), acc = g.accessors[p.attributes.POSITION];
    for (const a of Object.values(p.attributes)) { const d = read(a); check(d.every(Number.isFinite), `${m.name}: 非有限値`); check(g.accessors[a].count === acc.count, '頂点数の不一致'); }
    check(I.every((i) => i < acc.count), `${m.name}: index 範囲外`);
    const mn = [1e9, 1e9, 1e9], mx = [-1e9, -1e9, -1e9];
    for (let i = 0; i < P.length; i++) { const k = i % 3; mn[k] = Math.min(mn[k], P[i]); mx[k] = Math.max(mx[k], P[i]); lo[k] = Math.min(lo[k], P[i]); hi[k] = Math.max(hi[k], P[i]); }
    check(mn.every((x, k) => x === acc.min[k]) && mx.every((x, k) => x === acc.max[k]), `${m.name}: min/max`);
    for (let i = 0; i < N.length; i += 3) check(Math.abs(Math.hypot(N[i], N[i + 1], N[i + 2]) - 1) < 1e-3, `${m.name}: 法線が単位長でない`);
    for (let t = 0; t < I.length; t += 3) { // 面の向きと頂点法線の一致
      const v = [0, 1, 2].map((k) => [0, 1, 2].map((c) => P[I[t + k] * 3 + c])), e = [0, 1, 2].map((c) => v[1][c] - v[0][c]), f = [0, 1, 2].map((c) => v[2][c] - v[0][c]);
      const n = [e[1] * f[2] - e[2] * f[1], e[2] * f[0] - e[0] * f[2], e[0] * f[1] - e[1] * f[0]];
      tris++; if (n[0] * N[I[t] * 3] + n[1] * N[I[t] * 3 + 1] + n[2] * N[I[t] * 3 + 2] > 0) agree++;
    }
    check(g.materials[p.material].pbrMetallicRoughness, 'PBR マテリアル');
  }
  for (const im of g.images ?? []) { const v = g.bufferViews[im.bufferView]; check(bin.readUInt32BE(v.byteOffset) === 0x89504e47, `${im.name}: PNG`); }
  for (const id of PBR[asset] ?? []) check(g.materials.some((m) => m.name === id), `材質 ${id} がない`);
  check(agree === tris, `法線と面の向き ${agree}/${tris}`);
  const size = hi.map((x, k) => x - lo[k]), d = l.dimensions_m, want = [d.width, d.height, d.depth];
  check(size.every((x, k) => Math.abs(x - want[k]) < 1e-3), `寸法 ${size.map((x) => x.toFixed(3))} ≠ ${want}`);
  const pivot = l.grounding === 'deck' ? hi[1] : lo[1];
  check(Math.abs(pivot) < 1e-4 && Math.abs(hi[0] + lo[0]) < 1e-3 && Math.abs(hi[2] + lo[2]) < 1e-3, `ピボット ${pivot}`);
  failed ||= errors.length > 0;
  console.log(`${errors.length ? 'NG' : 'OK'} ${asset}  ${size.map((x) => x.toFixed(2)).join(' x ')} m  y=0 は${l.grounding === 'deck' ? '上面' : '底面'}  ${tris} tris  [${g.materials.map((m) => m.name).join(', ')}]${errors.length ? `\n   ${[...new Set(errors)].slice(0, 6).join('\n   ')}` : ''}`);
}
console.log(failed ? '検証失敗' : `検証成功: ${byAsset.size} ファイル`);
process.exit(failed ? 1 : 0);
