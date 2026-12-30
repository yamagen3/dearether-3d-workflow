// tools/pipeline_common.py の CameraPath / curve と同じ式。three.js に依存しない（Node の検証からも使う）。

const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const smoothstep = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };

/** [[x,y],...] の区分線形カーブ。端の値を保持。 */
export function curve(keys, x) {
  if (x <= keys[0][0]) return keys[0][1];
  for (let i = 0; i < keys.length - 1; i++) {
    const [x0, y0] = keys[i], [x1, y1] = keys[i + 1];
    if (x <= x1) return y0 + (y1 - y0) * (x - x0) / (x1 - x0);
  }
  return keys.at(-1)[1];
}

/** 値 > x となる最初の添字 (bisect_right) */
function upperBound(n, at, x) {
  let lo = 0, hi = n;
  while (lo < hi) { const mid = (lo + hi) >> 1; if (x < at(mid)) hi = mid; else lo = mid + 1; }
  return lo;
}

const other = (foot) => (foot === 'left' ? 'right' : 'left');
const SWING_SHARE = 0.8, SWING_MAX = 0.8, FOOT_LIFT = 0.06; // 振り出しは歩の間隔の後ろ 80%（最長 0.8 秒）、足上げ 6cm

/**
 * 着地イベントを二足接地の形へ揃える。landing_pos などの無い旧形式（position のみ）も同じ形になる。
 * 軸足の位置は「その足の直前の着地」から組み立てるので、着地の間に動くことはない。
 */
function footfalls(cam) {
  const { spec } = cam, names = new Map(spec.surface_segments.map((s) => [s.surface_id, s.surface]));
  const steps = spec.footsteps.events.map((e) => ({
    t: e.t, foot: e.foot, landing_pos: e.landing_pos ?? e.position, surface_id: e.surface_id, surface: e.surface ?? names.get(e.surface_id) ?? null,
    surface_weights: e.surface_weights ?? { [e.surface_id]: 1 }, on_boardwalk: e.on_boardwalk ?? e.surface_id === 4, intensity: e.intensity,
  }));
  if (!steps.length) return { steps, stance: null, lead: 0 };
  // 歩き始める前の足: 同じ歩調で t<0 から歩いてきたとみなし、経路を後ろへ延ばして置く
  const first = steps[0], raw = spec.footsteps.events[0], lead = (steps[1]?.t ?? first.t + 0.7) - first.t, side = spec.footsteps.generation?.lateral_offset_m ?? 0.09;
  const place = (foot, t) => {
    const vx = cam.rate('x', 0), vz = cam.rate('z', 0), v = Math.hypot(vx, vz) || 1, k = foot === 'right' ? side : -side;
    return [cam.sample('x', 0) + vx * t - vz / v * k, cam.sample('ground_y', 0) + cam.rate('ground_y', 0) * t, cam.sample('z', 0) + vz * t + vx / v * k];
  };
  const pivot = other(first.foot);
  return { steps, lead, stance: { [pivot]: raw.pivot_pos ?? place(pivot, first.t - lead), [first.foot]: place(first.foot, first.t - 2 * lead) } };
}

export class CameraPath {
  constructor(spec) {
    this.spec = spec;
    const keys = spec.keyframes, n = keys.length;
    this.times = keys.map((k) => k.t);
    const rows = {
      x: keys.map((k) => k.position[0]), y: keys.map((k) => k.position[1]), z: keys.map((k) => k.position[2]),
      ground_y: keys.map((k) => k.ground_y),
      tx: keys.map((k) => k.target[0]), ty: keys.map((k) => k.target[1]), tz: keys.map((k) => k.target[2]),
      fov: keys.map((k) => k.fov_deg), bob: keys.map((k) => k.head_bob_intensity),
    };
    this.channels = {};
    for (const [name, v] of Object.entries(rows)) {
      this.channels[name] = [v, v.map((_, i) => {
        const a = Math.max(0, i - 1), b = Math.min(n - 1, i + 1);
        return keys[i].hold ? 0 : (v[b] - v[a]) / (this.times[b] - this.times[a]);
      })];
    }
    this.steps = spec.footsteps.events;
    this.gait = footfalls(this);
    // planted[i] = i 歩目が着地する直前に両足が接地している位置。末尾は最後の着地後
    this.planted = [this.gait.stance];
    for (const s of this.gait.steps) this.planted.push({ ...this.planted.at(-1), [s.foot]: s.landing_pos });
  }

  segment(t) {
    const T = this.times;
    t = clamp(t, T[0], T.at(-1));
    const i = Math.min(T.length - 2, upperBound(T.length, (k) => T[k], t) - 1), dt = T[i + 1] - T[i];
    return [i, dt, (t - T[i]) / dt];
  }

  sample(name, t) {
    const [i, dt, u] = this.segment(t), [v, m] = this.channels[name], u2 = u * u, u3 = u2 * u;
    return (2 * u3 - 3 * u2 + 1) * v[i] + (u3 - 2 * u2 + u) * dt * m[i] + (3 * u2 - 2 * u3) * v[i + 1] + (u3 - u2) * dt * m[i + 1];
  }

  rate(name, t) {
    const [i, dt, u] = this.segment(t), [v, m] = this.channels[name];
    return (6 * u * u - 6 * u) * (v[i] - v[i + 1]) / dt + (3 * u * u - 4 * u + 1) * m[i] + (3 * u * u - 2 * u) * m[i + 1];
  }

