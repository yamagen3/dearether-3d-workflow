// JS と Python 参照実装 (tools/pipeline_common.py) の一致検証: カメラ全チャンネル・霧視程・PNG デコード
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { CameraPath, Timeline } from '../src/core/cameraPath.js';
import { decodeGrayPNG } from '../src/core/png.js';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../../..'), SCENE = join(ROOT, 'scenes/01_dawn_cape');
const MAIN = [0, 25, 55, 75, 95, 105];
const times = [...MAIN, ...Array.from({ length: 1051 }, (_, i) => i / 10), ...Array.from({ length: 300 }, (_, i) => (i * 10.513) % 105)];
const py = `
import sys, json, struct, hashlib
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1] + "/tools")
from pipeline_common import *
s = sys.argv[1] + "/scenes/01_dawn_cape/"
cam, scene, ts = CameraPath(load_json(s + "camera_path.json")), load_json(s + "scene_spec.json"), json.loads(sys.stdin.read())
def fog(t):
    return curve(next(a["fog_visibility_m"] for a in scene["timeline"] if t <= a["t_end"]), t)
rows = [[*cam.eye(t), *cam.target(t), cam.sample("fov", t), cam.sample("ground_y", t), cam.sample("bob", t), cam.speed(t), cam.yaw_deg(t), cam.surface_id(t), fog(t)] for t in ts]
png = {}
for n in ("heightmap_16bit", "surface_map"):
    w, h, b, v = read_gray_png(s + "terrain/" + n + ".png")
    png[n] = [w, h, b, hashlib.sha256(struct.pack("<%d%s" % (len(v), "H" if b == 16 else "B"), *v)).hexdigest()]
print(json.dumps({"rows": rows, "png": png}))`;
const ref = JSON.parse(execFileSync('python3', ['-c', py, ROOT], { input: JSON.stringify(times), maxBuffer: 1 << 28 }));

const load = (f) => JSON.parse(readFileSync(join(SCENE, f), 'utf8'));
const cam = new CameraPath(load('camera_path.json')), tl = new Timeline(load('scene_spec.json'));
const names = ['x', 'y', 'z', 'tx', 'ty', 'tz', 'fov', 'ground_y', 'bob', 'speed', 'yaw', 'surface', 'fog'];
const mine = (t) => [...cam.eye(t), ...cam.target(t), cam.sample('fov', t), cam.sample('ground_y', t), cam.sample('bob', t), cam.speed(t), cam.yawDeg(t), cam.surfaceId(t), tl.fogVisibility(t)];

let failed = false, worst = 0;
times.forEach((t, i) => {
  const a = mine(t), d = Math.max(...a.map((v, k) => Math.abs(v - ref.rows[i][k])));
  worst = Math.max(worst, d);
  if (!(d < 1e-9)) { failed = true; console.error(`NG t=${t}`, a.map((v, k) => [names[k], v, ref.rows[i][k]]).filter(([, p, q]) => !(Math.abs(p - q) < 1e-9))); }
  if (i < MAIN.length) console.log(`t=${String(t).padStart(3)}s eye=[${cam.eye(t).map((v) => v.toFixed(3))}] yaw=${a[10].toFixed(2)} fov=${a[6].toFixed(2)} fog=${a[12]}m  最大差=${d.toExponential(1)}`);
});
console.log(`カメラ・霧: ${times.length} 時刻 x ${names.length} チャンネル、最大差 ${worst.toExponential(2)}`);

// ヘッドボブ: 式の性質（着地で最下点、横揺れは符号が足に一致、全域で連続）
const h = cam.spec.head_bob, breath = (t) => h.breathing_amplitude_m * Math.sin(2 * Math.PI * t / h.breathing_period_sec);
for (const s of cam.steps) {
  const b = cam.headBob(s.t), k = cam.sample('bob', s.t);
  if (Math.abs(b.dy - breath(s.t) + h.vertical_amplitude_m * k) > 1e-9 || Math.abs(b.dx - (s.foot === 'right' ? 1 : -1) * h.lateral_amplitude_m * k) > 1e-9) { failed = true; console.error('NG head bob', s); }
}
let jump = 0;
for (let t = 0; t < 105; t += 0.001) jump = Math.max(jump, Math.abs(cam.headBob(t + 0.001).dy - cam.headBob(t).dy));
if (jump > 0.001) { failed = true; console.error('NG head bob が不連続', jump); }
console.log(`ヘッドボブ: 着地 ${cam.steps.length} 回で式と一致、1ms あたり最大変化 ${(jump * 1000).toFixed(3)} mm`);

for (const [n, want] of Object.entries(ref.png)) {
  const p = decodeGrayPNG(readFileSync(join(SCENE, `terrain/${n}.png`)));
  const got = [p.width, p.height, p.bitDepth, createHash('sha256').update(new Uint8Array(p.data.buffer)).digest('hex')];
  const ok = JSON.stringify(got) === JSON.stringify(want);
  failed ||= !ok;
  console.log(`${ok ? 'OK' : 'NG'} ${n}.png ${p.width}x${p.height} ${p.bitDepth}bit 全画素一致=${ok}`);
}
console.log(failed ? '検証失敗' : '検証成功');
process.exit(failed ? 1 : 0);
