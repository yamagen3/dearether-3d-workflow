"""共通ユーティリティ（標準ライブラリのみ）: JSON入出力 / JSON Schema検証 / PNG入出力 / カメラパス補間。

カメラパスの補間・二足接地・足元の地表判定の規則はここが参照実装。Three.js / UE5 側も同じ式を使うこと。
"""
import json
import math
import random
import re
import struct
import zlib
from bisect import bisect_right


# ---------------------------------------------------------------- JSON

def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump_json(value, path, width=170):
    """短い要素は1行に畳む、差分の読みやすい整形で書き出す。"""
    def render(v, indent):
        flat = json.dumps(v, ensure_ascii=False)
        if not isinstance(v, (dict, list)) or not v or len(flat) + indent <= width and indent > 0:
            return flat
        pad = " " * (indent + 2)
        if isinstance(v, dict):
            body = [f"{pad}{json.dumps(k, ensure_ascii=False)}: {render(x, indent + 2)}" for k, x in v.items()]
            return "{\n" + ",\n".join(body) + "\n" + " " * indent + "}"
        return "[\n" + ",\n".join(pad + render(x, indent + 2) for x in v) + "\n" + " " * indent + "]"

    with open(path, "w", encoding="utf-8") as f:
        f.write(render(value, 0) + "\n")


# ---------------------------------------------------------------- JSON Schema (使用するサブセット)

_ANNOTATIONS = {"$schema", "$id", "$defs", "title", "description", "default", "examples"}
_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: not isinstance(v, bool) and (isinstance(v, int) or isinstance(v, float) and v.is_integer()),
}


def validate_schema(value, schema, root=None, path="$"):
    """エラー文字列のリストを返す。未対応キーワードは黙って通さず例外にする。"""
    root = root or schema
    errors = []
    for key, rule in schema.items():
        if key in _ANNOTATIONS:
            continue
        if key == "$ref":
            node = root
            for part in rule.lstrip("#/").split("/"):
                node = node[part]
            errors += validate_schema(value, node, root, path)
        elif key == "type":
            kinds = rule if isinstance(rule, list) else [rule]
            if not any(_TYPES[k](value) for k in kinds):
                return errors + [f"{path}: 型が {rule} ではない ({value!r:.60})"]
        elif key == "enum":
            if value not in rule:
                errors.append(f"{path}: {value!r} は {rule} に含まれない")
        elif key == "const":
            if value != rule:
                errors.append(f"{path}: {value!r} != {rule!r}")
        elif key == "required":
            if isinstance(value, dict):
                errors += [f"{path}: 必須キー '{k}' がない" for k in rule if k not in value]
        elif key == "properties":
            if isinstance(value, dict):
                for k, sub in rule.items():
                    if k in value:
                        errors += validate_schema(value[k], sub, root, f"{path}.{k}")
        elif key == "additionalProperties":
            if isinstance(value, dict):
                for k in value:
                    if k in schema.get("properties", {}):
                        continue
                    if rule is False:
                        errors.append(f"{path}: 未定義のキー '{k}'")
                    elif isinstance(rule, dict):
                        errors += validate_schema(value[k], rule, root, f"{path}.{k}")
        elif key == "items":
            if isinstance(value, list):
                for i, x in enumerate(value):
                    errors += validate_schema(x, rule, root, f"{path}[{i}]")
        elif key == "oneOf":
            hits = sum(not validate_schema(value, sub, root, path) for sub in rule)
            if hits != 1:
                errors.append(f"{path}: oneOf に一致した数が {hits}（1であるべき）")
        elif key in ("minItems", "maxItems"):
            if isinstance(value, list) and (len(value) < rule if key == "minItems" else len(value) > rule):
                errors.append(f"{path}: 要素数 {len(value)} が {key}={rule} に違反")
        elif key in ("minimum", "maximum", "exclusiveMinimum"):
            if _TYPES["number"](value):
                bad = {"minimum": value < rule, "maximum": value > rule, "exclusiveMinimum": value <= rule}[key]
                if bad:
                    errors.append(f"{path}: {value} が {key}={rule} に違反")
        elif key == "pattern":
            if isinstance(value, str) and not re.search(rule, value):
                errors.append(f"{path}: {value!r} が pattern {rule} に不一致")
        else:
            raise NotImplementedError(f"未対応の JSON Schema キーワード: {key} ({path})")
    return errors


