#!/usr/bin/env python3
"""共通音響レンダラー: audio_system.json + camera_path.json → 48kHz/24bit ステレオ WAV（標準ライブラリのみ・決定論的）。

  python3 tools/render_audio.py --synth-fallback                      # 仮音だけで全編プレビュー
  python3 tools/render_audio.py --audio-root <library/originals>      # 実素材（スロット不足なら停止）
  python3 tools/render_audio.py --audio-root <...> --synth-fallback   # 不足スロットだけ仮音で補う
  python3 tools/render_audio.py --verify out.wav                      # 既存 WAV の検査
  python3 tools/render_audio.py --self-test                           # 単体テスト

仮音も「合成したクリップ」として実素材と同じミキサーを通るので、素材を差し替えても配置・同期は変わらない。

audio_system.json に明記のない点の解釈:
- 音量の基準: 環境音/BGM はクリップ全体の K特性ラウドネス、ワンショットは最大の短時間 K特性 RMS を 0dB に正規化して
  から *_gain_db を掛ける（素材ごとの録音レベル差を消す）。
- smoothing_sec は 1次遅れの時定数。距離減衰は ref/max(ref,d) で、max_m の 75%〜100% で 0 へ絞る。
- パンはカメラの視線方位に対する音源の左右。足音は、着地した足の座標 (landing_pos) のカメラから見た横ずれで決める。
- 足音の地表は events[].surface_weights（着地点の座標で判定済み）に従う。境界上では上位2つの地表を、
  重みの平方根の比（等パワー）で重ねる。どちらもアタックを同じ時刻に揃える。
- 足音は「聴覚アタック中心」（短時間エネルギーの主ピークから -3dB まで遡った点）を events[].t に合わせる。
  timing_jitter_ms は映像との同期を優先して ±4ms に制限する。1スライスは必ず1歩で、2打目は手前で切る。
"""
import argparse
import hashlib
import json
import math
import multiprocessing
import os
import random
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from array import array
from concurrent.futures import ThreadPoolExecutor
from itertools import accumulate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from pipeline_common import CameraPath, curve, load_json, smoothstep  # noqa: E402

CONTROL_HZ = 100             # 音量・フィルタ係数の更新周期
FOOT_PAN_PER_M = 1.5         # 着地点がカメラの正面から左右へ 1m ずれるごとのパン量
FOOT_PAN_MAX = 0.45          # 足音のパンの上限（足元の音なので片側へ振り切らない）
BLEND_MIN_WEIGHT = 0.22      # 2番目の地表の重みがこれ以上なら、2種類の足音を重ねる
POINT_PAN = 0.75             # 点音源・面音源の最大パン量
MAX_CREST_DB = 12.0          # 正規化後のワンショットのピーク上限（基準比）
BED_CLIP_MAX_SEC = 60.0      # 環境音1ファイルから使う最大長
PREROLL_SEC = 0.040          # 切り出しでアタックの前に残す最大長（この範囲で最も静かな点から始める）
STEP_MAX_SEC = 0.45          # アタックから数えた1歩の最大長
ATTACK_MAX_SEC = 0.025       # アタック中心から主ピークまでの上限
JITTER_MAX_MS = 4.0          # 着地時刻のゆらぎの上限
SECOND_HIT_SEC = 0.120       # 主ピークからこれ以降に
SECOND_HIT_RATIO = 0.32      # 振幅でこの割合以上の音があれば2打目とみなす
RAW_PEAK_WITHIN_SEC = 0.025  # 波形そのものの最大振幅と主ピークのずれの上限
STEP_MIN_TAIL_SEC = 0.16     # 2打目の手前で切った結果、主ピーク後がこれより短いスライスは使わない
ACCENT_MAX_SEC = 0.45        # 足音に重ねる軋みの最大長
SYNC_LIMITS_MS = (15.0, 25.0, 35.0)  # 足音ステムの実ピークと着地時刻の差（中央値 / P95 / 最大）
SYNC_SECOND_HIT_RATIO = 0.35  # 足音ステムで2重打ちと判定する振幅比
MAX_SLICES_PER_FILE = 16
MIN_STEP_SNR_DB = 14.0       # 連続録音で、暗騒音との差がこれ未満の着地は使わない
WAV_EXT = (".wav", ".wave")
STEP_TAIL_DROP_DB = 6.0      # スライス末尾が最大部よりこれだけ下がっていなければ、余韻が途中で切れている
STEP_MAX_DEFICIT_DB = 8.0    # ピーク上限のせいで基準音量にこれ以上届かないスライスは、歩ごとの音量がばらつく
MIN_CLEAN_SHOTS = 6          # 良いスライスがこれ未満のスロットでは選別しない
BED_HIGHPASS_HZ = 35         # 環境音の DC・超低域（風吹かれ）を落とす
CONVERTIBLE_EXT = (".flac", ".aif", ".aiff")


def db(x):
    return 10.0 ** (x / 20.0)


def to_db(x):
    return 20.0 * math.log10(x) if x > 1e-12 else -240.0


def rng_for(*parts):
    return random.Random("/".join(str(p) for p in parts))


# ================================================================ WAV 入出力

def read_wav(path, max_sec=None):
    """PCM 16/24/32bit・float32（EXTENSIBLE 含む）を読み、(sample_rate, [ch ごとの array('f')], bits) を返す。"""
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:] != b"WAVE":
            raise ValueError("RIFF/WAVE ではない")
        fmt = None
        while True:
            h = f.read(8)
            if len(h) < 8:
                raise ValueError("fmt / data チャンクがない")
            tag, size = struct.unpack("<4sI", h)
            if tag == b"fmt ":
                body = f.read(size + (size & 1))
                code, ch, sr, _, align, bits = struct.unpack("<HHIIHH", body[:16])
                if code == 0xFFFE and size >= 26:
                    code = struct.unpack("<H", body[24:26])[0]
                fmt = (code, ch, sr, align, bits)
            elif tag == b"data":
                if fmt is None:
                    raise ValueError("data が fmt より前にある")
                code, ch, sr, align, bits = fmt
                if (code, bits) not in ((1, 16), (1, 24), (1, 32), (3, 32)) or not ch or align != ch * bits // 8:
                    raise ValueError(f"未対応の形式 (code={code}, {bits}bit, {ch}ch)")
                if max_sec is not None:
                    size = min(size, int(max_sec * sr) * align)
                data = f.read(size)
                break
            else:
                f.seek(size + (size & 1), 1)
    n = len(data) // align
    data = data[:n * align]
    if not n:
        raise ValueError("音声データが空")
    if code == 3:
        flat = array("f", data)
        scale = 1.0
    elif bits == 16:
        flat, scale = array("h", data), 1 / 32768
    elif bits == 32:
        flat, scale = array("i", data), 1 / 2147483648
    else:
        flat, scale = unpack24(data), 1 / 2147483648
    if sys.byteorder == "big" and bits != 24:
        flat.byteswap()
    return sr, [array("f", [v * scale for v in flat[c::ch]]) for c in range(ch)], bits


def unpack24(data):
    """24bit LE → 上位詰め 32bit 整数の array。"""
    wide = bytearray(len(data) // 3 * 4)
    wide[1::4], wide[2::4], wide[3::4] = data[0::3], data[1::3], data[2::3]
    out = array("i", bytes(wide))
    if sys.byteorder == "big":
        out.byteswap()
    return out


def write_wav24(path, sr, left, right):
    """範囲外は飽和させ、その標本数を返す（0 であることを呼び出し側が確認する）。書き終えてから置き換える。"""
    top, n, clipped = 8388607, len(left), 0
    packed = bytearray(n * 6)
    for c, chan in enumerate((left, right)):
        ints = [round(v * 8388608.0) for v in chan]
        if max(ints, default=0) > top or min(ints, default=0) < -top - 1:
            clipped += sum(not -top - 1 <= v <= top for v in ints)
            ints = [min(top, max(-top - 1, v)) for v in ints]
        a = array("i", ints)
        if sys.byteorder == "big":
            a.byteswap()
        raw = a.tobytes()
        for b in range(3):
            packed[c * 3 + b::6] = raw[b::4]
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(packed), b"WAVE", b"fmt ", 16,
                                1, 2, sr, sr * 6, 6, 24, b"data", len(packed)))
            f.write(packed)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return clipped


# ================================================================ DSP 基本

def one_pole(x, a):
    y, out = 0.0, array("f", bytes(4 * len(x)))
    for i, v in enumerate(x):
        y += a * (v - y)
        out[i] = y
    return out


def pole_coef(hz, sr):
    return 1.0 - math.exp(-2.0 * math.pi * min(hz, 0.45 * sr) / sr)


def biquad(x, c):
    b0, b1, b2, a1, a2 = c
    z1 = z2 = 0.0
    out = array("f", bytes(4 * len(x)))
    for i, v in enumerate(x):
        y = b0 * v + z1
        z1 = b1 * v - a1 * y + z2
        z2 = b2 * v - a2 * y
        out[i] = y
    return out


def filter_coefs(kind, hz, sr, q=0.7071):
    w = 2 * math.pi * min(hz, 0.45 * sr) / sr
    s, c = math.sin(w), math.cos(w)
    al = s / (2 * q)
    a0 = 1 + al
    if kind == "low":
        b = ((1 - c) / 2, 1 - c, (1 - c) / 2)
    elif kind == "high":
        b = ((1 + c) / 2, -(1 + c), (1 + c) / 2)
    else:  # band（中心 0dB）
        b = (al, 0.0, -al)
    return b[0] / a0, b[1] / a0, b[2] / a0, -2 * c / a0, (1 - al) / a0