  eye(t) { return ['x', 'y', 'z'].map((c) => this.sample(c, t)); }
  target(t) { return ['tx', 'ty', 'tz'].map((c) => this.sample(c, t)); }
  speed(t) { return Math.hypot(this.rate('x', t), this.rate('z', t)); }

  yawDeg(t) {
    const e = this.eye(t), g = this.target(t);
    return Math.atan2(g[0] - e[0], -(g[2] - e[2])) * 180 / Math.PI;
  }

  /** 区間表による公称の地表。いま踏んでいる地表は bipedalState(t).activeStep を使う */
  surfaceId(t) {
    const segs = this.spec.surface_segments;
    return (segs.find((s) => t < s.t_end) ?? segs.at(-1)).surface_id;
  }

  /** 直前の着地イベントの添字。最初の着地前は -1。 */
  stepIndex(t) { return upperBound(this.steps.length, (k) => this.steps[k].t, t) - 1; }

  /**
   * 時刻 t の二足の状態。軸足は接地したまま、振り出し足だけが次の着地点へ動く。
   * activeStep は直前の着地（最初の着地前は null）、nextLanding は次の着地（最後の着地後は null）。
   */
  bipedalState(t) {
    const { steps, lead } = this.gait;
    if (!steps.length) return { pivotFoot: null, swingFoot: null, leftFootPos: null, rightFootPos: null, nextLanding: null, activeStep: null, swing: 0 };
    const n = this.stepIndex(t), active = steps[n] ?? null, next = steps[n + 1] ?? null, planted = this.planted[n + 1];
    const swingFoot = next ? next.foot : other(active.foot), feet = { left: [...planted.left], right: [...planted.right] };
    let swing = 0;
    if (next) {
      const from = active ? active.t : next.t - lead, span = Math.min((next.t - from) * SWING_SHARE, SWING_MAX);
      swing = smoothstep(next.t - span, next.t, t);
      feet[swingFoot] = planted[swingFoot].map((v, i) => v + (next.landing_pos[i] - v) * swing + (i === 1 ? FOOT_LIFT * Math.sin(Math.PI * swing) : 0));
    }
    return {
      pivotFoot: other(swingFoot), swingFoot, leftFootPos: feet.left, rightFootPos: feet.right, swing, activeStep: active,
      nextLanding: next && { t: next.t, foot: next.foot, landing_pos: next.landing_pos, surface_id: next.surface_id, surface: next.surface, on_boardwalk: next.on_boardwalk },
    };
  }

  /** head_bob.formula。{dx: 右方向 m, dy: 上方向 m, rollDeg} */
  headBob(t) {
    const h = this.spec.head_bob, intensity = this.sample('bob', t), steps = this.steps, n = this.stepIndex(t), last = steps.length - 1;
    const side = (i) => (steps[i].foot === 'right' ? 1 : -1);
    let vertical, lateral;
    if (n < 0) { // 最初の着地へ向けて 0 から立ち上げ
      const k = smoothstep(0, steps[0].t, t);
      vertical = -k; lateral = side(0) * k;
    } else if (n >= last) { // 最後の着地から 1.2 秒で静止
      const k = 1 - smoothstep(0, 1.2, t - steps[last].t);
      vertical = -k; lateral = side(last) * k;
    } else {
      const p = (t - steps[n].t) / (steps[n + 1].t - steps[n].t);
      vertical = -Math.cos(2 * Math.PI * p); lateral = side(n) * Math.cos(Math.PI * p);
    }
    return {
      dx: h.lateral_amplitude_m * lateral * intensity,
      dy: h.vertical_amplitude_m * vertical * intensity + h.breathing_amplitude_m * Math.sin(2 * Math.PI * t / h.breathing_period_sec),
      rollDeg: h.roll_amplitude_deg * lateral * intensity,
    };
  }

  /** ボブ込みの最終カメラ姿勢。注視方向はボブで変えない（位置とロールだけ動かす）。 */
  pose(t) {
    const eye = this.eye(t), target = this.target(t), bob = this.headBob(t), yaw = this.yawDeg(t) * Math.PI / 180;
    const offset = [Math.cos(yaw) * bob.dx, bob.dy, Math.sin(yaw) * bob.dx]; // 右 = (cos yaw, 0, sin yaw)
    return {
      position: eye.map((v, i) => v + offset[i]), target: target.map((v, i) => v + offset[i]),
      rollDeg: bob.rollDeg, fov: this.sample('fov', t), groundY: this.sample('ground_y', t), bob,
    };
  }
}

/** 幕・霧・フェードの時間評価 */
export class Timeline {
  constructor(scene) { this.scene = scene; }
  act(t) { return this.scene.timeline.find((a) => t < a.t_end) ?? this.scene.timeline.at(-1); }
  /** pipeline 側と同じく t <= t_end の幕のカーブを引く */
  fogVisibility(t) { return curve((this.scene.timeline.find((a) => t <= a.t_end) ?? this.scene.timeline.at(-1)).fog_visibility_m, t); }
  /** 0 = 完全に transitions.color、1 = 映像 */
  fade(t) {
    const { fade_in: i, fade_out: o } = this.scene.transitions;
    return smoothstep(i.t_start, i.t_end, t) * (1 - smoothstep(o.t_start, o.t_end, t));
  }
}
