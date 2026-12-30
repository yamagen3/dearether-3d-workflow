#!/usr/bin/env python3
"""共通地形を UE5 Landscape 用に書き出す（標準ライブラリのみ・決定論的）。

  python3 tools/export_ue5_terrain.py            # 生成して検証
  python3 tools/export_ue5_terrain.py --verify   # 検証のみ

- 高さ: 1025x1025 → 1009x1009 を双線形補間（16bit のまま）。四隅は元画像と一致し、覆う範囲は同じ 240m。
- 地表: ID を 0/1 マスクに分けて 3x3 の弱いぼかし → 双線形補間 → 4枚の合計が必ず 255 になるよう配分。
- 水面下 (ID 0) は専用レイヤーがないため、汀線の材質と続く wet_gravel に含める。
"""
import argparse
import multiprocessing
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from pipeline_common import CameraPath, curve, dump_json, load_json, read_gray_png, write_png  # noqa: E402

SIZE = 1009
LAYERS = ("wet_rock", "damp_grass_soil", "wet_gravel", "weathered_wood")  # 地表ID 1..4
LAYER_OF_ID = (2, 0, 1, 2, 3)
HEIGHT_FILE = f"heightmap_ue5_{SIZE}_16bit.png"
_shared = {}


def share(n, heights, surface):
    _shared.update(n=n, heights=heights, layer=bytes(LAYER_OF_ID[v] for v in surface))


def source_position(i, n):
    p = i * (n - 1) / (SIZE - 1)
    k = min(n - 2, int(p))
    return k, p - k


def height_row(r):
    n, h = _shared["n"], _shared["heights"]
    k, v = source_position(r, n)
    out = bytearray()
    for c in range(SIZE):
        j, u = source_position(c, n)
        i = k * n + j
        value = (h[i] * (1 - u) + h[i + 1] * u) * (1 - v) + (h[i + n] * (1 - u) + h[i + n + 1] * u) * v
        out += int(value + 0.5).to_bytes(2, "big")
    return bytes(out)


def quantize(weights):
    """合計ちょうど 255 の整数に丸める（最大剰余法）。"""
    total = sum(weights)
    exact = [w * 255 / total for w in weights]
    out = [int(e) for e in exact]
    for i in sorted(range(len(out)), key=lambda k: (out[k] - exact[k], k))[:255 - sum(out)]:
        out[i] += 1
    return out


def blurred(r, c):
    """(1,2,1)x(1,2,1) で平滑化したレイヤー重み。"""
    n, layer, out = _shared["n"], _shared["layer"], [0, 0, 0, 0]
    for dr, a in ((-1, 1), (0, 2), (1, 1)):
        row = min(n - 1, max(0, r + dr)) * n
        for dc, b in ((-1, 1), (0, 2), (1, 1)):
            out[layer[row + min(n - 1, max(0, c + dc))]] += a * b
    return out


def weight_row(r):
    n, layer = _shared["n"], _shared["layer"]
    k, v = source_position(r, n)
    rows = [bytearray(SIZE) for _ in LAYERS]
    near = [layer[min(n - 1, max(0, y)) * n:(min(n - 1, max(0, y)) + 1) * n] for y in range(k - 1, k + 3)]
    for c in range(SIZE):
        j, u = source_position(c, n)
        a, b = max(0, j - 1), min(n, j + 3)
        only = near[0][j]
        if all(line.count(only, a, b) == b - a for line in near):  # 周囲が同じ材質（大半の画素）
            rows[only][c] = 255
            continue
        corners = ((blurred(k, j), (1 - u) * (1 - v)), (blurred(k, j + 1), u * (1 - v)),
                   (blurred(k + 1, j), (1 - u) * v), (blurred(k + 1, j + 1), u * v))
        for i, q in enumerate(quantize([sum(w[i] * f for w, f in corners) for i in range(4)])):
            rows[i][c] = q
    return [bytes(x) for x in rows]


def landscape_info(spec):
    size_cm, e = spec["world_size_m"] * 100, spec["elevation"]
    span = (e["max_m"] - e["min_m"]) * 100
    return {
        "heightmap": HEIGHT_FILE, "resolution": SIZE,
        "sections_per_component": "2x2", "quads_per_section": "63x63", "components": "8x8",
        "location_cm": [-size_cm / 2, -size_cm / 2, (e["min_m"] + e["max_m"]) * 50],
        "scale": [size_cm / (SIZE - 1), size_cm / (SIZE - 1), span / 512],
        "layers": [{"name": n, "surface_id": i + 1, "weightmap": f"weight_{n}.png"} for i, n in enumerate(LAYERS)],
        "notes": "UE の高さ(cm) = location.z + (value - 32768) / 128 * scale.z。location はアクター原点（北西の角）",
    }