# ---------------------------------------------------------------- PNG

def write_png(path, width, height, rows, bit_depth, rgb=False):
    """rows: 1行ごとの bytes（16bitはビッグエンディアン）。"""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    raw = b"".join(b"\0" + bytes(r) for r in rows)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bit_depth, 2 if rgb else 0, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(raw, 9)))
        f.write(chunk(b"IEND", b""))


def read_gray_png(path):
    """8/16bit グレースケール PNG を (width, height, bit_depth, 行優先の値リスト) で返す。"""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"PNGではない: {path}")
    pos, idat, header = 8, b"", None
    while pos < len(data):
        size, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + size]
        if struct.unpack(">I", data[pos + 8 + size:pos + 12 + size])[0] != zlib.crc32(tag + body):
            raise ValueError(f"CRC不一致: {path}")
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat += body
        pos += 12 + size
    w, h, depth, color, _, _, interlace = header
    if color != 0 or depth not in (8, 16) or interlace:
        raise ValueError(f"8/16bit 非インターレースのグレースケールではない: {path}")
    raw, bpp = zlib.decompress(idat), depth // 8
    stride, prev, out = w * bpp, bytearray(w * bpp), bytearray()
    for r in range(h):
        kind = raw[r * (stride + 1)]
        line = bytearray(raw[r * (stride + 1) + 1:(r + 1) * (stride + 1)])
        if kind:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                if kind == 1:
                    p = a
                elif kind == 2:
                    p = b
                elif kind == 3:
                    p = (a + b) // 2
                else:
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    p = a if pa <= pb and pa <= pc else b if pb <= pc else c
                line[i] = (line[i] + p) & 255
        out += line
        prev = line
    values = list(out) if depth == 8 else list(struct.unpack(f">{w * h}H", bytes(out)))
    return w, h, depth, values


# ---------------------------------------------------------------- 数学

def smoothstep(a, b, x):
    u = min(1.0, max(0.0, (x - a) / (b - a)))
    return u * u * (3 - 2 * u)


