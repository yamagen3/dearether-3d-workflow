// 木道の配置。踏板の見た目と「木道の上か」の判定を同じ寸法から求める。three.js 非依存（Node の検証からも使う）。

export const DECK_LEAD = 0.9; // m。停止位置から先へ延ばす長さ（scene_spec の boardwalk.notes）
const GAP = 0.014, DT = 0.005;

/**
 * spec: scene_spec.landmarks の boardwalk。踏板を経路の t_start から停止位置の DECK_LEAD 先まで隙間なく割り付ける。
 * planks: [x, 上面 y, z, 方位 rad(北0・東90)] / contains(x, z): 踏板の敷かれた範囲の内側か
 */
export function planBoardwalk(spec, cam) {
  const { t_start, t_end, width_m } = spec.path_ref, at = (t) => [cam.sample('x', t), cam.sample('z', t)];
  const end = at(t_end), before = at(t_end - 1.2), len = Math.hypot(end[0] - before[0], end[1] - before[1]), tail = [(end[0] - before[0]) / len, (end[1] - before[1]) / len];
  const n = Math.round((t_end - t_start) / DT), line = []; // [道のり, x, y, z, dx, dz]
  let s = 0, prev = at(t_start);
  for (let i = 0; i <= n; i++) {
    const t = t_start + (t_end - t_start) * i / n, [x, z] = at(t), slow = cam.speed(t) < 0.05;
    s += Math.hypot(x - prev[0], z - prev[1]); prev = [x, z];
    line.push([s, x, cam.sample('ground_y', t), z, slow ? tail[0] : cam.rate('x', t), slow ? tail[1] : cam.rate('z', t)]);
  }
  const length = s + DECK_LEAD, count = Math.round(length / (spec.dimensions_m.depth + GAP)), pitch = length / count, planks = [];
  for (let k = 0, i = 0; k < count; k++) {
    const d = (k + 0.5) * pitch, over = d - s;
    let x, y, z, dx, dz;
    if (over > 0) { [x, y, z, dx, dz] = [end[0] + tail[0] * over, line.at(-1)[2], end[1] + tail[1] * over, ...tail]; }
    else { while (line[i][0] < d) i++; [, x, y, z, dx, dz] = line[i]; }
    planks.push([x, y, z, Math.atan2(dx, -dz)]);
  }
  const contains = (x, z) => planks.some(([px, , pz, az]) => {
    const ex = x - px, ez = z - pz, along = ex * Math.sin(az) - ez * Math.cos(az), across = ex * Math.cos(az) + ez * Math.sin(az);
    return Math.abs(along) <= pitch / 2 + 0.01 && Math.abs(across) <= width_m / 2; // 0.01: 曲がりで開く継ぎ目
  });
  return { planks, contains, length, pitch };
}