def load_sources(scene_dir):
    scene = load_json(os.path.join(scene_dir, "scene_spec.json"))
    base = os.path.join(scene_dir, os.path.dirname(scene["terrain"]["spec"]))
    spec = load_json(os.path.join(scene_dir, scene["terrain"]["spec"]))
    n, h, depth, heights = read_gray_png(os.path.join(base, spec["outputs"]["heightmap"]))
    w2, h2, d2, surface = read_gray_png(os.path.join(base, spec["outputs"]["surface_map"]))
    if (n, h, depth, w2, h2, d2) != (spec["resolution"], spec["resolution"], 16, n, n, 8) or max(surface) >= len(LAYER_OF_ID):
        raise SystemExit("元のハイトマップ / 地表IDマップが terrain_spec.json と一致しない")
    cam = CameraPath(load_json(os.path.join(scene_dir, scene["camera_path"])))
    return spec, cam, n, heights, surface


def generate(out_dir, spec, n, heights, surface):
    os.makedirs(out_dir, exist_ok=True)
    with multiprocessing.get_context("spawn").Pool(min(8, os.cpu_count() or 1), share, (n, heights, surface)) as pool:
        rows = pool.map(height_row, range(SIZE), 32)
        weights = pool.map(weight_row, range(SIZE), 32)
    write_png(os.path.join(out_dir, HEIGHT_FILE), SIZE, SIZE, rows, 16)
    for i, name in enumerate(LAYERS):
        write_png(os.path.join(out_dir, f"weight_{name}.png"), SIZE, SIZE, [r[i] for r in weights], 8)
    dump_json(landscape_info(spec), os.path.join(out_dir, "landscape_import.json"))


def verify(out_dir, spec, cam, n, heights, surface):
    """書き出したファイルを読み直して検証する。生成側の関数には頼らず元データと比べる。"""
    problems = []

    def check(name, ok, detail):
        print(f"  [{'OK' if ok else 'NG'}] {name}: {detail}")
        if not ok:
            problems.append(name)

    w, h, depth, out = read_gray_png(os.path.join(out_dir, HEIGHT_FILE))
    check("ハイトマップ形式", (w, h, depth) == (SIZE, SIZE, 16), f"{w}x{h} {depth}bit gray")
    corners = [(out[0], heights[0]), (out[SIZE - 1], heights[n - 1]), (out[-SIZE], heights[-n]), (out[-1], heights[-1])]
    check("四隅が元画像と一致", all(a == b for a, b in corners), str([a for a, _ in corners]))
    check("値域が元画像の範囲内", min(heights) <= min(out) and max(out) <= max(heights), f"{min(out)}..{max(out)} / 元 {min(heights)}..{max(heights)}")

    info = load_json(os.path.join(out_dir, "landscape_import.json"))
    loc, scale = info["location_cm"], info["scale"]

    def ue_height_m(x, z):  # UE の復元式で標高を求める
        c, r = (x * 100 - loc[0]) / scale[0], (z * 100 - loc[1]) / scale[1]
        j, k = min(SIZE - 2, int(c)), min(SIZE - 2, int(r))
        u, v, i = c - j, r - k, k * SIZE + j
        value = (out[i] * (1 - u) + out[i + 1] * u) * (1 - v) + (out[i + SIZE] * (1 - u) + out[i + SIZE + 1] * u) * v
        return (loc[2] + (value - 32768) / 128 * scale[2]) / 100

    drop, worst = spec["route"]["deck_drop_by_time"], 0.0
    for f in range(int(cam.spec["duration_sec"] * cam.spec["fps"])):
        t = f / cam.spec["fps"]
        x, _, z = cam.eye(t)
        worst = max(worst, abs(ue_height_m(x, z) + curve(drop, t) - cam.sample("ground_y", t)))
    check("UE復元標高と歩行面の差（全フレーム）", worst <= 0.08, f"最大 {worst * 100:.1f}cm")

    maps = []
    for name in LAYERS:
        w, h, depth, values = read_gray_png(os.path.join(out_dir, f"weight_{name}.png"))
        check(f"weight_{name}", (w, h, depth) == (SIZE, SIZE, 8), f"{w}x{h} {depth}bit gray / 面積 {sum(values) / 255 / SIZE ** 2 * 100:.2f}%")
        maps.append(values)
    sums = {a + b + c + d for a, b, c, d in zip(*maps)}
    check("4枚の合計（全画素）", sums == {255}, str(sorted(sums)[:5]))
    soft = agree = 0
    ratio = (n - 1) / (SIZE - 1)
    near = [round(i * ratio) for i in range(SIZE)]
    i = 0
    for r in near:
        for c in near:
            want = LAYER_OF_ID[surface[r * n + c]]
            m = [q[i] for q in maps]
            agree += m[want] == max(m)
            soft += max(m) < 255
            i += 1
    check("最大レイヤーが元の地表IDと一致", agree / i > 0.98, f"{agree / i * 100:.2f}%（境界の中間画素 {soft / i * 100:.2f}%）")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", default=os.path.join(ROOT, "scenes", "01_dawn_cape"))
    ap.add_argument("--out", default=os.path.join(ROOT, "prototypes", "ue5_lite", "import_assets"))
    ap.add_argument("--verify", action="store_true", help="生成せず検証のみ")
    args = ap.parse_args()
    spec, cam, n, heights, surface = load_sources(args.scene)
    if not args.verify:
        generate(args.out, spec, n, heights, surface)
    print(f"検証: {args.out}")
    problems = verify(args.out, spec, cam, n, heights, surface)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
