#!/usr/bin/env python3
"""UE 版だけで使う軽量アセットを import_assets/ に書き出す（標準ライブラリのみ・決定論的）。

  python3 prototypes/ue5_lite/scripts/make_support_assets.py

- water_waves_normal.png : 継ぎ目なしの波の法線。赤 = 東向き、緑 = 南向きの傾き（UE の世界軸そのまま。緑の反転は不要）
- water_shallow_mask.png : 地形 240m 四方の浅さ。exp(-0.42 * 水深m)（Three.js 版の海面と同じ式）
- grass_tuft.glb         : 高さ 1m に正規化した草の株。UV = (葉ごとの乱数, 根元0→先端1)
"""
import json
import math
import os
import random
import struct
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from pipeline_common import load_json, read_gray_png, write_png  # noqa: E402

SCENE_DIR = os.path.join(ROOT, "scenes", "01_dawn_cape")
OUT_DIR = os.path.join(ROOT, "prototypes", "ue5_lite", "import_assets")
WAVE_TILE_WAVES = 3.0  # 1タイルに主波長がおよそ何本入るか（import_dawn_cape.py の WAVE_TILE_WAVES と同じ）
WAVE_SIZE = 512
MASK_SIZE = 256
BLADES = 14


def wave_vectors(direction_deg):
    """(kx, ky, 傾きの比率, 位相)。k は整数なのでタイルが継ぎ目なくつながる。比率は Three.js 版の4つのうねりに倣う。"""
    a, out = math.radians(direction_deg), []
    for turn, length, amplitude, phase in ((0, 1, 0.55, 0.0), (0.42, 0.63, 0.30, 1.7), (-0.61, 0.41, 0.19, 4.1), (1.05, 0.27, 0.10, 2.3)):
        k, b = WAVE_TILE_WAVES / length, a + turn
        out.append((round(k * math.sin(b)), round(-k * math.cos(b)), amplitude, phase))
    return out


def make_waves(scene):
    n, vectors = WAVE_SIZE, wave_vectors(scene["water"]["wave_direction_deg"])
    cos = [math.cos(2 * math.pi * i / n) for i in range(n)]
    sin = [math.sin(2 * math.pi * i / n) for i in range(n)]
    peak = sum(math.hypot(kx, ky) * a for kx, ky, a, _ in vectors)
    rows = []
    for y in range(n):
        row = bytearray()
        for x in range(n):
            gx = gy = 0.0
            for kx, ky, a, phase in vectors:
                i = (kx * x + ky * y) % n
                s = a / peak * (cos[i] * math.cos(phase) - sin[i] * math.sin(phase))
                gx += kx * s
                gy += ky * s
            length = math.sqrt(gx * gx + gy * gy + 1)
            row += bytes(int(round((v / length * 0.5 + 0.5) * 255)) for v in (-gx, -gy, 1))
        rows.append(row)
    write_png(os.path.join(OUT_DIR, "water_waves_normal.png"), n, n, rows, 8, rgb=True)


def make_shallow_mask(scene):
    base = os.path.join(SCENE_DIR, os.path.dirname(scene["terrain"]["spec"]))
    spec = load_json(os.path.join(SCENE_DIR, scene["terrain"]["spec"]))
    w, _, _, heights = read_gray_png(os.path.join(base, spec["outputs"]["heightmap"]))
    low, span, n, rows = spec["elevation"]["min_m"], spec["elevation"]["max_m"] - spec["elevation"]["min_m"], MASK_SIZE, []
    for r in range(n):
        row = bytearray()
        for c in range(n):
            j, i = round((c + 0.5) / n * (w - 1)), round((r + 0.5) / n * (w - 1))
            depth = max(0.0, -(low + heights[i * w + j] / 65535 * span))
            edge = min(1.0, min(r, c, n - 1 - r, n - 1 - c) / 8)  # 端は 0。地形の外は深い海として延長される
            row.append(round(255 * math.exp(-0.42 * depth) * edge))
        rows.append(row)
    write_png(os.path.join(OUT_DIR, "water_shallow_mask.png"), n, n, rows, 8)


def make_grass():
    r, pos, uv, idx, levels = random.Random(5150), [], [], [], (0, 0.4, 0.74, 1)
    for _ in range(BLADES):
        a, out, tone, first = r.uniform(0, 2 * math.pi), r.uniform(0, 0.16), r.random(), len(pos)
        lean, bend, face = r.uniform(0.12, 0.54), a + r.uniform(-0.8, 0.8), r.uniform(0, 2 * math.pi)
        height, half = r.uniform(0.55, 1.0), r.uniform(0.010, 0.018)
        for v in levels:
            cx = math.cos(a) * out + math.cos(bend) * lean * v * v
            cz = math.sin(a) * out + math.sin(bend) * lean * v * v
            w = half * (1 - v * 0.82)
            for side in ((-1, 1) if v < 1 else (0,)):
                pos.append((cx + math.cos(face) * w * side, height * (v - 0.16 * lean * v * v), cz + math.sin(face) * w * side))
                uv.append((tone, v))
        idx += [first + i for i in (0, 1, 2, 2, 1, 3, 2, 3, 4, 4, 3, 5, 4, 5, 6)]
    chunks = [b"".join(struct.pack("<3f", *p) for p in pos), struct.pack("<3f", 0, 1, 0) * len(pos),
              b"".join(struct.pack("<2f", *p) for p in uv), struct.pack(f"<{len(idx)}H", *idx)]
    chunks[3] += b"\0" * (-len(chunks[3]) % 4)
    offsets = [sum(map(len, chunks[:i])) for i in range(4)]
    gltf = {
        "asset": {"version": "2.0", "generator": "dawn-cape make_support_assets.py"}, "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "grass_tuft", "mesh": 0}],
        "meshes": [{"name": "grass_tuft", "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2}, "indices": 3, "material": 0}]}],
        "materials": [{"name": "grass", "doubleSided": True, "pbrMetallicRoughness": {"baseColorFactor": [0.2, 0.25, 0.15, 1], "metallicFactor": 0}}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(pos), "type": "VEC3",
             "min": [min(struct.unpack("<f", struct.pack("<f", p[k]))[0] for p in pos) for k in range(3)],
             "max": [max(struct.unpack("<f", struct.pack("<f", p[k]))[0] for p in pos) for k in range(3)]},
            {"bufferView": 1, "componentType": 5126, "count": len(pos), "type": "VEC3"},
            {"bufferView": 2, "componentType": 5126, "count": len(pos), "type": "VEC2"},
            {"bufferView": 3, "componentType": 5123, "count": len(idx), "type": "SCALAR"}],
        "bufferViews": [{"buffer": 0, "byteOffset": o, "byteLength": len(c)} for o, c in zip(offsets, chunks)],
        "buffers": [{"byteLength": sum(map(len, chunks))}],
    }
    text, body = json.dumps(gltf).encode(), b"".join(chunks)
    text += b" " * (-len(text) % 4)
    with open(os.path.join(OUT_DIR, "grass_tuft.glb"), "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, 28 + len(text) + len(body)))
        f.write(struct.pack("<I4s", len(text), b"JSON") + text + struct.pack("<I4s", len(body), b"BIN\0") + body)


if __name__ == "__main__":
    spec = load_json(os.path.join(SCENE_DIR, "scene_spec.json"))
    make_waves(spec)
    make_shallow_mask(spec)
    make_grass()
    for name in ("water_waves_normal.png", "water_shallow_mask.png", "grass_tuft.glb"):
        print(f"{name}  {os.path.getsize(os.path.join(OUT_DIR, name)) / 1024:.0f} KiB")
