// 音声の検証。実際に鳴らした標本の位置と映像時刻 t を突き合わせる
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { CameraPath } from '../src/core/cameraPath.js';
import { decodeWav } from '../src/wav.js';
import { ROOT, launch } from './browser.mjs';

const results = [], check = (ok, msg) => { results.push(!!ok); console.log(`${ok ? 'OK' : 'NG'} ${msg}`); };
const REAL = 'dawn_cape_real_48k24b.wav', SYNTH = 'dawn_cape_synth_48k24b.wav', SEC = 105, RATE = 48000, LIMIT = 2; // ms
const PAGE = '/index.html?terrain=256&grass=0.1&dpr=1&t=5', SIZE = { width: 960, height: 540 };
const b = await launch();

// n 番目の標本が値 n を持つ 48kHz / 24bit モノラル。鳴った値から再生位置が1標本単位で分かる
const ruler = Buffer.alloc(44 + SEC * RATE * 3);
ruler.write('RIFF', 0); ruler.writeUInt32LE(ruler.length - 8, 4); ruler.write('WAVEfmt ', 8); ruler.writeUInt32LE(16, 16); ruler.writeUInt16LE(1, 20); ruler.writeUInt16LE(1, 22);
ruler.writeUInt32LE(RATE, 24); ruler.writeUInt32LE(RATE * 3, 28); ruler.writeUInt16LE(3, 32); ruler.writeUInt16LE(24, 34); ruler.write('data', 36); ruler.writeUInt32LE(ruler.length - 44, 40);
for (let n = 0; n < SEC * RATE; n++) ruler.writeIntLE(n, 44 + n * 3, 3);

/** files: 配信する音声 { 名前: 中身 }。省略時は outputs/audio_preview/ の実物 */
const serve = (files) => async (page) => {
  await page.route('**/audio/index.json', (r) => r.fulfill({ json: Object.keys(files).map((file) => ({ file, v: 1 })) }));
  await page.route('**/audio/*.wav*', (r) => r.fulfill({ contentType: 'audio/wav', body: files[Object.keys(files).find((f) => r.request().url().includes(f))] }));
};
async function open(files, { path = PAGE, init } = {}) {
  const requests = [];
  const x = await b.open(path, SIZE, null, async (page) => {
    page.on('request', (r) => { if (r.url().includes('/audio/')) requests.push(r.url()); });
    if (files) await serve(files)(page);
    if (init) await page.addInitScript(init);
  });
  const click = async (sel) => { await x.page.mouse.move(400, 200 + Math.random() * 50); await x.page.click(sel); }; // 再生中に隠れたパネルを起こしてから押す
  const ui = () => x.page.evaluate(() => {
    const A = window.__DAWN_CAPE__, a = A.audio, s = document.querySelector('#sound');
    return { t: A.getState().time, playing: a.playing, muted: a.muted, gain: a.gain.gain.value, id: a.current?.id ?? null, decoder: a.decoder, seconds: a.buffer?.duration ?? 0, channels: a.buffer?.numberOfChannels, rate: a.buffer?.sampleRate,
      label: s.innerText.trim(), pressed: s.ariaPressed, disabled: s.disabled, visible: s.checkVisibility(), notice: document.querySelector('#notice').textContent, panel: document.querySelector('#panel').innerText };
  });
  return { ...x, requests, click, ui };
}

