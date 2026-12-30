import { AudioClock } from './audio.js';
import { createStage } from './stage.js';
import { createUI } from './ui.js';

// ?offline=1&w=1920&h=1080&ss=2&terrain=1024&grass=1.4  … 連番書き出し用（UI・実時間ループなし）
// ?pbr=0                                                  … CC0 PBR を使わず手続きテクスチャで描く（比較用）
// ?walls=0                                                … 岩壁の細分なし（比較用）
// ?t=72                                                   … 開始時刻
// ?audio=synth                                            … 合成音を優先して読む（開発用）
const AUDIO_WAIT = 15000; // ms。描画の準備後、音声の読み込みを待つ上限。遅れて届いた音はその時点の映像へ合流する
const q = new URLSearchParams(location.search), num = (k, d) => (q.has(k) && Number.isFinite(+q.get(k)) ? +q.get(k) : d);
const offline = q.get('offline') === '1', canvas = document.querySelector('#view'), status = document.querySelector('#status');

async function start() {
  // 音声は描画の準備と並行して読む。書き出しでは使わない
  const audio = offline ? null : new AudioClock({ prefer: q.get('audio') === 'synth' ? 'synth' : 'real' }), audioReady = audio?.load();
  const stage = await createStage(canvas, './scene/', {
    terrainSegments: num('terrain', offline ? 1024 : 512), grassDensity: num('grass', offline ? 1.4 : 1), supersample: num('ss', 1), pbr: num('pbr', 1) !== 0, wallDetail: num('walls', 1) !== 0,
    onProgress: (s) => { status.textContent = s; },
  });
  const { spec } = stage;
  if (audio) {
    audio.duration = spec.duration_sec;
    status.textContent = '音を整えています';
    await Promise.race([audioReady, new Promise((ok) => setTimeout(ok, AUDIO_WAIT))]);
  }

  const fit = () => {
    if (offline) return stage.setSize(num('w', 1920), num('h', 1080));
    const aspect = stage.cam.spec.aspect, w = Math.min(innerWidth, innerHeight * aspect), dpr = Math.min(devicePixelRatio, num('dpr', 1.5));
    canvas.style.width = `${w}px`; canvas.style.height = `${w / aspect}px`;
    stage.setSize(Math.round(w * dpr), Math.round(w / aspect * dpr));
  };
  fit();

  let ui = null;
  const setTime = (sec) => { if (ui) ui.seek(sec); else stage.render(sec); return stage.getState(); };
  window.__DAWN_CAPE__ = {
    /** 秒を指定して1枚描く */
    setTime,
    /** 連番書き出し用: t = frameIndex / fps */
    renderFrame(frameIndex, fps = 30) { ui?.seek(frameIndex / fps); stage.render(frameIndex / fps, fps); return stage.getState(); },
    getState: stage.getState,
    /** 調整・デバッグ用の内部参照 */
    stage,
    audio,
    /** 直前に描いた時刻を描き直して PNG (data URL) を返す */
    capture() { const s = stage.getState(); stage.render(s.time); return canvas.toDataURL('image/png'); },
    /** renderFrame と capture を一度の描画で行う */
    captureFrame(frameIndex, fps = 30) { stage.render(frameIndex / fps, fps); return canvas.toDataURL('image/png'); },
  };

  stage.render(num('t', 0));
  if (offline) document.body.classList.add('offline');
  else { ui = createUI(stage, audio, num('t', 0)); addEventListener('resize', () => { fit(); stage.render(stage.getState().time); }); }
  document.title = `${spec.title} — Three.js`;
  document.body.classList.add('ready');
  document.documentElement.dataset.ready = '1';
}

start().catch((e) => { console.error(e); document.body.classList.add('error'); status.textContent = `読み込みに失敗しました: ${e.message}`; document.documentElement.dataset.ready = 'error'; });
