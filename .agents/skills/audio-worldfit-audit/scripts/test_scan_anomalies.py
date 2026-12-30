#!/usr/bin/env python3
"""Tests for scan_anomalies.py. Python standard library only.

  python3 test_scan_anomalies.py              # everything
  python3 test_scan_anomalies.py synthetic    # one or more groups by name

The real_* groups need the collected originals. Set AUDIO_WORLDFIT_LIBRARY to the
folder that holds dawn_cape_ambience/ if it is not in the default place. They are
reported as SKIP, not as passed, when the originals are missing.
"""
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from scan_anomalies import OTHER_AUDIO_EXT, compare_slots, scan  # noqa: E402

SCANNER = os.path.join(HERE, "scan_anomalies.py")
LIBRARY = os.environ.get("AUDIO_WORLDFIT_LIBRARY") or os.path.expanduser(
    "~/Downloads/素材集/library/originals")


# ---------------------------------------------------------------- helpers

def write_wav(path, chans, sr, bits, is_float=False):
    flat = [v for frame in zip(*chans) for v in frame]
    if is_float:
        data = struct.pack("<%df" % len(flat), *flat)
    elif bits == 24:
        data = b"".join(int(v * 8388607).to_bytes(3, "little", signed=True) for v in flat)
    else:
        top = 2 ** (bits - 1) - 1
        data = struct.pack("<%d%s" % (len(flat), "h" if bits == 16 else "i"),
                           *[int(v * top) for v in flat])
    n = len(chans)
    head = struct.pack("<HHIIHH", 3 if is_float else 1, n, sr, sr * n * bits // 8, n * bits // 8, bits)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " +
                struct.pack("<I", 16) + head + b"data" + struct.pack("<I", len(data)) + data)


def synth_sea(sec, sr, seed, level=0.05):
    """Low-passed noise with slow swell: steady wind and waves."""
    rnd, y, out = random.Random(seed), 0.0, []
    for i in range(int(sec * sr)):
        w = rnd.uniform(-1, 1)
        y = 0.9 * y + 0.1 * w
        out.append(level * (2 * y + 0.3 * w) * (1 + 0.5 * math.sin(2 * math.pi * 0.12 * i / sr)))
    return out


def add_voice(x, sr, start, sec, f0, amp=0.03):
    """Voiced sound, 300-3400 Hz, 4.5 Hz syllables, gliding pitch."""
    phase = 0.0
    for i in range(int(sec * sr)):
        t = i / sr
        f = f0 * (1 + 0.08 * math.sin(2 * math.pi * 1.3 * t))
        phase += 2 * math.pi * f / sr
        gate = max(0.0, math.sin(2 * math.pi * 2.25 * t)) ** 0.5 + max(0.0, -math.sin(2 * math.pi * 2.25 * t)) ** 0.5
        x[int(start * sr) + i] += amp * gate * sum(
            math.sin(h * phase) / h ** 0.5 for h in range(1, 13) if 300 <= h * f <= 3400) / 2
    return x


def synth_steps(sec, sr, tail=0.03, double_at=None, heel_toe=False):
    rnd = random.Random(5)
    x = [rnd.uniform(-1, 1) * 0.0005 for _ in range(int(sec * sr))]

    def hit(t, amp):
        for i in range(int(min(1.0, tail * 8) * sr)):
            j = int(t * sr) + i
            if j < len(x):
                x[j] += amp * rnd.uniform(-1, 1) * math.exp(-i / sr / tail)
    n, t = 0, 0.5
    while t < sec - 0.5:
        hit(t, 0.4)
        if heel_toe or n == double_at:
            hit(t + 0.12, 0.35)
        n, t = n + 1, t + 0.9
    return x