/** 着地イベントに対して、画面の揺れの最下点と WAV の足音の立ち上がりが揃っているか */
function walking() {
  const cam = new CameraPath(JSON.parse(readFileSync(join(ROOT, 'scenes/01_dawn_cape/camera_path.json'), 'utf8'))), steps = cam.steps;
  let bob = 0;
  for (const { t } of steps.slice(1, -2)) {
    let low = Infinity, at = 0;
    for (let d = -0.2; d <= 0.2; d += 0.002) { const { dy } = cam.headBob(t + d); if (dy < low) { low = dy; at = d; } }
    bob = Math.max(bob, Math.abs(at));
  }
  check(bob < 1 / 60, `着地と画面の揺れの最下点: 差 最大 ${(bob * 1000).toFixed(0)} ms`);
  const bytes = readFileSync(join(ROOT, 'outputs/audio_preview', REAL)), { channels: [L, R] } = decodeWav(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length)), hop = 240; // 5ms
  const level = (n) => { let e = 1e-12; for (let i = Math.max(1, n * hop); i < Math.min(L.length, (n + 1) * hop); i++) e += (L[i] + R[i] - L[i - 1] - R[i - 1]) ** 2; return 10 * Math.log10(e); }; // 差分で波音の低域を除く
  for (const { surface_id: id, surface } of cam.spec.surface_segments) { // 環境音に埋もれる歩もあるので、地表ごとに全歩を重ねて平均する
    const own = steps.filter((e) => e.surface_id === id), mean = (k) => own.reduce((a, e) => a + level(Math.round(e.t * 200) + k), 0) / own.length;
    const before = Array.from({ length: 40 }, (_, i) => mean(i - 60)), base = before.reduce((a, x) => a + x) / 40, noise = Math.max(...before.map((x) => Math.abs(x - base)));
    let at = -10; while (at < 40 && mean(at) - base < Math.max(1, noise * 1.5)) at++;
    check(Math.abs(at * 5) <= 40, `着地と足音の立ち上がり（${surface}・${own.length} 歩の平均）: ${at * 5} ms`);
  }
}

async function defaults() {
  const { page, errors, ui, click } = await open();
  const s = await ui();
  check(s.id === 'real' && s.decoder === 'native' && s.seconds === SEC && s.channels === 2 && s.rate === RATE, `準備完了の時点で ${REAL} を展開済み（${s.decoder} / ${s.channels}ch / ${s.rate}Hz / ${s.seconds}s）`);
  check(s.visible && s.label === '音あり' && s.pressed === 'true' && !s.muted && s.gain === 1 && !s.notice, '最初から「音あり」');
  check(!(await page.locator('#sources').count()) && !/REAL|SYNTH/i.test(s.panel), 'REAL / SYNTH の切替は出ない');
  await page.keyboard.press('KeyM'); await page.waitForTimeout(100); const off = await ui();
  await click('#sound'); await page.waitForTimeout(100); const on = await ui();
  check(off.label === '音無し' && off.pressed === 'false' && off.muted && on.label === '音あり' && on.pressed === 'true' && !on.muted, 'M キーとボタンで 音あり / 音無し を切替');

  const pcm = await page.evaluate(async (file) => { // 純 JS の展開がブラウザの展開と一致するか
    const { decodeWav } = await import('/src/wav.js'), bytes = await (await fetch(`./audio/${file}`)).arrayBuffer(), t0 = performance.now(), w = decodeWav(bytes), ms = performance.now() - t0, B = window.__DAWN_CAPE__.audio.buffer;
    let max = 0;
    w.channels.forEach((c, i) => { const n = B.getChannelData(i); for (let k = 0; k < c.length; k++) max = Math.max(max, Math.abs(c[k] - n[k])); });
    return { ms, max, same: w.length === B.length && w.channels.length === B.numberOfChannels };
  }, REAL);
  check(pcm.same && pcm.max < 2 ** -22, `純 JS の 24bit 展開がブラウザの結果と一致（最大差 ${pcm.max.toExponential(1)} / ${pcm.ms.toFixed(0)} ms）`);
  check(!errors.length, `実音源のコンソール警告なし ${errors.slice(0, 2)}`);
  await page.close();
}