def k_coefs(sr):
    """BS.1770 の K特性（任意サンプルレート）。"""
    k = math.tan(math.pi * 1681.974450955533 / sr)
    q, vh = 0.7071752369554196, 10 ** (3.999843853973347 / 20)
    vb = vh ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    shelf = ((vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
             2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0)
    k, q = math.tan(math.pi * 38.13547087602444 / sr), 0.5003270373238773
    a0 = 1 + k / q + k * k
    return shelf, (1.0, -2.0, 1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0)


def k_energy(x, sr, block_sec=0.1):
    """K特性フィルタ後の二乗平均を block_sec ごとに返す。"""
    (b0, b1, b2, a1, a2), (_, _, _, c1, c2) = k_coefs(sr)
    size = max(1, int(round(block_sec * sr)))
    z1 = z2 = w1 = w2 = 0.0
    out = []
    for start in range(0, len(x), size):
        block, acc = x[start:start + size], 0.0
        for v in block:
            y = b0 * v + z1
            z1 = b1 * v - a1 * y + z2
            z2 = b2 * v - a2 * y
            u = y + w1
            w1 = -2.0 * y - c1 * u + w2
            w2 = y - c2 * u
            acc += u * u
        out.append(acc / len(block))
    return out


def k_energy_job(job):
    return k_energy(*job)


def integrated_lufs(energy_l, energy_r):
    """100ms ブロック列から BS.1770 ゲーティング付き Integrated Loudness。"""
    e = [a + b for a, b in zip(energy_l, energy_r)]
    win = [sum(e[i:i + 4]) / 4 for i in range(max(0, len(e) - 3))]

    def lufs(m):
        return -0.691 + 10 * math.log10(m) if m > 0 else -240.0

    win = [m for m in win if lufs(m) > -70]
    if not win:
        return -240.0
    gate = lufs(sum(win) / len(win)) - 10
    win = [m for m in win if lufs(m) > gate]
    return lufs(sum(win) / len(win))


def resample(x, ratio):
    """線形補間。ratio>1 で速く（高く・短く）なる。"""
    if abs(ratio - 1) < 1e-9:
        return array("f", x)
    n = int((len(x) - 1) / ratio)
    out = array("f", bytes(4 * n))
    for i in range(n):
        p = i * ratio
        k = int(p)
        a = x[k]
        out[i] = a + (x[k + 1] - a) * (p - k)
    return out


def convert_rate(x, src, dst):
    if src == dst:
        return x
    if src > dst:  # 折り返し防止
        c = filter_coefs("low", 0.42 * dst, src)
        x = biquad(biquad(x, c), c)
    return resample(x, src / dst)


# ================================================================ 仮音（プロシージャル素材）

def noise(rng, n):
    r = rng.random
    return array("f", [2.0 * r() - 1.0 for _ in range(n)])


def wobble(rng, seconds, period, lo, hi):
    """CONTROL_HZ 間隔のゆっくりした乱数カーブ。"""
    count = int(seconds / period) + 3
    pts = [rng.uniform(lo, hi) for _ in range(count)]
    out = []
    for i in range(int(seconds * CONTROL_HZ) + 2):
        p = i / CONTROL_HZ / period
        k = int(p)
        out.append(pts[k] + (pts[k + 1] - pts[k]) * smoothstep(0, 1, p - k))
    return out


def apply_env(x, env, sr):
    """CONTROL_HZ の折れ線エンベロープを掛ける。"""
    out, step = array("f"), sr // CONTROL_HZ
    for b, start in enumerate(range(0, len(x), step)):
        g0, g1 = env[min(b, len(env) - 1)], env[min(b + 1, len(env) - 1)]
        d = (g1 - g0) / step
        out.extend([v * (g0 + d * i) for i, v in enumerate(x[start:start + step])])
    return out


def mix(*parts):
    return array("f", [sum(v) for v in zip(*parts)]) if len(parts) > 2 else array("f", [a + b for a, b in zip(*parts)])


def scaled(x, g):
    return array("f", [v * g for v in x])


def synth_bed(kind, seconds, sr, seed):
    """環境音の仮クリップ（ステレオ）。包絡は左右共通、ノイズは左右独立。"""
    rng = rng_for("bed", kind, seed)
    n = int(seconds * sr)
    if "wind" in kind:
        low_env, air_env = wobble(rng, seconds, 4.3, 0.65, 1.0), wobble(rng, seconds, 6.1, 0.25, 0.8)
    elif "grass" in kind:
        slow, fast = wobble(rng, seconds, 3.1, 0.4, 1.0), wobble(rng, seconds, 0.17, 0.6, 1.0)
        env = [a * b for a, b in zip(slow, fast)]
    elif "waves" in kind:
        body_env, foam_env = [0.3] * (int(seconds * CONTROL_HZ) + 2), [0.05] * (int(seconds * CONTROL_HZ) + 2)
        t = -3.0
        while t < seconds:
            power, rise = rng.uniform(0.6, 1.0), rng.uniform(2.6, 3.6)
            for i in range(max(0, int(t * CONTROL_HZ)), min(len(body_env), int((t + 14) * CONTROL_HZ))):
                u = i / CONTROL_HZ - t
                body_env[i] += power * (smoothstep(0, rise, u) if u < rise else math.exp(-(u - rise) / 1.9))
                w = u - rise * 0.85
                if w > 0:
                    foam_env[i] += power * smoothstep(0, 0.7, w) * math.exp(-w / 2.4)
            t += rng.uniform(7.5, 11.0)
    else:  # 入江の潮: 小さな波が岩を洗う短い水音
        env = [0.10] * (int(seconds * CONTROL_HZ) + 2)
        t, blips = 0.3, []
        while t < seconds - 0.8:
            power, length = rng.uniform(0.35, 1.0), rng.uniform(0.18, 0.42)
            for i in range(int(t * CONTROL_HZ), min(len(env), int((t + 1.8) * CONTROL_HZ))):
                u = i / CONTROL_HZ - t
                env[i] += power * smoothstep(0, 0.14, u) * math.exp(-u / length)
            blips += [(t + rng.uniform(0.05, 0.6), rng.uniform(380, 950), power * rng.uniform(0.1, 0.3), rng.uniform(-0.5, 0.5))
                      for _ in range(rng.randint(1, 4))]
            t += rng.uniform(0.7, 2.1)
    channels = []
    for side in (0, 1):
        r = rng_for("bed", kind, seed, side)
        x = noise(r, n)
        if "wind" in kind:
            low = biquad(one_pole(x, pole_coef(260, sr)), filter_coefs("high", 70, sr))
            air = one_pole(biquad(x, filter_coefs("band", 900, sr, 0.5)), pole_coef(2200, sr))
            y = mix(apply_env(scaled(low, 3.0), low_env, sr), apply_env(scaled(air, 0.5), air_env, sr))
        elif "grass" in kind:
            y = apply_env(one_pole(biquad(x, filter_coefs("band", 3600, sr, 0.6)), pole_coef(6500, sr)), env, sr)
        elif "waves" in kind:
            body = biquad(one_pole(x, pole_coef(420, sr)), filter_coefs("high", 60, sr))
            foam = biquad(x, filter_coefs("band", 2300, sr, 0.5))
            y = mix(apply_env(scaled(body, 2.2), body_env, sr), apply_env(scaled(foam, 0.35), foam_env, sr))
        else:
            y = apply_env(one_pole(biquad(x, filter_coefs("band", 850, sr, 0.7)), pole_coef(3000, sr)), env, sr)
            for at, hz, amp, pan in blips:  # 泡のような上昇音
                g, start = amp * (1 + pan * (1 if side else -1)), int(at * sr)
                for i in range(min(int(0.09 * sr), n - start)):
                    u = i / sr
                    y[start + i] += g * math.sin(2 * math.pi * hz * (1 + 2.2 * u) * u) * math.exp(-u / 0.018) * min(1, u / 0.003)
        channels.append(y)
    return channels


def add_burst(out, sr, rng, at, amp, kind, hz, q, attack, decay):
    """帯域ノイズの短い塊を out に足す。"""
    n, start = int((attack + decay * 6) * sr), int(at * sr)
    y = biquad(noise(rng, n), filter_coefs(kind, hz, sr, q))
    for i in range(min(n, len(out) - start)):
        u = i / sr
        out[start + i] += amp * y[i] * (u / attack if u < attack else math.exp(-(u - attack) / decay))


def add_mode(out, sr, at, amp, hz, decay, glide=0.0):
    start = int(at * sr)
    for i in range(min(int(decay * 7 * sr), len(out) - start)):
        u = i / sr
        out[start + i] += amp * math.sin(2 * math.pi * hz * (1 + glide * math.exp(-u / 0.02)) * u) * math.exp(-u / decay) * min(1.0, u / 0.0008)


def synth_step(surface, variant, sr):
    """革ブーツの1歩: かかと着地 → 少し遅れてつま先。"""
    rng = rng_for("step", surface, variant)
    out = array("f", bytes(4 * int(0.7 * sr)))
    toe, j = rng.uniform(0.085, 0.125), lambda s=0.08: rng.uniform(1 - s, 1 + s)
    if surface == "wet_rock":  # 硬い踵の打音 + 薄い水気
        for at, g in ((0.0, 1.0), (toe, 0.45)):
            add_burst(out, sr, rng, at, 1.3 * g, "band", 2300 * j(), 0.8, 0.0007, 0.010)
            add_mode(out, sr, at, 0.45 * g, 1180 * j(), 0.013)
            add_mode(out, sr, at, 0.30 * g, 690 * j(), 0.018)
            add_mode(out, sr, at, 0.28 * g, 135 * j(), 0.024, 0.5)
        add_burst(out, sr, rng, toe * 0.6, 0.20, "band", 4300 * j(), 1.0, 0.012, 0.045)
    elif surface == "damp_grass_soil":  # 鈍い沈み込み + 草の擦れ
        add_mode(out, sr, 0.0, 0.42, 82 * j(), 0.045, 0.5)
        add_burst(out, sr, rng, 0.0, 1.9, "low", 520 * j(), 0.7, 0.008, 0.055)
        add_burst(out, sr, rng, toe, 1.1, "low", 600 * j(), 0.7, 0.018, 0.070)
        add_burst(out, sr, rng, 0.015, 0.42, "band", 2600 * j(), 0.7, 0.045, 0.080)
    elif surface == "wet_gravel":  # 小石の粒が崩れる
        add_mode(out, sr, 0.0, 0.16, 120 * j(), 0.026, 0.4)
        add_burst(out, sr, rng, 0.0, 0.30, "band", 1500 * j(), 0.6, 0.010, 0.080)
        for _ in range(rng.randint(48, 64)):
            at = min(0.42, rng.choice((0.0, toe)) + rng.expovariate(1 / 0.060))
            add_burst(out, sr, rng, at, rng.uniform(0.2, 1.0) * math.exp(-at / 0.22), "band",
                      rng.uniform(1900, 6200), 2.5, 0.0005, rng.uniform(0.0015, 0.005))
    else:  # weathered_wood: 板の低い響き
        for at, g in ((0.0, 1.0), (toe, 0.4)):
            for hz, amp, decay in ((98, 0.4, 0.075), (187, 0.65, 0.075), (304, 0.65, 0.060), (468, 0.45, 0.042), (742, 0.25, 0.026)):
                add_mode(out, sr, at, amp * g * j(0.2), hz * j(0.05), decay)
            add_burst(out, sr, rng, at, 0.7 * g, "band", 950 * j(), 0.8, 0.001, 0.009)
    return out


def synth_creak(variant, sr):
    """木の軋み: 摩擦の引っかかり（パルス列）で板の共鳴を鳴らす。"""
    rng = rng_for("creak", variant)
    length = rng.uniform(0.8, 1.5)
    n = int((length + 0.4) * sr)
    pulses, t = array("f", bytes(4 * n)), 0.0
    base, bend = rng.uniform(34, 52), rng.uniform(-0.35, 0.45)
    while t < length:
        u = t / length
        pulses[int(t * sr)] = math.sin(math.pi * u) ** 1.5 * rng.uniform(0.6, 1.0)
        t += rng.uniform(0.9, 1.1) / (base * (1 + bend * u))
    parts = [scaled(biquad(pulses, filter_coefs("band", hz * rng.uniform(0.93, 1.07), sr, 11)), g)
             for hz, g in ((310, 1.0), (560, 0.8), (930, 0.45), (1480, 0.2))]
    return mix(*parts)


# ================================================================ 素材の読み込み

class Shot:
    """ワンショット1個。onset は聴覚アタック中心（標本番号）。"""

    def __init__(self, data, onset, source):
        self.data, self.onset, self.source = data, onset, source


def frame_db(x, sr, hop_sec=0.005):
    """プリエンファシス後の短時間エネルギー(dB)。風などの低域うなりに引きずられないようにする。"""
    hop = max(1, int(hop_sec * sr))
    d = [b - 0.95 * a for a, b in zip(x, x[1:])]
    e = [sum(v * v for v in d[i:i + hop]) / hop for i in range(0, max(1, len(d) - hop + 1), hop)]
    e = [(e[max(0, i - 1)] + v + e[min(len(e) - 1, i + 1)]) / 3 for i, v in enumerate(e)]
    return hop, [10 * math.log10(v + 1e-14) for v in e]


def attack_envelope(x, sr):
    """プリエンファシス後の 10ms 窓エネルギーを 1ms ごとに返す。i 番目の窓の中心は i*hop。"""
    hop, half = max(1, sr // 1000), max(1, int(0.005 * sr))
    pad = [0.0] * half
    d = pad + [b - 0.95 * a for a, b in zip(x, x[1:])] + pad + [0.0]
    total = [0.0] + list(accumulate([v * v for v in d]))
    return hop, [max(0.0, total[i + 2 * half] - total[i]) for i in range(0, len(x), hop)]


def attack_start(env, peak, hop, sr):
    """主ピークから半分のエネルギー(-3dB)まで遡った枠番号。"""
    k, back = peak, int(ATTACK_MAX_SEC * sr / hop)
    while k > 0 and peak - k < back and env[k - 1] >= 0.5 * env[peak]:
        k -= 1
    return k


def find_attack(x, sr):
    """(聴覚アタック中心, 主ピーク) を標本番号で返す。"""
    hop, env = attack_envelope(x, sr)
    peak = env.index(max(env))
    return attack_start(env, peak, hop, sr) * hop, peak * hop


def second_hit_ratio(x, peak, sr):
    """主ピークの SECOND_HIT_SEC 以降に残る最大の音の、主ピークに対する振幅比。"""
    hop, env = attack_envelope(x, sr)
    late = env[(peak + int(SECOND_HIT_SEC * sr)) // hop:]
    return math.sqrt(max(late, default=0.0) / max(1e-20, env[min(len(env) - 1, peak // hop)]))


class Onset:
    """検出した着地。attack=アタック中心, peak=主ピーク, foot=立ち上がりの裾（いずれも標本番号）。"""

    def __init__(self, attack, peak, foot, level):
        self.attack, self.peak, self.foot, self.level = attack, peak, foot, level


def detect_onsets(x, sr, min_gap_sec=0.28):
    """エネルギーの山を強い順に拾い、着地を時刻順で返す。"""
    hop, level = frame_db(x, sr)
    ranked = sorted(level)
    floor, top = ranked[len(ranked) // 5], ranked[-1]
    gap, back = int(min_gap_sec / 0.005), int(0.15 / 0.005)
    need = max(floor + 9.0, top - 22.0)
    peaks = [i for i, v in enumerate(level) if v >= need and v == max(level[max(0, i - 3):i + 4])]
    taken = []
    for i in sorted(peaks, key=lambda k: (-level[k], k)):
        if all(abs(i - k) >= gap for k in taken):
            taken.append(i)
    fine, env = attack_envelope(x, sr)
    onsets = []
    for i in sorted(taken):
        edge, k = max(floor + 5.0, level[i] - 18.0), i
        while k > 0 and i - k < back and level[k - 1] > edge:
            k -= 1
        lo, hi = max(0, i * hop - int(0.015 * sr)) // fine, (i * hop + int(0.020 * sr)) // fine
        peak = max(range(lo, min(len(env), hi + 1)), key=lambda q: env[q])
        attack = attack_start(env, peak, fine, sr)
        onsets.append(Onset(attack * fine, peak * fine, min(k * hop, attack * fine), level[i]))
    if onsets:  # 砂利の崩れなど、歩より明らかに弱い余韻の山は数えない
        middle = sorted(o.level for o in onsets)[len(onsets) // 2]
        onsets = [o for o in onsets if o.level >= middle - 12]
    return onsets, floor


def cut_step(x, sr, onset, limit, source):
    """1歩だけを切り出す。limit（次の歩の手前）と STEP_MAX_SEC で止め、2打目があればその手前の谷で切る。"""
    hop, env = attack_envelope(x[:limit], sr)
    attack, peak = onset.attack // hop, onset.peak // hop
    ms = lambda sec: int(sec * sr / hop)  # noqa: E731
    head = range(max(0, attack - ms(PREROLL_SEC)), max(1, attack - ms(0.006) + 1))
    start = min(head, key=lambda k: (env[k], -k))
    end = min(len(env), attack + ms(STEP_MAX_SEC))
    # ピッチを下げると間隔が最大 1 割延びるので、判定は少し手前から・少し厳しめに行う
    loud = (0.9 * SECOND_HIT_RATIO) ** 2 * env[peak]
    hit = next((k for k in range(peak + ms(0.9 * SECOND_HIT_SEC), end) if env[k] >= loud), None)
    if hit is not None:
        end = min(range(peak + ms(0.05), hit + 1), key=lambda k: env[k])
    start, end = start * hop, min(limit, end * hop)
    return Shot(fade_edges(x[start:end], sr, 0.004, 0.06), onset.attack - start, source)


def slice_steps(x, sr, source):
    """足音の録音（連続歩行でも単発でも）を1歩ずつに切り出す。"""
    onsets, floor = detect_onsets(x, sr)
    if not onsets:
        return []
    hop, level = frame_db(x, sr)
    shots = []
    for n, o in enumerate(onsets):
        if len(onsets) > 1 and o.level < floor + MIN_STEP_SNR_DB:
            continue
        limit = min(len(x), onsets[n + 1].foot - int(0.008 * sr) if n + 1 < len(onsets) else len(x),
                    o.attack + int(STEP_MAX_SEC * sr))
        k = limit // hop - 1  # 末尾の暗騒音だけの部分を落とす
        while k * hop > o.attack + int(0.12 * sr) and level[min(k, len(level) - 1)] < floor + 3:
            k -= 1
        limit = min(limit, (k + 2) * hop)
        if limit - o.attack < int(0.08 * sr):
            continue
        shots.append(cut_step(x, sr, o, limit, f"{source}#{n + 1}"))
    return shots[:MAX_SLICES_PER_FILE]


def fade_edges(x, sr, fade_in=0.003, fade_out=0.04):
    out = array("f", x)
    a, b = min(len(out) // 4, int(fade_in * sr)), min(len(out) // 3, int(fade_out * sr))
    for i in range(a):
        out[i] *= i / a
    for i in range(b):
        out[len(out) - 1 - i] *= i / b
    return out


def normalize_shot(x, sr, window_sec):
    e = max(k_energy(x, sr, window_sec))
    peak = max(max(x), -min(x))
    if e <= 1e-14 or peak <= 1e-7:
        return None
    return scaled(x, min(1 / math.sqrt(e), db(MAX_CREST_DB) / peak))


def is_clean_step(data, onset, sr):
    """正規化済みスライスが、過不足のない1歩だけを含むか。"""
    hop = max(1, int(0.01 * sr))
    e = [sum(v * v for v in data[i:i + hop]) / hop for i in range(0, len(data) - hop + 1, hop)]
    e = [sum(e[i:i + 3]) / 3 for i in range(max(1, len(e) - 2))]
    end = e[max(0, len(e) - 9):max(1, len(e) - 5)]  # フェードアウト(60ms)直前
    attack, peak = find_attack(data, sr)
    raw = max(range(len(data)), key=lambda i: abs(data[i]))
    return (abs(attack - onset) <= 0.005 * sr
            and abs(raw - peak) <= RAW_PEAK_WITHIN_SEC * sr
            and len(data) - peak >= STEP_MIN_TAIL_SEC * sr
            and second_hit_ratio(data, peak, sr) < SECOND_HIT_RATIO
            and 10 * math.log10(max(e) / (max(end) + 1e-14)) >= STEP_TAIL_DROP_DB
            and max(k_energy(data, sr, 0.05)) >= db(-STEP_MAX_DEFICIT_DB) ** 2)


def trim_accent(data, sr):
    """軋みの最も強いアタックの周りだけを短く残す。"""
    attack, _ = find_attack(data, sr)
    start = max(0, attack - int(0.03 * sr))
    return normalize_shot(fade_edges(data[start:start + int(ACCENT_MAX_SEC * sr)], sr, 0.015, 0.15), sr, 0.1)


def slot_files(root, sample_set):
    folder = os.path.join(root, *sample_set.split("/"))
    if not os.path.isdir(folder):
        return []
    return [os.path.join(d, f) for d, _, names in sorted(os.walk(folder)) for f in sorted(names)
            if f.lower().endswith(WAV_EXT + CONVERTIBLE_EXT) and not f.startswith(".")]


def load_audio(path, max_sec=None):
    if path.lower().endswith(WAV_EXT):
        return read_wav(path, max_sec)
    with tempfile.TemporaryDirectory() as tmp:  # FLAC/AIFF は macOS 標準の afconvert で一時 WAV にする
        out = os.path.join(tmp, "decoded.wav")
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI24", path, out], check=True, capture_output=True)
        return read_wav(out, max_sec)


def to_mono(channels):
    if len(channels) == 1:
        return channels[0]
    return array("f", [(a + b) * 0.5 for a, b in zip(channels[0], channels[1])])


def load_files(root, sample_set, sr, max_sec, warnings):
    """読めないファイルは警告して飛ばす。"""
    for path in slot_files(root, sample_set) if root else []:
        try:
            src, channels, _ = load_audio(path, max_sec)
        except (ValueError, struct.error, OSError, subprocess.CalledProcessError) as e:
            warnings.append(f"読み込めないため除外: {path} ({e})")
            continue
        yield os.path.basename(path), [convert_rate(c, src, sr) for c in channels[:2]]


def load_shots(root, sample_set, sr, window_sec, slicing, fallback, warnings):
    """ワンショット集。slicing=True なら連続録音を自動で切り出す。"""
    shots = []
    for name, channels in load_files(root, sample_set, sr, 60.0, warnings):
        x = to_mono(channels)
        if slicing:
            found = slice_steps(x, sr, name)
        else:
            onsets, _ = detect_onsets(x, sr)
            start = max(0, onsets[0].foot - int(0.05 * sr)) if onsets else 0
            found = [Shot(fade_edges(x[start:start + int(6 * sr)], sr, 0.02, 0.3), 0, name)]
        if not found:
            warnings.append(f"着地音を検出できず除外: {sample_set}/{name}")
        shots += found
    if not shots and fallback:
        slot = sample_set.split("/")[-1]
        surface = next((s for key, s in (("rock", "wet_rock"), ("grass", "damp_grass_soil"), ("gravel", "wet_gravel"),
                                         ("wood_boots", "weathered_wood")) if key in slot), None)
        for v in range(6 if surface else 3):
            x, source = synth_step(surface, v, sr) if surface else synth_creak(v, sr), f"synth:{surface or 'creak'}:{v}"
            if surface:
                attack, peak = find_attack(x, sr)
                shots.append(cut_step(x, sr, Onset(attack, peak, 0, 0.0), len(x), source))
            else:
                shots.append(Shot(x, 0, source))
    out = []
    for s in shots:
        data = normalize_shot(s.data, sr, window_sec)
        if data is not None:
            out.append(Shot(data, s.onset, s.source))
    if not out:
        raise FileNotFoundError(sample_set)
    if slicing:
        clean = [s for s in out if is_clean_step(s.data, s.onset, sr)]
        if len(clean) >= MIN_CLEAN_SHOTS:
            return clean
        if len(clean) < len(out):
            warnings.append(f"{sample_set}: 良いスライスが {len(clean)} 個しかなく、選別せず {len(out)} 個を使用")
    return out


def load_bed(root, sample_set, sr, fallback, warnings):
    """環境音クリップ [(名前, L, R)]。ラウドネスを 0 LUFS 相当に正規化。"""
    clips = []
    for name, channels in load_files(root, sample_set, sr, BED_CLIP_MAX_SEC, warnings):
        if len(channels[0]) < 2 * sr:
            warnings.append(f"環境音として短すぎるため除外: {sample_set}/{name}")
            continue
        if len(channels) == 1:  # モノラルは半分ずらした自身を薄く混ぜて広げる
            x = channels[0]
            y = x[len(x) // 2:] + x[:len(x) // 2]
            fade = min(len(x) // 8, sr)
            h = len(x) - len(x) // 2
            for i in range(-fade, fade):  # ずらした継ぎ目を消す
                y[h + i] *= abs(i) / fade
            channels = [array("f", [a + 0.45 * b for a, b in zip(x, y)]), array("f", [a - 0.45 * b for a, b in zip(x, y)])]
        clips.append((name, channels[0], channels[1]))
    if not clips and fallback:
        for v, seconds in enumerate((23.0, 17.0)):
            left, right = synth_bed(sample_set, seconds, sr, v)
            clips.append((f"synth:{sample_set.split('/')[-1]}:{v}", left, right))
    out = []
    cut = filter_coefs("high", BED_HIGHPASS_HZ, sr)
    for name, left, right in clips:
        left, right = biquad(left, cut), biquad(right, cut)
        e = [a + b for a, b in zip(k_energy(left, sr), k_energy(right, sr))]
        level = math.sqrt(sum(e) / len(e))
        if level > 1e-7:
            out.append((name, scaled(left, 1 / level), scaled(right, 1 / level)))
        else:
            warnings.append(f"無音のため除外: {sample_set}/{name}")
    if not out:
        raise FileNotFoundError(sample_set)
    return out


def loop_extend(clips, total, xfade):
    """クリップを順に等パワークロスフェードでつなぎ、total 標本まで延長する。clips: [(L, R), ...]"""
    out = [array("f"), array("f")]
    turn = 0
    while len(out[0]) < total:
        clip = clips[turn % len(clips)]
        shortest = min(len(clips[turn % len(clips)][0]), len(clips[(turn - 1) % len(clips)][0]))
        f = min(xfade, shortest // 3) if turn else 0
        for c in (0, 1):
            base = len(out[c]) - f
            for i in range(f):
                a = (i + 0.5) / f * math.pi / 2
                out[c][base + i] = out[c][base + i] * math.cos(a) + clip[c][i] * math.sin(a)
            out[c].extend(clip[c][f:])
        turn += 1
    return [c[:total] for c in out]


# ================================================================ 空間

def polygon_nearest(px, pz, poly):
    """(内側か, 境界の最近点, 距離)。"""
    inside, best = False, (1e18, px, pz)
    for (ax, az), (bx, bz) in zip(poly, poly[1:] + poly[:1]):
        if (az > pz) != (bz > pz) and px < (bx - ax) * (pz - az) / (bz - az) + ax:
            inside = not inside
        dx, dz = bx - ax, bz - az
        u = min(1.0, max(0.0, ((px - ax) * dx + (pz - az) * dz) / (dx * dx + dz * dz)))
        qx, qz = ax + u * dx, az + u * dz
        best = min(best, (math.hypot(px - qx, pz - qz), qx, qz))
    return inside, (best[1], best[2]), best[0]


def zone_weights(x, z, zones):
    raw = {}
    for zone in zones:
        inside, _, d = polygon_nearest(x, z, zone["polygon_xz"])
        raw[zone["id"]] = 1.0 if inside else 1.0 - smoothstep(0, zone["crossfade_m"], d)
    total = sum(raw.values())
    if total <= 0:  # どのゾーンからも遠い: 最寄りに寄せる
        near = min(zones, key=lambda q: polygon_nearest(x, z, q["polygon_xz"])[2])["id"]
        return {k: float(k == near) for k in raw}
    return {k: v / total for k, v in raw.items()}


def distance_gain(d, cfg):
    ref, far = cfg["reference_m"], cfg["max_m"]
    return ref / max(ref, d) * (1.0 - smoothstep(0.75 * far, far, d))


def pan_gains(pan):
    """等パワー。中央で両側 1.0。"""
    a = (min(1.0, max(-1.0, pan)) + 1) * math.pi / 4
    return math.cos(a) * math.sqrt(2), math.sin(a) * math.sqrt(2)


def bearing_pan(cam, t, x, z):
    ex, _, ez = cam.eye(t)
    return POINT_PAN * math.sin(math.atan2(x - ex, -(z - ez)) - math.radians(cam.yaw_deg(t)))


def control_curves(layer, scene, cam, duration, smoothing):
    """CONTROL_HZ ごとの (左ゲイン, 右ゲイン, ローパスHz or None)。"""
    zones, cutoff = scene["audio_zones"], layer.get("lowpass_hz_by_zone")
    keep = math.exp(-1 / (CONTROL_HZ * smoothing)) if smoothing > 0 else 0.0
    state, rows = None, []
    for i in range(int(math.ceil(duration * CONTROL_HZ)) + 1):
        t = min(duration, i / CONTROL_HZ)
        x, _, z = cam.eye(t)
        w = zone_weights(x, z, zones)
        state = w if state is None else {k: keep * state[k] + (1 - keep) * v for k, v in w.items()}
        gains = layer["zone_gains_db"]
        g = math.sqrt(sum(v * db(gains[k]) ** 2 for k, v in state.items() if k in gains))
        g *= db(layer["base_gain_db"] + curve(layer["time_gain_db"], t))
        left = right = 1.0
        if layer["spatial"] == "area_source":
            inside, (qx, qz), d = polygon_nearest(x, z, layer["source_polygon_xz"])
            if not inside:
                g *= distance_gain(d, layer["distance"])
                left, right = pan_gains(bearing_pan(cam, t, qx, qz))
        hz = None
        if cutoff:
            hz = math.exp(sum(v * math.log(cutoff.get(k, 20000)) for k, v in state.items()))
        rows.append((g * left, g * right, hz))
    return rows


def shape_channel(x, gains, cutoffs, sr):
    """ゲイン曲線と（必要なら）2段 1次ローパスを1パスで掛ける。"""
    out, step = array("f"), sr // CONTROL_HZ
    y1 = y2 = 0.0
    for b, start in enumerate(range(0, len(x), step)):
        g, d = gains[b], (gains[b + 1] - gains[b]) / step
        block = x[start:start + step]
        if cutoffs[b] is None:
            out.extend([v * (g + d * i) for i, v in enumerate(block)])
            continue
        a = pole_coef(cutoffs[b] * 1.554, sr)  # 2段で -3dB 点が合う補正
        for v in block:
            y1 += a * (v - y1)
            y2 += a * (y1 - y2)
            out.append(y2 * g)
            g += d
    return out


# ================================================================ ステム

def load_scene(scene_dir):
    scene = load_json(os.path.join(scene_dir, "scene_spec.json"))
    return (scene, CameraPath(load_json(os.path.join(scene_dir, scene["camera_path"]))),
            load_json(os.path.join(scene_dir, scene["audio_system"])))


def render_bed(job):
    layer_index, opt = job
    scene, cam, audio = load_scene(opt["scene"])
    layer, sr, warnings = audio["ambience"]["layers"][layer_index], opt["sr"], []
    total = int(round(audio["duration_sec"] * sr))
    clips = load_bed(opt["root"], layer["sample_set"], sr, opt["synth"], warnings)
    left, right = loop_extend([c[1:] for c in clips], total, int(layer["loop_crossfade_sec"] * sr))
    rows = control_curves(layer, scene, cam, audio["duration_sec"], audio["ambience"]["zone_mix"]["smoothing_sec"])
    cut = [r[2] for r in rows]
    return {"stem": layer["id"], "left": shape_channel(left, [r[0] for r in rows], cut, sr),
            "right": shape_channel(right, [r[1] for r in rows], cut, sr),
            "sources": {layer["sample_set"]: [c[0] for c in clips]}, "warnings": warnings}


def pick_no_repeat(rng, count, recent, window):
    banned = recent[-min(window, count - 1):] if count > 1 and window > 0 else []
    return rng.choice([i for i in range(count) if i not in banned])


def surface_mix(event):
    """[(surface_id, 振幅)]。主地表と、重みが BLEND_MIN_WEIGHT 以上なら2番目の地表。二乗和は 1。"""
    main = event["surface_id"]
    ranked = sorted(((int(k), w) for k, w in event["surface_weights"].items()), key=lambda q: (q[0] != main, -q[1], q[0]))
    used = [q for i, q in enumerate(ranked[:2]) if i == 0 or q[1] >= BLEND_MIN_WEIGHT]
    total = sum(w for _, w in used)
    return [(k, math.sqrt(w / total)) for k, w in used]


def foot_pan(cam, t, landing):
    """着地した足の、カメラの右方向への距離から決めるパン。"""
    ex, _, ez = cam.eye(t)
    yaw = math.radians(cam.yaw_deg(t))
    lateral = (landing[0] - ex) * math.cos(yaw) + (landing[2] - ez) * math.sin(yaw)
    return max(-FOOT_PAN_MAX, min(FOOT_PAN_MAX, FOOT_PAN_PER_M * lateral))


def plan_steps(cam, foot, shot_counts):
    """1歩ごとの再生計画（いつ・どこから・どの素材を・どのピッチ/音量で鳴らすか）。境界上の歩は layers が2つになる。"""
    surfaces = {s["surface_id"]: s for s in foot["surfaces"]}
    window, recent, plan = foot["round_robin"]["no_repeat_window"], {}, []
    for n, e in enumerate(cam.spec["footsteps"]["events"]):
        step = {"t": e["t"], "foot": e["foot"], "surface_id": e["surface_id"], "pan": foot_pan(cam, e["t"], e["landing_pos"]),
                "layers": [], "accent": None}
        for i, (sid, share) in enumerate(surface_mix(e)):
            rng, s = rng_for(foot["seed"], n, *(["blend"] if i else [])), surfaces[sid]
            history = recent.setdefault(sid, [])
            shot = pick_no_repeat(rng, shot_counts[sid], history, window)
            history.append(shot)
            jitter = max(-JITTER_MAX_MS, min(JITTER_MAX_MS, rng.uniform(*s["timing_jitter_ms"])))
            step["layers"].append({
                "surface_id": sid, "shot": shot, "ratio": 2 ** (rng.uniform(*s["pitch_semitones"]) / 12),
                "gain_db": foot["bus_gain_db"] + s["gain_db"] + curve(foot["intensity_to_gain_db"], e["intensity"])
                + rng.uniform(*s["gain_jitter_db"]) + to_db(share),
            })
            if i == 0:  # 時刻のゆらぎと軋みは1歩に1つ
                step["play_t"] = e["t"] + jitter / 1000
                accent = s.get("accent")
                if accent and rng.random() < accent["probability"]:
                    step["accent"] = rng.random()
        plan.append(step)
    return plan


def add_shot(buses, data, start, gains):
    lo, hi = max(0, -start), min(len(data), len(buses[0]) - start)
    if hi <= lo:
        return
    part = data[lo:hi]
    for bus, g in zip(buses, gains):
        if g:
            a = start + lo
            bus[a:a + len(part)] = array("f", [p + v * g for p, v in zip(bus[a:a + len(part)], part)])


def slice_stats(bank, sr):
    """採用スライスの onset→peak 最大値(ms) と2重打ち件数。"""
    rises, doubles = [], 0
    for shot in bank:
        attack, peak = find_attack(shot.data, sr)
        rises.append((peak - attack) / sr * 1000)
        doubles += second_hit_ratio(shot.data, peak, sr) >= SECOND_HIT_RATIO
    return {"count": len(bank), "onset_to_peak_ms": [round(min(rises), 1), round(percentile(rises, 0.5), 1), round(max(rises), 1)],
            "double_hits": doubles, "max_sec": round(max(len(b.data) for b in bank) / sr, 3)}


def percentile(values, q):
    ranked = sorted(values)
    return ranked[max(0, math.ceil(q * len(ranked)) - 1)]


def measure_sync(left, right, times, sr):
    """足音ドライステムの実波形から、各着地時刻 -60〜+150ms の最大ピークを探して誤差(ms)を測る。

    peak_ms は 10ms 窓エネルギーのピーク、raw_ms は波形の最大振幅。second は次の歩の手前までに残る2打目の振幅比。
    """
    peak_ms, raw_ms, second = [], [], []
    before, after = int(0.06 * sr), int(0.15 * sr)
    for n, t in enumerate(times):
        at = int(round(t * sr))
        lo = max(0, at - before)
        hi = min(len(left), int(((times[n + 1] if n + 1 < len(times) else t + 0.7) - 0.06) * sr))
        x = mix(left[lo:hi], right[lo:hi])
        near = x[:at + after - lo]
        _, peak = find_attack(near, sr)
        raw = max(range(len(near)), key=lambda i: abs(near[i]))
        peak_ms.append((lo + peak - t * sr) / sr * 1000)
        raw_ms.append((lo + raw - t * sr) / sr * 1000)
        second.append(second_hit_ratio(x, peak, sr))
    return {"peak_ms": peak_ms, "raw_ms": raw_ms, "second": second}


def sync_summary(errors):
    e = [abs(v) for v in errors]
    return tuple(round(v, 2) for v in (percentile(e, 0.5), percentile(e, 0.95), max(e)))


def within_sync_limits(errors):
    return all(v <= limit for v, limit in zip(sync_summary(errors), SYNC_LIMITS_MS))


def check_sync(steps):
    """足音ステムの同期と2重打ちの不合格理由。"""
    sync, bad = steps["sync"], []
    if not within_sync_limits(sync["peak_ms"]):
        bad.append(f"足音の同期誤差 中央値/P95/最大 = {sync_summary(sync['peak_ms'])} ms")
    doubles = sum(v >= SYNC_SECOND_HIT_RATIO for v in sync["second"])
    if doubles:
        bad.append(f"足音ステムの2重打ち {doubles} 歩")
    sliced = sum(v["double_hits"] for v in steps["slices"].values())
    if sliced:
        bad.append(f"2重打ちスライス {sliced} 個")
    return bad


def render_footsteps(job):
    """ドライ音（ステレオ）とゾーン別リバーブへの送り（モノラル）。"""
    _, opt = job
    scene, cam, audio = load_scene(opt["scene"])
    foot, sr, warnings, sources = audio["footsteps"], opt["sr"], [], {}
    total = int(round(audio["duration_sec"] * sr))
    banks, accents = {}, {}
    for s in foot["surfaces"]:
        bank = load_shots(opt["root"], s["sample_set"], sr, 0.05, True, opt["synth"], warnings)
        banks[s["surface_id"]] = bank
        sources[s["sample_set"]] = [b.source for b in bank]
        if len(bank) < s.get("sample_count", 0):
            warnings.append(f"{s['sample_set']}: ワンショット {len(bank)} 個（目標 {s['sample_count']}）")
        if "accent" in s:
            creaks = load_shots(opt["root"], s["accent"]["sample_set"], sr, 0.1, False, opt["synth"], warnings)
            accents[s["surface_id"]] = [c for c in (trim_accent(b.data, sr) for b in creaks) if c is not None]
    surfaces = {s["surface_id"]: s for s in foot["surfaces"]}
    left, right = (array("f", bytes(4 * total)) for _ in range(2))
    sends = {z["zone_id"]: array("f", bytes(4 * total)) for z in audio["zone_reverb"]}
    plan = plan_steps(cam, foot, {k: len(v) for k, v in banks.items()})
    for p in plan:
        x, _, z = cam.eye(p["t"])
        zone, (gl, gr) = zone_weights(x, z, scene["audio_zones"]), pan_gains(p["pan"])
        for layer in p["layers"]:
            s, shot = surfaces[layer["surface_id"]], banks[layer["surface_id"]][layer["shot"]]
            layer["source"] = shot.source
            data = resample(shot.data, layer["ratio"])
            data = biquad(data, filter_coefs("high", s["highpass_hz"], sr))
            data = biquad(data, filter_coefs("low", s["lowpass_hz"], sr))
            attack, _ = find_attack(data, sr)  # ピッチとフィルタを掛けた後の、実際に鳴る波形で合わせる
            start, g = int(round(p["play_t"] * sr)) - attack, db(layer["gain_db"])
            add_shot((left, right), data, start, (g * gl, g * gr))
            send = g * db(s["reverb_send_db"])
            add_shot(list(sends.values()), data, start, [send * math.sqrt(zone[k]) for k in sends])
        main = p["layers"][0]
        if p["accent"] is not None and accents[main["surface_id"]]:
            bank = accents[main["surface_id"]]
            creak = bank[int(p["accent"] * len(bank))]
            a = db(main["gain_db"]) * db(surfaces[main["surface_id"]]["accent"]["gain_db"])
            add_shot((left, right), creak, int(round(p["play_t"] * sr)), (a * gl, a * gr))
    return {"stem": "footsteps", "left": left, "right": right, "sends": sends, "sources": sources, "warnings": warnings,
            "slices": {s["sample_set"]: slice_stats(banks[s["surface_id"]], sr) for s in foot["surfaces"]},
            "sync": measure_sync(left, right, [p["t"] for p in plan], sr),
            "plan": plan}


def render_emitters(job):
    """小舟・木道の軋み。発音時点の距離とパンで1発ずつ置く。"""
    _, opt = job
    _, cam, audio = load_scene(opt["scene"])
    sr, warnings, sources, events = opt["sr"], [], {}, []
    total = int(round(audio["duration_sec"] * sr))
    left, right = (array("f", bytes(4 * total)) for _ in range(2))
    for em in audio["emitters"]:
        bank = load_shots(opt["root"], em["sample_set"], sr, 0.1, False, opt["synth"], warnings)
        sources[em["sample_set"]] = [b.source for b in bank]
        rng, recent = rng_for(em["seed"]), []
        t = em["active"]["t_start"] + rng.uniform(0.2, 0.6) * em["interval_sec"][0]
        while t < em["active"]["t_end"]:
            pick = pick_no_repeat(rng, len(bank), recent, 1)
            recent.append(pick)
            ratio = 2 ** (rng.uniform(*em["pitch_semitones"]) / 12)
            x, y, z = em["position"]
            g = db(em["gain_db"]) * distance_gain(math.dist(cam.eye(t), (x, y, z)), em["distance"])
            pan = bearing_pan(cam, t, x, z)
            if g > 0:
                gl, gr = pan_gains(pan)
                add_shot((left, right), resample(bank[pick].data, ratio), int(t * sr), (g * gl, g * gr))
                events.append({"id": em["id"], "t": round(t, 2), "gain_db": round(to_db(g), 1), "pan": round(pan, 2)})
            t += rng.uniform(*em["interval_sec"])
    return {"stem": "emitters", "left": left, "right": right, "sources": sources, "warnings": warnings, "events": events}


def render_reverb(job):
    """初期反射タップ + 減衰コム4本。送りが無音の区間は計算しない。"""
    name, send, preset, sr = job
    total = len(send)
    left, right = (array("f", bytes(4 * total)) for _ in range(2))
    step = sr // 10
    active = [i for i in range(0, total, step) if any(send[i:i + step])]
    result = {"stem": f"reverb_{name}", "left": left, "right": right, "sources": {}, "warnings": []}
    if not active:
        return result
    pre = int(preset["pre_delay_ms"] / 1000 * sr)
    begin = active[0]
    end = min(total, active[-1] + step + pre + int((preset["decay_sec"] + 0.1) * sr))
    x = array("f", bytes(4 * pre)) + send[begin:end]
    n = end - begin
    rng = rng_for("early", preset["id"])
    spread = 0.018 + 0.03 * min(1.0, preset["pre_delay_ms"] / 38)
    taps = [(int(spread * (k + rng.uniform(0.1, 0.9)) / 4 * sr), 0.72 ** k * rng.choice((1, -1))) for k in range(4) for _ in (0, 1)]
    norm = db(preset["early_reflections_db"]) / math.sqrt(sum(g * g for _, g in taps) / 2)
    for i, (delay, g) in enumerate(taps):
        out, g = (left, right)[i % 2], g * norm
        seg = x[:max(0, n - delay)]
        a = begin + delay
        out[a:a + len(seg)] = array("f", [p + v * g for p, v in zip(out[a:a + len(seg)], seg)])
    damp = pole_coef(preset["high_damping_hz"], sr)
    for k, ms in enumerate((29.7, 34.1, 38.9, 43.3)):
        size = int(ms / 1000 * sr)
        fb = 10 ** (-3 * size / sr / preset["decay_sec"])
        buf, pos, low = [0.0] * size, 0, 0.0
        g = db(preset["wet_db"]) * math.sqrt(1 - fb * fb) / 2
        wet = array("f", bytes(4 * n))
        for i in range(n):
            y = buf[pos]
            low += damp * (y - low)
            buf[pos] = x[i] + low * fb
            pos += 1
            if pos == size:
                pos = 0
            wet[i] = low
        for out, sign in ((left, 1 if k % 2 == 0 else -1), (right, 1 if k < 2 else -1)):
            s = g * sign
            out[begin:end] = array("f", [p + v * s for p, v in zip(out[begin:end], wet)])
    return result


def render_bgm(job):
    """bgm.enabled=true のときだけ呼ばれる任意枠。足音の直後だけ duck_under_footsteps_db 下げる。"""
    _, opt = job
    _, cam, audio = load_scene(opt["scene"])
    sr, bgm, duration, warnings = opt["sr"], audio["bgm"], audio["duration_sec"], []
    total, sources = int(round(duration * sr)), {}
    left, right = (array("f", bytes(4 * total)) for _ in range(2))
    steps = [e["t"] for e in cam.spec["footsteps"]["events"]]
    duck = [0.0] * (int(duration * CONTROL_HZ) + 2)
    for t in steps:
        for i in range(max(0, int((t - 0.05) * CONTROL_HZ)), min(len(duck), int((t + 0.5) * CONTROL_HZ))):
            u = i / CONTROL_HZ - t
            duck[i] = max(duck[i], smoothstep(-0.05, 0, u) * (1 - smoothstep(0.1, 0.5, u)))
    for tr in bgm["tracks"]:
        if not tr["file"]:
            raise ValueError(f"bgm.tracks[{tr['id']}].file が未設定のまま enabled=true になっている")
        path = next((p for p in (os.path.join(opt["root"] or "", tr["file"]), os.path.join(opt["scene"], tr["file"])) if os.path.isfile(p)), None)
        if path is None:
            raise FileNotFoundError(tr["file"])
        length = tr["t_end"] - tr["t_start"]
        src, ch, _ = load_audio(path, length)
        ch = [convert_rate(c, src, sr) for c in (ch * 2)[:2]]
        e = [a + b for a, b in zip(k_energy(ch[0], sr), k_energy(ch[1], sr))]
        g0 = db(tr["gain_db"]) / max(1e-7, math.sqrt(sum(e) / len(e)))
        played = len(ch[0]) / sr
        env = []
        for i in range(int(played * CONTROL_HZ) + 2):
            u = i / CONTROL_HZ
            fade = smoothstep(0, tr["fade_in_sec"] or 1e-6, u) * (1 - smoothstep(played - (tr["fade_out_sec"] or 1e-6), played, u))
            k = min(len(duck) - 1, int((tr["t_start"] + u) * CONTROL_HZ))
            env.append(g0 * fade * db(bgm["duck_under_footsteps_db"] * duck[k]))
        for bus, c in zip((left, right), ch):
            add_shot((bus,), apply_env(c, env, sr), int(tr["t_start"] * sr), (1.0,))
        sources[tr["id"]] = [tr["file"]]
    return {"stem": "bgm", "left": left, "right": right, "sources": sources, "warnings": warnings}


def run_job(job):
    kind, payload = job
    return {"bed": render_bed, "steps": render_footsteps, "emitters": render_emitters, "reverb": render_reverb,
            "bgm": render_bgm}[kind](payload)


# ================================================================ マスター

def sum_channel(parts):
    return array("f", [sum(v) for v in zip(*parts)])


def apply_fades(x, sr, master, duration):
    fi, fo = master["fade_in"], master["fade_out"]
    step = sr // CONTROL_HZ
    gains = [smoothstep(fi["t_start"], fi["t_end"], i / CONTROL_HZ) * (1 - smoothstep(fo["t_start"], fo["t_end"], i / CONTROL_HZ))
             for i in range(len(x) // step + 2)]
    return shape_channel(x, gains, [None] * len(gains), sr)


_TP = [[(lambda t, u: (math.sin(math.pi * t) / (math.pi * t) if t else 1.0) * (0.5 + 0.5 * math.cos(math.pi * u)))
        (k - 5 - p / 4, (k - 5 - p / 4) / 6.5) for k in range(12)] for p in (1, 2, 3)]


def block_peaks(x, size, floor):
    """ブロックごとのトゥルーピーク推定（4倍補間）。floor 未満のブロックは標本ピークのみ。"""
    out, n = [], len(x)
    for start in range(0, n, size):
        block = x[start:start + size]
        peak = max(max(block), -min(block))
        if peak > floor:
            for i in range(max(start, 5), min(start + size, n - 6)):
                if abs(x[i]) > floor or abs(x[i + 1]) > floor:
                    seg = x[i - 5:i + 7]
                    for taps in _TP:
                        v = abs(sum([a * b for a, b in zip(seg, taps)]))
                        if v > peak:
                            peak = v
        out.append(peak)
    return out


def block_peaks_job(job):
    return block_peaks(*job)


def limiter_curve(peaks, ceiling, size, sr):
    """先読みリミッターのゲイン（ブロック境界の値。間は直線）。戻り値が全て1なら無加工。"""
    need = [min(1.0, ceiling / p) if p > 0 else 1.0 for p in peaks]
    edge = [min(need[max(0, i - 1)], need[min(i, len(need) - 1)]) for i in range(len(need) + 1)]
    up, down = db(size / sr / 0.120 * 8), db(size / sr / 0.004 * 8)  # 8dB 戻るのに 120ms / 下げるのに 4ms
    for i in range(1, len(edge)):
        edge[i] = min(edge[i], edge[i - 1] * up)
    for i in range(len(edge) - 2, -1, -1):
        edge[i] = min(edge[i], edge[i + 1] * down)
    return edge


def apply_limiter(x, edge, size, gain):
    out = array("f")
    for b, start in enumerate(range(0, len(x), size)):
        block, a, c = x[start:start + size], edge[b] * gain, edge[b + 1] * gain
        if a == c:
            out.extend([v * a for v in block])
        else:
            d = (c - a) / size
            out.extend([v * (a + d * i) for i, v in enumerate(block)])
    return out


def master(left, right, cfg, sr, pool_map):
    """target_lufs へ揃え、超過ピークだけ先読みリミッターで抑える。"""
    size, ceiling = 64, db(cfg["true_peak_max_dbtp"] - 0.15)
    loud = integrated_lufs(*pool_map(k_energy_job, [(left, sr), (right, sr)]))
    if loud < -100:
        raise ValueError("ミックスが無音")
    gain_db, reduction = cfg["target_lufs"] - loud, 0.0
    for _ in range(3):
        gain = db(gain_db)
        pl, pr = pool_map(block_peaks_job, [(c, size, 0.5 * ceiling / gain) for c in (left, right)])
        edge = limiter_curve([max(a, b) * gain for a, b in zip(pl, pr)], ceiling, size, sr)
        reduction = -to_db(min(edge))
        out = [apply_limiter(c, edge, size, gain) for c in (left, right)]
        if reduction < 0.01:
            break
        after = integrated_lufs(*pool_map(k_energy_job, [(c, sr) for c in out]))
        if abs(after - cfg["target_lufs"]) < 0.1:
            break
        gain_db += cfg["target_lufs"] - after
    limited = sum(e < 0.999 for e in edge) / len(edge)
    return out[0], out[1], {"mix_lufs_before_master": round(loud, 2), "master_gain_db": round(gain_db, 2),
                            "limiter_max_reduction_db": round(reduction, 2), "limiter_active_ratio": round(limited, 4)}


# ================================================================ 検査

def analyze(path, pool_map=None):
    pool_map = pool_map or (lambda f, jobs: [f(j) for j in jobs])
    sr, ch, bits = read_wav(path)
    if len(ch) != 2:
        raise ValueError(f"ステレオではない ({len(ch)}ch)")
    n = len(ch[0])
    peak = max(max(max(c), -min(c)) for c in ch)
    tp = max(max(p) for p in pool_map(block_peaks_job, [(c, 64, 0.5 * peak) for c in ch])) if peak else 0.0
    el, er = pool_map(k_energy_job, [(c, sr) for c in ch])
    square = [sum([v * v for v in c]) for c in ch]
    lsb = 1 / 8388608
    return {"path": path, "sample_rate_hz": sr, "bit_depth": bits, "channels": len(ch), "frames": n, "duration_sec": n / sr,
            "sample_peak_dbfs": round(to_db(peak), 2), "true_peak_dbtp_est": round(to_db(tp), 2),
            "rms_dbfs": round(10 * math.log10(max(1e-24, sum(square) / (2 * n))), 2),
            "integrated_lufs_est": round(integrated_lufs(el, er), 2),
            "clipped_samples": sum(v >= 1 - lsb or v <= -1 for c in ch for v in c),
            "energy": (el, er)}


def act_levels(energy, scene):
    rows = []
    for act in scene["timeline"]:
        a, b = int(act["t_start"] * 10), int(act["t_end"] * 10)
        e = [x + y for x, y in zip(energy[0][a:b], energy[1][a:b])]
        ranked = sorted(e)
        rows.append((act["act"], act["title"], -0.691 + 10 * math.log10(sum(e) / len(e) + 1e-24),
                     -0.691 + 10 * math.log10(ranked[len(ranked) // 10] + 1e-24)))
    return rows


def check_output(info, audio, sr):
    cfg, bad = audio["master"], []
    if info["frames"] != int(round(audio["duration_sec"] * sr)):
        bad.append(f"長さ {info['duration_sec']}s != {audio['duration_sec']}s")
    if (info["sample_rate_hz"], info["bit_depth"], info["channels"]) != (sr, cfg["bit_depth"], cfg["channels"]):
        bad.append("サンプルレート / ビット深度 / チャンネル数が不一致")
    if info["clipped_samples"]:
        bad.append(f"クリップ {info['clipped_samples']} 標本")
    if info["true_peak_dbtp_est"] > cfg["true_peak_max_dbtp"]:
        bad.append(f"トゥルーピーク {info['true_peak_dbtp_est']} dBTP")
    lo, hi = cfg["lufs_range"]
    if not lo - 0.1 <= info["integrated_lufs_est"] <= hi + 0.1:
        bad.append(f"ラウドネス {info['integrated_lufs_est']} LUFS が {lo}..{hi} の外")
    return bad


def print_report(info, scene, bad):
    print(f"\n{info['path']}")
    print(f"  形式         {info['sample_rate_hz']}Hz / {info['bit_depth']}bit / {info['channels']}ch / {info['duration_sec']:.2f}s ({info['frames']} frames)")
    print(f"  ピーク       {info['sample_peak_dbfs']} dBFS / 推定 {info['true_peak_dbtp_est']} dBTP / クリップ {info['clipped_samples']} 標本")
    print(f"  RMS          {info['rms_dbfs']} dBFS")
    print(f"  ラウドネス   {info['integrated_lufs_est']} LUFS（BS.1770 ゲート付き・自前実装による推定）")
    for act, title, loud, bed in act_levels(info["energy"], scene):
        print(f"  Act {act} {title}: {loud:.1f} LUFS（足音の合間 {bed:.1f}）")
    print("  [NG] " + " / ".join(bad) if bad else "  [OK] 仕様どおり")


# ================================================================ 実行

def missing_slots(root, audio):
    wanted = [x["sample_set"] for x in audio["ambience"]["layers"] + audio["emitters"] + audio["footsteps"]["surfaces"]]
    return [s for s in dict.fromkeys(wanted) if not (root and slot_files(root, s))]


def render(scene_dir, out_path, root=None, synth=False, sr=48000, jobs=None, log=print):
    if sr % CONTROL_HZ or sr < 8000:
        raise ValueError(f"--sample-rate は 8000 以上の {CONTROL_HZ} の倍数")
    scene, cam, audio = load_scene(scene_dir)
    missing = missing_slots(root, audio)
    if missing and not synth:
        raise FileNotFoundError("素材のないスロット:\n  " + "\n  ".join(missing) + "\n--synth-fallback を付けると不足分だけ仮音で補う")
    opt = {"scene": scene_dir, "root": root, "synth": synth, "sr": sr}
    work = [("bed", (i, opt)) for i in range(len(audio["ambience"]["layers"]))]
    work += [("steps", (0, opt)), ("emitters", (0, opt))]
    if audio["bgm"]["enabled"]:
        work.append(("bgm", (0, opt)))
    jobs = jobs or max(1, min(8, (os.cpu_count() or 2) - 1))
    pool = multiprocessing.get_context("spawn").Pool(jobs) if jobs > 1 else None
    pool_map = (lambda f, items: pool.map(f, items, 1)) if pool else (lambda f, items: [f(i) for i in items])
    try:
        stems = pool_map(run_job, work)
        steps = next(s for s in stems if s["stem"] == "footsteps")
        presets = {p["id"]: p for p in audio["reverb_presets"]}
        stems += pool_map(run_job, [("reverb", (z["zone_id"], steps["sends"][z["zone_id"]], presets[z["reverb_preset"]], sr))
                                    for z in audio["zone_reverb"]])
        left, right = (apply_fades(sum_channel([s[c] for s in stems]), sr, audio["master"], audio["duration_sec"])
                       for c in ("left", "right"))
        left, right, info = master(left, right, audio["master"], sr, pool_map)
        saturated = write_wav24(out_path, sr, left, right)
        report = analyze(out_path, pool_map)
    finally:
        if pool:
            pool.close()
            pool.join()
    report["clipped_samples"] = max(saturated, report["clipped_samples"])
    report.update(info)
    report["sources"] = {k: v for s in stems for k, v in s["sources"].items()}
    report["warnings"] = list(dict.fromkeys(w for s in stems for w in s["warnings"]))
    report["steps"] = steps["plan"]
    report["emitter_events"] = next(s for s in stems if s["stem"] == "emitters")["events"]
    report["step_slices"], report["step_sync"] = steps["slices"], steps["sync"]
    if not within_sync_limits(steps["sync"]["raw_ms"]):  # 低い胴鳴りが遅れて最大になる素材。聴こえるアタックは合っている
        report["warnings"].append(f"足音の波形最大振幅のずれ 中央値/P95/最大 = {sync_summary(steps['sync']['raw_ms'])} ms")
    bad = check_output(report, audio, sr) + check_sync(steps)
    log("素材:")
    for name, files in report["sources"].items():
        kind = "仮音" if files[0].startswith("synth:") else "実素材"
        log(f"  {name}: {kind} {len(files)} 個")
    for w in report["warnings"]:
        log(f"  [注意] {w}")
    log(f"足音 {len(report['steps'])} 歩（2種類の地表を重ねた歩 {sum(len(p['layers']) > 1 for p in report['steps'])}）/ 軋み {len(report['emitter_events'])} 回 / マスターゲイン {info['master_gain_db']:+.1f}dB / "
        f"リミッター最大 {info['limiter_max_reduction_db']:.1f}dB（作動 {info['limiter_active_ratio'] * 100:.1f}%）")
    log("足音スライス（onset→peak は最小/中央値/最大 ms）:")
    for name, v in steps["slices"].items():
        log(f"  {name}: {v['count']} 個 / onset→peak {v['onset_to_peak_ms']} / 2重打ち {v['double_hits']} / 最長 {v['max_sec']}s")
    sync = steps["sync"]
    log(f"足音ステムの同期（{len(sync['peak_ms'])} 歩, |実ピーク - 着地時刻| 中央値/P95/最大 ms）: "
        f"エネルギー {sync_summary(sync['peak_ms'])} / 最大振幅 {sync_summary(sync['raw_ms'])} / "
        f"2重打ち {sum(v >= SYNC_SECOND_HIT_RATIO for v in sync['second'])} 歩（最大比 {max(sync['second']):.2f}）")
    if log is print:
        print_report(report, scene, bad)
    return report, bad


# ================================================================ 単体テスト

def _sine(sr, hz, sec, amp=0.5):
    return array("f", [amp * math.sin(2 * math.pi * hz * i / sr) for i in range(int(sr * sec))])


def _write_pcm(path, sr, channels, bits, extensible=False):
    """テスト用 WAV。奇数長の JUNK チャンクも挟む。"""
    full = 1 << (bits - 1)
    data = b"".join(int(max(-full, min(full - 1, round(v * full)))).to_bytes(bits // 8, "little", signed=True)
                    for row in zip(*channels) for v in row)
    align = len(channels) * bits // 8
    fmt = struct.pack("<HHIIHH", 0xFFFE if extensible else 1, len(channels), sr, sr * align, align, bits)
    if extensible:
        fmt += struct.pack("<HHIH", 22, bits, 3, 1) + bytes.fromhex("000000001000800000aa00389b71")
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"JUNK" + struct.pack("<I", 3) + b"abc\0"
    body += b"data" + struct.pack("<I", len(data)) + data
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", len(body)) + body)


def _walk(sr, times, seconds, surface="wet_rock", floor=0.0015):
    rng = random.Random(3)
    x = array("f", [rng.uniform(-floor, floor) for _ in range(int(seconds * sr))])
    for i, t in enumerate(times):
        step = synth_step(surface, i % 6, sr)
        g = 0.4 / max(max(step), -min(step))
        add_shot((x,), step, int(t * sr), (g,))
    return x


class SelfTest(unittest.TestCase):
    SR = 16000
    SCENE = os.path.join(ROOT, "scenes", "01_dawn_cape")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def path(self, *p):
        return os.path.join(self.tmp, *p)

    def test_wav24_roundtrip(self):
        x = array("f", [0.0, 0.5, -0.5, 1 - 1 / 8388608, -1.0, 1 / 8388608, -1 / 8388608, 0.123456])
        self.assertEqual(write_wav24(self.path("a.wav"), 48000, x, scaled(x, -0.5)), 0)
        sr, ch, bits = read_wav(self.path("a.wav"))
        self.assertEqual((sr, bits, len(ch)), (48000, 24, 2))
        for a, b in zip(x, ch[0]):
            self.assertAlmostEqual(a, b, delta=1 / 8388608)
        for a, b in zip(x, ch[1]):
            self.assertAlmostEqual(-0.5 * a, b, delta=1 / 8388608)

    def test_read_pcm_variants(self):
        x = _sine(48000, 440, 0.02)
        for bits, ext in ((16, False), (24, False), (24, True), (32, False)):
            _write_pcm(self.path("v.wav"), 48000, [x, scaled(x, -1)], bits, ext)
            sr, ch, got = read_wav(self.path("v.wav"))
            self.assertEqual((sr, got, len(ch[0])), (48000, bits, len(x)))
            self.assertLess(max(abs(a - b) for a, b in zip(x, ch[0])), 1.1 / (1 << (bits - 1)) + 1e-7)
        with open(self.path("bad.wav"), "wb") as f:
            f.write(b"not a wav file at all")
        self.assertRaises(ValueError, read_wav, self.path("bad.wav"))

    def test_write_saturates_without_wraparound(self):
        n = write_wav24(self.path("c.wav"), 48000, array("f", [1.5, -1.5]), array("f", [0, 0]))
        self.assertEqual(n, 2)
        _, ch, _ = read_wav(self.path("c.wav"))
        self.assertGreater(ch[0][0], 0.99)
        self.assertLess(ch[0][1], -0.99)

    def test_loudness_reference(self):
        """BS.1770: 997Hz・0dBFS 正弦波を片chに入れると -3.01 LUFS。"""
        x = _sine(48000, 997, 3, 1.0)
        e = k_energy(x, 48000)
        self.assertAlmostEqual(integrated_lufs(e, [0.0] * len(e)), -3.01, delta=0.05)

    def test_true_peak_estimate(self):
        """fs/4 を 45度ずらすと標本ピークは真値より 3dB 低い。"""
        x = array("f", [math.sin(math.pi / 2 * i + math.pi / 4) for i in range(512)])
        self.assertAlmostEqual(max(x), 0.7071, delta=1e-3)
        self.assertAlmostEqual(max(block_peaks(x, 64, 0.1)[1:-1]), 1.0, delta=0.03)

    def test_slicer(self):
        for surface in ("wet_rock", "damp_grass_soil", "wet_gravel", "weathered_wood"):
            times, sr = [0.5 + 0.62 * i for i in range(9)], 48000
            walk = _walk(sr, times, 6.5, surface)
            shots = slice_steps(walk, sr, surface)
            self.assertEqual(len(shots), len(times), surface)
            # 仮音の草は擦れ音が 45ms かけて立ち上がり、砂利はつま先側の粒が最大になることがある
            late = {"damp_grass_soil": 0.06, "wet_gravel": 0.15}.get(surface, 0.02)
            for t, o in zip(times, detect_onsets(walk, sr)[0]):
                self.assertTrue(-0.01 <= o.attack / sr - t <= late, (surface, t, o.attack / sr))
            for s in shots:
                attack, peak = find_attack(s.data, sr)
                self.assertAlmostEqual(attack / sr, s.onset / sr, delta=0.003, msg=surface)
                self.assertTrue(0 <= peak - attack <= ATTACK_MAX_SEC * sr, surface)
                self.assertLess(second_hit_ratio(s.data, peak, sr), SECOND_HIT_RATIO, surface)
                self.assertLess(len(s.data) / sr, STEP_MAX_SEC + PREROLL_SEC + 0.001)

    def test_second_hit_is_cut(self):
        """検出の最小間隔(0.28s)より近い2打目も、1スライスに残さない。"""
        sr = 48000
        for gap in (0.16, 0.20, 0.25, 0.35):
            x = _walk(sr, [0.5], 1.5)
            add_shot((x,), scaled(_walk(sr, [0.0], 0.6, floor=0.0), 0.7), int((0.5 + gap) * sr), (1.0,))
            hop, env = attack_envelope(x, sr)
            self.assertGreater(second_hit_ratio(x, env.index(max(env)) * hop, sr), 0.5)
            first = slice_steps(x, sr, "double")[0]
            attack, peak = find_attack(first.data, sr)
            self.assertAlmostEqual(attack, first.onset, delta=0.003 * sr)
            self.assertLess(second_hit_ratio(first.data, peak, sr), SECOND_HIT_RATIO)

    def test_slow_attack_is_anchored_near_peak(self):
        """裾が長い立ち上がりでも、基準点は裾ではなくピーク直前になる。"""
        sr, n = 48000, 48000
        rng = random.Random(5)
        x = array("f", [rng.uniform(-1, 1) * (0.12 * smoothstep(0.30, 0.42, i / sr) if i < 0.45 * sr
                                                else math.exp(-(i / sr - 0.45) / 0.03)) for i in range(n)])
        o = detect_onsets(x, sr)[0][0]
        self.assertAlmostEqual(o.attack / sr, 0.45, delta=0.010)
        self.assertLess(o.foot / sr, 0.42)
        self.assertTrue(0 <= o.peak - o.attack <= ATTACK_MAX_SEC * sr)

    def test_write_is_atomic(self):
        path = self.path("atomic.wav")
        write_wav24(path, 48000, array("f", [0.1]), array("f", [0.1]))
        old = open(path, "rb")
        self.addCleanup(old.close)
        write_wav24(path, 48000, array("f", [0.2] * 9), array("f", [0.2] * 9))
        self.assertEqual(len(old.read()), 44 + 6)  # 読み込み中の側には古い全体が見え続ける
        self.assertEqual(os.listdir(self.tmp), ["atomic.wav"])

    def test_slicer_silence(self):
        self.assertEqual(slice_steps(array("f", bytes(4 * 48000)), 48000, "silence"), [])

    def test_loop_extend_keeps_power(self):
        a, b = noise(random.Random(1), 20000), noise(random.Random(2), 20000)
        out = loop_extend([(a, b)], 90000, 4000)
        self.assertEqual([len(c) for c in out], [90000, 90000])
        rms = [math.sqrt(sum(v * v for v in out[0][i:i + 2000]) / 2000) for i in range(0, 90000, 2000)]
        self.assertLess(max(rms) / min(rms), 1.12)

    def test_round_robin(self):
        scene, cam, audio = load_scene(self.SCENE)
        plan = plan_steps(cam, audio["footsteps"], {1: 6, 2: 6, 3: 3, 4: 2})
        self.assertEqual(len(plan), 131)
        for sid, window in ((1, 2), (2, 2), (3, 2), (4, 1)):
            seq = [q["shot"] for p in plan for q in p["layers"] if q["surface_id"] == sid]
            for i in range(1, len(seq)):
                self.assertNotIn(seq[i], seq[max(0, i - window):i])
        self.assertTrue(all(abs(p["play_t"] - p["t"]) <= JITTER_MAX_MS / 1000 + 1e-9 for p in plan))
        one = plan_steps(cam, audio["footsteps"], {1: 1, 2: 1, 3: 1, 4: 1})
        self.assertEqual({q["shot"] for p in one for q in p["layers"]}, {0})

    def test_surface_mix(self):
        """境界上だけ2種類を等パワーで重ねる。しきい値未満の地表は鳴らさない。"""
        def mix_of(sid, **w):
            return surface_mix({"surface_id": sid, "surface_weights": {k[1:]: v for k, v in w.items()}})
        self.assertEqual(mix_of(4, s4=1.0), [(4, 1.0)])
        self.assertEqual(mix_of(2, s2=0.79, s3=0.21), [(2, 1.0)])
        (a, ga), (b, gb) = mix_of(3, s2=0.22, s3=0.78)
        self.assertEqual((a, b), (3, 2))
        self.assertAlmostEqual(ga * ga + gb * gb, 1.0)
        self.assertAlmostEqual(gb / ga, math.sqrt(0.22 / 0.78))
        self.assertEqual([k for k, _ in mix_of(2, s1=0.3, s2=0.4, s3=0.3)], [2, 1])

    def test_foot_pan_follows_landing_position(self):
        """パンは足の座標から決まり、続く2歩では必ず左足が右足より左に聞こえる。"""
        _, cam, _ = load_scene(self.SCENE)
        events = cam.spec["footsteps"]["events"]
        pans = [foot_pan(cam, e["t"], e["landing_pos"]) for e in events]
        for (a, pa), (b, pb) in zip(zip(events, pans), list(zip(events, pans))[1:]):
            self.assertLess(*((pa, pb) if a["foot"] == "left" else (pb, pa)), msg=str(b["t"]))
        ex, _, ez = cam.eye(40)
        yaw = math.radians(cam.yaw_deg(40))
        self.assertAlmostEqual(foot_pan(cam, 40, [ex + 0.1 * math.cos(yaw), 0, ez + 0.1 * math.sin(yaw)]), 0.1 * FOOT_PAN_PER_M)
        self.assertAlmostEqual(foot_pan(cam, 40, [ex + math.sin(yaw), 0, ez - math.cos(yaw)]), 0.0)

    def test_blended_footsteps_stay_in_sync(self):
        """全歩を境界上（主 0.6 / 隣 0.4）にしても、同期が保たれ2重打ちにならない。"""
        for name in ("scene_spec.json", "camera_path.json", "audio_system.json"):
            data = load_json(os.path.join(self.SCENE, name))
            if name == "camera_path.json":
                for e in data["footsteps"]["events"]:
                    e["surface_weights"] = {str(e["surface_id"]): 0.6, str(e["surface_id"] % 4 + 1): 0.4}
            with open(self.path(name), "w", encoding="utf-8") as f:
                json.dump(data, f)
        root = os.path.join(self.SCENE, "audio_pool")
        real = os.path.isdir(os.path.join(root, "dawn_cape_footsteps_boots"))
        res = self.check_steps(root if real else None, not real, 48000 if real else self.SR, self.tmp)
        self.assertTrue(all(len(p["layers"]) == 2 for p in res["plan"]))

    def test_zone_weights_and_pan(self):
        scene, cam, _ = load_scene(self.SCENE)
        for t in range(0, 106, 3):
            x, _, z = cam.eye(t)
            self.assertAlmostEqual(sum(zone_weights(x, z, scene["audio_zones"]).values()), 1.0)
        self.assertEqual(zone_weights(-14, 45, scene["audio_zones"])["rock_cut"], 1.0)
        ex, _, ez = cam.eye(40)
        yaw = math.radians(cam.yaw_deg(40))
        self.assertGreater(bearing_pan(cam, 40, ex + math.cos(yaw), ez + math.sin(yaw)), 0.7)
        self.assertLess(bearing_pan(cam, 40, -29, 0), 0)  # 小舟は左手

    def test_limiter(self):
        x = scaled(_sine(self.SR, 500, 2), 0.3)
        for i in range(8000, 8040):
            x[i] *= 20
        cfg = {"target_lufs": -16, "true_peak_max_dbtp": -1.5}
        left, right, info = master(x, x, cfg, self.SR, lambda f, jobs: [f(j) for j in jobs])
        self.assertLessEqual(to_db(max(block_peaks(left, 64, 0.1))), -1.5)
        self.assertGreater(info["limiter_max_reduction_db"], 1)

    def test_missing_material_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            render(self.SCENE, self.path("x.wav"), root=self.tmp, sr=self.SR, jobs=1, log=lambda *_: None)

    def test_real_material_end_to_end(self):
        """連続歩行・単発・16/24bit・モノラル/ステレオ・44.1kHz・壊れファイルを混ぜた実素材経路。"""
        _, cam, audio = load_scene(self.SCENE)
        sr = self.SR
        for i, layer in enumerate(audio["ambience"]["layers"]):
            left, right = synth_bed(layer["sample_set"], 6, sr, 9)
            peak = max(max(left), -min(left), max(right), -min(right)) * 1.1
            left, right = scaled(left, 1 / peak), scaled(right, 1 / peak)
            _write_pcm(self.path(layer["sample_set"], "a.wav"), sr, [left] if i == 0 else [left, right], 16 if i == 1 else 24)
        creak = synth_creak(0, sr)
        _write_pcm(self.path("dawn_cape_ambience/05_wood_boat_creak/c.wav"), sr, [scaled(creak, 0.5 / max(creak))], 24)
        for s in audio["footsteps"]["surfaces"]:
            walk = _walk(sr, [0.4 + 0.6 * i for i in range(7)], 5, s["surface"])
            _write_pcm(self.path(s["sample_set"], "walk.wav"), sr, [walk, walk], 24)
        _write_pcm(self.path(s["sample_set"], "single.wav"), 44100, [_walk(44100, [0.2], 1.0, "weathered_wood")], 16)
        with open(self.path(s["sample_set"], "broken.wav"), "wb") as f:
            f.write(b"RIFF\0\0\0\0WAVE")
        report, bad = render(self.SCENE, self.path("out.wav"), root=self.tmp, sr=sr, jobs=4, log=lambda *_: None)
        self.assertEqual(bad, [])
        self.assertEqual(report["duration_sec"], 105.0)
        self.assertEqual(len(report["steps"]), 131)
        self.assertFalse(any(x.startswith("synth:") for v in report["sources"].values() for x in v))
        self.assertEqual(len(report["sources"]["dawn_cape_footsteps_boots/01_wet_rock_boots"]), 7)
        self.assertEqual(len(report["sources"]["dawn_cape_footsteps_boots/04_weathered_wood_boots"]), 8)
        self.assertTrue(any("broken.wav" in w for w in report["warnings"]))

    def check_steps(self, root, synth, sr, scene=None):
        res = render_footsteps((0, {"scene": scene or self.SCENE, "root": root, "synth": synth, "sr": sr}))
        self.assertEqual(len(res["sync"]["peak_ms"]), 131)
        self.assertEqual(check_sync(res), [])
        for name, v in res["slices"].items():
            self.assertLessEqual(v["onset_to_peak_ms"][2], ATTACK_MAX_SEC * 1000, name)
        return res

    def test_footsteps_land_on_events(self):
        """仮音の足音ステムで、131歩の実ピークが着地時刻と一致するか。"""
        self.check_steps(None, True, self.SR)

    def test_real_footsteps_land_on_events(self):
        """実素材の足音ステムで、131歩の実ピークが着地時刻と一致し、2重打ちがないか。"""
        root = os.path.join(self.SCENE, "audio_pool")
        if not os.path.isdir(os.path.join(root, "dawn_cape_footsteps_boots")):
            self.skipTest("実素材なし")
        res = self.check_steps(root, False, 48000)
        self.assertTrue(within_sync_limits(res["sync"]["raw_ms"]), sync_summary(res["sync"]["raw_ms"]))

    def test_sync_check_detects_errors(self):
        """ずれと2重打ちを入れたステムは不合格になる。"""
        sr, times = self.SR, [0.5 + 0.7 * i for i in range(10)]
        step = synth_step("wet_rock", 0, sr)
        for delay, extra in ((0.0, None), (0.05, None), (0.0, 0.2)):
            x = array("f", bytes(4 * 8 * sr))
            for t in times:
                add_shot((x,), step, int((t + delay) * sr), (0.5,))
                if extra:
                    add_shot((x,), step, int((t + extra) * sr), (0.3,))
            bad = check_sync({"sync": measure_sync(x, x, times, sr), "slices": {}})
            self.assertEqual(bool(bad), bool(delay or extra), bad)

    def test_deterministic_across_jobs(self):
        digests = []
        for jobs in (1, 4):
            render(self.SCENE, self.path("d.wav"), synth=True, sr=8000, jobs=jobs, log=lambda *_: None)
            with open(self.path("d.wav"), "rb") as f:
                digests.append(hashlib.sha256(f.read()).hexdigest())
        self.assertEqual(digests[0], digests[1])


def run_self_tests(names):
    if names:
        suite = unittest.TestSuite(SelfTest(n) for n in names)
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    names = unittest.defaultTestLoader.getTestCaseNames(SelfTest)

    def one(name):
        return name, subprocess.run([sys.executable, os.path.abspath(__file__), "--self-test", name], capture_output=True, text=True)

    failed = 0
    with ThreadPoolExecutor(5) as pool:
        for name, r in pool.map(one, names):
            failed += r.returncode != 0
            print(f"[{'NG' if r.returncode else 'OK'}] {name}" + (f"\n{r.stderr}" if r.returncode else ""), flush=True)
    print(f"{len(names) - failed}/{len(names)} 件合格")
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", default=os.path.join(ROOT, "scenes", "01_dawn_cape"))
    ap.add_argument("--audio-root", help="sfx-collector の library/originals")
    ap.add_argument("--synth-fallback", action="store_true", help="素材のないスロットを仮音で補う")
    ap.add_argument("--out", "--output", help="既定: outputs/audio_preview/dawn_cape_{synth|mix}_48k24b.wav")
    ap.add_argument("--sample-rate", type=int, default=48000)
    ap.add_argument("--jobs", type=int, help="並列プロセス数（結果は変わらない）")
    ap.add_argument("--report", help="歩ごとの素材割り当てまで含む JSON レポートの出力先")
    ap.add_argument("--verify", metavar="WAV", help="既存 WAV を検査するだけ")
    ap.add_argument("--self-test", nargs="*", metavar="TEST", help="単体テスト（名前を省くと全件を並列実行）")
    args = ap.parse_args()
    if args.self_test is not None:
        return run_self_tests(args.self_test)
    if args.verify:
        scene, _, audio = load_scene(args.scene)
        info = analyze(args.verify)
        bad = check_output(info, audio, args.sample_rate)
        print_report(info, scene, bad)
        return 1 if bad else 0
    if not args.audio_root and not args.synth_fallback:
        ap.error("--audio-root か --synth-fallback を指定する")
    if args.audio_root and not os.path.isdir(args.audio_root):
        ap.error(f"--audio-root が見つからない: {args.audio_root}")
    rate = f"{args.sample_rate / 1000:g}k"
    out = args.out or os.path.join(ROOT, "outputs", "audio_preview",
                                   f"dawn_cape_{'mix' if args.audio_root else 'synth'}_{rate}24b.wav")
    began = time.time()
    try:
        report, bad = render(os.path.abspath(args.scene), out, args.audio_root, args.synth_fallback, args.sample_rate, args.jobs)
    except (FileNotFoundError, ValueError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2
    print(f"  処理時間     {time.time() - began:.1f}s")
    if args.report:
        report.pop("energy")
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
