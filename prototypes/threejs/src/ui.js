// シネマティックな再生オーバーレイ。時計は AudioClock が持ち、描画は stage.render(t) を呼ぶだけ。

const SURFACE_LABEL = { water: '水', wet_rock: '濡れた岩', damp_grass_soil: '朝露の草土', wet_gravel: '濡れた砂利', weathered_wood: '木道' };
const $ = (id) => document.getElementById(id);
const clock = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, '0')}`;

export function createUI(stage, audio, startAt) {
  const { spec } = stage, D = spec.duration_sec, seek = $('seek'), play = $('play'), acts = $('acts'), sound = $('sound'), notice = $('notice');
  let t = startAt, playing = false, idle = 0;

  seek.max = D;
  for (const a of spec.timeline) {
    const b = document.createElement('button');
    b.type = 'button'; b.dataset.act = a.act; b.title = `${a.title} — ${a.t_start}秒`;
    b.style.flexGrow = a.t_end - a.t_start;
    b.innerHTML = `<i>${a.act}</i><span></span>`; b.querySelector('span').textContent = a.title;
    b.onclick = () => go(a.t_start);
    acts.append(b);
  }

  const showSound = () => {
    const on = !audio.muted && !audio.failed;
    sound.ariaPressed = String(on); sound.disabled = audio.failed;
    sound.querySelector('span').textContent = on ? '音あり' : '音無し';
    notice.textContent = audio.failed ? '音声を読み込めないため、映像だけで再生します' : audio.fallback ? '予備の効果音で再生します' : '';
  };
  audio.onChange = showSound;
  const show = () => {
    const s = stage.getState();
    seek.value = t; seek.style.setProperty('--p', `${t / D * 100}%`);
    seek.setAttribute('aria-valuetext', `${clock(t)}、第${s.act}幕 ${s.actTitle}`);
    $('time').textContent = clock(t);
    $('surface').textContent = `${s.surfaceFoot === 'left' ? 'L' : 'R'} ${SURFACE_LABEL[s.surface] ?? s.surface}`; // いま足音を鳴らした足と、その接地面
    $('step').textContent = `${s.footstep} / ${s.footstepTotal}`;
    $('fog').textContent = `${Math.round(s.fogVisibility)} m`;
    for (const b of acts.children) b.setAttribute('aria-current', b.dataset.act === String(s.act));
  };
  const go = (to) => { t = Math.min(D, Math.max(0, to)); if (playing) audio.play(t); stage.render(t); show(); };
  const toggle = (on = !playing) => {
    if (on) audio.play(t = t >= D ? 0 : t); else t = audio.pause();
    playing = on; play.ariaPressed = String(on); play.setAttribute('aria-label', on ? '一時停止' : '再生');
    stage.render(t); show();
  };
  const wake = () => { document.body.classList.remove('idle'); clearTimeout(idle); idle = setTimeout(() => { if (playing) document.body.classList.add('idle'); }, 2600); };

  play.onclick = () => toggle();
  seek.oninput = () => go(+seek.value);
  sound.onclick = () => audio.setMuted(!audio.muted);
  addEventListener('pointermove', wake);
  addEventListener('keydown', (e) => {
    wake();
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.code === 'KeyH') document.body.classList.toggle('hidden');
    else if (e.code === 'KeyM') { if (!e.repeat && !audio.failed) audio.setMuted(!audio.muted); }
    else if (e.code === 'Space' && !(e.target instanceof HTMLButtonElement)) { e.preventDefault(); toggle(); }
    else if (/^Digit[1-4]$/.test(e.code)) go(spec.timeline[+e.code.at(-1) - 1]?.t_start ?? t);
    else if (e.target !== seek && (e.code === 'ArrowLeft' || e.code === 'ArrowRight')) go(t + (e.code === 'ArrowLeft' ? -1 : 1) * (e.shiftKey ? 5 : 1));
  });

  const loop = () => {
    if (playing) {
      t = audio.now();
      if (t >= D) toggle(false); else { stage.render(t); show(); }
    }
    requestAnimationFrame(loop);
  };
  show(); showSound(); wake(); requestAnimationFrame(loop);
  return { seek(to) { if (playing) toggle(false); go(to); } };
}
