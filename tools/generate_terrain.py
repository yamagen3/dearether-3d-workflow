#!/usr/bin/env python3
"""terrain_spec.json + camera_path.json から共通地形アセットを決定論的に生成・検証する（標準ライブラリのみ）。

  python3 tools/generate_terrain.py                    生成して続けて全検証
  python3 tools/generate_terrain.py --verify           生成済みPNGと全JSONの検証のみ
  python3 tools/generate_terrain.py --bake-footsteps   camera_path.json の左右の足の着地イベントを、生成済みPNG上の座標判定で再計算して書き戻す
  （--scene scenes/<scene_id> で対象シーンを切替）

画素 (col,row) は頂点に対応: X = -W/2 + col*W/(N-1), Z = -W/2 + row*W/(N-1)。row 0 = 北端(-Z)、col 0 = 西端(-X)。
標高 Y = min + v/65535*(max-min)。
"""
import argparse
import math
import multiprocessing
import os
import struct
import sys
import time

from pipeline_common import (CameraPath, FootGround, curve, dump_json, load_json, read_gray_png, smoothstep,
                             validate_schema, write_png)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WATER, ROCK, GRASS, GRAVEL, WOOD = range(5)
COARSE = 4  # 低周波成分（陸塊・尾根）はこの画素間隔で評価して双線形補間する


# ================================================================ 幾何・ノイズ

def segment_distance(px, pz, a, b):
    dx, dz = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dz * dz
    u = min(1.0, max(0.0, ((px - a[0]) * dx + (pz - a[1]) * dz) / n)) if n else 0.0
    return math.hypot(px - a[0] - u * dx, pz - a[1] - u * dz), u


def point_in_polygon(px, pz, poly):
    inside = False
    for i, (x0, z0) in enumerate(poly):
        x1, z1 = poly[i - 1]
        if (z0 > pz) != (z1 > pz) and px < (x1 - x0) * (pz - z0) / (z1 - z0) + x0:
            inside = not inside
    return inside


def signed_distance(px, pz, poly):
    """内側が正。"""
    d = min(segment_distance(px, pz, poly[i - 1], poly[i])[0] for i in range(len(poly)))
    return d if point_in_polygon(px, pz, poly) else -d