def cli(*args, path=None):
    """Run the scanner as a user would. Returns (exit code, parsed JSON)."""
    env = dict(os.environ) if path is None else dict(os.environ, PATH=path)
    p = subprocess.run([sys.executable, SCANNER, "--json", "--jobs", "2"] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    return p.returncode, json.loads(p.stdout.decode("utf-8"))


def digest_of(folder):
    out = {}
    for root, _, names in os.walk(folder):
        for n in names:
            q = os.path.join(root, n)
            out[q] = (os.path.getsize(q), os.stat(q).st_mtime_ns)
    return out


# ---------------------------------------------------------------- groups
# Each group yields (name, ok, detail). ok=None means skipped.

def synthetic(tmp):
    """The 21 checks carried over from v1, conditions unchanged."""
    out, path = [], os.path.join(tmp, "t.wav")

    def check(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    def run(chans, sr, profile="unmanned_nature", bits=24, is_float=False):
        write_wav(path, chans, sr, bits, is_float)
        r = scan(path, profile)
        brief = ", ".join("%s %.1f-%.1fs" % (e["type"], e["start_sec"], e["end_sec"])
                          for e in r["events"])
        return r, brief or "no candidates"

    def hits(r, kind, a, b):
        return [e for e in r["events"] if e["type"] == kind
                and e["start_sec"] < b and e["end_sec"] > a]

    def only(r, kind):
        return {e["type"] for e in r["events"]} <= {kind}

    for seed in range(4):
        r, d = run([synth_sea(20, 16000, seed)], 16000)
        check("steady sea noise has no candidates (seed %d)" % seed, not r["events"], d)
    check("scanner never issues a verdict", r["verdict"] is None and r["listening_required"])

    for label, f0 in (("adult 140Hz", 140), ("adult 220Hz", 220), ("child 380Hz", 380)):
        r, d = run([add_voice(synth_sea(12, 16000, 9), 16000, 5, 2, f0)], 16000)
        check("voice detected: " + label, hits(r, "speech_like_activity", 5, 7)
              and all(4.5 < e["start_sec"] and e["end_sec"] < 7.6 for e in r["events"])
              and only(r, "speech_like_activity")
              and all(abs(e["evidence"]["pitch_hz"] / f0 - 1) < 0.15 for e in r["events"]), d)

    for sr, bits, flt, ch in ((48000, 24, False, 2), (44100, 16, False, 1),
                              (48000, 32, True, 2), (96000, 32, False, 1)):
        x = add_voice(synth_sea(6, sr, 3), sr, 2, 1.5, 250)
        r, d = run([x] * ch, sr, bits=bits, is_float=flt)
        check("format %dHz %dbit%s %dch" % (sr, bits, " float" if flt else "", ch),
              bool(hits(r, "speech_like_activity", 2, 3.5)) and abs(r["duration_sec"] - 6) < 0.01, d)
    x = add_voice(synth_sea(6, 16000, 3), 16000, 2, 1.5, 250)
    r, d = run([x, [-v for v in x]], 16000)
    check("out-of-phase stereo is not cancelled", bool(hits(r, "speech_like_activity", 2, 3.5)), d)

    x = synth_sea(15, 16000, 4)
    for i in range(8000):
        x[8 * 16000 + i] += 0.6 * math.sin(math.pi * i / 8000) * math.sin(2 * math.pi * 45 * i / 16000)
    r, d = run([x], 16000)
    check("wind rumble burst detected", hits(r, "wind_rumble_burst", 8, 8.5)
          and only(r, "wind_rumble_burst"), d)

    x = synth_sea(15, 16000, 6)
    rnd = random.Random(1)
    for i in range(160):
        x[6 * 16000 + i] += 0.7 * rnd.uniform(-1, 1) * math.exp(-i / 40)
    r, d = run([x], 16000)
    check("transient detected", hits(r, "unexpected_transient", 5.9, 6.1)
          and only(r, "unexpected_transient"), d)

    x = [a + b for a, b in zip(synth_sea(12, 16000, 6), synth_steps(12, 16000))]
    r, d = run([x], 16000, "master_mix")
    check("master: scripted footsteps are not candidates", not r["events"], d)
    for i in range(8):
        x[7 * 16000 + i] += 0.8 * (-1) ** i
    r, d = run([x], 16000, "master_mix")
    check("master: edit click detected", hits(r, "unexpected_transient", 6.9, 7.1)
          and len(r["events"]) == 1, d)

    foot = "footstep_outdoor"
    r, d = run([synth_steps(9, 16000)], 16000, foot)
    check("clean footsteps have no candidates", not r["events"] and r["footsteps"]["steps"] == 9, d)
    r, d = run([synth_steps(9, 16000, double_at=4)], 16000, foot)
    check("footstep double hit detected", len(hits(r, "footstep_double_hit", 4.0, 4.4)) == 1
          and len(r["events"]) == 1, d)
    r, d = run([synth_steps(9, 16000, heel_toe=True)], 16000, foot)
    check("regular heel-toe gait is not a double hit", not r["events"], d)
    r, d = run([synth_steps(9, 16000, tail=0.2)], 16000, foot)
    check("long reverb tail detected", bool(hits(r, "excessive_reverb_tail", 0, 9))
          and only(r, "excessive_reverb_tail"), d)

    return out


def invalid(tmp):
    noise = synth_sea(5, 16000, 1)
    for name, x, bits, flt, want in (
            ("empty file (0 frames)", [], 24, False, "INVALID"),
            ("digital silence", [0.0] * 80000, 24, False, "INVALID"),
            ("one-LSB noise below -90 dBFS", [v * 1e-4 for v in noise], 32, True, "INVALID"),
            ("NaN samples", noise[:-1] + [float("nan")], 32, True, "INVALID"),
            ("quiet but real audio (about -70 dBFS)", [v * 0.012 for v in noise], 24, False,
             "NO_CANDIDATES")):
        p = os.path.join(tmp, "x.wav")
        write_wav(p, [x], 16000, bits, flt)
        rc, d = cli(p, "--propose-clean", "--min-clean-sec", "3")
        r = d["results"][0]
        yield ("%s -> %s" % (name, want), r["status"] == want and rc == 0
               and r["needs_review"] == (want == "INVALID")
               and bool(r["clean_proposals"]["segments"]) == (want != "INVALID"),
               "%s rms=%s" % (r["status"], r["rms_dbfs"]))
    with open(p, "rb") as f:
        raw = f.read()
    with open(p, "wb") as f:
        f.write(raw[:len(raw) // 2])
    r = scan(p, "unmanned_nature")
    yield "truncated WAV needs review", r["needs_review"], str(r["review_reasons"])


def formats(tmp):
    def errors(d):
        return [os.path.basename(e["file"]) for e in d["errors"]]
    pool = os.path.join(tmp, "slot")
    os.mkdir(pool)
    wav = os.path.join(pool, "a.wav")
    write_wav(wav, [add_voice(synth_sea(8, 16000, 3), 16000, 3, 1.5, 250)], 16000, 24)
    for n in ("b.flac", "c.AIFF", "d.mp3", "e.ogg", "f.m4a", "g.aif"):
        with open(os.path.join(pool, n), "wb") as f:
            f.write(b"not really audio")
    with open(os.path.join(pool, "notes.txt"), "w") as f:
        f.write("x")
    others = ["b.flac", "c.AIFF", "d.mp3", "e.ogg", "f.m4a", "g.aif"]
    rc, d = cli(pool, "--compare-by-slot")
    yield ("directory: other audio formats are errors, exit 2",
           rc == 2 and errors(d) == others and len(d["results"]) == 1, str(errors(d)))
    yield ("a slot with unread files is marked incomplete",
           not d["slots"][0]["complete"] and len(d["slots"][0]["unread"]) == 6, "")
    mixed = os.path.join(tmp, "mixed")
    os.mkdir(mixed)
    shutil.copy(wav, mixed)
    for n in ("mystery.xyz", "noext", "notes.txt", ".DS_Store", "._a.wav"):
        with open(os.path.join(mixed, n), "wb") as f:
            f.write(b"x")
    rc, d = cli(mixed)
    warned = [os.path.basename(w["file"]) for w in d["warnings"]]
    yield ("unknown file types are warned about, not dropped silently",
           rc == 0 and len(d["results"]) == 1 and warned == ["mystery.xyz", "noext"], str(warned))
    every = os.path.join(tmp, "every")
    os.mkdir(every)
    names = sorted("x" + e for e in OTHER_AUDIO_EXT)
    for n in names:
        with open(os.path.join(every, n), "wb") as f:
            f.write(b"x")
    rc, d = cli(every)
    added = {"x" + e for e in (".webm", ".mov", ".mp2", ".tta", ".dsf", ".3gp", ".aax")}
    yield ("every known audio extension is an error, exit 2",
           rc == 2 and sorted(errors(d)) == names and added <= set(names), "%d names" % len(names))
    man = os.path.join(tmp, "manifest.jsonl")
    with open(man, "w") as f:
        for n in ("a.wav", "b.flac", "missing.wav"):
            f.write(json.dumps(dict(theme="t", slot="s", file="slot/" + n)) + "\n")
        f.write("{broken\n")
    rc, d = cli("--manifest", man)
    yield ("manifest: flac, missing file, broken line are errors, exit 2",
           rc == 2 and len(d["errors"]) == 3 and d["results"][0]["slot"] == "t/s", str(errors(d)))
    pm = os.path.join(tmp, "pool_manifest.json")
    with open(pm, "w") as f:
        json.dump(dict(files=[dict(theme="t", slot="s", file="slot/a.wav", sha256="0" * 64)]), f)
    rc, d = cli("--manifest", pm)
    yield ("manifest: changed file (SHA-256) is an error", rc == 2 and not d["results"],
           d["errors"][0]["error"])
    empty = os.path.join(tmp, "empty")
    os.mkdir(empty)
    rc, d = cli(empty)
    yield "directory without audio: exit 2 and an error", rc == 2 and len(d["errors"]) == 1, ""
    rc, d = cli(pool, "--decode-with-afconvert", path=empty)
    yield ("afconvert missing: errors, exit 2", rc == 2 and errors(d) == others,
           d["errors"][0]["error"])
    if not shutil.which("afconvert"):
        yield "decode with afconvert", None, "afconvert not available"
        return
    rc, d = cli(pool, "--decode-with-afconvert")
    yield ("afconvert failure on broken files: errors, exit 2", rc == 2 and errors(d) == others,
           d["errors"][0]["error"])
    good = os.path.join(tmp, "good")
    os.mkdir(good)
    for name, kind, data in (("a.flac", "flac", "flac"), ("b.aiff", "AIFF", "BEI24")):
        subprocess.run(["afconvert", "-f", kind, "-d", data, wav, os.path.join(good, name)], check=True)
    before = digest_of(good)
    rc, d = cli(good, "--decode-with-afconvert")
    same = scan(wav, "unmanned_nature")["events"]
    yield ("FLAC and AIFF decode to the same candidates as the WAV, sources untouched",
           rc == 0 and len(d["results"]) == 2 and same and digest_of(good) == before
           and all(r["events"] == same and r["file"].endswith((".flac", ".aiff"))
                   for r in d["results"]), str([len(r["events"]) for r in d["results"]]))


def master(tmp):
    p, sr = os.path.join(tmp, "m.wav"), 16000

    def run(x):
        write_wav(p, [x], sr, 24)
        r = scan(p, "master_mix")
        return r["events"], ", ".join("%s %.2f-%.2f" % (e["type"], e["start_sec"], e["end_sec"])
                                      for e in r["events"])
    base = [a + b for a, b in zip(synth_sea(14, sr, 6), synth_steps(14, sr))]
    ev, d = run(base[:6 * sr] + [0.0] * sr + base[7 * sr:])
    drop = [e for e in ev if e["type"] == "silence_dropout"]
    yield ("1 s dropout detected", len(drop) == 1 and abs(drop[0]["start_sec"] - 6) < 0.05
           and abs(drop[0]["end_sec"] - 7) < 0.05
           and not any(e["type"] == "level_jump" for e in ev), d)
    ev, d = run(base[:10 * sr] + [0.0] * (4 * sr))
    yield "audio that stops early detected", any(e["type"] == "silence_dropout" for e in ev), d
    sea = [v * 0.3 for v in synth_sea(14, sr, 6)]
    for name, before, after in (("up", 0.1, 1.0), ("down", 1.0, 0.1)):
        ev, d = run([v * (before if i < 7 * sr else after) for i, v in enumerate(sea)])
        jump = [e for e in ev if e["type"] == "level_jump"]
        yield ("20 dB step %s detected" % name, len(jump) == 1 and abs(jump[0]["start_sec"] - 7) < 0.1
               and abs(abs(jump[0]["evidence"]["step_db"]) - 20) < 3, d)
    ev, d = run([v * 10 ** (-min(1, max(0, i / sr - 5) / 4)) for i, v in enumerate(sea)])
    yield "slow 20 dB fade is not a step", not ev, d
    ev, d = run([v * max(0.0, 1 - max(0, i / sr - 8) / 4) for i, v in enumerate(sea)])
    yield "fade-out to silence is not a dropout", not ev, d
    loud = [v * 3 for v in synth_sea(14, sr, 6)]
    for sec in (0.8, 2, 5):
        ev, d = run([v * min(1.0, i / sr / sec) * max(0.0, min(1.0, (12 - i / sr) / sec))
                     for i, v in enumerate(loud)])
        yield "loud master with %.1f s linear fades has no candidates" % sec, not ev, d

    def stereo(left, right):
        write_wav(p, [left, right], sr, 24)
        r = scan(p, "master_mix")
        drops = [e for e in r["events"] if e["type"] == "silence_dropout"]
        return r, drops, str([(e.get("channel"), e["start_sec"], e["end_sec"]) for e in drops])

    def cut(x, a, b):
        return x[:a * sr] + [0.0] * ((b - a) * sr) + x[b * sr:]
    other = [a + b for a, b in zip(synth_sea(14, sr, 7), synth_steps(14, sr))]
    r, drops, d = stereo(base, other)
    yield "stereo without a dropout has no candidates", not r["events"] and not r["needs_review"], d
    for name, left, right in (("L", cut(base, 6, 7), other), ("R", base, cut(other, 6, 7))):
        r, drops, d = stereo(left, right)
        yield ("1 s dropout in %s only detected" % name, len(drops) == len(r["events"]) == 1
               and drops[0]["channel"] == name and abs(drops[0]["start_sec"] - 6) < 0.05
               and abs(drops[0]["end_sec"] - 7) < 0.05, d)
    r, drops, d = stereo(cut(base, 6, 7), cut(other, 6, 7))
    yield "dropout in both channels is reported once", len(drops) == 1 and "channel" not in drops[0], d
    r, drops, d = stereo(cut(base, 5, 8), cut(other, 6, 7))
    yield ("longer dropout in one channel is reported besides the shared part",
           [e.get("channel") for e in drops] == ["L", None], d)
    r, drops, d = stereo(base, cut([-v for v in base], 6, 7))
    yield ("dropout in R of an out-of-phase master detected", r["format"]["mix"] == "left"
           and [e.get("channel") for e in drops] == ["R"], d)
    r, drops, d = stereo(base, [0.0] * len(base))
    yield ("channel that is silent throughout needs review",
           any("R チャンネル" in w for w in r["review_reasons"]), str(r["review_reasons"]))


def footsteps(tmp):
    p = os.path.join(tmp, "f.wav")
    for heel_toe in (True, False):
        write_wav(p, [synth_steps(9, 16000, heel_toe=heel_toe)], 16000, 24)
        r = scan(p, "footstep_outdoor")
        yield ("suppressed double hits need review" if heel_toe else "clean walk needs no review",
               r["needs_review"] == heel_toe == bool(r["review_reasons"]), str(r["review_reasons"]))


def compare(tmp):
    def fake(name, harmonic, rumble=0.0, status="NO_CANDIDATES"):
        return dict(file=name, slot="s", status=status, events=[], summary={}, needs_review=False,
                    review_reasons=[],
                    features={} if status == "INVALID" else dict(
                        harmonic_track_max_db=harmonic, rumble_density=rumble))

    def by_name(rows):
        s = compare_slots(rows, [])[0]
        return s, {c["file"]: c for c in s["candidates"]}
    near = [fake("n%d" % i, 7 + 0.1 * i) for i in range(3)]
    _, c = by_name(near + [fake("n3", 9.0)])
    yield ("floored MAD: small differences are not outliers",
           not any(x["slot_outliers"] for x in c.values()), str(c["n3"]["deviations"]))
    s, c = by_name(near + [fake("bad", 40, 60)])
    yield ("4 candidates: extreme outlier is last but only SUSPECT",
           c["bad"]["rank"] == 4 and c["bad"]["recommended_status"] == "SUSPECT"
           and len(c["bad"]["slot_outliers"]) == 2 and bool(s["notes"]), "")
    _, c = by_name(near + [fake("bad", 40, 60), fake("empty", 0, status="INVALID")])
    yield ("an INVALID file does not count toward the 5 and ranks last",
           c["bad"]["recommended_status"] == "SUSPECT" and c["empty"]["rank"] == 5, "")
    _, c = by_name(near + [fake("n4", 7.5), fake("bad", 40, 60)])
    yield ("5 candidates: two strong outliers recommend REJECT",
           c["bad"]["recommended_status"] == "REJECT"
           and all(x["recommended_status"] == "KEEP_FOR_LISTENING"
                   for n, x in c.items() if n != "bad"), "")
    _, c = by_name([fake("a", 7), fake("b", 40)])
    yield "2 candidates: no outlier call", not c["b"]["slot_outliers"] and c["b"]["rank"] == 2, ""


def clean(tmp):
    p, sr = os.path.join(tmp, "c.wav"), 8000
    write_wav(p, [add_voice(synth_sea(150, sr, 2), sr, 20, 1.5, 250)], sr, 16)
    rc, d = cli(p, "--propose-clean")
    r = d["results"][0]
    seg, ev = r["clean_proposals"]["segments"], r["events"]
    text = str([(s["start_sec"], s["end_sec"]) for s in seg])
    yield ("every segment is proposed, 15-60 s, and 2 s away from events",
           rc == 0 and ev and len(seg) == 4 and all(
               s["status"] == "proposed" and 15 <= s["duration_sec"] <= 60
               and all(s["end_sec"] <= e["start_sec"] - 1.99 or s["start_sec"] >= e["end_sec"] + 1.99
                       for e in ev) for s in seg), text)
    yield ("split parts are contiguous", all(a["end_sec"] == b["start_sec"]
                                             for a, b in zip(seg[1:], seg[2:])), text)
    flat = json.dumps(d).lower()
    yield "output never says approved as a status", '"status": "approved"' not in flat, ""


def real_file(prefix, slot):
    folder = os.path.join(LIBRARY, "dawn_cape_ambience", slot)
    names = [n for n in sorted(os.listdir(folder)) if n.startswith(prefix)] if os.path.isdir(folder) else []
    return os.path.join(folder, names[0]) if names else None


def real_slot(tmp):
    folder = os.path.join(LIBRARY, "dawn_cape_ambience", "01_dawn_coastal_wind")
    if not os.path.isdir(folder):
        yield "real 01_dawn_coastal_wind", None, "originals not found: " + folder
        return
    before = digest_of(folder)
    rc, d = cli(folder, "--compare-by-slot")
    rows = {os.path.basename(c["file"])[:3]: c for c in d["slots"][0]["candidates"]}
    table = "; ".join("#%d %s %s" % (rows[k]["rank"], k, rows[k]["recommended_status"])
                      for k in sorted(rows, key=lambda k: rows[k]["rank"]))
    bad = rows["003"]
    yield ("real: fs487004 ranks last with slot outliers", rc == 0 and bad["rank"] == len(rows) == 4
           and any(o["feature"] == "harmonic_track_max_db" for o in bad["slot_outliers"]), table)
    yield ("real: fs829624 and fs829628 are not excluded",
           all(rows[k]["recommended_status"] == "KEEP_FOR_LISTENING" for k in ("002", "004")), "")
    ev = next(r for r in d["results"] if "/003_" in r["file"])["events"]
    yield ("real: fs487004 late voices (73.9, 78.6, 102.6 s) are candidates",
           all(any(e["type"] == "speech_like_activity" and abs(e["start_sec"] - t) < 0.2 for e in ev)
               for t in (73.9, 78.6, 102.6)), "")
    yield "real: originals untouched", digest_of(folder) == before, ""


def real_clean(tmp):
    p = real_file("003_calm_sea", "03_distant_calm_waves")
    if not p:
        yield "real fs243665", None, "original not found"
        return
    rc, d = cli(p, "--propose-clean", "--min-clean-sec", "15", "--guard-sec", "2")
    seg = d["results"][0]["clean_proposals"]["segments"]
    got = [(s["start_sec"], s["end_sec"], s["status"]) for s in seg]
    want = [(0, 35.02), (39.4, 61.87)]
    yield ("real: fs243665 proposes the two ranges around 37.02-37.40 s", rc == 0 and len(got) == 2
           and all(s == "proposed" and abs(a - x) < 0.1 and abs(b - y) < 0.1
                   for (a, b, s), (x, y) in zip(got, want)), str(got))


def real_flac(tmp):
    p = real_file("002_wind_medium", "02_ridge_grass_breeze")
    if not p:
        yield "real FLAC", None, "original not found"
        return
    rc, d = cli(p)
    yield "real: FLAC without decoding is an error, exit 2", rc == 2 and len(d["errors"]) == 1, ""
    if not shutil.which("afconvert"):
        yield "real: FLAC with afconvert", None, "afconvert not available"
        return
    rc, d = cli(p, "--decode-with-afconvert")
    yield ("real: FLAC with afconvert is scanned in full", rc == 0
           and abs(d["results"][0]["duration_sec"] - 122.28) < 0.02, d["results"][0]["status"])


GROUPS = [real_slot, synthetic, real_flac, formats, master, clean, real_clean, invalid,
          footsteps, compare]


def run_group(group):
    try:
        with tempfile.TemporaryDirectory() as tmp:
            return group.__name__, list(group(tmp))
    except Exception as e:          # a crash is a failure of that group, not of the run
        return group.__name__, [("group crashed", False, repr(e))]


def main():
    names = sys.argv[1:]
    unknown = set(names) - {g.__name__ for g in GROUPS}
    if unknown:
        print("unknown group: " + ", ".join(sorted(unknown)))
        return 2
    groups = [g for g in GROUPS if not names or g.__name__ in names]
    total = {True: 0, False: 0, None: 0}
    with ProcessPoolExecutor(min(4, len(groups))) as pool:
        for name, rows in pool.map(run_group, groups):
            for label, ok, detail in rows:
                ok = None if ok is None else bool(ok)
                total[ok] += 1
                print("%-4s  [%s] %s%s" % ({True: "ok", False: "FAIL", None: "SKIP"}[ok], name, label,
                                          "  " + detail if detail else ""))
    print("tests: %s  passed=%d failed=%d skipped=%d" % (
        "FAIL" if total[False] else "PASS", total[True], total[False], total[None]))
    return 1 if total[False] else 0


if __name__ == "__main__":
    sys.exit(main())
