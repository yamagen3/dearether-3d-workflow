#!/usr/bin/env python3
"""Entry scanner: nominate audio ranges and candidates that may not fit the scene.

Python 3.9+ standard library only. Files are opened read-only.
It never returns PASS and never approves a range. It nominates ranges and orders
candidates for listening; proposed clean segments are only the complement of what
it detected, so contamination it missed can still be inside them.

  python3 scan_anomalies.py <audio_or_dir>... --profile unmanned_nature --json
  python3 scan_anomalies.py --manifest manifest.jsonl --compare-by-slot --propose-clean --json
  python3 scan_anomalies.py --self-test

Exit code: 0 = every file was scanned, 2 = something could not be read (see errors).
"""
import argparse
import cmath
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from array import array
from concurrent.futures import ProcessPoolExecutor
from itertools import accumulate
from operator import add, mul, sub
from statistics import median

FFT_N = 512          # ~64 ms at the ~8 kHz analysis rate
FFT_HOP = 256
BLOCK_SEC = 0.005    # full-rate envelope resolution
SILENT_DBFS = -90.0  # whole-file RMS below this is INVALID, not "no candidates"

WAV_EXT = (".wav", ".wave")
# Known audio that is not read directly. It is an error unless decoded; never skipped.
OTHER_AUDIO_EXT = (".flac", ".aiff", ".aif", ".aifc", ".caf", ".mp3", ".ogg", ".oga", ".opus",
                   ".m4a", ".m4b", ".mp4", ".aac", ".ac3", ".alac", ".ape", ".wv", ".wma",
                   ".w64", ".rf64", ".bwf", ".au", ".snd", ".amr", ".mka", ".weba", ".webm",
                   ".mov", ".mp2", ".tta", ".dsf", ".3gp", ".aax")
# Ordinary companions of a sound library. Any other unknown file gets a warning.
SIDECAR_EXT = (".json", ".jsonl", ".md", ".txt", ".csv", ".tsv", ".html", ".pdf",
               ".png", ".jpg", ".jpeg")

# speech:       harmonic-track strength (dB) needed to open a speech range
# rumble_db:    <90 Hz jump above the local median
# rumble_dbfs:  absolute <90 Hz level below which a jump is ignored
# rumble_sec:   shortest burst reported; a foot thump in a master is shorter
# transient_db: high-frequency-weighted peak above the local median (None = off)
# click_only:   ignore peaks that decay like foot contacts, keep clicks (edit points)
# continuity:   report silence dropouts and level steps
PROFILES = {
    "unmanned_nature": dict(speech=11.0, rumble_db=15.0, rumble_dbfs=-45.0, rumble_sec=0.10,
                            transient_db=20.0, click_only=False, footsteps=False, continuity=False),
    "footstep_outdoor": dict(speech=13.0, rumble_db=None, rumble_dbfs=None, rumble_sec=None,
                             transient_db=None, click_only=False, footsteps=True, continuity=False),
    "master_mix": dict(speech=11.0, rumble_db=15.0, rumble_dbfs=-45.0, rumble_sec=0.18,
                       transient_db=20.0, click_only=True, footsteps=False,
                       continuity=True),
}


# Per feature: (smallest spread used for comparison, label). Higher is always worse.
# The floor stops near-identical candidates from turning tiny differences into outliers.
COMPARE = {
    "harmonic_track_max_db": (2.0, "声らしい倍音列の強さ"),
    "speech_mod_max": (1.0, "音節に近い 3〜8Hz の揺れ"),
    "transient_density": (2.0, "突発音の密度（回/分）"),
    "rumble_density": (2.0, "低域バーストの密度（回/分）"),
    "band_outlier_max": (3.0, "特定帯域だけの突出"),
    "reverb_rt60_median": (0.15, "残響の長さ"),
    "double_contact_ratio": (0.10, "2重接地の割合"),
}
OUTLIER_Z = 3.5
REJECT_Z = 7.0
MIN_SLOT_FOR_REJECT = 5     # below this, a difference between candidates proves too little


class WavError(Exception):
    pass


# ---------------------------------------------------------------- WAV input

