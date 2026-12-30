"""『払暁の岬と白い灯台』を共通データから UE5 に組み立てる（標準機能 + Python Editor Script Plugin のみ）。

エディタの Output Log（Cmd）で:
  py "<repo>/prototypes/ue5_lite/scripts/import_dawn_cape.py"            組み立て（何度実行してもよい）
  py "<repo>/prototypes/ue5_lite/scripts/import_dawn_cape.py" --render   組み立て後に Movie Render Queue を開始
  オプション: --format exr|png|prores  --temporal 4..8  --no-grass（草を置かない）

UE の外では python3 import_dawn_cape.py で座標変換とベイク結果の要約だけを表示する。

Landscape だけは手作業が1回要る。UE の Python API には PNG から Landscape を新規作成する関数がないため、
初回実行が表示する値で Landscape モードから取り込み、もう一度このスクリプトを実行する。

自動生成したアクターにはタグ DawnCapeAuto を付け、再実行時はそのタグのものだけを作り直す。
"""
import argparse
import hashlib
import json
import math
import os
import random
import struct
import sys

ROOT = os.environ.get("DEARETHER_ROOT") or os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from pipeline_common import CameraPath, curve, load_json, read_gray_png, smoothstep  # noqa: E402

try:
    import unreal
except ImportError:
    unreal = None

SCENE_DIR = os.path.join(ROOT, "scenes", "01_dawn_cape")
ASSET_DIR = os.path.join(ROOT, "prototypes", "ue5_lite", "import_assets")
OUTPUT_DIR = os.path.join(ROOT, "outputs", "ue5_lite")
GAME = "/Game/DawnCape"
TAG = "DawnCapeAuto"
PLANK_PITCH_M = 0.192   # 踏板 0.18m + 隙間 12mm
PLANK_OVERHANG_M = 0.9  # 停止位置から先端まで（scene_spec の boardwalk.notes）
SENSOR_WIDTH_MM = 23.76
WAVE_TILE_WAVES = 3.0   # water_waves_normal.png の1タイルに入る主波長の数（make_support_assets.py と同じ）
WIND_FUNCTION = "/Engine/Functions/Engine_MaterialFunctions02/WorldPositionOffset/SimpleGrassWind"

# scene_spec.json は相対光量だけを決めている。以下は UE 側の換算の初期値で、実機で見ながら調整する場所。
LOOK = {
    "twilight_sun_lux": 6.0,        # 地平線下の太陽（SkyAtmosphere 用）
    "key_lux_per_unit": 1.0,        # lighting.key.relative_intensity 1.0 あたり
    "skylight_per_unit": 1.0,
    "fog_luminance": 1.0,           # fog.color（リニア）に掛ける倍率
    "candela_per_unit": 8.0,        # landmarks[].light.relative_intensity 1.0 あたり
    "lighthouse_beam_ratio": 6.0,   # 回転光条の光度（点光源比）
    "volumetric_distance_m": 120.0,
    "cliff_normal_z": (0.68, 0.86),  # 地形の法線 Z がこの範囲で岩へ切り替わる（約47度→31度。Three.js 版と同じ）
    "wave_gain": 1.0,               # うねりの傾き。1.0 = wave_height_m / wave_length_m どおり
    "ripple_slope": 0.06,           # 細かいさざ波の最大の傾き
    "grass_max": 12000,             # 草の株数の上限（1株 70 三角形）
    "grass_reach_m": 14.0,          # 歩行路から草を生やす距離
    "grass_cull_m": (45.0, 60.0),   # 草が消え始める / 消える距離
    "grass_wind_per_mps": 0.08,     # wind.speed_mps 1.0 あたりの SimpleGrassWind の強さ
}

# 払暁の配色。Three.js 版と同じ手順で、albedo を平均色で割って模様だけを取り出し、color を掛ける。
#   mean = albedo のリニア平均（取得済みの 2K 画像の実測）。画像を差し替えたら測り直す
#   sat = 模様の彩度、contrast = 模様の指数、normal = 法線の強さ、rough = (倍率, 加算)。加算が負なら濡れ側
TERRAIN_GRADE = {
    "wet_rock": {"mean": (0.2276, 0.1428, 0.0814), "color": "#626263", "sat": 0.35, "contrast": 1.0, "normal": 1.25, "rough": (1.4, -0.61)},
    "damp_grass_soil": {"mean": (0.0788, 0.0476, 0.0077), "color": "#515740", "sat": 0.4, "contrast": 1.0, "normal": 0.8, "rough": (1.0, -0.06)},
    "wet_gravel": {"mean": (0.2255, 0.1903, 0.1501), "color": "#55565a", "sat": 0.4, "contrast": 1.0, "normal": 0.9, "rough": (1.2, -0.37)},
    "weathered_wood": {"mean": (0.1510, 0.1313, 0.1043), "color": "#383329", "sat": 0.3, "contrast": 1.0, "normal": 0.6, "rough": (1.0, 0.38)},  # 踏板の下の暗い土
}
LANDMARK_GRADE = {
    "weathered_wood": {"mean": (0.1510, 0.1313, 0.1043), "color": "#6c6863", "sat": 0.6, "contrast": 1.0, "normal": 1.0, "rough": (1.25, 0.0)},
    "lighthouse_plaster": {"mean": (0.4013, 0.3646, 0.3464), "color": "#d2d0c9", "sat": 0.8, "contrast": 2.6, "normal": 1.4, "rough": (0.76, 0.0)},
    "cairn_stone": {"mean": (0.1561, 0.1509, 0.0974), "color": "#6b6c69", "sat": 0.32, "contrast": 1.0, "normal": 1.0, "rough": (0.9, 0.0)},
}

# マップの種類 → UE のテクスチャ設定。normal_gl は OpenGL 規約（緑が上）なので、DirectX 規約の UE では緑を反転する
MAP_SETTINGS = {
    "albedo": {"srgb": True, "compression_settings": "TC_DEFAULT", "flip_green_channel": False},
    "normal_gl": {"srgb": False, "compression_settings": "TC_NORMALMAP", "flip_green_channel": True},
    "roughness": {"srgb": False, "compression_settings": "TC_MASKS", "flip_green_channel": False},
    "ao": {"srgb": False, "compression_settings": "TC_MASKS", "flip_green_channel": False},
    "displacement": {"srgb": False, "compression_settings": "TC_GRAYSCALE", "flip_green_channel": False},
    "waves": {"srgb": False, "compression_settings": "TC_NORMALMAP", "flip_green_channel": False},  # 初めから UE の軸で作ってある
}
SAMPLER_TYPES = {"albedo": "SAMPLERTYPE_COLOR", "normal_gl": "SAMPLERTYPE_NORMAL", "waves": "SAMPLERTYPE_NORMAL",
                 "roughness": "SAMPLERTYPE_MASKS", "ao": "SAMPLERTYPE_MASKS"}


# ================================================================ エンジン非依存の計算（UE なしでテストできる）

def to_ue(p):
    """正規座標 [X東, Y上, Z南] m → UE (X東, Y南, Z上) cm。"""
    return p[0] * 100.0, p[2] * 100.0, p[1] * 100.0


def yaw_to_ue(yaw_deg):
    """方位角（北0・東90）でモデル前方 -Z を向ける → UE の Yaw。

    glTF の前方 -Z は取り込み後 UE の -Y（北）になるため、UE の +Yaw（上から見て時計回り）と一致する。
    """
    return (yaw_deg + 180.0) % 360.0 - 180.0


def look_at(eye, target):
    """UE 座標の (pitch, yaw) 度。UE の前方は +X。"""
    dx, dy, dz = (b - a for a, b in zip(eye, target))
    return math.degrees(math.atan2(dz, math.hypot(dx, dy))), math.degrees(math.atan2(dy, dx))