def lattice(seed, ix, iz):
    """整数ハッシュ → [-1, 1)。"""
    h = (ix * 374761393 + iz * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    h = ((h ^ (h >> 16)) * 2246822519) & 0xFFFFFFFF
    return ((h ^ (h >> 13)) & 0xFFFFFF) / 0x800000 - 1.0


class Noise:
    """行単位で評価する値ノイズ fBm。"""

    def __init__(self, seed, cfg, coords):
        self.octaves = []
        amp, wavelength, total = 1.0, cfg["wavelength_m"], 0.0
        for o in range(cfg["octaves"]):
            cols = []
            for x in coords:
                f = x / wavelength + 1000
                i = math.floor(f)
                u = f - i
                cols.append((i, u * u * (3 - 2 * u)))
            self.octaves.append((seed + o * 101, wavelength, amp, cols))
            total += amp
            amp *= cfg["gain"]
            wavelength /= 2
        self.scale = 1 / total

    def row(self, z):
        out = [0.0] * len(self.octaves[0][3])
        for seed, wavelength, amp, cols in self.octaves:
            f = z / wavelength + 1000
            iz = math.floor(f)
            w = f - iz
            w = w * w * (3 - 2 * w)
            first = cols[0][0]
            v = [(1 - w) * lattice(seed, ix, iz) + w * lattice(seed, ix, iz + 1)
                 for ix in range(first, cols[-1][0] + 2)]
            amp *= self.scale
            out = [s + amp * (v[i - first] + (v[i - first + 1] - v[i - first]) * u)
                   for s, (i, u) in zip(out, cols)]
        return out


# ================================================================ 地形

class Terrain:
    """量子化済みハイトマップと地表IDマップ。生成時もPNG読込時も同じ形で扱う。"""

    def __init__(self, spec, heights16, surface):
        self.n = spec["resolution"]
        self.world = spec["world_size_m"]
        self.half = self.world / 2
        self.cell = self.world / (self.n - 1)
        self.lo = spec["elevation"]["min_m"]
        self.step = (spec["elevation"]["max_m"] - self.lo) / 65535
        self.raw, self.surface = heights16, surface

    def height(self, x, z):
        n = self.n
        fx = min(n - 1.0, max(0.0, (x + self.half) / self.cell))
        fz = min(n - 1.0, max(0.0, (z + self.half) / self.cell))
        c, r = min(n - 2, int(fx)), min(n - 2, int(fz))
        u, v, i = fx - c, fz - r, r * n + c
        a = self.raw
        value = (a[i] * (1 - u) + a[i + 1] * u) * (1 - v) + (a[i + n] * (1 - u) + a[i + n + 1] * u) * v
        return self.lo + value * self.step

    def surface_at(self, x, z):
        c, r = round((x + self.half) / self.cell), round((z + self.half) / self.cell)
        return self.surface[r * self.n + c]

    def line_of_sight(self, a, b):
        """a→b の視線が地形に遮られなければ True。"""
        n = max(2, int(math.dist(a, b) / (self.cell * 0.8)))
        for i in range(1, n):
            u = i / n
            x, y, z = (p + (q - p) * u for p, q in zip(a, b))
            if abs(x) > self.half or abs(z) > self.half:
                break
            if self.height(x, z) > y:
                return False
        return True


def route_polyline(spec, cam):
    """[(x, z, 地形標高, t)]。木道区間はデッキ厚ぶん地形を下げる。開始点の手前にも道を延長する。"""
    route = spec["route"]
    end = min((k["t"] for k in cam.keys if k.get("hold")), default=cam.times[-1])
    pts = []
    for i in range(int(end / 0.5) + 1):
        t = i * 0.5
        y = cam.sample("ground_y", t) - curve(route["deck_drop_by_time"], t)
        pts.append((cam.sample("x", t), cam.sample("z", t), y, t))
    v = max(cam.speed(0), 1e-6)
    lead = route["lead_in_m"] / v
    x, z, y, _ = pts[0]
    pts.insert(0, (x - cam.rate("x", 0) * lead, z - cam.rate("z", 0) * lead, y - cam.rate("ground_y", 0) * lead, 0.0))
    return pts


def route_field(spec, pts, coords, r0, r1):
    """行 r0..r1 のルート周辺画素 {index: (距離, 時刻, ルート標高)}。"""
    n, reach = len(coords), spec["route"]["influence_m"]
    segs = list(zip(pts, pts[1:]))
    x0, x1 = min(p[0] for p in pts) - reach, max(p[0] for p in pts) + reach
    z0, z1 = min(p[1] for p in pts) - reach, max(p[1] for p in pts) + reach
    cols = [c for c in range(n) if x0 <= coords[c] <= x1]
    field = {}
    for r in range(r0, r1):
        z = coords[r]
        if not z0 <= z <= z1:
            continue
        near = [(a, b) for a, b in segs if min(a[1], b[1]) - reach <= z <= max(a[1], b[1]) + reach]
        prepared = []
        for a, b in near:
            dx, dz = b[0] - a[0], b[1] - a[1]
            prepared.append((a[0], z - a[1], dx, dz, dx * dx + dz * dz or 1e-12, a, b))
        for c in cols:
            x, best, hit = coords[c], reach * reach, None
            for ax, qz, dx, dz, nn, a, b in prepared:
                qx = x - ax
                u = (qx * dx + qz * dz) / nn
                u = 0.0 if u < 0 else 1.0 if u > 1 else u
                ex, ez = qx - u * dx, qz - u * dz
                d = ex * ex + ez * ez
                if d < best:
                    best, hit = d, (u, a, b)
            if hit:
                u, a, b = hit
                field[r * n + c] = (math.sqrt(best), a[3] + (b[3] - a[3]) * u, a[2] + (b[2] - a[2]) * u)
    return field


def coarse_layers(spec, coords, r0, r1):
    """各陸塊の (岸線からの符号付き距離, 台地標高) を粗い格子で求める。行 r0..r1 に必要な範囲だけ計算する。"""
    grid = coords[::COARSE]
    layers = []
    for land in spec["landmasses"]:
        rows = {}
        for k in range(r0 // COARSE, min(len(grid) - 1, (r1 - 1) // COARSE + 1) + 1):
            z, row = grid[k], []
            for x in grid:
                sd = signed_distance(x, z, land["polygon_xz"])
                top = land["plateau_m"]
                if sd > 0:
                    total = 0.0  # 尾根どうしは3乗ノルムで滑らかに合成する
                    for ridge in land["ridges"]:
                        pts, bump = ridge["points_xzh"], 0.0
                        for a, b in zip(pts, pts[1:]):
                            d, u = segment_distance(x, z, a, b)
                            h = a[2] + (b[2] - a[2]) * u - land["plateau_m"]
                            bump = max(bump, h * math.exp(-(d / ridge["sigma_m"]) ** 2))
                        total += bump ** 3
                    top += total ** (1 / 3)
                row.append((sd, top))
            rows[k] = row
        layers.append(rows)
    return layers


def upsample_row(rows, r, n):
    k, v = divmod(r, COARSE)
    k2 = k + 1 if k + 1 in rows else k
    v /= COARSE
    line = [(a[0] + (b[0] - a[0]) * v, a[1] + (b[1] - a[1]) * v) for a, b in zip(rows[k], rows[k2])]
    out = []
    for a, b in zip(line, line[1:]):
        for j in range(COARSE):
            u = j / COARSE
            out.append((a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u))
    out.append(line[-1])
    return out[:n]


def ease_out(u):
    u = min(1.0, max(0.0, u))
    return 1 - (1 - u) ** 2


def generate_band(job):
    """行 r0..r1 の標高 (m) とルート近傍情報。行ごとに独立なので分割数は結果に影響しない。"""
    spec, cam_spec, r0, r1 = job
    cam = CameraPath(cam_spec)
    n, world = spec["resolution"], spec["world_size_m"]
    cell = world / (n - 1)
    coords = [-world / 2 + i * cell for i in range(n)]
    lo = spec["elevation"]["min_m"]
    seed, noise_cfg, sea = spec["seed"], spec["noise"], spec["seafloor"]
    coast = Noise(seed + 1, noise_cfg["coastline"], coords)
    hills = Noise(seed + 2, noise_cfg["hills"], coords)
    rough = Noise(seed + 3, noise_cfg["rock"], coords)
    field = route_field(spec, route_polyline(spec, cam), coords, r0, r1)
    layers = coarse_layers(spec, coords, r0, r1)
    route, walls = spec["route"], spec["rock_cutting"]

    heights = []
    for r in range(r0, r1):
        z = coords[r]
        nc, nh, nr = coast.row(z), hills.row(z), rough.row(z)
        lands = [upsample_row(rows, r, n) for rows in layers]
        mounds = [m for m in spec["mounds"] if abs(m["center_xz"][1] - z) < m["radius_m"] * 2.5]
        pads = [p for p in spec["pads"] if abs(p["center_xz"][1] - z) < p["radius_m"] + p["blend_m"]]
        for c in range(n):
            x, h = coords[c], None
            for land, row in zip(spec["landmasses"], lands):
                sd, top = row[c]
                sd += nc[c] * noise_cfg["coastline"]["amplitude_m"]
                if sd > 0:
                    u = sd / land["cliff_width_m"]
                    face = max(0.0, 1 - abs(u - 0.6) / 0.6)  # 崖面だけ岩の凹凸を強める
                    y = ((top + nh[c] * noise_cfg["hills"]["amplitude_m"]) * ease_out(u)
                         + nr[c] * noise_cfg["rock"]["amplitude_m"] * face)
                    y = max(y, 0.02)
                else:
                    y = -sea["depth_m"] * ease_out(-sd / sea["shelf_width_m"])
                    y += nh[c] * sea["roughness_m"] * smoothstep(3, 12, -sd)
                h = y if h is None or y > h else h
            for m in mounds:
                d = math.hypot(x - m["center_xz"][0], z - m["center_xz"][1]) / m["radius_m"]
                d *= 1 + 0.45 * nc[c] + 0.12 * nr[c]  # 輪郭を崩して円柱に見せない
                if d < 1:
                    top = m["peak_m"] + nr[c] * m["roughness_m"]
                    h = max(h, top - (top - lo) * d ** m["exponent"])
            hit = field.get(r * n + c)
            if hit:
                route_d, t, gy = hit
                rise = curve(walls["height_by_time"], t)
                if rise > 0:
                    shape = smoothstep(walls["inner_m"], walls["crest_m"], route_d)
                    reach = 1 - smoothstep(walls["shoulder_m"], walls["outer_m"], route_d)
                    rock = gy + rise * shape + nr[c] * walls["roughness_m"] * shape
                    h = h + (max(h, rock) - h) * reach * smoothstep(0, 1.0, rise)
            for p in pads:
                d = math.hypot(x - p["center_xz"][0], z - p["center_xz"][1])
                w = 1 - smoothstep(p["radius_m"], p["radius_m"] + p["blend_m"], d)
                h += (p["height_m"] - h) * w
            if hit:  # 歩行ルートを最優先
                core = route["core_half_width_m"]
                w = 1 - smoothstep(core, core + curve(route["blend_by_time"], t), route_d)
                h += (gy - h) * w
            heights.append(h)

    return heights, field


def generate(spec, cam):
    n = spec["resolution"]
    if (n - 1) % COARSE:
        raise ValueError(f"resolution-1 は {COARSE} の倍数であること")
    lo, hi = spec["elevation"]["min_m"], spec["elevation"]["max_m"]
    coords = [-spec["world_size_m"] / 2 + i * spec["world_size_m"] / (n - 1) for i in range(n)]
    workers = max(1, min(6, (os.cpu_count() or 2) // 2))
    bands = workers * 4
    edges = [n * i // bands for i in range(bands + 1)]
    heights, field = [], {}
    with multiprocessing.Pool(workers) as pool:
        for h, f in pool.map(generate_band, [(spec, cam.spec, a, b) for a, b in zip(edges, edges[1:])], chunksize=1):
            heights += h
            field.update(f)
    clipped = sum(h < lo or h > hi for h in heights)
    if clipped:
        print(f"  警告: {clipped} 画素が標高レンジ外でクランプされた")
    raw = [round(min(1.0, max(0.0, (h - lo) / (hi - lo))) * 65535) for h in heights]
    terrain = Terrain(spec, raw, None)
    rough = Noise(spec["seed"] + 3, spec["noise"]["rock"], coords)
    terrain.surface = classify(spec, cam, terrain, field, rough, coords)
    return terrain


def classify(spec, cam, terrain, field, rough, coords):
    n, raw, rules = terrain.n, terrain.raw, spec["surface_rules"]
    width = {w["surface_id"]: w for w in rules["route_strips"]}
    grad = terrain.step / (2 * terrain.cell)
    steep, out = math.tan(math.radians(rules["rock_min_slope_deg"])), bytearray(n * n)
    for r in range(n):
        noise = rough.row(coords[r])
        up, down = (-n if r else 0), (n if r < n - 1 else 0)
        for c in range(n):
            i = r * n + c
            y = terrain.lo + raw[i] * terrain.step
            if y <= 0:
                continue  # WATER
            slope = math.hypot(raw[i + (c < n - 1)] - raw[i - (c > 0)], raw[i + down] - raw[i + up]) * grad
            if slope > steep * (1 + 0.25 * noise[c]):
                s = ROCK
            elif y < rules["shore_gravel_below_m"] + noise[c]:
                s = GRAVEL
            else:
                s = GRASS
            hit = field.get(i)
            if hit:
                strip = width[cam.surface_id(hit[1])]
                if hit[0] <= strip["half_width_m"] + strip["edge_jitter_m"] * noise[c]:
                    s = strip["surface_id"]
            out[i] = s
    return out


# ================================================================ プレビュー

FONT = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -.:+", (
    "25755 65656 34443 65556 74647 74644 34553 55755 72227 11153 55655 44447 57755 65555 25552 65644 25563 65655 "
    "34216 72222 55557 55552 55775 55255 55222 71247 "
    "75557 26227 71747 71317 55711 74717 74757 71122 75757 75717 00000 00700 00002 02020 02720").split()))


class Canvas:
    def __init__(self, n):
        self.n, self.px = n, [bytearray(n * 3) for _ in range(n)]

    def dot(self, x, y, color, radius=0):
        for j in range(math.ceil(y - radius), math.floor(y + radius) + 1):
            for i in range(math.ceil(x - radius), math.floor(x + radius) + 1):
                if 0 <= i < self.n and 0 <= j < self.n and (i - x) ** 2 + (j - y) ** 2 <= radius * radius + 0.3:
                    self.px[j][i * 3:i * 3 + 3] = bytes(color)

    def line(self, a, b, color, radius=0):
        steps = max(1, int(math.dist(a, b)))
        for k in range(steps + 1):
            self.dot(round(a[0] + (b[0] - a[0]) * k / steps), round(a[1] + (b[1] - a[1]) * k / steps), color, radius)

    def text(self, x, y, s, color=(255, 255, 255), scale=2):
        x, y = int(x), int(y)
        for shade, off in (((12, 16, 24), 1), (color, 0)):
            for k, ch in enumerate(s.upper()):
                for j, bits in enumerate(FONT.get(ch, "00000")):
                    for i in range(3):
                        if int(bits) >> (2 - i) & 1:
                            for q in range(scale * scale):
                                self.dot(x + (k * 4 + i) * scale + q % scale + off, y + j * scale + q // scale + off, shade)


def draw_preview(path, spec, scene, cam, terrain):
    n, raw, surface = terrain.n, terrain.raw, terrain.surface
    base = {WATER: (38, 66, 96), ROCK: (112, 112, 122), GRASS: (86, 122, 82), GRAVEL: (176, 160, 130), WOOD: (150, 92, 48)}
    canvas = Canvas(n)
    k = terrain.step / (2 * terrain.cell)
    for r in range(n):
        line = canvas.px[r]
        for c in range(n):
            i = r * n + c
            y = terrain.lo + raw[i] * terrain.step
            gx = (raw[i + (c < n - 1)] - raw[i - (c > 0)]) * k
            gz = (raw[i + (n if r < n - 1 else 0)] - raw[i - (n if r else 0)]) * k
            if surface[i] == WATER:
                f = 1.15 + y / 9
            else:
                f = max(0.3, (1.1 + 0.8 * gx * -1 + 0.8 * gz) / math.sqrt(1 + gx * gx + gz * gz)) * (0.72 + y / 70)
                if int(y / 2) != int((y + max(abs(gx), abs(gz)) * terrain.cell) / 2):
                    f *= 0.8  # 2m等高線
            for j, v in enumerate(base[surface[i]]):
                line[c * 3 + j] = min(255, max(0, int(v * f)))

    def px(x, z):
        return (x + terrain.half) / terrain.cell, (z + terrain.half) / terrain.cell

    end = cam.times[-1]
    colors = [(255, 120, 120), (255, 214, 90), (120, 230, 255), (255, 150, 255)]
    pts = [(t / 4, px(cam.sample("x", t / 4), cam.sample("z", t / 4))) for t in range(int(end * 4) + 1)]
    for act, color in zip(scene["timeline"], colors):
        part = [p for t, p in pts if act["t_start"] <= t <= act["t_end"]]
        for a, b in zip(part, part[1:]):
            canvas.line(a, b, color, 1)
        canvas.dot(*part[0], (255, 255, 255), 4)
        canvas.dot(*part[0], color, 3)
        canvas.text(part[0][0] + 9, part[0][1] - 5, f"ACT {act['act']} {act['t_start']:g}S", color)
    for t in range(0, int(end) + 1, 10):  # 視線
        x, _, z = cam.eye(t)
        yaw = math.radians(cam.yaw_deg(t))
        canvas.line(px(x, z), px(x + 5 * math.sin(yaw), z - 5 * math.cos(yaw)), (255, 255, 255))
    for m in scene["landmarks"]:
        p = px(m["position"][0], m["position"][2])
        lit = "light" in m
        canvas.dot(*p, (20, 20, 28), 5)
        canvas.dot(*p, (255, 205, 120) if lit else (235, 235, 240), 4)
        if m.get("map_label"):
            canvas.text(p[0] - 4 * len(m["map_label"]), p[1] + 9, m["map_label"], (255, 236, 200))
    x, y = 14, n - 116
    for name, color in (("0 WATER", base[0]), ("1 WET ROCK", base[1]), ("2 DAMP GRASS", base[2]),
                        ("3 WET GRAVEL", base[3]), ("4 WOOD", base[4])):
        canvas.line((x, y + 5), (x + 14, y + 5), color, 4)
        canvas.text(x + 26, y, name)
        y += 17
    bar = 40 / terrain.cell
    canvas.line((x, y + 14), (x + bar, y + 14), (255, 255, 255), 1)
    canvas.text(x + bar + 8, y + 9, "40 M")
    canvas.text(n / 2 - 40, 10, "NORTH -Z")
    canvas.text(n - 124, n / 2, "EAST +X DAWN", (255, 200, 210))
    write_png(path, n, n, canvas.px, 8, rgb=True)


# ================================================================ 足元

def foot_ground(scene, spec, cam, terrain):
    boardwalk = next(m for m in scene["landmarks"] if "path_ref" in m)
    return FootGround(cam, terrain, boardwalk, {m["id"]: m["name"] for m in spec["surface_materials"]})


def plank_rects(cam, boardwalk):
    """landmarks.js の layBoardwalk と同じ手順で敷いた踏板 [(中心x, 中心z, 向きx, 向きz)] と敷設間隔。検証用。"""
    t0, t1 = boardwalk["path_ref"]["t_start"], boardwalk["path_ref"]["t_end"]
    pitch = boardwalk["dimensions_m"]["depth"] + 0.014
    end, before = (cam.sample("x", t1), cam.sample("z", t1)), (cam.sample("x", t1 - 1.2), cam.sample("z", t1 - 1.2))
    n = math.dist(end, before)
    tail = ((end[0] - before[0]) / n, (end[1] - before[1]) / n)
    planks, acc, p = [], pitch / 2, (cam.sample("x", t0), cam.sample("z", t0))
    for i in range(1, int(round((t1 - t0) / 0.005)) + 1):
        t = t0 + i * 0.005
        q = cam.sample("x", t), cam.sample("z", t)
        acc += math.dist(p, q)
        p = q
        if acc >= pitch:
            acc -= pitch
            v = cam.speed(t)
            planks.append((*q, *(tail if v < 0.05 else (cam.rate("x", t) / v, cam.rate("z", t) / v))))
    s = pitch - acc
    while s <= FootGround.DECK_TAIL_M:
        planks.append((end[0] + tail[0] * s, end[1] + tail[1] * s, *tail))
        s += pitch
    return planks, pitch


# ================================================================ 検証

class Report:
    def __init__(self):
        self.failures = 0

    def check(self, name, problems, detail=""):
        self.failures += bool(problems)
        print(f"  [{'NG' if problems else 'OK'}] {name}{': ' + detail if detail else ''}")
        for p in problems[:8]:
            print(f"       - {p}")
        if len(problems) > 8:
            print(f"       ... 他 {len(problems) - 8} 件")


def verify_json(docs, report):
    for name, (doc, schema_name) in docs.items():
        schema = load_json(os.path.join(ROOT, "schemas", schema_name))
        report.check(f"スキーマ {name}", validate_schema(doc, schema))


def verify_references(scene, cam_spec, audio, terrain_spec, report):
    bad = []
    duration, fps = scene["duration_sec"], scene["fps"]
    if round(duration * fps) != scene["total_frames"]:
        bad.append("total_frames != duration_sec * fps")
    if len({d["scene_id"] for d in (scene, cam_spec, audio, terrain_spec)}) != 1:
        bad.append("scene_id が不一致")
    if cam_spec["duration_sec"] != duration or cam_spec["fps"] != fps or audio["duration_sec"] != duration:
        bad.append("duration_sec / fps がファイル間で不一致")
    if scene["terrain"]["world_size_m"] != terrain_spec["world_size_m"]:
        bad.append("world_size_m が不一致")
    for label, spans in (("timeline", scene["timeline"]), ("surface_segments", cam_spec["surface_segments"])):
        edges = [0] + [s["t_end"] for s in spans]
        if [s["t_start"] for s in spans] != edges[:-1] or edges[-1] != duration:
            bad.append(f"{label} に隙間・重複がある")
    times = [k["t"] for k in cam_spec["keyframes"]]
    if times != sorted(set(times)) or times[0] != 0 or times[-1] != duration:
        bad.append("keyframes の t が 0..duration の昇順でない")
    names = {m["id"]: m["name"] for m in terrain_spec["surface_materials"]}
    for label, rows in (("surface_segments", cam_spec["surface_segments"]),
                        ("footstep surfaces", audio["footsteps"]["surfaces"])):
        bad += [f"{label}: ID {s['surface_id']} と名称 {s['surface']} が不一致" for s in rows
                if names.get(s["surface_id"]) != s["surface"]]
    covered = {s["surface_id"] for s in audio["footsteps"]["surfaces"]}
    bad += [f"足音定義のない地表ID {s['surface_id']}" for s in cam_spec["surface_segments"] if s["surface_id"] not in covered]
    zones = {z["id"] for z in scene["audio_zones"]}
    marks = {m["id"] for m in scene["landmarks"]}
    presets = {p["id"] for p in audio["reverb_presets"]}
    refs = [(a["audio_zone_id"], zones) for a in scene["timeline"]]
    refs += [(z, zones) for layer in audio["ambience"]["layers"] for z in layer["zone_gains_db"]]
    refs += [(z["zone_id"], zones) for z in audio["zone_reverb"]] + [(z["reverb_preset"], presets) for z in audio["zone_reverb"]]
    refs += [(e["landmark_id"], marks) for e in audio["emitters"]]
    refs += [(v["landmark_id"], marks) for v in terrain_spec["verification"]["visibility"]]
    refs += [(m, marks) for a in scene["timeline"] for m in a["landmark_ids"]]
    bad += [f"未定義の参照 '{r}'" for r, pool in refs if r not in pool]
    report.check("ファイル間の参照・時間整合", bad)


def verify_footsteps(scene, spec, cam, terrain, report):
    """左右の足が独立に動き、各着地点の座標にある地表を踏んでいるか。左右で地表が違うのは境界では正常。"""
    events, ground = cam.spec["footsteps"]["events"], foot_ground(scene, spec, cam, terrain)
    gen, tol = cam.spec["footsteps"]["generation"], spec["verification"]["ground_tolerance_m"]
    bad = [] if events == cam.footsteps(ground) else ["生成規則と不一致。--bake-footsteps で再計算すること"]
    feet = {f: cam.foot_target(0.0, f, 0.0, ground) for f in ("left", "right")}
    previous, reach = None, []
    for e in events:
        at, foot, pivot = f"t={e['t']}", e["foot"], e["pivot_foot"]
        if {foot, pivot} != {"left", "right"} or foot == previous:
            bad.append(f"{at}: 左右交互でない")
        if e["pivot_pos"] != feet[pivot] or e[f"{pivot}_foot_pos"] != feet[pivot]:
            bad.append(f"{at}: 軸足（{pivot}）が前回の着地点から動いた")
        if e[f"{foot}_foot_pos"] != e["landing_pos"]:
            bad.append(f"{at}: 踏み出した足の現在地が landing_pos でない")
        (x, _, z), (px, _, pz), (hx, hz) = e["landing_pos"], e["pivot_pos"], cam.heading(e["t"])
        side = ((x - px) * -hz + (z - pz) * hx) * (1 if foot == "right" else -1)
        ahead = (x - px) * hx + (z - pz) * hz
        reach.append(ahead)
        if side <= 0 or not 0 < ahead < 1.0:
            bad.append(f"{at}: 軸足に対して横 {side:.2f}m・前 {ahead:.2f}m（足の交差か、届かない歩幅）")
        feet[foot], previous = e["landing_pos"], foot
    report.check(f"二足接地 {len(events)} 歩（軸足の固定・左右交互・歩幅）", bad, f"軸足から前へ {min(reach):.2f}〜{max(reach):.2f}m")

    bad, drop = [], spec["route"]["deck_drop_by_time"]
    boardwalk = next(m for m in scene["landmarks"] if "path_ref" in m)
    planks, pitch = plank_rects(cam, boardwalk)
    names = {m["id"]: m["name"] for m in spec["surface_materials"]}
    for e in events:
        (x, y, z), at, w = e["landing_pos"], f"t={e['t']}", e["surface_weights"]
        on = any(abs((x - cx) * dx + (z - cz) * dz) <= pitch / 2 and abs((z - cz) * dx - (x - cx) * dz) <= boardwalk["path_ref"]["width_m"] / 2
                 for cx, cz, dx, dz in planks)
        if e["on_boardwalk"] != on:
            bad.append(f"{at}: on_boardwalk={e['on_boardwalk']} だが、敷かれた踏板との重なりは {on}")
        if on != (e["surface_id"] == ground.WOOD):
            bad.append(f"{at}: 踏板 {on} なのに地表 {e['surface']}")
        if abs(sum(w.values()) - 1) > 1e-6 or w.get(str(e["surface_id"])) != max(w.values()) or names[e["surface_id"]] != e["surface"]:
            bad.append(f"{at}: 地表の重み {w} と {e['surface_id']} {e['surface']} が不整合")
        if not on and max(w.values()) > 0.75 and ground.normal_y(x, z) > 0.86 and terrain.surface_at(x, z) != e["surface_id"]:
            bad.append(f"{at}: surface_map の画素は {terrain.surface_at(x, z)} だが {e['surface_id']}")
        if abs(terrain.height(x, z) + (max(d for _, d in drop) if on else 0.0) - y) > tol:
            bad.append(f"{at}: 着地点の標高 {y} が地面と合わない")
    count = {i: sum(e["surface_id"] == i for e in events) for i in range(1, 5)}
    split = [f"{b['t']}s {a['surface']}→{b['surface']}" for a, b in zip(events, events[1:]) if a["surface_id"] != b["surface_id"]]
    report.check("着地点の座標と地表（踏板の矩形・surface_map・標高）", bad, "地表ID別 " + ", ".join(f"{i}:{c}" for i, c in count.items())
                 + " / 左右の足で地表が分かれる歩: " + ", ".join(split))


def verify_terrain(scene, spec, cam, terrain, report):
    cfg, tol = spec["verification"], spec["verification"]["ground_tolerance_m"]
    drop = spec["route"]["deck_drop_by_time"]
    frames = [i / scene["fps"] for i in range(scene["total_frames"])]
    stop = cam.spec["footsteps"]["generation"]["stop_time"]

    def on_edge(t):  # 地表境界の直近は1画素の丸めでどちらのIDにもなり得る
        return {cam.surface_id(max(0, t - 0.3)), cam.surface_id(t), cam.surface_id(t + 0.3)}

    bad, worst = [], 0.0
    for k in cam.keys:
        x, y, z = k["position"]
        err = abs(terrain.height(x, z) + curve(drop, k["t"]) - k["ground_y"])
        worst = max(worst, err)
        if err > tol:
            bad.append(f"t={k['t']}: ground_y={k['ground_y']} 地形との差 {err:.3f}m")
        if abs(y - k["ground_y"] - cam.spec["eye_height_m"]) > 0.002:
            bad.append(f"t={k['t']}: 目線高が {y - k['ground_y']:.3f}m")
        if k["surface_id"] != cam.surface_id(k["t"]):
            bad.append(f"t={k['t']}: surface_id が surface_segments と不一致")
        if terrain.surface_at(x, z) not in on_edge(k["t"]):
            bad.append(f"t={k['t']}: 地表 {terrain.surface_at(x, z)} != {k['surface_id']}")
    report.check(f"ウェイポイント {len(cam.keys)} 点の標高・目線高・地表ID", bad, f"最大標高差 {worst * 100:.1f}cm / 許容 {tol * 100:.0f}cm")

    bad, worst = [], 0.0
    for t in frames:
        x, y, z = cam.eye(t)
        err = abs(terrain.height(x, z) + curve(drop, t) - cam.sample("ground_y", t))
        worst = max(worst, err)
        if err > tol:
            bad.append(f"t={t:.2f}: 差 {err:.3f}m")
        if terrain.surface_at(x, z) not in on_edge(t):
            bad.append(f"t={t:.2f}: 地表 {terrain.surface_at(x, z)} != {cam.surface_id(t)}")
        around = max(terrain.height(x + 0.6 * math.cos(a), z + 0.6 * math.sin(a)) for a in range(0, 6))
        if around > y - 1.0:
            bad.append(f"t={t:.2f}: カメラ至近に地形が迫る")
    report.check(f"全 {len(frames)} フレームの接地・地表ID・めり込み", bad, f"最大標高差 {worst * 100:.1f}cm")

    lo, hi = cfg["walk_speed_range_mps"]
    speeds = [(t, cam.speed(t)) for t in frames]
    walk = [v for t, v in speeds if t <= cfg["full_walk_until_s"]]
    bad = [f"t={t:.2f}: {v:.3f}m/s" for t, v in speeds if t <= cfg["full_walk_until_s"] and not lo - 0.005 <= v <= hi + 0.005]
    bad += [f"t={t:.2f}: 停止後に {v:.4f}m/s" for t, v in speeds if t >= stop and v > 1e-6]
    bad += [f"t={k['t']}: speed_mps={k['speed_mps']} だが実速度 {cam.speed(k['t']):.3f}" for k in cam.keys
            if abs(k["speed_mps"] - cam.speed(k["t"])) > 0.03]
    report.check("歩行速度と停止", bad, f"歩行中 {min(walk):.2f}〜{max(walk):.2f}m/s、t={stop:g}s で停止")

    yaws = [cam.yaw_deg(t) for t in frames]
    rates = [abs((b - a + 180) % 360 - 180) * scene["fps"] for a, b in zip(yaws, yaws[1:])]
    limit = cfg["max_yaw_rate_deg_per_s"]
    report.check("視線の旋回速度", [f"{max(rates):.1f}°/s"] if max(rates) > limit else [], f"最大 {max(rates):.1f}°/s / 上限 {limit}°/s")

    verify_footsteps(scene, spec, cam, terrain, report)

    w, bad, low = cfg["walls"], [], 99.0
    t = w["t_start"]
    while t <= w["t_end"]:
        x, _, z = cam.eye(t)
        vx, vz = cam.rate("x", t), cam.rate("z", t)
        v = math.hypot(vx, vz)
        for name, s in (("左", 1), ("右", -1)):
            rise = terrain.height(x + s * vz / v * w["offset_m"], z - s * vx / v * w["offset_m"]) - cam.sample("ground_y", t)
            low = min(low, rise)
            if rise < w["min_rise_m"]:
                bad.append(f"t={t:g} {name}壁 {rise:.2f}m")
        t += 0.5
    report.check(f"Act 1 両側の岩壁（中心から{w['offset_m']}m）", bad, f"最低 {low:.2f}m / 必要 {w['min_rise_m']}m")

    marks, bad = {m["id"]: m for m in scene["landmarks"]}, []
    for m in marks.values():
        x, y, z = m["position"]
        g = terrain.height(x, z)
        if m["grounding"] == "floating":
            if y != 0 or g > -0.5:
                bad.append(f"{m['id']}: 水面に浮いていない（海底 {g:.2f}m）")
        elif m["grounding"] == "terrain" and abs(y - g) > cfg["landmark_tolerance_m"]:
            bad.append(f"{m['id']}: Y={y} 地形 {g:.2f}")
        elif m["grounding"] == "deck" and abs(y - g - max(d for _, d in drop)) > cfg["landmark_tolerance_m"]:
            bad.append(f"{m['id']}: Y={y} 木道面 {g:.2f}")
    report.check(f"ランドマーク {len(marks)} 点の接地・浮き", bad)

    bad = []

    def in_frame(t, goal):
        e, g = cam.eye(t), cam.target(t)
        half_v = math.radians(cam.sample("fov", t) / 2)
        half_h = math.atan(math.tan(half_v) * cam.spec["aspect"])
        pitch = math.atan2(g[1] - e[1], math.hypot(g[0] - e[0], g[2] - e[2]))
        d = [q - p for p, q in zip(e, goal)]
        yaw = math.radians(cam.yaw_deg(t))
        side = d[0] * math.cos(yaw) + d[2] * math.sin(yaw)
        ahead = d[0] * math.sin(yaw) - d[2] * math.cos(yaw)
        depth = ahead * math.cos(pitch) + d[1] * math.sin(pitch)
        up = d[1] * math.cos(pitch) - ahead * math.sin(pitch)
        return depth > 0 and abs(side) < depth * math.tan(half_h) and abs(up) < depth * math.tan(half_v)

    def seen_at(t, goal):  # 地形に遮られず、かつ霧の視程（コントラスト2%）以内
        fog = next(a["fog_visibility_m"] for a in scene["timeline"] if t <= a["t_end"])
        return math.dist(cam.eye(t), goal) <= curve(fog, t) and terrain.line_of_sight(cam.eye(t), goal)

    for v in cfg["visibility"]:
        m = marks[v["landmark_id"]]
        goal = m["light"]["position"] if "light" in m else [m["position"][0], m["position"][1] + 0.5, m["position"][2]]
        steps = [v["t_start"] + 0.5 * i for i in range(int((v["t_end"] - v["t_start"]) * 2) + 1)]
        seen = sum(seen_at(t, goal) and (v["expect"] == "hidden" or in_frame(t, goal)) for t in steps)
        if seen != (len(steps) if v["expect"] == "visible" else 0):
            bad.append(f"{v['landmark_id']} {v['t_start']}-{v['t_end']}s: {v['expect']} のはずが可視 {seen}/{len(steps)}")
    lamp = marks[cfg["reveal_landmark_id"]]["light"]["position"]
    first = next((t / 2 for t in range(int(stop * 2)) if all(
        seen_at(u / 2, lamp) for u in range(t, int(stop * 2) + 1))), None)
    report.check("見通し（地形の視線レイ・霧の視程・画角）", bad, f"灯台の灯が見え続けるのは t={first}s 以降")

    bad = []
    eye = cam.eye(stop)
    for az in cfg["open_horizon_azimuths_deg"]:
        a = math.radians(az)
        if not terrain.line_of_sight(eye, (eye[0] + 400 * math.sin(a), eye[1], eye[2] - 400 * math.cos(a))):
            bad.append(f"方位 {az}° の水平線が地形に遮られる")
    report.check("終点から見た水平線の抜け", bad, f"方位 {cfg['open_horizon_azimuths_deg']}°")

    bad = [f"({x},{z}) 標高 {terrain.height(x, z):.2f}" for x, z in cfg["water_probes_xz"] if terrain.height(x, z) >= 0]
    n = terrain.n
    mismatch = sum((terrain.lo + v * terrain.step <= 0) != (s == WATER) for v, s in zip(terrain.raw, terrain.surface))
    if mismatch:
        bad.append(f"海面と地表ID 0 の不一致 {mismatch} 画素")
    if max(terrain.surface) > 4:
        bad.append("地表IDが 0..4 の範囲外")
    share = [terrain.surface.count(i) / (n * n) * 100 for i in range(5)]
    top, bottom = max(terrain.raw), min(terrain.raw)
    report.check("海面 Y=0 と地表IDマップ", bad, "面積比% " + "/".join(f"{s:.1f}" for s in share)
                 + f"、標高 {terrain.lo + bottom * terrain.step:.2f}〜{terrain.lo + top * terrain.step:.2f}m")

    zones, bad = {z["id"]: z for z in scene["audio_zones"]}, []
    for act in scene["timeline"]:
        t = (act["t_start"] + act["t_end"]) / 2
        x, _, z = cam.eye(t)
        if not point_in_polygon(x, z, zones[act["audio_zone_id"]]["polygon_xz"]):
            bad.append(f"Act {act['act']} 中間 t={t} が {act['audio_zone_id']} の外")
    report.check("音響ゾーンと歩行ルート", bad)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", default=os.path.join(ROOT, "scenes", "01_dawn_cape"))
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="生成せず検証のみ")
    mode.add_argument("--bake-footsteps", action="store_true", help="着地イベントを再計算して camera_path.json に書き戻す")
    args = ap.parse_args()

    def at(*p):
        return os.path.join(args.scene, *p)

    scene, cam_spec = load_json(at("scene_spec.json")), load_json(at("camera_path.json"))
    audio, spec = load_json(at("audio_system.json")), load_json(at("terrain", "terrain_spec.json"))
    if args.bake_footsteps:
        cam = CameraPath(cam_spec)
        heights, surface = (read_gray_png(at("terrain", spec["outputs"][k]))[3] for k in ("heightmap", "surface_map"))
        cam_spec["footsteps"]["events"] = cam.footsteps(foot_ground(scene, spec, cam, Terrain(spec, heights, surface)))
        dump_json(cam_spec, at("camera_path.json"))
        print(f"{len(cam_spec['footsteps']['events'])} 歩を書き込んだ")
        return 0

    report = Report()
    print("JSON検証")
    verify_json({"scene_spec.json": (scene, "scene_spec.schema.json"),
                 "camera_path.json": (cam_spec, "camera_path.schema.json"),
                 "audio_system.json": (audio, "audio_system.schema.json"),
                 "terrain_spec.json": (spec, "terrain_spec.schema.json")}, report)
    verify_references(scene, cam_spec, audio, spec, report)
    if report.failures:
        print("JSONに誤りがあるため中止")
        return 1
    cam = CameraPath(cam_spec)

    files = {k: at("terrain", v) for k, v in spec["outputs"].items()}
    if not args.verify:
        begin = time.time()
        terrain = generate(spec, cam)
        n = terrain.n
        write_png(files["heightmap"], n, n,
                  [struct.pack(f">{n}H", *terrain.raw[r * n:(r + 1) * n]) for r in range(n)], 16)
        write_png(files["surface_map"], n, n, [terrain.surface[r * n:(r + 1) * n] for r in range(n)], 8)
        draw_preview(files["preview"], spec, scene, cam, terrain)
        print(f"生成完了 ({time.time() - begin:.1f}s): " + ", ".join(os.path.basename(f) for f in files.values()))

    print("地形・カメラ整合検証（書き出したPNGを読み直して判定）")
    w, h, depth, raw = read_gray_png(files["heightmap"])
    w2, h2, depth2, surface = read_gray_png(files["surface_map"])
    size = spec["resolution"]
    ok = (w, h, depth, w2, h2, depth2) == (size, size, 16, size, size, 8)
    report.check("PNG形式", [] if ok else [f"{w}x{h}x{depth}, {w2}x{h2}x{depth2}"], f"{w}x{h} 16bit / {w2}x{h2} 8bit")
    if ok:
        verify_terrain(scene, spec, cam, Terrain(spec, raw, surface), report)
    print("結果: " + (f"NG {report.failures} 項目" if report.failures else "すべてOK（エラー0）"))
    return 1 if report.failures else 0


if __name__ == "__main__":
    sys.exit(main())
