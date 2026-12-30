// 固定フレームステップの PNG 書き出し
//   node scripts/render_frames.mjs --stills [--times 10,40,72,92] [--out dir]
//   node scripts/render_frames.mjs [--start-frame 0] [--end-frame 3149] [--out-dir dir] [--fps 30] [--ss 1.5] [--force]
//     両端を含む。--from / --to / --out は同じ意味の短縮名。正常な既存ファイルは飛ばすので再開できる（--force で描き直す）
import { closeSync, existsSync, fstatSync, mkdirSync, openSync, readSync, renameSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { ROOT, launch } from './browser.mjs';

const fail = (msg) => { console.error(msg); process.exit(2); };
const ALIAS = { 'start-frame': 'from', 'end-frame': 'to', 'out-dir': 'out' }, text = { type: 'string' };
let args;
try {
  args = parseArgs({ options: { stills: { type: 'boolean' }, force: { type: 'boolean' }, ...Object.fromEntries(['times', 'fps', 'ss', 'width', 'height', 'query', 'from', 'to', 'out', ...Object.keys(ALIAS)].map((k) => [k, text])) } }).values;
} catch (e) { fail(e.message); }
for (const [long, short] of Object.entries(ALIAS)) if (args[long] !== undefined) { if (args[short] !== undefined) fail(`--${long} と --${short} は同時に指定できません`); args[short] = args[long]; }
const opt = (k, d) => args[k] ?? d;
const int = (k, d, min) => { const v = Number(opt(k, d)); if (!Number.isInteger(v) || v < min) fail(`--${k} は ${min} 以上の整数で指定してください: ${args[k]}`); return v; };
const { stills = false, force = false } = args, fps = int('fps', 30, 1), w = int('width', 1920, 1), h = int('height', 1080, 1), from = int('from', 0, 0), to = args.to === undefined ? null : int('to', 0, 0);
if (to !== null && to < from) fail(`終了フレーム ${to} が開始フレーム ${from} より前です`);
const out = resolve(opt('out', join(ROOT, stills ? 'outputs/threejs_stills' : 'outputs/threejs_frames')));
const extra = opt('query', '');

/** 寸法が合い、末尾 (IEND) まで書かれた PNG か */
function intact(file) {
  if (!existsSync(file)) return false;
  const fd = openSync(file), head = Buffer.alloc(24), tail = Buffer.alloc(8);
  try {
    const { size } = fstatSync(fd);
    if (size < 45) return false;
    readSync(fd, head, 0, 24, 0); readSync(fd, tail, 0, 8, size - 8);
    return head.toString('latin1', 1, 4) === 'PNG' && head.readUInt32BE(16) === w && head.readUInt32BE(20) === h && tail.toString('latin1', 0, 4) === 'IEND';
  } finally { closeSync(fd); }
}
mkdirSync(out, { recursive: true });

const b = await launch(), t0 = performance.now();
const { page, errors } = await b.open(`/index.html?offline=1&w=${w}&h=${h}&ss=${opt('ss', stills ? 2 : 1.5)}${extra && `&${extra}`}`, { width: w, height: h });
if (await page.evaluate(() => document.documentElement.dataset.ready) === 'error') { console.error(errors.join('\n')); await b.close(); process.exit(1); }
const info = await page.evaluate(() => { const g = document.querySelector('canvas').getContext('webgl2'), e = g.getExtension('WEBGL_debug_renderer_info'); return { gpu: g.getParameter(e ? e.UNMASKED_RENDERER_WEBGL : g.RENDERER), ...window.__DAWN_CAPE__.getState() }; });
console.log(`GPU: ${info.gpu}\n準備 ${((performance.now() - t0) / 1000).toFixed(1)}s  草 ${info.stats.grassTufts} 株 / ${info.stats.grassBlades} 葉  踏板 ${info.stats.planks} 枚`);

const save = async (file, frame) => {
  const url = await page.evaluate(([f, r]) => window.__DAWN_CAPE__.captureFrame(f, r), [frame, fps]);
  writeFileSync(`${file}.part`, Buffer.from(url.slice(url.indexOf(',') + 1), 'base64')); renameSync(`${file}.part`, file); // 中断しても壊れたPNGを残さない
};
const t1 = performance.now();
let n = 0;
if (stills) for (const t of opt('times', '10,40,72,92').split(',').map(Number)) {
  const file = join(out, `dawn_cape_${t.toFixed(1).padStart(5, '0')}s.png`);
  await save(file, Math.round(t * fps)); n++; console.log(file);
}
else {
  const last = Math.round(info.duration * fps) - 1, end = to ?? last, name = (f) => join(out, `frame_${String(f).padStart(5, '0')}.png`);
  if (end > last) { console.error(`終了フレームは ${last} までです: ${end}`); await b.close(); process.exit(2); }
  let skipped = 0;
  for (let f = from; f <= end; f++) {
    if (!force && intact(name(f))) { skipped++; continue; }
    await save(name(f), f);
    if (++n % 60 === 0) console.log(`${f}  ${(n / (performance.now() - t1) * 1000).toFixed(1)} fps`);
  }
  const bad = []; for (let f = from; f <= end; f++) if (!intact(name(f))) bad.push(f);
  console.log(`連番 ${from}–${end}（${end - from + 1} 枚）: ${bad.length ? `欠け・破損 ${bad.length} 枚 ${bad.slice(0, 10)}` : '欠けなし'}  既存 ${skipped} 枚を利用`);
  if (bad.length) process.exitCode = 1;
}
console.log(`${n} 枚 / ${((performance.now() - t1) / 1000).toFixed(1)}s`);
if (errors.length) { console.error(`コンソール警告・エラー ${errors.length} 件:\n${[...new Set(errors)].join('\n').slice(0, 6000)}`); process.exitCode = 1; }
await b.close();
