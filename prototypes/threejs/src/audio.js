// 効果音の再生と、映像時刻 t の唯一の時計。
// 再生中の t は AudioContext.currentTime から毎回じかに求める。積算も補正もしないので、コマ落ちしても音と映像は離れない。
import { decodeWav } from './wav.js';

/** 優先順。上から順に、読めるものを使う */
export const AUDIO_SOURCES = [
  { id: 'real', file: 'dawn_cape_real_48k24b.wav' },
  { id: 'synth', file: 'dawn_cape_synth_48k24b.wav' },
];

const RATE = 48000;     // 素材と同じ。リサンプルさせない
const RAMP = 0.02;      // 秒。音あり / 音無しの切替
const STALL_MS = 1500;  // 音声の時計がこれだけ進まなければ、実時間で映像だけ進める

export class AudioClock {
  /** @param prefer 最優先で読む音源の id（開発用） */
  constructor({ prefer = 'real', duration = Infinity } = {}) {
    Object.assign(this, { prefer, duration, onChange: () => {}, ctx: null, gain: null, buffer: null, source: null, current: null, decoder: null, failed: false, fallback: false });
    Object.assign(this, { muted: false, playing: false, startOffset: 0, startCtxTime: 0, startWall: 0, seenCtxTime: -1, seenAt: 0, stalled: false });
    try {
      this.ctx = new AudioContext({ sampleRate: RATE, latencyHint: 'interactive' });
      this.gain = new GainNode(this.ctx, { gain: 1 });
      this.gain.connect(this.ctx.destination);
    } catch { this.ctx = null; }
  }

  /** 音声を丸ごとメモリへ展開する。失敗しても例外は投げない（映像は動く） */
  async load() {
    const order = [...AUDIO_SOURCES].sort((a, b) => (b.id === this.prefer) - (a.id === this.prefer));
    if (this.ctx) {
      // 一覧があれば、無いファイルへの 404 と古いキャッシュを避けられる。一覧の無い配信でも順に試す
      const list = await fetch('./audio/index.json', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
      for (const s of order) {
        const entry = list?.find((x) => x.file === s.file);
        if (list && !entry) continue;
        try {
          const res = await fetch(`./audio/${s.file}${entry ? `?v=${entry.v}` : ''}`);
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          this.buffer = await this.decode(await res.arrayBuffer());
          this.current = s; break;
        } catch (e) { console.info(`音声を読めません: ${s.file} (${e.message})`); }
      }
    }
    this.failed = !this.buffer; this.fallback = !!this.current && this.current !== order[0];
    this.onChange(this);
  }

  async decode(bytes) {
    try {
      const buffer = await this.ctx.decodeAudioData(bytes.slice(0)); // 渡した領域は失われるので写しを渡す
      this.decoder = 'native';
      return buffer;
    } catch { // 24bit WAV を読めないブラウザ
      const { sampleRate, length, channels } = decodeWav(bytes), buffer = this.ctx.createBuffer(channels.length, length, sampleRate);
      channels.forEach((c, i) => buffer.copyToChannel(c, i));
      this.decoder = 'pcm';
      return buffer;
    }
  }

  /** t から再生する。再生中に呼べばその位置へ飛ぶ */
  play(t) {
    this.playing = true; this.startOffset = t; this.startWall = performance.now();
    if (!this.ctx) return;
    this.ctx.resume().catch(() => {}); // 拒否されても now() が実時間へ切り替える
    if (this.buffer && !this.stalled) this.startSource(t);
  }

  startSource(t) {
    this.stopSource();
    const { ctx } = this;
    // currentTime は出力バッファ単位で更新される。わずかに先を予約し、記録した時刻ちょうどに鳴らす
    this.startOffset = t; this.startCtxTime = ctx.currentTime + (ctx.state === 'running' ? 0.01 + 2 * ctx.baseLatency : 0);
    this.source = new AudioBufferSourceNode(ctx, { buffer: this.buffer });
    this.source.connect(this.gain);
    if (t < this.buffer.duration) this.source.start(this.startCtxTime, t);
    else this.source.start(this.startCtxTime, 0, 0);
    this.seenCtxTime = ctx.currentTime; this.seenAt = performance.now();
  }

  stopSource() { this.source?.stop(); this.source?.disconnect(); this.source = null; }

  /** 止めて、その瞬間の時刻を返す */
  pause() {
    const t = this.now();
    this.playing = false; this.startOffset = t; this.stopSource();
    return t;
  }

  /** いまの映像時刻（秒） */
  now() {
    if (!this.playing) return this.startOffset;
    const wall = performance.now(), ctxTime = this.ctx?.currentTime ?? -1, moved = ctxTime !== this.seenCtxTime;
    if (moved) { this.seenCtxTime = ctxTime; this.seenAt = wall; }
    let t;
    if (this.source) {
      t = this.startOffset + Math.max(0, ctxTime - this.startCtxTime);
      if (!moved && wall - this.seenAt > STALL_MS) { // 再生を許可されない・出力機器が無いなど
        this.stopSource(); this.stalled = true; this.startOffset = t; this.startWall = wall;
      }
    } else {
      t = this.startOffset + (wall - this.startWall) / 1000;
      if (this.buffer && moved && this.ctx.state === 'running') { this.stalled = false; if (t < this.duration) this.startSource(t); } // 音が使えるようになったら時計を戻す
    }
    return Math.min(this.duration, t);
  }

  /** 音量だけを変える。音源と時計は止めない */
  setMuted(muted) {
    this.muted = muted;
    if (this.gain) {
      const g = this.gain.gain, at = this.ctx.currentTime;
      g.cancelScheduledValues(at); g.setValueAtTime(g.value, at); g.linearRampToValueAtTime(muted ? 0 : 1, at + RAMP);
    }
    this.onChange(this);
  }
}