def curve(keys, x):
    """[[x, y], ...] の区分線形補間（端は保持）。"""
    if x <= keys[0][0]:
        return keys[0][1]
    for (x0, y0), (x1, y1) in zip(keys, keys[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return keys[-1][1]


# ---------------------------------------------------------------- カメラパス

class CameraPath:
    """キーフレーム列の 3次エルミート補間 (interpolation = "cubic_hermite_finite_difference")。

    接線 m_i = (p[i+1]-p[i-1]) / (t[i+1]-t[i-1])、両端は片側差分、hold=true のキーは 0。
    """

    def __init__(self, spec):
        self.spec = spec
        self.keys = spec["keyframes"]
        self.times = [k["t"] for k in self.keys]
        self.channels = {}
        rows = {
            "x": [k["position"][0] for k in self.keys], "y": [k["position"][1] for k in self.keys],
            "z": [k["position"][2] for k in self.keys], "ground_y": [k["ground_y"] for k in self.keys],
            "tx": [k["target"][0] for k in self.keys], "ty": [k["target"][1] for k in self.keys],
            "tz": [k["target"][2] for k in self.keys], "fov": [k["fov_deg"] for k in self.keys],
            "bob": [k["head_bob_intensity"] for k in self.keys],
        }
        n = len(self.keys)
        for name, v in rows.items():
            tangents = []
            for i in range(n):
                a, b = max(0, i - 1), min(n - 1, i + 1)
                held = self.keys[i].get("hold", False)
                tangents.append(0.0 if held else (v[b] - v[a]) / (self.times[b] - self.times[a]))
            self.channels[name] = (v, tangents)

    def _segment(self, t):
        t = min(self.times[-1], max(self.times[0], t))
        i = min(len(self.times) - 2, bisect_right(self.times, t) - 1)
        dt = self.times[i + 1] - self.times[i]
        return i, dt, (t - self.times[i]) / dt

    def sample(self, name, t):
        i, dt, u = self._segment(t)
        v, m = self.channels[name]
        u2, u3 = u * u, u * u * u
        return ((2 * u3 - 3 * u2 + 1) * v[i] + (u3 - 2 * u2 + u) * dt * m[i]
                + (3 * u2 - 2 * u3) * v[i + 1] + (u3 - u2) * dt * m[i + 1])

    def rate(self, name, t):
        i, dt, u = self._segment(t)
        v, m = self.channels[name]
        return ((6 * u * u - 6 * u) * (v[i] - v[i + 1]) / dt
                + (3 * u * u - 4 * u + 1) * m[i] + (3 * u * u - 2 * u) * m[i + 1])

    def eye(self, t):
        return tuple(self.sample(c, t) for c in "xyz")

    def target(self, t):
        return tuple(self.sample(c, t) for c in ("tx", "ty", "tz"))

    def speed(self, t):
        """水平歩行速度 (m/s)。"""
        return math.hypot(self.rate("x", t), self.rate("z", t))

    def yaw_deg(self, t):
        """北(-Z)=0、東(+X)=90 の方位角。"""
        e, g = self.eye(t), self.target(t)
        return math.degrees(math.atan2(g[0] - e[0], -(g[2] - e[2])))

    def surface_id(self, t):
        """地形生成で歩行帯を塗り分けるための時間割り。足音の地表はこれを使わず、着地座標から FootGround で決める。"""
        for seg in self.spec["surface_segments"]:
            if t < seg["t_end"]:
                return seg["surface_id"]
        return self.spec["surface_segments"][-1]["surface_id"]

    def heading(self, t):
        """水平の進行単位ベクトル (x, z)。停止中は、止まる直前に歩いていた向きを保つ。"""
        t = min(t, self.times[-1])
        while t > 0 and self.speed(t) < 0.05:
            t -= 1 / 60
        rx, rz = self.rate("x", max(0.0, t)), self.rate("z", max(0.0, t))
        n = math.hypot(rx, rz)
        return rx / n, rz / n

    def step_times(self):
        """[(着地時刻, 強さ)]。位相 = first_phase + ∫ speed / step_length dt が整数を跨ぐ時刻が着地。"""
        g = self.spec["footsteps"]["generation"]
        rng = random.Random(g["seed"])
        base, gain = g["step_length_base_m"], g["step_length_per_mps"]
        dt, phase, out = 1 / 240, g["first_phase"], []
        for i in range(int(round(g["stop_time"] / dt))):
            t = (i + 0.5) * dt
            v = self.speed(t)
            if v < g["min_speed_mps"]:
                continue
            phase += v / (base + gain * v) * dt
            if phase >= 1:
                phase -= 1
                jitter = (rng.random() * 2 - 1) * g["intensity_jitter"]
                out.append((round(t, 3), round(min(1.0, max(0.0, curve(g["intensity_by_speed"], v) + jitter)), 3)))
        return out + [(g["settle_step"]["t"], g["settle_step"]["intensity"])]

    def foot_target(self, t, foot, lead, ground):
        """時刻 t に foot が着く位置 [x, y, z]。体幹から左右へ stance_half_width_m、進行方向へ lead (m)。"""
        fx, fz = self.heading(t)
        side = self.spec["footsteps"]["generation"]["stance_half_width_m"] * (-1 if foot == "left" else 1)
        x = round(self.sample("x", t) - fz * side + fx * lead, 3)  # 右 = (-fz, fx)
        z = round(self.sample("z", t) + fx * side + fz * lead, 3)
        return [x, round(ground.at(x, z)["y"], 3), z]

    def footsteps(self, ground):
        """二足接地モデル。左右の足が別々の現在地を持ち、1歩ごとに踏み出した足だけが次の着地点へ移る。

        軸足は前回の着地点から動かない。地表は時刻ではなく、着地点の座標 (x, z) を ground (FootGround) に問い合わせて決める。
        """
        g = self.spec["footsteps"]["generation"]
        feet = {f: self.foot_target(0.0, f, 0.0, ground) for f in ("left", "right")}  # t=0 は両足を揃えて立つ
        foot, events = g["first_foot"], []
        for t, intensity in self.step_times():
            pivot = "right" if foot == "left" else "left"
            before, feet[foot] = feet[foot], self.foot_target(t, foot, g["lead_offset_m"], ground)
            here = ground.at(feet[foot][0], feet[foot][2])
            events.append({
                "t": t, "foot": foot, "pivot_foot": pivot, "landing_pos": list(feet[foot]), "pivot_pos": list(feet[pivot]),
                "left_foot_pos": list(feet["left"]), "right_foot_pos": list(feet["right"]),
                "surface_id": here["surface_id"], "surface": here["surface"], "surface_weights": here["surface_weights"],
                "on_boardwalk": here["on_boardwalk"], "intensity": intensity,
                "stride_m": round(math.hypot(feet[foot][0] - before[0], feet[foot][2] - before[2]), 3),
            })
            foot = pivot
        return events


# ---------------------------------------------------------------- 足元の地表

class FootGround:
    """座標 (x, z) の足元の地表。描画 (terrain.js / landmarks.js) と同じ順で決める: 木道の踏板 → surface_map → 急斜面の岩。

    terrain は height(x, z)・half・cell・n・surface を持つ generate_terrain.Terrain。names は {surface_id: 名称}。
    """
    DECK_TAIL_M = 0.9  # 停止位置から先へ延ばす長さ。landmarks.js の layBoardwalk と同じ
    WATER, ROCK, GRAVEL, WOOD = 0, 1, 3, 4

    def __init__(self, cam, terrain, boardwalk, names):
        self.terrain, self.names = terrain, names
        ref = boardwalk["path_ref"]
        self.half_width, t0, t1 = ref["width_m"] / 2, ref["t_start"], ref["t_end"]
        count = int(round((t1 - t0) / 0.05))
        line = [tuple(cam.sample(c, t0 + (t1 - t0) * i / count) for c in ("x", "z", "ground_y")) for i in range(count + 1)]
        (ax, az), (bx, bz, by) = (cam.sample("x", t1 - 1.2), cam.sample("z", t1 - 1.2)), line[-1]
        n = math.hypot(bx - ax, bz - az)
        line.append((bx + (bx - ax) / n * self.DECK_TAIL_M, bz + (bz - az) / n * self.DECK_TAIL_M, by))
        self.deck = [(a, b) for a, b in zip(line, line[1:]) if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-6]

    def deck_y(self, x, z):
        """踏板の上ならその上面の標高、外なら None。始端・終端は中心線に直角に切れる。"""
        best = None
        for i, (a, b) in enumerate(self.deck):
            dx, dz = b[0] - a[0], b[1] - a[1]
            raw = ((x - a[0]) * dx + (z - a[1]) * dz) / (dx * dx + dz * dz)
            u = min(1.0, max(0.0, raw))
            d = math.hypot(x - a[0] - u * dx, z - a[1] - u * dz)
            if best is None or d < best[0]:
                beyond = i == 0 and raw < 0 or i == len(self.deck) - 1 and raw > 1
                best = (d, beyond, a[2] + (b[2] - a[2]) * u)
        return None if best[1] or best[0] > self.half_width else best[2]

    def map_weights(self, x, z):
        """surface_map の周囲 2x2 を双線形補間した {surface_id: 重み}。水面下は描画と同じく砂利とみなす。"""
        m = self.terrain
        fx = min(m.n - 1.0, max(0.0, (x + m.half) / m.cell))
        fz = min(m.n - 1.0, max(0.0, (z + m.half) / m.cell))
        c, r = min(m.n - 2, int(fx)), min(m.n - 2, int(fz))
        u, v, w = fx - c, fz - r, dict.fromkeys(range(1, 5), 0.0)
        for j, i, k in ((0, 0, (1 - u) * (1 - v)), (0, 1, u * (1 - v)), (1, 0, (1 - u) * v), (1, 1, u * v)):
            w[m.surface[(r + j) * m.n + c + i] or self.GRAVEL] += k
        return w

    def normal_y(self, x, z):
        h, d = self.terrain.height, self.terrain.cell
        return 2 * d / math.hypot(h(x - d, z) - h(x + d, z), 2 * d, h(x, z - d) - h(x, z + d))

    def at(self, x, z):
        deck = self.deck_y(x, z)
        if deck is not None:
            w, y = {self.WOOD: 1.0}, deck
        else:
            w, y = self.map_weights(x, z), self.terrain.height(x, z)
            steep = smoothstep(0.86, 0.68, self.normal_y(x, z)) * (1 - w[self.WOOD])
            w = {k: v * (1 - steep) + (steep if k == self.ROCK else 0.0) for k, v in w.items()}
        main = max(sorted(w), key=lambda k: w[k])
        w = {k: round(v, 3) for k, v in w.items() if k != main and round(v, 3) > 0}
        w[main] = round(1.0 - sum(w.values()), 3)
        return {"y": y, "surface_id": main, "surface": self.names[main], "on_boardwalk": deck is not None,
                "surface_weights": {str(k): w[k] for k in sorted(w)}}