def open_wav(path):
    """Return (file positioned at PCM data, info). Handles WAVE_EXTENSIBLE."""
    f = open(path, "rb")
    try:
        head = f.read(12)
        if len(head) < 12 or head[:4] not in (b"RIFF", b"RF64") or head[8:] != b"WAVE":
            raise WavError("not a RIFF/WAVE file")
        file_size = os.path.getsize(path)
        fmt = None
        while True:
            h = f.read(8)
            if len(h) < 8:
                raise WavError("no data chunk")
            cid, size = struct.unpack("<4sI", h)
            if cid == b"fmt ":
                raw = f.read(size + (size & 1))
                if len(raw) < 16:
                    raise WavError("broken fmt chunk")
                tag, ch, sr, _, align, bits = struct.unpack("<HHIIHH", raw[:16])
                if tag == 0xFFFE and len(raw) >= 26:
                    tag = struct.unpack("<H", raw[24:26])[0]
                fmt = (tag, ch, sr, align, bits)
            elif cid == b"data":
                if fmt is None:
                    raise WavError("data chunk before fmt chunk")
                break
            else:
                f.seek(size + (size & 1), 1)
        tag, ch, sr, align, bits = fmt
        if (tag, bits) not in ((1, 16), (1, 24), (1, 32), (3, 32)):
            raise WavError("unsupported format tag=%d bits=%d" % (tag, bits))
        if ch < 1 or sr < 8000 or align != ch * bits // 8:
            raise WavError("unsupported layout ch=%d rate=%d align=%d" % (ch, sr, align))
        left = file_size - f.tell()
        cut = left < size < 0x7FFFF000      # larger values are RF64 / streaming headers
        return f, dict(channels=ch, sample_rate=sr, bits=bits, float=tag == 3,
                       align=align, frames=min(size, left) // align, truncated=cut)
    except Exception:
        f.close()
        raise


def decode(raw, info):
    """Bytes -> list of per-channel sequences (unscaled)."""
    bits = info["bits"]
    if bits == 24:
        n = len(raw) // 3
        wide = bytearray(n * 4)
        for k in range(3):
            wide[k + 1::4] = raw[k::3]
        a = array("i")
        a.frombytes(bytes(wide))
    else:
        a = array("f" if info["float"] else "h" if bits == 16 else "i")
        a.frombytes(raw)
    if sys.byteorder == "big":
        a.byteswap()
    ch = info["channels"]
    return [a[c::ch] for c in range(ch)]


def mix_mode(path):
    """Mid mix normally; first channel if a stereo file is mostly out of phase."""
    f, info = open_wav(path)
    with f:
        if info["channels"] != 2:
            return "mix"
        mid = side = 0.0
        start = f.tell()
        for i in range(8):
            f.seek(start + info["frames"] * i // 8 * info["align"])
            left, right = decode(f.read(min(4096, info["frames"]) * info["align"]), info)
            mid += sum((a + b) ** 2 for a, b in zip(left, right))
            side += sum((a - b) ** 2 for a, b in zip(left, right))
    return "left" if side > 2 * mid else "mix"


def load(path, per_channel=False):
    """Return (info, ~8 kHz mono signal, rate, envelope dB, level dB, block seconds).

    per_channel adds info["channel_levels"]: one level list for each channel.
    """
    mode = mix_mode(path)
    f, info = open_wav(path)
    sr = info["sample_rate"]
    q = max(1, round(sr / 8000))
    block = max(1, round(sr * BLOCK_SEC))
    used = 1 if mode == "left" else info["channels"]
    unit = 1.0 if info["float"] else 2.0 ** -(15 if info["bits"] == 16 else 31)
    scale = unit / used
    split = [[] for _ in range(info["channels"])] if per_channel and info["channels"] > 1 else []
    taps = lowpass(q, scale)
    tail = [0.0] * (len(taps) // 2)
    low, env, level, prev, power, count = array("d"), [], [], 0.0, 0.0, 0
    remaining = info["frames"]
    chunk = block * q * (sr * 20 // (block * q))
    with f:
        while remaining > 0:
            raw = f.read(min(chunk, remaining) * info["align"])
            raw = raw[:len(raw) // info["align"] * info["align"]]
            if not raw:
                break
            chans = decode(raw, info)
            for one, c in zip(split, chans):
                for i in range(0, len(c) - block + 1, block):
                    s = c[i:i + block]
                    one.append(db(sum(map(mul, s, s)) / block * unit * unit))
            x = chans[0]
            for c in chans[1:used]:
                x = list(map(add, x, c))
            x = list(x)
            remaining -= len(x)
            # First difference: suppresses rumble so clicks and foot contacts stand out.
            d = list(map(sub, x, [prev] + x[:-1]))
            prev = x[-1]
            for i in range(0, len(d) - block + 1, block):
                s = d[i:i + block]
                env.append(db(sum(map(mul, s, s)) / block * scale * scale))
                s = x[i:i + block]
                e = sum(map(mul, s, s)) * scale * scale
                power += e
                level.append(db(e / block))
            s = x[len(x) // block * block:]
            power += sum(map(mul, s, s)) * scale * scale
            count += len(x)
            if remaining <= 0:
                x += [0.0] * (len(taps) // 2)
            x = tail + x
            n = len(taps)
            stop = len(x) - n + 1
            low.extend([sum(map(mul, taps, x[i:i + n])) for i in range(0, stop, q)])
            tail = x[max(0, len(range(0, stop, q)) * q):]
    info["mix"] = mode
    info["channel_levels"] = split
    info["finite"] = math.isfinite(power)
    info["rms_dbfs"] = db(power / count) if count else -160.0
    return info, low, sr / q, env, level, block / sr


def lowpass(q, scale):
    if q == 1:
        return [scale]
    n, m = 8 * q + 1, 4 * q
    h = []
    for i in range(n):
        t = i - m
        w = 0.42 + 0.5 * math.cos(math.pi * t / (m + 1)) + 0.08 * math.cos(2 * math.pi * t / (m + 1))
        h.append(w * (0.9 / q if t == 0 else math.sin(0.9 * math.pi / q * t) / (math.pi * t)))
    g = scale / sum(h)
    return [v * g for v in h]


# ---------------------------------------------------------------- DSP helpers

def db(power):
    return 10 * math.log10(power + 1e-16) if power == power and power < 1e30 else -160.0


def clip01(v):
    return max(0.0, min(1.0, v))


_TW = {}


def fft(x):
    n = len(x)
    if n == 4:
        a, b, c, d = x
        p, q, r, s = a + c, a - c, b + d, (b - d) * -1j
        return [p + r, q + s, p - r, q - s]
    e, o = fft(x[0::2]), fft(x[1::2])
    w = _TW.get(n)
    if w is None:
        w = _TW[n] = [cmath.exp(-2j * math.pi * k / n) for k in range(n // 2)]
    o = list(map(mul, w, o))
    return list(map(add, e, o)) + list(map(sub, e, o))


def spectra(x):
    """Yield Hann power spectra (two real frames per complex FFT)."""
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / FFT_N) for i in range(FFT_N)]
    norm = 1 / (4 * sum(win) ** 2 / 4)      # full-scale sine -> about 0 dBFS
    count = max(0, (len(x) - FFT_N) // FFT_HOP + 1)
    for j in range(0, count, 2):
        i = j * FFT_HOP
        two = j + 1 < count
        a = map(mul, win, x[i:i + FFT_N])
        b = map(mul, win, x[i + FFT_HOP:i + FFT_HOP + FFT_N]) if two else [0.0] * FFT_N
        z = fft(list(map(complex, a, b)))
        rev = [v.conjugate() for v in [z[0]] + z[:FFT_N // 2 - 1:-1]]
        half = z[:FFT_N // 2 + 1]
        yield [abs(u + v) ** 2 * norm for u, v in zip(half, rev)]
        if two:
            yield [abs(u - v) ** 2 * norm for u, v in zip(half, rev)]


def rolling_median(v, half, step):
    """Median over +-half samples, evaluated every `step` samples and held."""
    if not v:
        return []
    out = []
    for i in range(0, len(v), step):
        c = i + step // 2
        out += [median(v[max(0, c - half):c + half + 1] or v)] * step
    return out[:len(v)]


def merge(ranges, gap):
    out = []
    for a, b in sorted(ranges):
        if out and a - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


# ---------------------------------------------------------------- features

def frame_features(x, rate):
    """Per frame: harmonic-track strength, pitch, speech-band dB, <90 Hz dB, band ratio,
    and the dB of four octave-like bands between 250 and 3400 Hz.

    Each frame is whitened against its own neighbouring bins, so wave and gust
    loudness cancels out. A pitch candidate scores by (level on its harmonics) minus
    (level between them). Scores accumulate only along a continuous pitch path;
    noise peaks jump around and do not accumulate, voices do.
    """
    hz = rate / FFT_N
    pitches, combs = [], []
    p = 100.0
    while p < 620:          # adults, children, and shouted children
        on, off, h = [], [], 1
        while h <= 10 and (h + 0.5) * p < min(3500, rate / 2 - 12 * hz):
            if h * p >= 190:
                on.append(round(h * p / hz))
            if (h + 0.5) * p >= 190:
                off.append(round((h + 0.5) * p / hz))
            h += 1
        combs.append((on, off, 1 / len(on), 1 / len(off), math.sqrt(len(on) / 10)))
        pitches.append(p)
        p *= 1.03
    top = min(FFT_N // 2 + 1, int(3700 / hz) + 10)
    b90, b300, b3400 = max(2, int(90 / hz)), int(300 / hz), int(3400 / hz)
    edges = [int(f / hz) for f in (250, 500, 1000, 2000, 3400)]
    track = [0.0] * len(pitches)
    out = []
    for spec in spectra(x):
        cs = [0.0] + list(accumulate(spec))
        white = [0.0] * top
        for k in range(8, top - 8):
            m = (cs[k + 9] - cs[k - 8]) / 17
            white[k] = max(-8.0, min(12.0, 10 * math.log10((spec[k] + 1e-18) / (m + 1e-18))))
        pad = [0.0, 0.0] + track + [0.0, 0.0]
        track = []
        for j, (on, off, a, b, g) in enumerate(combs):
            s = (sum([white[i] for i in on]) * a - sum([white[i] for i in off]) * b) * g
            track.append(max(0.0, (s - 3 if s > 0 else s) + 0.8 * max(pad[j:j + 5])))
        best = max(track)
        j = track.index(best)
        # Report the octave above when it also scores: for a true pitch p, 2p scores
        # near zero because the odd harmonics of p fall between its teeth.
        up = max(range(j + 22, j + 26), key=track.__getitem__) if j + 25 < len(track) else j
        pitch = pitches[up if track[up] >= 0.35 * best else j]
        voice = cs[b3400 + 1] - cs[b300]
        total = cs[b3400 + 1] - cs[b90 + 1]
        out.append((best, pitch, db(voice),
                    db(cs[b90 + 1] - cs[1]), voice / (total + 1e-18),
                    [db(cs[v + 1] - cs[u + 1]) for u, v in zip(edges, edges[1:])]))
    return out


def syllabic_depth(level, centre):
    """RMS (dB) of the 3-8 Hz part of the speech-band envelope around a frame."""
    a = max(0, min(centre - 32, len(level) - 64))
    seg = level[a:a + 64]
    if len(seg) < 64:
        return 0.0
    m = sum(seg) / 64
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / 64) for i in range(64)]
    z = fft([complex((v - m) * w) for v, w in zip(seg, win)])
    return math.sqrt(2 * sum(abs(v) ** 2 for v in z[6:17]) / (64 * sum(w * w for w in win)))


def band_outlier(feats, dt):
    """Largest rise (dB) of one band against the other bands and its own local median.

    Overall loudness is removed first, so a wave or gust that lifts every band
    together does not count.
    """
    best = 0.0
    shape = [[v - sum(f[5]) / 4 for v in f[5]] for f in feats]
    for b in range(4):
        v = [row[b] for row in shape]
        v = [sum(v[i:i + 3]) / 3 for i in range(len(v) - 2)]
        base = rolling_median(v, int(5 / dt), int(1 / dt))
        best = max([best] + [x - m for x, m in zip(v, base)])
    return best


def event(kind, a, b, score, dur, reason, **evidence):
    a, b = max(0.0, a), min(dur, b)
    return dict(type=kind, start_sec=round(a, 2), end_sec=round(max(a, b), 2),
                score=round(clip01(score), 2), reason=reason,
                evidence={k: round(v, 2) for k, v in evidence.items()})


# ---------------------------------------------------------------- detectors

def detect_speech(feats, dt, dur, threshold):
    strength = [f[0] for f in feats]
    if not strength:
        return []
    # A constant hum raises the median and so does not trigger on its own.
    base = max(0.0, median(strength) - 4.0)
    s = [v - base for v in strength]
    level = [f[2] for f in feats]
    ranges, i = [], 0
    while i < len(s):
        if s[i] < threshold:
            i += 1
            continue
        a = b = i
        while a > 0 and s[a - 1] >= 5:
            a -= 1
        peak = s[i]
        while b + 1 < len(s) and s[b + 1] >= max(6, 0.35 * peak):
            b += 1
            peak = max(peak, s[b])
        ranges.append((a, b))
        i = b + 1
    out = []
    for a, b in merge(ranges, 1.0 / dt):
        k = max(range(a, b + 1), key=s.__getitem__)
        depth = max(syllabic_depth(level, c) for c in range(a, b + 1, 16))
        ratio = feats[k][4]
        pitch = median(feats[i][1] for i in range(a, b + 1) if s[i] >= threshold)
        score = 0.7 * clip01(s[k] / 25) + 0.15 * clip01(depth / 4) + 0.15 * clip01(ratio)
        out.append(event(
            "speech_like_activity", a * dt, b * dt + 2 * dt, score, dur,
            "連続するピッチに沿った倍音列（人声・子供の声・鳴き声・きしみの候補）",
            harmonic_track_db=s[k], pitch_hz=pitch,
            syllabic_3_8hz_db=depth, speech_band_ratio=ratio))
    return out


def detect_rumble(feats, dt, dur, jump, floor, shortest):
    low = [f[3] for f in feats]
    base = rolling_median(low, int(5 / dt), int(1 / dt))
    hot = [i for i, v in enumerate(low) if v - base[i] >= jump and v >= floor]
    out = []
    for a, b in merge([(i, i) for i in hot], 0.4 / dt):
        if (b - a + 1) * dt < shortest - 0.02:
            continue
        k = max(range(a, b + 1), key=lambda i: low[i] - base[i])
        rise = low[k] - min(low[max(0, a - int(0.6 / dt)):k + 1])
        if rise < 0.7 * jump:       # slow swell, not a burst
            continue
        over = low[k] - base[k]
        out.append(event("wind_rumble_burst", a * dt, b * dt + 2 * dt, over / 30, dur,
                         "90Hz未満の急激なエネルギー突出（マイク吹かれ・ハンドリング・波の衝撃の候補）",
                         over_local_median_db=over, level_dbfs=low[k]))
    return out


def detect_transient(env, dt, dur, jump, click_only):
    base = rolling_median(env, int(1 / dt), int(0.1 / dt))
    hot = [(i, i) for i, v in enumerate(env) if v - base[i] >= jump and v > -85]
    out = []
    for a, b in merge(hot, 0.15 / dt):
        k = max(range(a, b + 1), key=lambda i: env[i] - base[i])
        over = env[k] - base[k]
        width = sum(v > env[k] - 12 for v in env[max(0, k - 10):k + 11])
        if click_only and width > 2:
            continue
        out.append(event("unexpected_transient", a * dt, (b + 1) * dt, over / 40, dur,
                         "局所背景から突出する短いピーク（クリック・物音・編集点の候補）",
                         over_local_median_db=over, width_ms=width * dt * 1000))
    return out


def detect_dropout(level, dt, dur):
    """0.5 s or more of near silence with an abrupt edge. Slow fades are not reported."""
    def abrupt(at, way):
        """Audible right at the edge (20-100 ms away) and not already fading there."""
        def around(near, far):
            a, b = sorted((at + way * int(near / dt), at + way * int(far / dt)))
            return level[max(0, a):max(0, b)]
        edge, earlier = around(0.02, 0.1), around(0.45, 0.65)
        return (bool(edge) and median(edge) > -65
                and (not earlier or median(edge) > median(earlier) - 12))
    out = []
    quiet = [(i, i) for i, v in enumerate(level) if v < -75]
    for a, b in merge(quiet, 0.02 / dt):
        if (b - a + 1) * dt < 0.5 - dt or not (abrupt(a, -1) or abrupt(b + 1, 1)):
            continue
        sec = (b - a + 1) * dt
        out.append(event("silence_dropout", a * dt, (b + 1) * dt, 0.7 + 0.1 * sec, dur,
                         "0.5秒以上の突然の無音（音切れ・書き出し失敗・素材の途切れの候補）",
                         silent_sec=sec, level_dbfs=median(level[a:b + 1])))
    return out


def detect_channel_dropouts(levels, dt, dur, mixed):
    """Dropouts of single channels. The mix hides them, because the other side still sounds."""
    out = []
    for n, level in enumerate(levels):
        name = channel_name(n)
        for e in detect_dropout(level, dt, dur):
            if any(m["start_sec"] - 0.05 <= e["start_sec"] and e["end_sec"] <= m["end_sec"] + 0.05
                   for m in mixed):
                continue                # the whole mix is silent here: already reported
            e.update(channel=name, reason="%s チャンネルだけの%s" % (name, e["reason"]))
            out.append(e)
    return out


def channel_name(n):
    return "LR"[n] if n < 2 else "ch%d" % (n + 1)


def detect_level_jump(level, dt, dur, dropouts, jump=15.0):
    """A step that lasts: 0.5 s medians differ, and so do the 50 ms right at the edge."""
    wide, edge, step = int(0.5 / dt), int(0.05 / dt), max(1, int(0.02 / dt))
    diff = {}
    for i in range(wide, len(level) - wide + 1, step):
        t = i * dt
        if any(e["start_sec"] - 0.5 <= t <= e["end_sec"] + 0.5 for e in dropouts):
            continue                # already reported as a dropout
        before, after = median(level[i - wide:i]), median(level[i:i + wide])
        if min(before, after) < -75:
            continue                # to or from silence: detect_dropout separates cuts from fades
        d = after - before
        if abs(d) >= jump and abs(median(level[i + step:i + step + edge])
                                  - median(level[i - step - edge:i - step])) >= 0.7 * jump:
            diff[i] = d
    out = []
    for a, b in merge([(i, i) for i in diff], 0.5 / dt):
        k = max((i for i in diff if a <= i <= b), key=lambda i: abs(diff[i]))
        out.append(event("level_jump", (k - step) * dt, (k + step) * dt, abs(diff[k]) / 30, dur,
                         "15dB以上の急な音量段差（つなぎ目・ゲイン設定ミスの候補）",
                         step_db=diff[k]))
    return out


def find_hits(env, dt):
    """Foot contacts: local envelope peaks with a clear rise. Returns block indexes."""
    if not env:
        return []
    ordered = sorted(env)
    floor, loud = ordered[len(env) // 5], ordered[int(len(env) * 0.995)]
    gate = max(floor + 12, loud - 22)
    w = max(1, int(0.03 / dt))
    hits = []
    for i, v in enumerate(env):
        if v < gate or v < max(env[max(0, i - w):i + w + 1]):
            continue
        if hits and i - hits[-1] <= w:
            continue
        since = env[hits[-1]:i] if hits else env[max(0, i - 2 * w):i]
        if hits and i - hits[-1] < 0.25 / dt:
            if v - min(since) < 9:
                continue
        elif v - min(env[max(0, i - 3 * w):i] or [-160]) < 9:
            continue
        hits.append(i)
    return hits


def detect_footsteps(env, dt, dur):
    hits = find_hits(env, dt)
    # Group contacts of one step; each group is led by its first contact.
    steps = []
    for h in hits:
        if steps and h - steps[-1][0] < 0.25 / dt:
            steps[-1].append(h)
        else:
            steps.append([h])
    doubles = []
    for g in steps:
        for h in g[1:]:
            if abs(env[h] - env[g[0]]) <= 4:
                doubles.append((g[0], h))
                break
    out = []
    # Pairs on many steps are the walker's heel-toe gait or loose ground, not an error.
    gait = len(steps) >= 4 and len(doubles) > 0.25 * len(steps)
    if not gait:
        for a, b in doubles:
            gap = (b - a) * dt
            diff = abs(env[a] - env[b])
            out.append(event("footstep_double_hit", a * dt - 0.02, b * dt + 0.05,
                             0.9 - 0.05 * diff, dur,
                             "1歩の間隔内に同程度の強さの接地が2回（2重打ち・素材重複の候補）",
                             gap_ms=gap * 1000, level_diff_db=diff))
    ordered = sorted(env)
    floor = ordered[len(env) // 10] if env else 0
    smooth = [db(sum(10 ** (v / 10) for v in env[i:i + 4]) / 4) for i in range(len(env))]
    tails = []
    for n, g in enumerate(steps):
        k = max(g, key=env.__getitem__)
        end = steps[n + 1][0] - int(0.03 / dt) if n + 1 < len(steps) else len(env)
        if env[k] - floor < 30:
            continue                # not enough decay range to measure
        t10 = next((i for i in range(k, end) if smooth[i] <= env[k] - 10), None)
        t25 = next((i for i in range(k, end) if smooth[i] <= env[k] - 25), None)
        if t10 is not None and t25 is not None:
            tails.append(((t25 - t10) * dt * 4, k, t25))
    # A room colours every step, so judge the median. One long tail is only a scuff
    # or a creak unless it is extreme.
    typical = median(t[0] for t in tails) if tails else None
    limit = 0.8 if typical is not None and typical >= 0.8 else 1.6
    for rt60, k, t25 in tails:
        if rt60 >= limit:
            out.append(event("excessive_reverb_tail", k * dt, t25 * dt, rt60 / 2, dur,
                             "接地後の減衰が長い（室内残響・きしみ・引きずりの候補）",
                             estimated_rt60_sec=rt60))
    info = dict(steps=len(steps), double_contacts=len(doubles), double_hits_treated_as_gait=gait,
                median_rt60_sec=None if typical is None else round(typical, 2),
                rt60_measured_steps=len(tails))
    return out, info


# ---------------------------------------------------------------- scan

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def scan(path, profile, speech_threshold=None, clean=None):
    """Scan one WAV. `clean` = (min_clean_sec, guard_sec, max_segment_sec) or None."""
    cfg = PROFILES[profile]
    info, low, rate, env, level, bdt = load(path, per_channel=cfg["continuity"])
    dur = info["frames"] / info["sample_rate"]
    result = dict(file=os.path.abspath(path), profile=profile, duration_sec=round(dur, 2),
                  format=dict(sample_rate=info["sample_rate"], channels=info["channels"],
                              bits=info["bits"], float=info["float"], mix=info["mix"]),
                  rms_dbfs=round(info["rms_dbfs"], 1))
    invalid = ("0 フレーム（空ファイル）" if not info["frames"]
               else "NaN または無限大のサンプルを含む" if not info["finite"]
               else "ほぼ完全な無音（RMS %.1f dBFS）" % info["rms_dbfs"]
               if info["rms_dbfs"] < SILENT_DBFS else None)
    events, review = [], []
    if info["truncated"]:
        review.append("ヘッダーの長さよりデータが短い（途中で切れたファイルの可能性）")
    if invalid:
        review.append(invalid)
        result.update(harmonic_track_db=None, features={})
    else:
        dt = FFT_HOP / rate
        feats = frame_features(low, rate)
        strength = sorted(f[0] for f in feats) or [0.0]
        speech_level = [f[2] for f in feats]
        per_min = 1 / max(dur / 60, 1 / 6)      # one click in a short clip is not "60/min"
        features = dict(harmonic_track_max_db=strength[-1],
                        band_outlier_max=band_outlier(feats, dt))
        if not cfg["footsteps"]:        # the walking rhythm itself would dominate it
            features["speech_mod_max"] = max([syllabic_depth(speech_level, c)
                                              for c in range(0, len(feats), 16)] or [0.0])
        events = detect_speech(feats, dt, dur, speech_threshold or cfg["speech"])
        if cfg["rumble_db"] is not None:
            found = detect_rumble(feats, dt, dur, cfg["rumble_db"], cfg["rumble_dbfs"],
                                  cfg["rumble_sec"])
            features["rumble_density"] = len(found) * per_min
            events += found
        if cfg["transient_db"] is not None:
            found = detect_transient(env, bdt, dur, cfg["transient_db"], cfg["click_only"])
            features["transient_density"] = len(found) * per_min
            events += found
        if cfg["continuity"]:
            # An out-of-phase file is analysed from L alone, so its "mix" is not both sides.
            found = [] if info["mix"] == "left" else detect_dropout(level, bdt, dur)
            found += detect_channel_dropouts(info["channel_levels"], bdt, dur, found)
            for n, one in enumerate(info["channel_levels"]):
                if one and max(one) < -75:
                    review.append("%s チャンネルが全編ほぼ無音（片チャンネルの欠落の可能性）"
                                  % channel_name(n))
            events += found + detect_level_jump(level, bdt, dur, found)
        if cfg["footsteps"]:
            found, steps = detect_footsteps(env, bdt, dur)
            result["footsteps"] = steps
            features["reverb_rt60_median"] = steps["median_rt60_sec"]
            if steps["steps"]:
                features["double_contact_ratio"] = steps["double_contacts"] / steps["steps"]
            if steps["double_hits_treated_as_gait"]:
                review.append("2重接地が %d/%d 歩（25%%超）あり、歩き方とみなして個別報告を止めた。"
                              "2重打ち・素材重複でないか全歩を聴く"
                              % (steps["double_contacts"], steps["steps"]))
            events += found
        result.update(
            harmonic_track_db=dict(p95=round(strength[int(len(strength) * 0.95)], 1),
                                   max=round(strength[-1], 1)),
            features={k: None if v is None else round(v, 2) for k, v in features.items()})
    events.sort(key=lambda e: (e["start_sec"], e["type"]))
    summary = {}
    for e in events:
        s = summary.setdefault(e["type"], dict(count=0, total_sec=0.0, max_score=0.0))
        s["count"] += 1
        s["total_sec"] = round(s["total_sec"] + e["end_sec"] - e["start_sec"], 2)
        s["max_score"] = max(s["max_score"], e["score"])
    status = "INVALID" if invalid else "SUSPECT" if events else "NO_CANDIDATES"
    result.update(status=status, stage1_status=status, verdict=None, listening_required=True,
                  needs_review=bool(review), review_reasons=review,
                  summary=summary, events=events)
    if clean:
        result["clean_proposals"] = propose_clean(
            events, 0.0 if invalid else dur, level, bdt, *clean)
    return result


def propose_clean(events, dur, level, dt, min_sec, guard, max_sec):
    """Complement of the detected ranges. Always "proposed": only listening can approve."""
    masked = merge([(max(0.0, e["start_sec"] - guard), min(dur, e["end_sec"] + guard))
                    for e in events], 0.0)
    gaps, at = [], 0.0
    for a, b in masked + [[dur, dur]]:
        if a - at >= min_sec - 1e-6:
            gaps.append((at, a))
        at = max(at, b)
    segments = []
    for a, b in gaps:
        for c, d in split_range(a, b, level, dt, min_sec, max_sec):
            c = math.ceil(c * 100 - 1e-6) / 100
            d = min(math.floor(d * 100 + 1e-6) / 100, round(c + max_sec, 2))
            segments.append(dict(status="proposed", start_sec=c, end_sec=d,
                                 duration_sec=round(d - c, 2)))
    return dict(note="検知区間の補集合にすぎない。全区間を試聴するまで approved にしない",
                min_clean_sec=min_sec, guard_sec=guard, max_segment_sec=max_sec,
                masked=[dict(start_sec=round(a, 2), end_sec=round(b, 2)) for a, b in masked],
                segments=segments)


def split_range(a, b, level, dt, min_sec, max_sec):
    """Split into parts of min_sec..max_sec, cutting at the quietest nearby moment."""
    n = math.ceil((b - a - 0.01) / max_sec - 1e-6)     # a 60.001 s loop is one 60 s part
    if n <= 1:
        return [(a, b)]
    if n * min_sec > b - a:         # equal parts would be too short: keep full-length ones
        return [(a + i * max_sec, a + (i + 1) * max_sec) for i in range(n - 1)]
    cuts, half = [a], int(0.25 / dt)
    for k in range(1, n):
        rest = n - k
        target = a + (b - a) * k / n
        lo = max(cuts[-1] + min_sec, b - rest * max_sec, target - 5)
        hi = min(cuts[-1] + max_sec, b - rest * min_sec, target + 5)
        spots = [lo + 0.1 * i for i in range(int(max(0.0, hi - lo) / 0.1) + 1)]
        cuts.append(round(min(spots, key=lambda t: (
            round(median(level[max(0, int(t / dt) - half):int(t / dt) + half] or [0.0]), 1),
            abs(t - target))), 2))
    return list(zip(cuts, cuts[1:] + [b]))


def decode_to_wav(path, folder):
    tool = shutil.which("afconvert")
    if not tool:
        raise WavError("afconvert not found; cannot decode %s" % os.path.splitext(path)[1])
    out = os.path.join(folder, "decoded.wav")
    p = subprocess.run([tool, "-f", "WAVE", "-d", "LEF32", os.path.abspath(path), out],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=600)
    if p.returncode or not os.path.isfile(out):
        text = " ".join(p.stdout.decode("utf-8", "replace").split())
        raise WavError("afconvert failed (%d): %s" % (p.returncode, text[:200]))
    return out


def scan_job(job):
    item, profile, threshold, clean, use_afconvert = job
    path = item["path"]
    try:
        digest = sha256(path)
        if item.get("sha256") not in (None, digest):
            raise WavError("SHA-256 differs from the manifest")
        if path.lower().endswith(OTHER_AUDIO_EXT):
            if not use_afconvert:
                raise WavError("unsupported audio format %s: not scanned "
                               "(use --decode-with-afconvert)" % os.path.splitext(path)[1])
            with tempfile.TemporaryDirectory() as tmp:
                r = scan(decode_to_wav(path, tmp), profile, threshold, clean)
            r.update(file=os.path.abspath(path), decoded_with="afconvert")
        else:
            r = scan(path, profile, threshold, clean)
        r.update(sha256=digest, slot=item["slot"])
        return r, None
    except (OSError, WavError, struct.error, subprocess.SubprocessError) as e:
        return None, dict(file=os.path.abspath(path), slot=item["slot"], error=str(e))


# ---------------------------------------------------------------- inputs

def folder_slot(path):
    """theme/slot style name taken from the two directories above the file."""
    return "/".join(os.path.dirname(os.path.abspath(path)).split(os.sep)[-2:])


def collect(paths):
    """Return (items, errors, warnings). Known audio in any format is listed, never dropped.

    Files of an unknown type may be audio, so they are named in warnings.
    """
    items, errors, warnings = [], [], []

    def walk_error(e):
        errors.append(dict(file=os.path.abspath(e.filename or "?"), slot=None, error=str(e)))
    for p in paths:
        if not os.path.isdir(p):
            items.append(dict(path=p, slot=folder_slot(p)))
            continue
        for root, dirs, names in os.walk(p, onerror=walk_error):
            dirs.sort()
            for d in dirs:
                if os.path.islink(os.path.join(root, d)):
                    errors.append(dict(file=os.path.abspath(os.path.join(root, d)), slot=None,
                                       error="linked directory is not followed; pass it directly"))
            for n in sorted(names):
                q = os.path.join(root, n)
                if n.startswith("._"):
                    continue
                if n.lower().endswith(WAV_EXT + OTHER_AUDIO_EXT):
                    items.append(dict(path=q, slot=folder_slot(q)))
                elif not n.startswith(".") and not n.lower().endswith(SIDECAR_EXT):
                    warnings.append(dict(file=os.path.abspath(q), slot=folder_slot(q),
                                         warning="unknown file type: not scanned"))
    return items, errors, warnings


def read_manifest(path):
    """Read sfx-collector manifest.jsonl or pool_manifest.json. Returns (items, errors)."""
    items, errors = [], []

    def bad(where, why):
        errors.append(dict(file="%s%s" % (os.path.abspath(path), where), slot=None, error=why))
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        bad("", str(e))
        return items, errors
    records = []
    try:
        whole = json.loads(text)
        records = [("", r) for r in whole["files"]] if "files" in whole else [("", whole)]
    except (ValueError, TypeError, KeyError):
        for n, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    records.append((":%d" % n, json.loads(line)))
                except ValueError as e:
                    bad(":%d" % n, "broken JSON: %s" % e)
    for where, r in records:
        if not isinstance(r, dict) or not isinstance(r.get("file"), str):
            bad(where, "record has no file")
            continue
        q = os.path.join(os.path.dirname(os.path.abspath(path)), r["file"])
        slot = "/".join(str(r[k]) for k in ("theme", "slot") if r.get(k)) or folder_slot(q)
        items.append(dict(path=q, slot=slot, sha256=r.get("sha256")))
    return items, errors


# ---------------------------------------------------------------- candidate comparison

def compare_slots(results, errors):
    """Rank the candidates of each slot feature by feature.

    Each value is compared with the median and floored MAD of the *other* candidates.
    Features are never averaged: one strong outlier must not be hidden by good values.
    """
    slots = {}
    for r in results:
        slots.setdefault(r["slot"], []).append(r)
    out = []
    for slot in sorted(set(slots) | {e["slot"] for e in errors if e["slot"]}):
        members = slots.get(slot, [])
        valid = [r for r in members if r["status"] != "INVALID"]
        rows = []
        for r in members:
            deviations, outliers, ranks = {}, [], {}
            for name, (floor, label) in COMPARE.items():
                v = r["features"].get(name)
                others = [o["features"][name] for o in valid
                          if o is not r and o["features"].get(name) is not None]
                if v is None or not others:
                    continue
                ranks[name] = 1 + sum(o < v for o in others)
                if len(others) < 2:         # one other value says nothing about spread
                    continue
                mid = median(others)
                spread = max(floor, 1.4826 * median(abs(o - mid) for o in others))
                z = (v - mid) / spread
                deviations[name] = round(z, 2)
                if z >= OUTLIER_Z:
                    outliers.append(dict(
                        feature=name, value=v, others_median=round(mid, 2),
                        spread=round(spread, 2), deviation=round(z, 2),
                        reason="%sが他候補より大きい（%.1f、他候補の中央値 %.1f）" % (label, v, mid)))
            outliers.sort(key=lambda o: -o["deviation"])
            strong = sum(o["deviation"] >= REJECT_Z for o in outliers)
            status = ("INVALID" if r["status"] == "INVALID"
                      else "REJECT" if len(valid) >= MIN_SLOT_FOR_REJECT and strong >= 2
                      else "SUSPECT" if outliers or r["events"] or r["needs_review"]
                      else "KEEP_FOR_LISTENING")
            reasons = [o["reason"] for o in outliers] + r["review_reasons"] + [
                "ファイル内の候補 %s %d 件" % (k, v["count"]) for k, v in r["summary"].items()]
            rows.append(dict(file=r["file"], recommended_status=status, slot_outliers=outliers,
                             reasons=reasons, deviations=deviations, feature_ranks=ranks,
                             features=r["features"]))
        order = ("KEEP_FOR_LISTENING", "SUSPECT", "REJECT", "INVALID")
        score = {r["file"]: max([e["score"] for e in r["events"]] or [0.0]) for r in members}
        rows.sort(key=lambda c: (order.index(c["recommended_status"]),
                                 max([0.0] + list(c["deviations"].values())),
                                 score[c["file"]], c["file"]))
        for n, c in enumerate(rows, 1):
            c["rank"] = n
        unread = [e["file"] for e in errors if e["slot"] == slot]
        notes = []
        if len(valid) < 3:
            notes.append("比較できる候補が 3 本未満のため、候補間の外れ値は判定していない")
        elif len(valid) < MIN_SLOT_FOR_REJECT:
            notes.append("候補が 5 本未満のため、候補間の差だけでは REJECT を推奨しない")
        if unread:
            notes.append("読めなかった候補がある。順位は不完全")
        out.append(dict(slot=slot, candidate_count=len(valid), complete=not unread, unread=unread,
                        notes=notes, candidates=rows))
    return out


# ---------------------------------------------------------------- output

def print_text(r):
    print("%s  %s  [%s, %.1fs]" % (r["status"], r["file"], r["profile"], r["duration_sec"]))
    for why in r["review_reasons"]:
        print("  NEEDS REVIEW: " + why)
    if "footsteps" in r:
        print("  footsteps: " + " ".join("%s=%s" % kv for kv in r["footsteps"].items()))
    for e in r["events"]:
        ev = " ".join("%s=%s" % kv for kv in e["evidence"].items())
        print("  %7.2f-%7.2fs  %-22s score=%.2f  %s%s" % (
            e["start_sec"], e["end_sec"], e["type"], e["score"],
            "channel=%s " % e["channel"] if "channel" in e else "", ev))
    if "clean_proposals" in r:
        for s in r["clean_proposals"]["segments"]:
            print("  %7.2f-%7.2fs  proposed (listen before approving)" % (s["start_sec"], s["end_sec"]))
        if not r["clean_proposals"]["segments"]:
            print("  no segment long enough to propose")


def print_slot(s):
    print("\nSLOT %s  (%d candidates)" % (s["slot"], s["candidate_count"]))
    for n in s["notes"]:
        print("  note: " + n)
    for c in s["candidates"]:
        print("  #%d  %-18s  %s" % (c["rank"], c["recommended_status"], os.path.basename(c["file"])))
        for why in c["reasons"]:
            print("        - " + why)
    for f in s["unread"]:
        print("  --  UNREAD              " + os.path.basename(f))


def main():
    ap = argparse.ArgumentParser(description="Nominate audio ranges that may not fit the scene. "
                                             "Never a PASS: listen to the audio afterwards.")
    ap.add_argument("paths", nargs="*", help="audio files or directories (recursive)")
    ap.add_argument("--manifest", action="append", default=[],
                    help="sfx-collector manifest.jsonl or pool_manifest.json (repeatable)")
    ap.add_argument("--profile", choices=sorted(PROFILES), default="unmanned_nature")
    ap.add_argument("--compare-by-slot", action="store_true",
                    help="rank candidates of the same slot (manifest slot, or parent directory)")
    ap.add_argument("--propose-clean", action="store_true",
                    help="propose ranges away from every detected event")
    ap.add_argument("--min-clean-sec", type=float, default=15)
    ap.add_argument("--guard-sec", type=float, default=2)
    ap.add_argument("--max-segment-sec", type=float, default=60)
    ap.add_argument("--decode-with-afconvert", action="store_true",
                    help="decode FLAC, AIFF, etc. to a temporary WAV (macOS)")
    ap.add_argument("--speech-threshold", type=float, help="harmonic track dB (default: per profile)")
    ap.add_argument("--jobs", type=int, default=4, help="files scanned in parallel (default 4)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    ap.add_argument("--self-test", action="store_true", help="run test_scan_anomalies.py")
    args = ap.parse_args()
    if args.self_test:
        return subprocess.call([sys.executable, os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "test_scan_anomalies.py")])
    if not args.paths and not args.manifest:
        ap.error("give an audio file, a directory, --manifest, or --self-test")
    if not (0 < args.min_clean_sec <= args.max_segment_sec < math.inf
            and 0 <= args.guard_sec < math.inf):
        ap.error("need 0 < --min-clean-sec <= --max-segment-sec and --guard-sec >= 0")
    found, errors, warnings = collect(args.paths)
    for m in args.manifest:
        more, bad = read_manifest(m)
        found, errors = more + found, errors + bad
    items = {}
    for item in found:              # manifest entries first: they carry slot and hash
        items.setdefault(os.path.realpath(item["path"]), item)
    clean = (args.min_clean_sec, args.guard_sec, args.max_segment_sec) if args.propose_clean else None
    jobs = [(i, args.profile, args.speech_threshold, clean, args.decode_with_afconvert)
            for i in items.values()]
    if not jobs and not errors:
        errors.append(dict(file=", ".join(args.paths + args.manifest), slot=None,
                           error="no audio files found"))
    for e in errors:
        print("ERROR  %(file)s: %(error)s" % e, file=sys.stderr)
    for w in warnings:
        print("WARN   %(file)s: %(warning)s" % w, file=sys.stderr)
    results = []
    workers = min(max(1, args.jobs), len(jobs))
    pool = ProcessPoolExecutor(workers) if workers > 1 else None
    for r, error in (pool.map if pool else map)(scan_job, jobs):
        if error:
            errors.append(error)
            print("ERROR  %(file)s: %(error)s" % error, file=sys.stderr)
            continue
        results.append(r)
        if not args.json:
            print_text(r)
    output = dict(stage=1, note="Scan only. Listening is required before any approval.",
                  results=results, errors=errors, warnings=warnings)
    if args.compare_by_slot:
        output["slots"] = compare_slots(results, errors)
        if not args.json:
            for s in output["slots"]:
                print_slot(s)
    if args.json:
        print(json.dumps(output, ensure_ascii=False, indent=2))
    return 2 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