async function fallbacks() {
  const broken = Buffer.from('broken'), moved = async (x) => { await x.page.evaluate(() => document.activeElement.blur()); await x.page.keyboard.press('Space'); await x.page.waitForTimeout(2500); return x.ui(); };
  let x = await open({ [REAL]: broken, [SYNTH]: ruler }), s = await x.ui();
  check(s.id === 'synth' && s.label === '音あり' && s.notice, `REAL が壊れていれば予備の音源（「${s.notice}」）`); await x.page.close();
  x = await open({ [REAL]: ruler, [SYNTH]: ruler }, { path: `${PAGE}&audio=synth` }); s = await x.ui();
  check(s.id === 'synth' && !s.notice, '?audio=synth で合成音を優先'); await x.page.close();
  x = await open({ [REAL]: ruler }, { init: () => { BaseAudioContext.prototype.decodeAudioData = () => Promise.reject(new DOMException('x', 'EncodingError')); } }); s = await x.ui();
  check(s.id === 'real' && s.decoder === 'pcm' && s.seconds === SEC, 'decodeAudioData が使えなくても純 JS で展開'); await x.page.close();
  x = await open({}); s = await moved(x);
  check(s.disabled && s.notice && s.t > 6 && !x.errors.length, `音声が無くても映像は再生（→ ${s.t.toFixed(2)}s「${s.notice}」）${x.errors.slice(0, 2)}`); await x.page.close();
  x = await open({ [REAL]: ruler }, { init: () => { AudioContext.prototype.resume = () => new Promise(() => {}); Object.defineProperty(AudioContext.prototype, 'currentTime', { get: () => 0 }); } }); s = await moved(x);
  check(s.t > 5.3, `音声の時計が動かなくても映像は進む（→ ${s.t.toFixed(2)}s）`); await x.page.close();
  x = await open(null, { path: '/index.html?offline=1&w=320&h=180&terrain=256&grass=0.1' });
  check(!x.requests.length && await x.page.evaluate(() => window.__DAWN_CAPE__.audio === null), '?offline=1 では音声を読まない'); await x.page.close();
}