def direction_yaw(azimuth_deg):
    """方位角 → UE の +X 前方をその方位へ向ける Yaw。"""
    return yaw_to_ue(azimuth_deg - 90.0)


def srgb_to_linear(code):
    out = []
    for i in (1, 3, 5):
        c = int(code[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return tuple(out)


def focal_length(vertical_fov_deg, sensor_height):
    return sensor_height / (2 * math.tan(math.radians(vertical_fov_deg) / 2))


def fog_visibility(scene, t):
    act = next((a for a in scene["timeline"] if t <= a["t_end"]), scene["timeline"][-1])
    return curve(act["fog_visibility_m"], t)


def fog_density(visibility_m):
    """視程（コントラスト2%）→ FogDensity。UE の透過率は 2^-(FogDensity/1000 * 距離cm)、仕様は e^-(3.912/V * 距離m)。"""
    return 3.912 / visibility_m / 100.0 * 1000.0 / math.log(2)


def fog_height_falloff(per_m):
    """e^-(k*高さm) → 2^-(FogHeightFalloff/1000 * 高さcm)。"""
    return per_m / 100.0 * 1000.0 / math.log(2)


def head_bob(cam, t):
    """head_bob.formula。(右方向 m, 上方向 m, ロール度)。立ち上がりと減衰は Three.js 版と同じ。"""
    h, steps, strength = cam.spec["head_bob"], cam.spec["footsteps"]["events"], cam.sample("bob", t)

    def side(e):
        return 1 if e["foot"] == "right" else -1

    n = sum(e["t"] <= t for e in steps) - 1
    if n < 0:
        k = smoothstep(0, steps[0]["t"], t)
        up, right = -k, side(steps[0]) * k
    elif n >= len(steps) - 1:
        k = 1 - smoothstep(0, 1.2, t - steps[-1]["t"])
        up, right = -k, side(steps[-1]) * k
    else:
        p = (t - steps[n]["t"]) / (steps[n + 1]["t"] - steps[n]["t"])
        up, right = -math.cos(2 * math.pi * p), side(steps[n]) * math.cos(math.pi * p)
    breath = h["breathing_amplitude_m"] * math.sin(2 * math.pi * t / h["breathing_period_sec"])
    return (h["lateral_amplitude_m"] * right * strength, h["vertical_amplitude_m"] * up * strength + breath,
            h["roll_amplitude_deg"] * right * strength)


def unwrap(values):
    """±180度の折り返しをなくし、サブフレームの線形補間で一回転しないようにする。"""
    out = []
    for v in values:
        if out:
            v += 360.0 * round((out[-1] - v) / 360.0)
        out.append(v)
    return out


def bake_camera(scene, cam):
    """全フレームのカメラと霧。キー i は t = i / fps の値そのもの。"""
    n, fps = scene["total_frames"], scene["fps"]
    sensor_height = SENSOR_WIDTH_MM / cam.spec["aspect"]
    names = ("x", "y", "z", "roll", "pitch", "yaw", "focal_mm", "fog_density")
    out = {k: [] for k in names}
    for i in range(n):
        t = i / fps
        eye, target = to_ue(cam.eye(t)), to_ue(cam.target(t))
        right, up, roll = head_bob(cam, t)
        pitch, yaw = look_at(eye, target)  # 注視方向はボブで変えない
        a = math.radians(cam.yaw_deg(t))
        row = (eye[0] + math.cos(a) * right * 100, eye[1] + math.sin(a) * right * 100, eye[2] + up * 100,
               roll, pitch, yaw, focal_length(cam.sample("fov", t), sensor_height), fog_density(fog_visibility(scene, t)))
        for k, v in zip(names, row):
            out[k].append(v)
    out["yaw"] = unwrap(out["yaw"])
    return out


def light_level(landmark, t):
    """明滅の倍率（1 が最大、1-depth が最小）。"""
    a = landmark["light"].get("animation")
    if not a:
        return 1.0
    w = 2 * math.pi * t / a["period_sec"]
    if a["type"] == "rotating_beam":
        return 1 - a["depth"] * (0.5 - 0.5 * math.cos(w))
    phase = random.Random(landmark["id"]).uniform(0, 2 * math.pi)
    return 1 - a["depth"] * (0.5 + 0.35 * math.sin(w + phase) + 0.15 * math.sin(2.7 * w + 1.9 * phase))


def float_offset(landmark, t):
    """水面に浮くものの揺れ (dx, dy, dz) m・正規座標。"""
    b = landmark.get("bob")
    if not b:
        return 0.0, 0.0, 0.0
    phase = random.Random(landmark["id"] + "/bob").uniform(0, 2 * math.pi)
    w = 2 * math.pi * t / b["period_sec"]
    return (b["drift_m"] * math.sin(w * 0.23 + phase), b["amplitude_m"] * math.sin(w + phase),
            b["drift_m"] * math.cos(w * 0.17 + phase))


def boardwalk_planks(landmark, cam):
    """踏板の (UE位置, UE Yaw)。camera_path を等間隔に歩き、停止位置の先は最後の向きで延長する。

    position = 上面。踏板アセットの原点も上面にある（tools/generate_assets.mjs の規約）。
    """
    ref = landmark["path_ref"]
    steps = int((ref["t_end"] - ref["t_start"]) * 120)
    line = []
    for i in range(steps + 1):
        t = ref["t_start"] + i / 120
        p = (cam.sample("x", t), cam.sample("ground_y", t), cam.sample("z", t))
        if not line or math.hypot(p[0] - line[-1][0], p[2] - line[-1][2]) > 0.004:
            line.append(p)
    (x0, _, z0), (x1, y1, z1) = line[-20], line[-1]
    d = math.hypot(x1 - x0, z1 - z0)
    line.append((x1 + (x1 - x0) / d * PLANK_OVERHANG_M, y1, z1 + (z1 - z0) / d * PLANK_OVERHANG_M))
    planks, travelled, want = [], 0.0, 0.0
    for a, b in zip(line, line[1:]):
        length = math.hypot(b[0] - a[0], b[2] - a[2])
        while want <= travelled + length:
            u = (want - travelled) / length
            heading = math.degrees(math.atan2(b[0] - a[0], -(b[2] - a[2])))
            planks.append((to_ue([p + (q - p) * u for p, q in zip(a, b)]), yaw_to_ue(heading)))
            want += PLANK_PITCH_M
        travelled += length
    return planks


def texture_sources(manifest):
    """[(材質ID, マップ名, ファイル, sha256)]。ファイルがなければここで止める。"""
    out = []
    for material_id, m in manifest["materials"].items():
        for kind, info in m["maps"].items():
            path = os.path.join(SCENE_DIR, "textures", info["path"])
            if not os.path.isfile(path):
                raise FileNotFoundError(f"{path} がない。tools/fetch_pbr_textures.py で取得する")
            out.append((material_id, kind, path, info["sha256"]))
    return out


def read_glb(path):
    """GLB の JSON 部分。"""
    with open(path, "rb") as f:
        size = struct.unpack("<4sIII4s", f.read(20))[3]
        return json.loads(f.read(size))


def asset_scale(landmark, gltf):
    """dimensions_m / アセット実寸 を UE の軸 (幅, 奥行, 高さ) で返す（cairn_b は cairn.glb の縮小）。"""
    size, d = gltf["nodes"][0]["extras"]["size_m"], landmark["dimensions_m"]
    return d["width"] / size[0], d["depth"] / size[2], d["height"] / size[1]


def match_material(names, material_ids):
    """スロット名・材質名などの候補から材質 ID を決める。取り込みで接頭辞が付いても拾う。"""
    for name in names:
        for material_id in material_ids:
            if material_id in str(name):
                return material_id
    return None


def wave_layers(scene):
    """波の法線2枚の [(1タイルの大きさ m, (東, 南) の速度 m/s, 傾きの強さ)]。短い波は重力波の分散 v ∝ √λ で遅くなる。"""
    w = scene["water"]
    tile, slope = w["wave_length_m"] * WAVE_TILE_WAVES, math.pi * w["wave_height_m"] / w["wave_length_m"] * LOOK["wave_gain"]
    out = []
    for ratio, turn, strength in ((1.0, 0.0, slope), (0.27, 38.0, LOOK["ripple_slope"])):
        a, speed = math.radians(w["wave_direction_deg"] + turn), w["wave_speed_mps"] * math.sqrt(ratio)
        out.append((tile * ratio, (math.sin(a) * speed, -math.cos(a) * speed), strength))
    return out


def grass_instances(data):
    """歩行路の近くの草地に置く株 [(UE位置 cm, Yaw, 幅の倍率, 高さの倍率)]。固定シードで毎回同じ。"""
    info, scene, cam = data["landscape"], data["scene"], data["cam"]
    n, _, _, heights = read_gray_png(os.path.join(ASSET_DIR, info["heightmap"]))
    layer = next(x for x in info["layers"] if x["name"] == "damp_grass_soil")
    weights = read_gray_png(os.path.join(ASSET_DIR, layer["weightmap"]))[3]
    (ox, oy, oz), (sx, sy, sz) = info["location_cm"], info["scale"]
    route = [(cam.sample("x", t * 0.5), cam.sample("z", t * 0.5), t * 0.5) for t in range(int(scene["duration_sec"] * 2) + 1)]
    solid = [(m["position"], 0.45 * max(m["dimensions_m"]["width"], m["dimensions_m"]["depth"])) for m in scene["landmarks"] if m["grounding"] == "terrain"]
    deck_from = next(m for m in scene["landmarks"] if "path_ref" in m)["path_ref"]["t_start"] - 2
    reach, rng, out = LOOK["grass_reach_m"], random.Random(5150), []
    near = {}  # reach 四方の区画 → その周囲 3x3 区画にある歩行路の点
    for p in route:
        i, j = int(p[0] // reach), int(p[1] // reach)
        for cell in ((i + a, j + b) for a in (-1, 0, 1) for b in (-1, 0, 1)):
            near.setdefault(cell, []).append(p)
    x0, x1 = min(p[0] for p in route) - reach, max(p[0] for p in route) + reach
    z0, z1 = min(p[1] for p in route) - reach, max(p[1] for p in route) + reach

    def height(c, r):  # 双線形補間。cm
        j, i = min(n - 2, int(c)), min(n - 2, int(r))
        u, v, k = c - j, r - i, i * n + j
        value = (heights[k] * (1 - u) + heights[k + 1] * u) * (1 - v) + (heights[k + n] * (1 - u) + heights[k + n + 1] * u) * v
        return oz + (value - 32768) / 128 * sz

    for _ in range(int((x1 - x0) * (z1 - z0) * 25)):  # 候補は 25 株/m2
        x, z, pick, size, yaw, wide = rng.uniform(x0, x1), rng.uniform(z0, z1), rng.random(), rng.random(), rng.uniform(0, 360), rng.random()
        c, r = (x * 100 - ox) / sx, (z * 100 - oy) / sy
        if not (1 <= c < n - 2 and 1 <= r < n - 2) or weights[int(r + 0.5) * n + int(c + 0.5)] < 128:
            continue
        d, t = min((math.hypot(x - px, z - pz), pt) for px, pz, pt in near.get((int(x // reach), int(z // reach)), ((math.inf, 0, 0),)))
        if d > reach or (t >= deck_from and d < 1.12) or any(math.hypot(x - q[0], z - q[2]) < radius for q, radius in solid):
            continue
        beside = smoothstep(0.25, 1.5, d)  # 踏み跡は低くまばら
        patch = 0.55 + 0.45 * math.sin(x * 1.1 + 1.7 * math.sin(z * 0.6)) * math.sin(z * 1.3 + 1.3 * math.sin(x * 0.7))
        if pick > (0.1 + 0.9 * beside) * (0.25 + 0.75 * patch) / (1 + (d / 7) ** 1.7):
            continue
        here = height(c, r)
        if math.hypot(height(c + 1, r) - here, height(c, r + 1) - here) > 0.75 * sx:  # 法線 Z < 0.8 の急斜面
            continue
        tall = (0.24 + 0.36 * size * size + 0.12 * patch) * (0.3 + 0.7 * beside)
        out.append(((x * 100, z * 100, here - 2.0), yaw, tall * (1.0 + 0.5 * wide), tall))
        if len(out) >= LOOK["grass_max"]:
            break
    return out


def load_data():
    scene = load_json(os.path.join(SCENE_DIR, "scene_spec.json"))
    return {
        "scene": scene, "cam": CameraPath(load_json(os.path.join(SCENE_DIR, scene["camera_path"]))),
        "terrain": load_json(os.path.join(SCENE_DIR, scene["terrain"]["spec"])),
        "landscape": load_json(os.path.join(ASSET_DIR, "landscape_import.json")),
        "manifest": load_json(os.path.join(SCENE_DIR, "textures", "textures_manifest.json")),
    }


# ================================================================ UE ヘルパー

_warnings = []


def warn(text):
    _warnings.append(text)
    unreal.log_warning(f"[DawnCape] {text}")


def setp(obj, **props):
    """プロパティ設定。版の違いで名前がないものは止めずに警告し、最後にまとめて表示する。"""
    for name, value in props.items():
        try:
            obj.set_editor_property(name, value)
        except Exception as e:  # UE は未知の名前にも型違いにも素の Exception を投げる
            warn(f"{type(obj).__name__}.{name} を設定できない: {e}")


def linear(code, gain=1.0):
    r, g, b = srgb_to_linear(code)
    return unreal.LinearColor(r * gain, g * gain, b * gain, 1.0)


def actors():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def spawn(cls, label, location=(0, 0, 0), rotation=(0, 0, 0)):
    """rotation = (roll, pitch, yaw)"""
    actor = actors().spawn_actor_from_class(cls, unreal.Vector(*location),
                                            unreal.Rotator(roll=rotation[0], pitch=rotation[1], yaw=rotation[2]))
    if actor is None:
        raise RuntimeError(f"{label} を配置できない")
    actor.set_actor_label(label)
    actor.set_folder_path("DawnCape")
    actor.set_editor_property("tags", [TAG])
    return actor


def component(actor, cls):
    return actor.get_component_by_class(cls)


def create_asset(name, folder, cls, factory):
    path = f"{folder}/{name}"
    if unreal.EditorAssetLibrary.does_asset_exist(path):
        unreal.EditorAssetLibrary.delete_asset(path)
    asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, cls, factory)
    if asset is None:
        raise RuntimeError(f"{path} を作成できない")
    return asset


# ================================================================ レベル・材質・地形

def open_level():
    path = f"{GAME}/Maps/DawnCape"
    levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    exists = unreal.EditorAssetLibrary.does_asset_exist(path)
    if not (levels.load_level(path) if exists else levels.new_level(path)):
        raise RuntimeError(f"{path} を開けない")
    for a in actors().get_all_level_actors():
        if TAG in [str(x) for x in a.get_editor_property("tags")]:
            actors().destroy_actor(a)
    return path


# ================================================================ テクスチャ

def import_textures(entries):
    """[(フォルダ, 名前, 設定名, ファイル, sha256)] を取り込み {(フォルダ, 名前): Texture2D} を返す。

    2K 画像 30 枚の再圧縮は重いので、元ファイルと設定が前回と同じものは飛ばす。
    """
    lib, tasks, stale = unreal.EditorAssetLibrary, [], []

    def stamp(kind, sha):
        return f"{sha}:{sorted(MAP_SETTINGS[kind].items())}"

    for folder, name, kind, path, sha in entries:
        asset = lib.load_asset(f"{folder}/{name}") if lib.does_asset_exist(f"{folder}/{name}") else None
        if asset and lib.get_metadata_tag(asset, "DawnCapeSource") == stamp(kind, sha):
            continue
        task = unreal.AssetImportTask()
        setp(task, filename=path, destination_path=folder, destination_name=name, automated=True, replace_existing=True, save=False)
        tasks.append(task)
        stale.append((folder, name, kind, sha))
    if tasks:
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks(tasks)
    for folder, name, kind, sha in stale:
        texture = lib.load_asset(f"{folder}/{name}")
        if not isinstance(texture, unreal.Texture2D):
            raise RuntimeError(f"{folder}/{name} をテクスチャとして取り込めない")
        before = len(_warnings)
        settings = MAP_SETTINGS[kind]
        setp(texture, srgb=settings["srgb"], compression_settings=getattr(unreal.TextureCompressionSettings, settings["compression_settings"]),
             flip_green_channel=settings["flip_green_channel"])
        if len(_warnings) == before:  # 設定に失敗したものは次回もやり直す
            lib.set_metadata_tag(texture, "DawnCapeSource", stamp(kind, sha))
        lib.save_loaded_asset(texture)
    return {(e[0], e[1]): lib.load_asset(f"{e[0]}/{e[1]}") for e in entries}


def import_pbr(manifest):
    """{材質ID: {マップ名: Texture2D}}"""
    entries = [(f"{GAME}/Textures/{mid}", os.path.splitext(os.path.basename(path))[0], kind, path, sha)
               for mid, kind, path, sha in texture_sources(manifest)]
    loaded, out = import_textures(entries), {}
    for folder, name, kind, _, _ in entries:
        out.setdefault(folder.rsplit("/", 1)[1], {})[kind] = loaded[folder, name]
    return out


def support_file(name):
    path = os.path.join(ASSET_DIR, name)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{path} がない。scripts/make_support_assets.py で生成する")
    return path


def import_water_textures():
    entries = []
    for name, kind in (("water_waves_normal", "waves"), ("water_shallow_mask", "roughness")):
        path = support_file(name + ".png")
        with open(path, "rb") as f:
            entries.append((f"{GAME}/Textures/water", name, kind, path, hashlib.sha256(f.read()).hexdigest()))
    loaded = import_textures(entries)
    return [loaded[e[0], e[1]] for e in entries]


# ================================================================ 材質グラフ

class Graph:
    """マテリアルのノードを式のように組む。入力にはノード・(ノード, 出力名)・数値・3要素の組・"#色" を渡せる。

    既存の材質は中身だけを作り直す。アセットを消さないので、Landscape やメッシュからの参照は切れない。
    ピン名 "" は先頭の入力 / 出力を指す。
    """

    def __init__(self, name, **props):
        path = f"{GAME}/Materials/{name}"
        self.lib = unreal.MaterialEditingLibrary
        if unreal.EditorAssetLibrary.does_asset_exist(path):
            self.material = unreal.EditorAssetLibrary.load_asset(path)
            self.lib.delete_all_material_expressions(self.material)
        else:
            self.material = create_asset(name, f"{GAME}/Materials", unreal.Material, unreal.MaterialFactoryNew())
        setp(self.material, **props)

    def node(self, kind, inputs=None, **props):
        node = self.lib.create_material_expression(self.material, getattr(unreal, f"MaterialExpression{kind}"), 0, 0)
        setp(node, **props)
        for pin, source in (inputs or {}).items():
            self.connect(source, node, pin)
        return node

    def source(self, value):
        """(ノード, 出力名) にそろえる。"""
        if isinstance(value, str):
            return self.node("Constant3Vector", constant=linear(value)), ""
        if isinstance(value, (int, float)):
            return self.node("Constant", r=float(value)), ""
        if isinstance(value, tuple) and isinstance(value[0], (int, float)):
            return self.node("Constant3Vector", constant=unreal.LinearColor(*value, 1.0)), ""
        return value if isinstance(value, tuple) else (value, "")

    def connect(self, source, node, pin):
        source, output = self.source(source)
        if self.lib.connect_material_expressions(source, output, node, pin):
            return
        names = [str(x) for x in self.lib.get_material_expression_input_names(node)]
        near = next((x for x in names if pin and x.startswith(pin)), None)  # 「WindWeight (S)」のような型つきの名前
        if near is None or not self.lib.connect_material_expressions(source, output, node, near):
            warn(f"{self.material.get_name()}: {type(node).__name__} の入力 {pin!r} に接続できない（候補 {names}）")

    def add(self, a, b): return self.node("Add", {"A": a, "B": b})
    def mul(self, a, b): return self.node("Multiply", {"A": a, "B": b})
    def lerp(self, a, b, k): return self.node("LinearInterpolate", {"A": a, "B": b, "Alpha": k})
    def step(self, low, high, x): return self.node("SmoothStep", {"Value": x}, const_min=low, const_max=high)
    def mask(self, x, channels): return self.node("ComponentMask", {"": x}, **{c: c in channels for c in "rgba"})

    def texture(self, texture, kind, uv, wrap="WRAP"):
        """粗さと AO は R だけを返す。サンプラーは共有（SM5/SM6 の上限 16 を使い切らないため）。"""
        node = self.node("TextureSample", {"": uv}, texture=texture, sampler_type=getattr(unreal.MaterialSamplerType, SAMPLER_TYPES[kind]),
                         sampler_source=getattr(unreal.SamplerSourceMode, f"SSM_{wrap}_WORLD_GROUP_SETTINGS"))
        return (node, "R") if kind in ("roughness", "ao") else node

    def finish(self, **outputs):
        for name, value in outputs.items():
            node, output = self.source(value)
            if not self.lib.connect_material_property(node, output, getattr(unreal.MaterialProperty, f"MP_{name.upper()}")):
                warn(f"{self.material.get_name()} の {name} に接続できない")
        self.lib.layout_material_expressions(self.material)
        for error in self.lib.recompile_material(self.material) or []:
            warn(f"{self.material.get_name()} のコンパイルエラー: {error}")
        unreal.EditorAssetLibrary.save_loaded_asset(self.material)
        return self.material


def graded(g, grade, sample):
    """sample(マップ名) の結果を払暁の配色に合わせ、材質の出力4つを返す。"""
    pattern = g.mul(sample("albedo"), tuple(1 / x for x in grade["mean"]))
    if grade["contrast"] != 1:
        pattern = g.node("Power", {"": pattern}, const_exponent=grade["contrast"])
    pattern = g.node("Desaturation", {"": pattern, "Fraction": 1 - grade["sat"]}, luminance_factors=unreal.LinearColor(0.2126, 0.7152, 0.0722, 0.0))
    gain, offset = grade["rough"]
    k = grade["normal"]
    return {"base_color": g.mul(pattern, grade["color"]), "normal": g.mul(sample("normal_gl"), (k, k, 1.0)),
            "roughness": g.add(g.mul(sample("roughness"), gain), offset), "ambient_occlusion": sample("ao")}


def clamp_roughness(g, value):
    return g.node("Clamp", {"": value}, min_default=0.06, max_default=1.0)


def cliff_layer(g, textures, tiling_m):
    """急斜面の岩。真上からの投影は崖で縦に伸びるので、世界の XZ 面と YZ 面から貼り、面の向きで選ぶ。"""
    size, position, up = tiling_m * 100.0, g.node("WorldPosition"), g.node("VertexNormalWS")

    def side(axis):  # U = 水平方向、V = 下向き
        uv = g.node("AppendVector", {"A": g.mask(position, axis), "B": g.mask(position, "b")})
        return g.mul(uv, g.node("Constant2Vector", r=1 / size, g=-1 / size))

    facing_x = g.step(-0.15, 0.15, g.node("Subtract", {"A": g.node("Abs", {"": g.mask(up, "r")}), "B": g.node("Abs", {"": g.mask(up, "g")})}))
    along_x, along_y = side("r"), side("g")

    def sample(kind):
        return g.lerp(g.texture(textures[kind], kind, along_x), g.texture(textures[kind], kind, along_y), facing_x)

    out = graded(g, TERRAIN_GRADE["wet_rock"], sample)
    # 法線マップの傾きを世界座標へ戻してから接空間へ: N + x * U方向 + y * V方向
    tilt = g.add(g.mul(g.mask(out["normal"], "r"), g.lerp((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), facing_x)), g.mul(g.mask(out["normal"], "g"), (0.0, 0.0, -1.0)))
    world = g.node("Normalize", {"": g.add(up, tilt)})
    out["normal"] = g.node("Transform", {"": world}, transform_source_type=unreal.MaterialVectorCoordTransformSource.TRANSFORMSOURCE_WORLD,
                           transform_type=unreal.MaterialVectorCoordTransform.TRANSFORM_TANGENT)
    return out, g.node("OneMinus", {"": g.step(*LOOK["cliff_normal_z"], g.mask(up, "b"))})


def build_landscape_material(info, manifest, pbr):
    """4レイヤーの CC0 PBR を Weightmap で混ぜ、急斜面は岩に置き換える。"""
    g = Graph("M_DawnCape_Landscape")
    layers = {}
    for layer in info["layers"]:
        name = layer["name"]
        # mapping_scale の単位は Landscape の頂点間隔なので、実寸 tiling_m から換算する
        uv = g.node("LandscapeLayerCoords", mapping_scale=manifest["materials"][name]["tiling_m"] * 100.0 / info["scale"][0])
        layers[name] = graded(g, TERRAIN_GRADE[name], lambda kind, maps=pbr[name], uv=uv: g.texture(maps[kind], kind, uv))
    cliff, steep = cliff_layer(g, pbr["wet_rock"], manifest["materials"]["wet_rock"]["tiling_m"])
    outputs = {}
    for channel in ("base_color", "normal", "roughness", "ambient_occlusion"):
        slots = []
        for name in layers:
            slot = unreal.LayerBlendInput()
            setp(slot, layer_name=name, blend_type=unreal.LandscapeLayerBlendType.LB_WEIGHT_BLEND, preview_weight=1.0 if name == "damp_grass_soil" else 0.0)
            slots.append(slot)
        blend = g.node("LandscapeLayerBlend", layers=slots)  # ピンは layers を設定した後に現れる
        for name, layer in layers.items():
            g.connect(layer[channel], blend, f"Layer {name}")
        outputs[channel] = g.lerp(blend, cliff[channel], steep)
    outputs["roughness"] = clamp_roughness(g, outputs["roughness"])
    return g.finish(**outputs)


def build_landmark_materials(pbr):
    """{材質ID: Material}。.glb の UV は 1.0 = tiling_m なので、そのまま貼れば実寸になる。"""
    out = {}
    for material_id, grade in LANDMARK_GRADE.items():
        g = Graph(f"M_DawnCape_{material_id}")
        uv = g.node("TextureCoordinate", coordinate_index=0, u_tiling=1.0, v_tiling=1.0)
        channels = graded(g, grade, lambda kind: g.texture(pbr[material_id][kind], kind, uv))
        channels["base_color"] = g.mul(channels["base_color"], g.node("VertexColor"))  # .glb に焼いた陰りと色むら
        channels["roughness"] = clamp_roughness(g, channels["roughness"])
        out[material_id] = g.finish(**channels)
    return out


def configure_landscape(info, material):
    """取り込み済みの Landscape に位置・スケール・材質を適用する。なければ手順を表示して False。"""
    found = [a for a in actors().get_all_level_actors() if isinstance(a, unreal.Landscape)]
    if found:
        land = found[0]
        if len(found) > 1:
            warn(f"Landscape が {len(found)} 個ある。最初の {land.get_actor_label()} だけを使う")
        land.set_actor_label("DawnCape_Landscape")
        land.set_actor_location(unreal.Vector(*info["location_cm"]), False, False)
        land.set_actor_scale3d(unreal.Vector(*info["scale"]))
        setp(land, landscape_material=material)
        _, extent = land.get_actor_bounds(False)
        width = info["scale"][0] * (info["resolution"] - 1)
        if abs(extent.x * 2 - width) > width * 0.01 or abs(extent.y * 2 - width) > width * 0.01:
            warn(f"Landscape の幅が {extent.x * 2:.0f}x{extent.y * 2:.0f}cm（正しくは {width:.0f}cm）。取り込み解像度を確認")
        return True
    lines = ["Landscape が未取り込み。次の値で1回だけ手動で取り込み、このスクリプトを再実行する:",
             "  Landscape モード（Shift+2）> Manage > New > Import from File",
             f"  Heightmap File : {os.path.join(ASSET_DIR, info['heightmap'])}",
             f"  Material       : {GAME}/Materials/M_DawnCape_Landscape",
             f"  Section Size {info['quads_per_section']} / Sections Per Component {info['sections_per_component']} / Components {info['components']}"
             f"（Overall Resolution {info['resolution']}x{info['resolution']}）",
             "  Location / Scale は既定のままでよい（再実行時にスクリプトが設定）",
             "  Layers         : 「Create Layer Info（Weight-Blended）」の後、レイヤーごとに次のファイルを指定"]
    lines += [f"    {x['name']:<16}: {os.path.join(ASSET_DIR, x['weightmap'])}" for x in info["layers"]]
    warn("\n".join(lines))
    return False


def build_water(scene, waves, shallow):
    """2枚の法線スクロール + 浅瀬の色 + フレネル。地形の海底は見えない不透明材質で、反射は Lumen に任せる。"""
    w = scene["water"]
    g = Graph("M_DawnCape_Water", tangent_space_normal=False)  # 法線は世界座標で作る
    position, time = g.mask(g.node("WorldPosition"), "rg"), g.node("Time")
    slopes = []
    for tile, velocity, strength in wave_layers(scene):
        uv = g.node("Divide", {"A": position, "B": tile * 100.0})
        # 模様を velocity の向きへ動かすには UV を逆向きへ送る
        moving = g.node("Panner", {"Coordinate": uv, "Time": time}, speed_x=-velocity[0] / tile, speed_y=-velocity[1] / tile, fractional_part=True)
        slopes.append(g.mul(g.texture(waves, "waves", moving), (strength * math.sqrt(2), strength * math.sqrt(2), 0.5)))  # 画像の最大の傾き 1 → xy 0.707
    normal = g.node("Normalize", {"": g.add(*slopes)})
    size = scene["terrain"]["world_size_m"] * 100.0
    near_shore = g.texture(shallow, "roughness", g.add(g.node("Divide", {"A": position, "B": size}), 0.5), wrap="CLAMP")
    body = g.lerp(w["deep_color"], w["shallow_color"], near_shore)
    fresnel = g.node("Fresnel", {"Normal": normal}, exponent=5.0, base_reflect_fraction=0.02)
    mat = g.finish(base_color=g.mul(body, g.node("OneMinus", {"": fresnel})),  # 斜めから見るほど水の色が消え、反射が勝つ
                   normal=normal, roughness=w["roughness"], specular=0.25)     # specular 0.25 = 水の F0 0.02
    sea = spawn(unreal.StaticMeshActor, "DawnCape_Sea")
    comp = component(sea, unreal.StaticMeshComponent)
    comp.set_static_mesh(unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Plane"))
    comp.set_material(0, mat)
    sea.set_actor_scale3d(unreal.Vector(4000, 4000, 1))  # 100cm の板 → 4km


# ================================================================ 草

def build_grass_material(scene):
    """朝露の草。UV = (葉ごとの乱数, 根元0→先端1)。"""
    g = Graph("M_DawnCape_Grass", two_sided=True, tangent_space_normal=False, used_with_instanced_static_meshes=True)
    uv = g.node("TextureCoordinate", coordinate_index=0)
    tone, tip = g.mask(uv, "r"), g.mask(uv, "g")
    color = g.lerp("#43544a", "#7f8a6e", g.node("PerInstanceRandom"))
    color = g.mul(color, g.mul(g.lerp(0.34, 1.25, g.step(0.0, 0.9, tip)), g.lerp(0.78, 1.22, tone)))
    dew = g.step(0.55, 1.0, tip)
    wind = g.node("MaterialFunctionCall")
    function = unreal.EditorAssetLibrary.load_asset(WIND_FUNCTION)
    outputs = {"base_color": g.lerp(color, (0.34, 0.39, 0.40), g.mul(dew, 0.22)), "roughness": g.lerp(0.75, 0.4, dew),
               "ambient_occlusion": g.lerp(0.45, 1.0, tip), "normal": (0.0, 0.0, 1.0)}  # 上向きの法線で、細い葉のちらつきを防ぐ
    if function and wind.set_material_function(function):
        spec = scene["wind"]
        for pin, value in (("WindIntensity", spec["speed_mps"] * LOOK["grass_wind_per_mps"] * (1 + spec["gust_amount"])),
                           ("WindWeight", g.mul(tip, tip)), ("WindSpeed", 1.0)):
            g.connect(value, wind, pin)
        outputs["world_position_offset"] = wind
    else:
        warn(f"{WIND_FUNCTION} がない。草は揺れない")
    return g.finish(**outputs)


def build_grass(data):
    """1つの HierarchicalInstancedStaticMesh に全株を入れる。戻り値は株数。"""
    meshes = import_glb("grass_tuft", support_file("grass_tuft.glb"))
    if not meshes:
        warn("grass_tuft.glb を取り込めない。草を置かない")
        return 0
    material = build_grass_material(data["scene"])
    actor = spawn(unreal.Actor, "DawnCape_Grass")
    subobjects = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    params = unreal.AddNewSubobjectParams()
    setp(params, parent_handle=subobjects.k2_gather_subobject_data_for_instance(actor)[0], new_class=unreal.HierarchicalInstancedStaticMeshComponent)
    _, reason = subobjects.add_new_subobject(params)
    comp = component(actor, unreal.HierarchicalInstancedStaticMeshComponent)
    if comp is None:
        warn(f"草のコンポーネントを追加できない: {reason}")
        return 0
    comp.set_static_mesh(meshes[0])
    comp.set_material(0, material)
    comp.set_collision_enabled(unreal.CollisionEnabled.NO_COLLISION)
    setp(comp, cast_shadow=False)
    comp.set_cull_distances(*(int(d * 100) for d in LOOK["grass_cull_m"]))
    items = grass_instances(data)
    comp.add_instances([unreal.Transform(location=unreal.Vector(*p), rotation=unreal.Rotator(roll=0, pitch=0, yaw=yaw), scale=unreal.Vector(wide, wide, tall))
                        for p, yaw, wide, tall in items], False, True, False)
    return len(items)


# ================================================================ ランドマーク

def import_glb(name, path=None):
    """GLB を取り込み StaticMesh の一覧を返す。全パーツが同じ原点を持つので、同じ座標へ重ねれば元の形になる。"""
    folder = f"{GAME}/Assets/{name}"
    task = unreal.AssetImportTask()
    setp(task, filename=path or os.path.join(SCENE_DIR, "assets", f"{name}.glb"), destination_path=folder,
         automated=True, replace_existing=True, save=True)
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    loaded = [unreal.EditorAssetLibrary.load_asset(p) for p in sorted(unreal.EditorAssetLibrary.list_assets(folder, True))]
    return [a for a in loaded if isinstance(a, unreal.StaticMesh)]


def assign_materials(name, meshes, gltf, materials):
    """.glb の材質名（= マニフェストの材質 ID）のスロットへ CC0 PBR を割り当てる。ほかのスロットは .glb の材質のまま。"""
    found = set()
    for mesh in meshes:
        slots, changed = mesh.get_editor_property("static_materials"), False
        for i, slot in enumerate(slots):
            source = slot.get_editor_property("material_interface")
            names = [slot.get_editor_property("material_slot_name"), slot.get_editor_property("imported_material_slot_name"),
                     source.get_name() if source else ""]
            # 再取り込みでスロット名が失われた場合の保険。メッシュ名も「<アセット>_<材質ID>」になっている
            material_id = match_material(names + ([mesh.get_name()] if len(slots) == 1 else []), materials)
            if material_id:
                mesh.set_material(i, materials[material_id])
                found.add(material_id)
                changed = True
        if changed:
            unreal.EditorAssetLibrary.save_loaded_asset(mesh)
    missing = {m["name"] for m in gltf["materials"]} & set(materials) - found
    if missing:
        warn(f"{name}.glb の材質 {sorted(missing)} に対応するスロットがない。CC0 PBR を割り当てられない")


def place_meshes(meshes, label, location, yaw):
    """先頭のパーツを親、残りを子にして配置し、親を返す。"""
    parent = None
    for i, mesh in enumerate(meshes):
        actor = spawn(unreal.StaticMeshActor, label if i == 0 else f"{label}_part{i}", location, (0, 0, yaw))
        comp = component(actor, unreal.StaticMeshComponent)
        comp.set_mobility(unreal.ComponentMobility.MOVABLE)
        comp.set_static_mesh(mesh)
        if parent:
            attach(actor, parent)
        parent = parent or actor
    return parent


def attach(child, parent):
    keep = unreal.AttachmentRule.KEEP_WORLD
    child.attach_to_actor(parent, "", keep, keep, keep, False)


def place_placeholder(landmark, label, location, yaw):
    actor = place_meshes([unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube")], label + "_PLACEHOLDER", location, yaw)
    d = landmark["dimensions_m"]
    actor.set_actor_scale3d(unreal.Vector(d["width"], d["depth"], d["height"]))
    return actor


def build_landmarks(scene, cam, materials):
    """{landmark_id: {"mesh": actor, "light": actor, "beam": actor}}"""
    built, cache, gltfs = {}, {}, {}
    for m in scene["landmarks"]:
        name = os.path.splitext(os.path.basename(m["asset"]))[0]
        if name not in cache:
            exists = os.path.isfile(os.path.join(SCENE_DIR, m["asset"]))
            cache[name] = import_glb(name) if exists else []
            if cache[name]:
                gltfs[name] = read_glb(os.path.join(SCENE_DIR, m["asset"]))
                assign_materials(name, cache[name], gltfs[name], materials)
            if not cache[name]:
                warn(f"{m['asset']} が{'取り込めない' if exists else 'ない'}。寸法どおりの箱で代用する")
        label, entry = f"DawnCape_{m['id']}", {}
        spots = boardwalk_planks(m, cam) if "path_ref" in m else [(to_ue(m["position"]), yaw_to_ue(m["yaw_deg"]))]
        for i, (location, yaw) in enumerate(spots):
            tag = f"{label}_{i:03d}" if len(spots) > 1 else label
            actor = place_meshes(cache[name], tag, location, yaw) if cache[name] else place_placeholder(m, tag, location, yaw)
            if cache[name] and any(abs(k - 1) > 1e-3 for k in asset_scale(m, gltfs[name])):
                actor.set_actor_scale3d(unreal.Vector(*asset_scale(m, gltfs[name])))  # 子パーツも同じ原点なので親の拡縮で揃う
            entry.setdefault("mesh", actor)
        if "light" in m:
            entry.update(build_light(m, label, entry["mesh"]))
        built[m["id"]] = entry
    return built


def build_light(m, label, mesh):
    spec, out = m["light"], {}
    base = spec["relative_intensity"] * LOOK["candela_per_unit"]

    def light(cls, comp_cls, suffix, rotation, **extra):
        actor = spawn(cls, label + suffix, to_ue(spec["position"]), rotation)
        comp = component(actor, comp_cls)
        comp.set_mobility(unreal.ComponentMobility.MOVABLE)
        comp.set_light_color(linear(spec["color"]), True)
        setp(comp, intensity_units=unreal.LightUnits.CANDELAS, attenuation_radius=spec["range_m"] * 100.0, cast_shadows=False, **extra)
        if m["grounding"] == "floating":
            attach(actor, mesh)
        return actor

    out["light"] = light(unreal.PointLight, unreal.PointLightComponent, "_Light", (0, 0, 0), intensity=base,
                         source_radius=min(30.0, spec["halo_radius_m"] * 5), volumetric_scattering_intensity=2.0)
    if spec.get("animation", {}).get("type") == "rotating_beam":
        out["beam"] = light(unreal.SpotLight, unreal.SpotLightComponent, "_Beam", (0, 0, 0), intensity=base * LOOK["lighthouse_beam_ratio"],
                            inner_cone_angle=2.0, outer_cone_angle=6.0, volumetric_scattering_intensity=3.0)
    return out


# ================================================================ 空・霧・ポスト

def build_environment(scene):
    sky, fog, light, post = scene["sky"], scene["fog"], scene["lighting"], scene["post"]
    atmosphere = component(spawn(unreal.SkyAtmosphere, "DawnCape_SkyAtmosphere"), unreal.SkyAtmosphereComponent)
    setp(atmosphere, multi_scattering_factor=1.0, height_fog_contribution=0.0, sky_luminance_factor=linear(sky["horizon_glow_color"], 2.0))

    def directional(label, azimuth, elevation, **props):  # 光源の方位・高度 → 光の進む向き
        actor = spawn(unreal.DirectionalLight, label, (0, 0, 5000), (0, -elevation, direction_yaw(azimuth + 180)))
        comp = component(actor, unreal.DirectionalLightComponent)
        comp.set_mobility(unreal.ComponentMobility.MOVABLE)
        setp(comp, **props)
        return comp

    tod, key = scene["time_of_day"], light["key"]
    directional("DawnCape_TwilightSun", tod["sun_azimuth_deg"], tod["sun_elevation_deg"], intensity=LOOK["twilight_sun_lux"],
                atmosphere_sun_light=True, cast_shadows=False)
    directional("DawnCape_KeyLight", key["azimuth_deg"], key["elevation_deg"], intensity=key["relative_intensity"] * LOOK["key_lux_per_unit"],
                atmosphere_sun_light=False, cast_shadows=key["cast_shadows"]).set_light_color(linear(key["color"]), True)

    skylight = component(spawn(unreal.SkyLight, "DawnCape_SkyLight", (0, 0, 3000)), unreal.SkyLightComponent)
    skylight.set_mobility(unreal.ComponentMobility.MOVABLE)
    skylight.set_light_color(linear(light["ambient"]["sky_color"], 4.0))
    setp(skylight, real_time_capture=True, intensity=light["ambient"]["relative_intensity"] * LOOK["skylight_per_unit"],
         lower_hemisphere_is_black=False)

    fog_actor = spawn(unreal.ExponentialHeightFog, "DawnCape_HeightFog", (0, 0, fog["height_base_m"] * 100.0))
    setp(component(fog_actor, unreal.ExponentialHeightFogComponent),
         fog_density=fog_density(fog_visibility(scene, 0)), fog_height_falloff=fog_height_falloff(fog["height_falloff_per_m"]),
         fog_inscattering_luminance=linear(fog["color"], LOOK["fog_luminance"]),
         directional_inscattering_luminance=linear(fog["inscatter_color"], LOOK["fog_luminance"] * 0.5),
         directional_inscattering_exponent=3.0, directional_inscattering_start_distance=0.0,
         sky_atmosphere_ambient_contribution_color_scale=unreal.LinearColor(0, 0, 0, 1), fog_max_opacity=1.0, start_distance=0.0,
         enable_volumetric_fog=True, volumetric_fog_distance=LOOK["volumetric_distance_m"] * 100.0,
         volumetric_fog_extinction_scale=1.0, volumetric_fog_scattering_distribution=0.35)

    volume = spawn(unreal.PostProcessVolume, "DawnCape_Post")
    settings = unreal.PostProcessSettings()
    values = {
        "auto_exposure_method": unreal.AutoExposureMethod.AEM_MANUAL, "auto_exposure_bias": post["exposure_ev"],
        "auto_exposure_apply_physical_camera_exposure": False,
        "bloom_intensity": post["bloom_intensity"], "film_grain_intensity": post["grain_intensity"],
        "motion_blur_amount": 0.5 if post["motion_blur"] else 0.0, "vignette_intensity": 0.0, "tone_curve_amount": 1.0,
        "dynamic_global_illumination_method": unreal.DynamicGlobalIlluminationMethod.LUMEN,
        "reflection_method": unreal.ReflectionMethod.LUMEN,
        "lumen_scene_lighting_quality": 0.75, "lumen_final_gather_quality": 1.0,
    }
    if hasattr(unreal, "TonemappingMethod"):  # 旧版は既定の Filmic（ACES 近似）
        values["tonemapping_method"] = unreal.TonemappingMethod.STANDARD_ACES
    for name, value in values.items():
        setp(settings, **{f"override_{name}": True, name: value})
    setp(volume, settings=settings, unbound=True)
    return fog_actor


# ================================================================ Sequencer

def bake_keys(channel, values):
    """1フレーム1キー。整数フレームの値は必ずベイク値そのものになる。"""
    unit = getattr(unreal, "MovieSceneTimeUnit", None) or unreal.SequenceTimeUnit
    mode = unreal.MovieSceneKeyInterpolation.LINEAR
    for i, v in enumerate(values):
        channel.add_key(unreal.FrameNumber(i), float(v), 0.0, unit.DISPLAY_RATE, mode)
    if channel.get_num_keys() != len(values):
        raise RuntimeError(f"キー数 {channel.get_num_keys()} != {len(values)}")


def transform_track(binding, frames, columns):
    """columns = [X, Y, Z, Roll, Pitch, Yaw] の各フレーム値。None の列は 0 固定。"""
    section = binding.add_track(unreal.MovieScene3DTransformTrack).add_section()
    section.set_range(0, frames)
    channels = section.get_all_channels()
    for channel, values in zip(channels[:6], columns):
        if values is None:
            channel.set_default(0.0)
        elif isinstance(values, float):
            channel.set_default(values)
        else:
            bake_keys(channel, values)
    for channel in channels[6:9]:
        channel.set_default(1.0)


def float_track(binding, frames, name, values):
    track = binding.add_track(unreal.MovieSceneFloatTrack)
    track.set_property_name_and_path(name, name)
    section = track.add_section()
    section.set_range(0, frames)
    bake_keys(section.get_all_channels()[0], values)


def build_sequence(scene, cam, landmarks, fog_actor):
    n, fps = scene["total_frames"], scene["fps"]
    baked = bake_camera(scene, cam)
    seq = create_asset("LS_DawnCape", f"{GAME}/Cinematics", unreal.LevelSequence, unreal.LevelSequenceFactoryNew())
    seq.set_display_rate(unreal.FrameRate(fps, 1))
    seq.set_playback_start(0)
    seq.set_playback_end(n)

    camera = spawn(unreal.CineCameraActor, "DawnCape_Camera", [baked[k][0] for k in "xyz"],
                   [baked[k][0] for k in ("roll", "pitch", "yaw")])
    comp = component(camera, unreal.CineCameraComponent)
    filmback = unreal.CameraFilmbackSettings()
    setp(filmback, sensor_width=SENSOR_WIDTH_MM, sensor_height=SENSOR_WIDTH_MM / cam.spec["aspect"])
    lens = unreal.CameraLensSettings()
    setp(lens, min_focal_length=4.0, max_focal_length=200.0, min_f_stop=1.2, max_f_stop=22.0, squeeze_factor=1.0)
    focus = unreal.CameraFocusSettings()
    setp(focus, focus_method=unreal.CameraFocusMethod.DISABLE)
    setp(comp, filmback=filmback, lens_settings=lens, focus_settings=focus, constrain_aspect_ratio=True,
         current_focal_length=baked["focal_mm"][0])

    binding = seq.add_possessable(camera)
    transform_track(binding, n, [baked[k] for k in ("x", "y", "z", "roll", "pitch", "yaw")])
    float_track(seq.add_possessable(comp), n, "CurrentFocalLength", baked["focal_mm"])
    cut = seq.add_track(unreal.MovieSceneCameraCutTrack).add_section()
    cut.set_range(0, n)
    cut.set_camera_binding_id(seq.get_binding_id(binding))

    seq.add_possessable(fog_actor)
    float_track(seq.add_possessable(component(fog_actor, unreal.ExponentialHeightFogComponent)), n, "FogDensity", baked["fog_density"])

    times = [i / fps for i in range(n)]
    for m in scene["landmarks"]:
        entry = landmarks[m["id"]]
        if "bob" in m:
            path = [to_ue([p + d for p, d in zip(m["position"], float_offset(m, t))]) for t in times]
            transform_track(seq.add_possessable(entry["mesh"]), n, [[p[k] for p in path] for k in range(3)] + [None, None, yaw_to_ue(m["yaw_deg"])])
        if "light" in entry:
            base = m["light"]["relative_intensity"] * LOOK["candela_per_unit"]
            seq.add_possessable(entry["light"])
            float_track(seq.add_possessable(component(entry["light"], unreal.PointLightComponent)), n, "Intensity",
                        [base * light_level(m, t) for t in times])
        if "beam" in entry:
            period, start = m["light"]["animation"]["period_sec"], direction_yaw(m["yaw_deg"])
            x, y, z = to_ue(m["light"]["position"])
            transform_track(seq.add_possessable(entry["beam"]), n, [x, y, z, None, None, [start + 360 * t / period for t in times]])
    unreal.EditorAssetLibrary.save_loaded_asset(seq)
    return f"{GAME}/Cinematics/LS_DawnCape"


# ================================================================ Movie Render Queue

def build_render_queue(scene, map_path, seq_path, fmt, temporal):
    queue = unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem).get_queue()
    for old in list(queue.get_jobs()):
        if old.get_editor_property("job_name") == "DawnCape":
            queue.delete_job(old)
    job = queue.allocate_new_job(unreal.MoviePipelineExecutorJob)
    setp(job, job_name="DawnCape", map=unreal.SoftObjectPath(f"{map_path}.DawnCape"), sequence=unreal.SoftObjectPath(f"{seq_path}.LS_DawnCape"))
    config = job.get_configuration()

    def setting(cls_name, **props):
        s = config.find_or_add_setting_by_class(getattr(unreal, cls_name))
        setp(s, **props)
        return s

    setting("MoviePipelineDeferredPassBase")
    if fmt == "prores" and not hasattr(unreal, "MoviePipelineAppleProResOutput"):
        warn("この環境の MRQ に ProRes 出力がない（macOS は非対応）。EXR 16bit で出力する")
        fmt = "exr"
    if fmt == "prores":
        setting("MoviePipelineAppleProResOutput", codec=unreal.AppleProResEncoderCodec.PRO_RES_422HQ, include_audio=False)
    else:
        setting({"exr": "MoviePipelineImageSequenceOutput_EXR", "png": "MoviePipelineImageSequenceOutput_PNG"}[fmt])
    setting("MoviePipelineOutputSetting", output_directory=unreal.DirectoryPath(os.path.join(OUTPUT_DIR, fmt)),
            file_name_format="dawn_cape.{frame_number}", output_resolution=unreal.IntPoint(1920, 1080),
            use_custom_frame_rate=True, output_frame_rate=unreal.FrameRate(scene["fps"], 1), zero_pad_frame_numbers=4,
            override_existing_output=True, use_custom_playback_range=False)
    setting("MoviePipelineAntiAliasingSetting", spatial_sample_count=1, temporal_sample_count=temporal, override_anti_aliasing=True,
            anti_aliasing_method=unreal.AntiAliasingMethod.AAM_TSR, engine_warm_up_count=64, render_warm_up_count=32, render_warm_up_frames=True)
    setting("MoviePipelineCameraSetting", shutter_timing=unreal.MoviePipelineShutterTiming.FRAME_OPEN)
    cvars = setting("MoviePipelineConsoleVariableSetting")
    for name, value in (("r.VolumetricFog.GridPixelSize", 8), ("r.VolumetricFog.GridSizeZ", 96), ("r.Lumen.HardwareRayTracing", 0),
                        ("r.ScreenPercentage", 100), ("r.MotionBlurQuality", 0)):
        cvars.add_or_update_console_variable(name, float(value))
    unreal.MoviePipelineEditorLibrary.export_config_to_asset(config, f"{GAME}/Cinematics", "MRQ_DawnCape_1080p30", True)
    return job


# ================================================================ 実行

def build(fmt="exr", temporal=8, render=False, grass=True):
    data = load_data()
    scene, cam = data["scene"], data["cam"]
    del _warnings[:]
    map_path = open_level()
    pbr = import_pbr(data["manifest"])
    ready = configure_landscape(data["landscape"], build_landscape_material(data["landscape"], data["manifest"], pbr))
    build_water(scene, *import_water_textures())
    landmarks = build_landmarks(scene, cam, build_landmark_materials(pbr))
    tufts = build_grass(data) if grass else 0
    fog_actor = build_environment(scene)
    seq_path = build_sequence(scene, cam, landmarks, fog_actor)
    unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).save_current_level()
    build_render_queue(scene, map_path, seq_path, fmt, temporal)
    unreal.log(f"[DawnCape] 完了: CC0 PBR {len(pbr)} 材質 / ランドマーク {len(landmarks)} / 草 {tufts} 株 / {scene['total_frames']} フレーム / 警告 {len(_warnings)} 件")
    if render and not ready:
        warn("Landscape がないためレンダリングを開始しない")
    elif render:
        unreal.get_editor_subsystem(unreal.MoviePipelineQueueSubsystem).render_queue_with_executor(unreal.MoviePipelinePIEExecutor)
    return ready


def summary():
    data = load_data()
    baked = bake_camera(data["scene"], data["cam"])
    print("UE の外で実行中。計算結果の確認のみ:")
    for i in (0, 1200, 2400, 3149):
        print(f"  frame {i:4d}: " + ", ".join(f"{k}={v[i]:.3f}" for k, v in baked.items()))
    plank = next(m for m in data["scene"]["landmarks"] if "path_ref" in m)
    print(f"  踏板 {len(boardwalk_planks(plank, data['cam']))} 枚 / Landscape {data['landscape']['location_cm']} scale {data['landscape']['scale']}")
    print(f"  CC0 PBR {len(data['manifest']['materials'])} 材質 / テクスチャ {len(texture_sources(data['manifest']))} 枚 / 草 {len(grass_instances(data))} 株")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--no-grass", action="store_true", help="草を置かない")
    ap.add_argument("--format", choices=("exr", "png", "prores"), default="exr")
    ap.add_argument("--temporal", type=int, choices=range(4, 9), default=8)
    args = ap.parse_args()
    if unreal is None:
        summary()
    else:
        build(args.format, args.temporal, args.render, not args.no_grass)


if __name__ == "__main__":
    main()