async function sync() {
  const { page, errors, ui, click } = await open({ [REAL]: ruler });
  await page.evaluate(async (rate) => {
    const A = window.__DAWN_CAPE__, { ctx } = A.audio;
    const code = 'registerProcessor("tap", class extends AudioWorkletProcessor { process([i]) { if (i[0]) this.port.postMessage([currentTime, i[0][0], i[0][127]]); return true; } })';
    await ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([code], { type: 'text/javascript' })));
    const tap = new AudioWorkletNode(ctx, 'tap'), log = window.__LOG__ = { heard: [], frames: [], stops: new Map(), on: false };
    tap.connect(ctx.destination);
    tap.port.onmessage = ({ data: [c, first, last] }) => { if (log.on) log.heard.push([c, first * 8388608 / rate, last * 8388608 / rate]); };
    const connect = AudioNode.prototype.connect; // 音量を掛ける前の、鳴っている標本そのものを聞く
    AudioNode.prototype.connect = function (...a) { if (this instanceof AudioBufferSourceNode) connect.call(this, tap); return connect.apply(this, a); };
    const stop = AudioBufferSourceNode.prototype.stop;
    AudioBufferSourceNode.prototype.stop = function (...a) { log.stops.set(A.audio.startCtxTime, ctx.currentTime); return stop.apply(this, a); };
    const loop = () => { const a = A.audio; if (log.on && a.playing && a.source) log.frames.push([a.seenCtxTime, A.getState().time, a.startCtxTime]); requestAnimationFrame(loop); };
    requestAnimationFrame(loop);
  }, RATE);
  /** act の直後から ms 間、描いた各フレームの t と、その瞬間に鳴っている標本の位置との差を測る */
  const measure = async (name, act, ms = 1000, extra = () => true) => {
    await page.evaluate(() => { Object.assign(window.__LOG__, { heard: [], frames: [], on: true }); });
    await act(); await page.waitForTimeout(ms);
    const r = await page.evaluate(async () => {
      const L = window.__LOG__, frames = L.frames.splice(0); await new Promise((ok) => setTimeout(ok, 200)); L.on = false;
      const Q = 128 / 48000, diffs = []; let gaps = 0, cut = 0;
      for (const [c, t, start] of frames) {
        if (c < start + Q) continue; // 発音前は t を据え置いている
        if (L.stops.get(start) <= c) { cut++; continue; } // 描いた直後、その標本が鳴る前に音源を止めた（ジャンプ・停止の瞬間の1コマ）
        const h = L.heard.find(([q]) => c >= q - 1e-6 && c < q + Q - 1e-6);
        diffs.push(h ? Math.abs(h[1] + (c - h[0]) - t) * 1000 : Infinity);
      }
      for (let i = 1; i < L.heard.length; i++) if (Math.abs(L.heard[i][1] - L.heard[i - 1][2] - 1 / 48000) > 1e-6) gaps++;
      return { n: diffs.length, max: Math.max(...diffs), gaps, cut };
    });
    const s = await ui();
    check(r.n > 10 && r.max < LIMIT && r.cut <= (name === '連続シーク' ? 21 : 1) && extra(s, r), `${name}: ズレ最大 ${r.max.toFixed(4)} ms（${r.n} フレーム${r.cut ? `・停止と同時の ${r.cut} コマを除く` : ''}、t=${s.t.toFixed(2)}）`);
  };
  await measure('再生開始', () => click('#play'), 1500, (s) => s.playing && s.gain === 1);
  await measure('Act 3 へジャンプ', () => click('#acts button:nth-child(3)'), 1000, (s) => s.t > 55 && s.t < 58);
  await measure('シーク', () => page.evaluate(() => { const e = document.querySelector('#seek'); e.value = 80; e.dispatchEvent(new Event('input')); }), 1000, (s) => s.t > 80 && s.t < 83);
  await measure('連続シーク', () => page.evaluate(async () => { const e = document.querySelector('#seek'); for (let v = 20; v <= 40; v++) { e.value = v; e.dispatchEvent(new Event('input')); await new Promise(requestAnimationFrame); } }), 1000, (s) => s.t > 40 && s.t < 43);
  await measure('音無しへ', () => page.keyboard.press('KeyM'), 1000, (s, r) => s.muted && s.gain === 0 && s.label === '音無し' && !r.gaps);
  await measure('音ありへ', () => click('#sound'), 1000, (s, r) => !s.muted && s.gain === 1 && !r.gaps);
  await measure('音あり / 音無しを連打（途切れなし）', async () => { for (let i = 0; i < 10; i++) await page.keyboard.press('KeyM'); }, 800, (s, r) => !r.gaps);
  await measure('描画が 400ms 固まった後', () => page.evaluate(() => { const end = performance.now() + 400; while (performance.now() < end); }));
  await click('#play'); await page.waitForTimeout(100);
  const p = await ui(); await page.waitForTimeout(400); const q = await ui();
  check(!p.playing && p.t === q.t, `一時停止で t を保持（${p.t.toFixed(3)}s）`);
  await measure('一時停止から再開', () => click('#play'), 800, (s) => s.t > p.t && s.t < p.t + 2);
  await page.evaluate(() => window.__DAWN_CAPE__.setTime(40));
  let s = await ui(); check(s.t === 40 && !s.playing, 'setTime(40) で停止して 40 秒');
  await page.evaluate(() => window.__DAWN_CAPE__.setTime(104.2)); await click('#play'); await page.waitForTimeout(1800);
  s = await ui(); check(s.t === SEC && !s.playing, '終端 105 秒で停止');
  await measure('終端から再生すると先頭へ', () => click('#play'), 800, (x) => x.t > 0 && x.t < 2);
  const lat = await page.evaluate(() => { const { ctx } = window.__DAWN_CAPE__.audio; return [ctx.baseLatency, ctx.outputLatency].map((v) => (v * 1000).toFixed(1)); });
  console.log(`   参考: baseLatency ${lat[0]} ms / outputLatency ${lat[1]} ms（出力機器側の遅れ。上のズレには含まない）`);
  check(!errors.length, `コンソール警告なし ${errors.slice(0, 2)}`);
}

try {
  if (existsSync(join(ROOT, 'outputs/audio_preview', REAL))) { walking(); await defaults(); } else check(false, `${REAL} がありません`);
  await fallbacks(); await sync();
} finally { await b.close(); }
const ok = results.every(Boolean);
console.log(ok ? '検証成功' : '検証失敗');
process.exit(ok ? 0 : 1);
