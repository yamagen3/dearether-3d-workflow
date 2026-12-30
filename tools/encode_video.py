#!/usr/bin/env python3
"""共通動画エンコード＆配信圧縮テスト（標準ライブラリのみ）。Three.js の PNG 連番と UE5 の EXR 連番を同じ条件で動画にする。

  python3 tools/encode_video.py --source-type threejs --dry-run
  python3 tools/encode_video.py --source-type ue5 --audio outputs/audio_preview/dawn_cape_real_48k24b.wav
  python3 tools/encode_video.py --source-type threejs --frames-dir /tmp/clip --start-frame 2100 --end-frame 2189 --prefix clip
  python3 tools/encode_video.py --self-test

出力（docs/workflow_architecture.md 5章）:
  <prefix>_master.mov   ProRes 422 HQ 10bit + 48kHz/24bit PCM
  <prefix>_youtube.mp4  H.264 High 10Mbps + AAC 320k（マスターから変換。暗部・霧の破綻チェック用）

終了コード: 0 = 成功、または ffmpeg 未導入で案内だけ表示 / 1 = 連番・音声の不備、またはエンコード失敗 / 2 = 引数の誤り
"""
import argparse
import json
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCENE = os.path.join(ROOT, "scenes", "01_dawn_cape", "scene_spec.json")
AUDIO_DIR = os.path.join(ROOT, "outputs", "audio_preview")
AUDIO_CANDIDATES = ("dawn_cape_real_48k24b.wav", "dawn_cape_synth_48k24b.wav")  # Three.js プレビューと同じ優先順
WIDTH, HEIGHT = 1920, 1080
SOURCES = {
    "threejs": {"stem": "frame_", "digits": 5, "ext": "png", "frames": "outputs/threejs_frames", "out": "outputs/threejs_video"},
    "ue5": {"stem": "dawn_cape.", "digits": 4, "ext": "exr", "frames": "outputs/ue5_lite/exr", "out": "outputs/ue5_lite"},
}
BT709 = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]


# ---------------------------------------------------------------- 入力の検査

def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
        if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("PNG ではない")
        f.seek(-8, os.SEEK_END)
        if f.read(4) != b"IEND":
            raise ValueError("PNG が途中で切れている")
    return struct.unpack(">II", head[16:24])


def exr_size(path):
    """displayWindow の寸法。dataWindow は切り詰められることがあるので使わない。"""
    with open(path, "rb") as f:
        head = f.read(65536)
    if head[:4] != b"\x76\x2f\x31\x01":
        raise ValueError("EXR ではない")
    pos = 8
    try:
        while head[pos] != 0:
            name_end = head.index(b"\0", pos)
            type_end = head.index(b"\0", name_end + 1)
            size, = struct.unpack_from("<i", head, type_end + 1)
            if size < 0:
                break
            if head[pos:name_end] == b"displayWindow":
                x0, y0, x1, y1 = struct.unpack_from("<4i", head, type_end + 5)
                return x1 - x0 + 1, y1 - y0 + 1
            pos = type_end + 5 + size
    except (IndexError, ValueError, struct.error):
        pass
    raise ValueError("EXR のヘッダーが壊れている")


def ranges(numbers):
    """[1,2,3,7] -> '1-3, 7'"""
    spans = []
    for n in numbers:
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    text = [str(a) if a == b else f"{a}-{b}" for a, b in spans]
    return ", ".join(text[:8]) + (f" ほか {len(text) - 8} 区間" if len(text) > 8 else "")


def check_frames(folder, source, start, end, size=(WIDTH, HEIGHT)):
    """連番の欠け・破損・寸法違いを調べ、問題の説明のリストを返す。"""
    spec = SOURCES[source]
    if not os.path.isdir(folder):
        return [f"フレームのフォルダがない: {folder}"]
    pattern = re.compile(re.escape(spec["stem"]) + r"(\d{%d,})\." % spec["digits"] + spec["ext"] + r"\Z")
    found = {int(m.group(1)) for m in map(pattern.match, os.listdir(folder)) if m}
    problems = []
    missing = [i for i in range(start, end + 1) if i not in found]
    if missing:
        problems.append(f"連番の欠け {len(missing)} 枚: {ranges(missing)}")
    broken, sizes = {}, {}
    for i in range(start, end + 1):
        if i not in found:
            continue
        try:
            got = (png_size if spec["ext"] == "png" else exr_size)(os.path.join(folder, frame_name(spec, i)))
        except (OSError, ValueError) as e:
            broken.setdefault(str(e), []).append(i)
        else:
            if got != size:
                sizes.setdefault(got, []).append(i)
    problems += [f"読めないフレーム {len(v)} 枚（{k}）: {ranges(v)}" for k, v in broken.items()]
    problems += [f"寸法が {size[0]}x{size[1]} でない {len(v)} 枚（{k[0]}x{k[1]}）: {ranges(v)}" for k, v in sizes.items()]
    return problems


def frame_name(spec, index):
    return f"{spec['stem']}{index:0{spec['digits']}d}.{spec['ext']}"


def wav_info(path):
    """(サンプルレート, ビット数, チャンネル数, 秒)。wave モジュールは EXTENSIBLE 形式の 24bit を読めない版があるので自前で読む。"""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:] != b"WAVE":
            raise ValueError("RIFF/WAVE ではない")
        fmt = None
        while True:
            chunk = f.read(8)
            if len(chunk) < 8:
                raise ValueError("data チャンクがない")
            name, length = struct.unpack("<4sI", chunk)
            if name == b"fmt ":
                if length < 16:
                    raise ValueError("fmt チャンクが短い")
                body = f.read(length)
                code, channels, rate, _, align, bits = struct.unpack_from("<HHIIHH", body)
                if code == 0xFFFE and length >= 26:
                    code, = struct.unpack_from("<H", body, 24)
                if code != 1 or not rate or not align:
                    raise ValueError("整数 PCM ではない")
                fmt = rate, bits, channels, align
                f.seek(length & 1, os.SEEK_CUR)
            elif name == b"data":
                if not fmt:
                    raise ValueError("fmt チャンクがない")
                rate, bits, channels, align = fmt
                return rate, bits, channels, min(length, size - f.tell()) / align / rate
            else:
                f.seek(length + (length & 1), os.SEEK_CUR)


def check_audio(path, need_sec):
    if not path or not os.path.isfile(path):
        return [f"音声がない: {path or os.path.join(AUDIO_DIR, AUDIO_CANDIDATES[0])}"]
    try:
        rate, bits, channels, seconds = wav_info(path)
    except (OSError, ValueError, struct.error) as e:
        return [f"音声を読めない（{e}）: {path}"]
    problems = []
    if (rate, bits) != (48000, 24):
        problems.append(f"音声が 48kHz/24bit でない: {rate}Hz/{bits}bit")
    if channels not in (1, 2):
        problems.append(f"音声が {channels} チャンネル（1 か 2 が必要）")
    if seconds < need_sec - 0.001:
        problems.append(f"音声が短い: {seconds:.3f} 秒（{need_sec:.3f} 秒必要）")
    return problems


# ---------------------------------------------------------------- コマンド

def fade_filters(transitions, offset, seconds):
    """UE5 用の暗転。Three.js 版と同じ smoothstep で transitions.color へ混ぜる。

    ffmpeg の fade は黒以外の色だと 8bit RGB に落ちて縞の原因になるため、16bit の geq を暗転の区間だけに掛ける。
    """
    color = [int(transitions["color"][i:i + 2], 16) * 257 for i in (1, 3, 5)]
    out = []
    for name, sign in (("fade_in", 1), ("fade_out", -1)):
        a, b = transitions[name]["t_start"] - offset, transitions[name]["t_end"] - offset
        if b <= 0 or a >= seconds:
            continue
        u = f"clip((T-({a:g}))/{b - a:g},0,1)"
        k = f"st(0,{u});st(1,ld(0)*ld(0)*(3-2*ld(0)));" + ("" if sign > 0 else "st(1,1-ld(1));")
        planes = ":".join(f"{p}='{k}{p}(X,Y)*ld(1)+{c}*(1-ld(1))'" for p, c in zip("rgb", color))
        out.append(f"geq={planes}:enable='between(t,{max(a, 0):g},{b:g})'")
    return ["format=gbrp16le"] + out if out else []


def build_commands(source, frames_dir, audio, out_dir, prefix, start, end, fps, transitions, ffmpeg="ffmpeg"):
    """[(説明, 出力パス, argv)]。書きかけを完成品と取り違えないよう、argv は .part 付きの名前へ書く。"""
    spec, seconds, offset = SOURCES[source], (end - start + 1) / fps, start / fps
    pattern = os.path.join(frames_dir.replace("%", "%%"), f"{spec['stem']}%0{spec['digits']}d.{spec['ext']}")
    master, web = os.path.join(out_dir, f"{prefix}_master.mov"), os.path.join(out_dir, f"{prefix}_youtube.mp4")
    base = [ffmpeg, "-hide_banner", "-nostdin", "-y"]
    decode = ["-apply_trc", "iec61966_2_1"] if source == "ue5" else []  # EXR は線形。sRGB の階調へ変換して読む
    filters = fade_filters(transitions, offset, seconds) if source == "ue5" else []  # Three.js は暗転を描き込み済み
    filters += ["scale=out_color_matrix=bt709:out_range=tv", "format=yuv422p10le", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"]
    return [
        ("マスター: ProRes 422 HQ 10bit + 24bit PCM", master, base + decode + [
            "-framerate", str(fps), "-start_number", str(start), "-i", pattern,
            *(["-ss", f"{offset:.6f}"] if start else []), "-i", audio,
            "-map", "0:v:0", "-map", "1:a:0", "-vf", ",".join(filters), "-frames:v", str(end - start + 1),
            "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0", "-pix_fmt", "yuv422p10le", *BT709,
            "-c:a", "pcm_s24le", "-ar", "48000", "-t", f"{seconds:.6f}", part(master)]),
        ("配信想定: H.264 High 10Mbps + AAC 320k", web, base + [
            "-i", master, "-map", "0:v:0", "-map", "0:a:0",
            "-c:v", "libx264", "-profile:v", "high", "-preset", "slow", "-pix_fmt", "yuv420p",
            "-b:v", "10M", "-maxrate", "12M", "-bufsize", "20M", "-g", str(fps * 2), *BT709,
            "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-movflags", "+faststart", part(web)]),
    ]


def part(path):
    stem, ext = os.path.splitext(path)
    return f"{stem}.part{ext}"


def probe(path, ffprobe, frames, codec, profile, pix_fmt):
    """できた動画を ffprobe で確かめる。問題のリストを返す。"""
    run = subprocess.run([ffprobe, "-v", "error", "-count_packets", "-show_entries",
                          "stream=codec_type,codec_name,profile,width,height,pix_fmt,r_frame_rate,nb_read_packets,sample_rate", "-of", "json", path],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if run.returncode:
        return [f"ffprobe が失敗: {run.stderr.strip()}"]
    streams = {s["codec_type"]: s for s in json.loads(run.stdout)["streams"]}
    v, a = streams.get("video", {}), streams.get("audio", {})
    want = {"codec_name": codec, "profile": profile, "pix_fmt": pix_fmt, "nb_read_packets": str(frames)}
    problems = [f"{k} が {v.get(k)}（期待値 {x}）" for k, x in want.items() if v.get(k) != x]
    return problems + ([] if a.get("sample_rate") == "48000" else ["48kHz の音声がない"])


# ---------------------------------------------------------------- CLI

def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source-type", choices=sorted(SOURCES))
    ap.add_argument("--frames-dir", help="既定: " + " / ".join(f"{k}={v['frames']}" for k, v in SOURCES.items()))
    ap.add_argument("--audio", help="48kHz/24bit WAV。既定: outputs/audio_preview の real、無ければ synth")
    ap.add_argument("--out-dir", help="既定: " + " / ".join(f"{k}={v['out']}" for k, v in SOURCES.items()))
    ap.add_argument("--prefix", help="既定: dawn_cape_<source-type>")
    ap.add_argument("--start-frame", type=int, default=0, help="短尺テスト用。音声も同じ時刻から切り出す")
    ap.add_argument("--end-frame", type=int, help="この番号を含む。既定: シーンの最終フレーム")
    ap.add_argument("--dry-run", action="store_true", help="入力の検査とコマンドの表示だけ")
    ap.add_argument("--overwrite", action="store_true", help="既存の動画を作り直す")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return args
    if not args.source_type:
        ap.error("--source-type threejs|ue5 が必要です")
    if args.prefix is not None and (not args.prefix or os.path.basename(args.prefix) != args.prefix):
        ap.error("--prefix にフォルダは含められません（--out-dir を使う）")
    with open(SCENE, encoding="utf-8") as f:
        args.scene = json.load(f)
    last = args.scene["total_frames"] - 1
    args.end_frame = last if args.end_frame is None else args.end_frame
    if not 0 <= args.start_frame <= args.end_frame <= last:
        ap.error(f"フレーム範囲は 0 から {last} の間で指定してください")
    spec = SOURCES[args.source_type]
    args.frames_dir = os.path.abspath(args.frames_dir or os.path.join(ROOT, spec["frames"]))
    args.out_dir = os.path.abspath(args.out_dir or os.path.join(ROOT, spec["out"]))
    args.prefix = args.prefix or f"dawn_cape_{args.source_type}"
    found = [p for p in (os.path.join(AUDIO_DIR, n) for n in AUDIO_CANDIDATES) if os.path.isfile(p)]
    args.audio = os.path.abspath(args.audio) if args.audio else found[0] if found else None
    return args


def main(argv=None):
    args = parse(argv)
    if args.self_test:
        return self_test()
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    fps, frames = args.scene["fps"], args.end_frame - args.start_frame + 1
    audio = args.audio or os.path.join(AUDIO_DIR, AUDIO_CANDIDATES[0])
    commands = build_commands(args.source_type, args.frames_dir, audio, args.out_dir, args.prefix, args.start_frame, args.end_frame, fps, args.scene["transitions"], ffmpeg or "ffmpeg")
    print(f"入力: {args.source_type}  フレーム {args.start_frame}-{args.end_frame}（{frames} 枚 / {frames / fps:.3f} 秒）\n連番: {args.frames_dir}\n音声: {audio}")
    problems = check_frames(args.frames_dir, args.source_type, args.start_frame, args.end_frame) + check_audio(args.audio, (args.end_frame + 1) / fps)
    print("\n".join(f"NG {p}" for p in problems) if problems else "OK 連番の欠け・破損なし、音声の形式と長さも適合")
    for label, final, cmd in commands:
        print(f"\n# {label}\n#   完了後 → {final}\n{' '.join(map(shlex.quote, cmd))}")
    if not ffmpeg:
        print("\nffmpeg が見つからないため、エンコードは行いません。導入してから同じコマンドを実行してください:\n  brew install ffmpeg")
    sys.stdout.flush()
    if problems:
        return 1
    if args.dry_run or not ffmpeg:
        return 0
    exists = [final for _, final, _ in commands if os.path.exists(final)]
    if exists and not args.overwrite:
        print("\n既に動画があります。作り直すには --overwrite を付けてください:\n  " + "\n  ".join(exists))
        return 1
    os.makedirs(args.out_dir, exist_ok=True)
    wants = (("prores", "HQ", "yuv422p10le"), ("h264", "High", "yuv420p"))
    for (label, final, cmd), want in zip(commands, wants):
        print(f"\n{label} を作成中…", flush=True)
        code = subprocess.run(cmd).returncode
        if code or not os.path.isfile(part(final)):
            print(f"NG ffmpeg が失敗しました（終了コード {code}）")
            return 1
        bad = probe(part(final), ffprobe, frames, *want) if ffprobe else []
        if bad:
            print("NG 出力が仕様と違います: " + " / ".join(bad) + f"\n  確認用に残したファイル: {part(final)}")
            return 1
        os.replace(part(final), final)
        print(f"OK {final}  {os.path.getsize(final) / 1e6:.1f} MB{'' if ffprobe else '（ffprobe が無いため仕様の確認は省略）'}")
    return 0


# ---------------------------------------------------------------- 自己テスト

def fake_png(w=WIDTH, h=HEIGHT):
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", w, h) + b"\x08\x02\0\0\0" + b"\0" * 8 + b"IEND\xaeB`\x82"


def fake_exr(w=WIDTH, h=HEIGHT):
    attr = lambda name, kind, body: name + b"\0" + kind + b"\0" + struct.pack("<i", len(body)) + body
    return (b"\x76\x2f\x31\x01\x02\0\0\0" + attr(b"dataWindow", b"box2i", struct.pack("<4i", 5, 5, 9, 9))
            + attr(b"displayWindow", b"box2i", struct.pack("<4i", 0, 0, w - 1, h - 1)) + b"\0")


def fake_wav(path, seconds, rate=48000, bits=24, extensible=False):
    align, n = 2 * bits // 8, int(round(seconds * rate))
    fmt = struct.pack("<HHIIHH", 0xFFFE if extensible else 1, 2, rate, rate * align, align, bits)
    if extensible:
        fmt += struct.pack("<HHIH", 22, bits, 3, 1) + b"\0\0\0\0\x10\0\x80\0\0\xaa\0\x38\x9b\x71"
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"JUNK" + struct.pack("<I", 3) + b"abc\0" + b"data" + struct.pack("<I", n * align)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", len(body) + n * align) + body)
        f.truncate(f.tell() + n * align)


class SelfTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        with open(SCENE, encoding="utf-8") as f:
            self.transitions = json.load(f)["transitions"]

    def path(self, *names):
        return os.path.join(self.dir, *names)

    def frames(self, source, indexes, data=None):
        for i in indexes:
            with open(self.path(frame_name(SOURCES[source], i)), "wb") as f:
                f.write(data if data is not None else fake_png() if source == "threejs" else fake_exr())

    def commands(self, source, start=0, end=3149, folder="/f"):
        return build_commands(source, folder, "/a.wav", "/o", "p", start, end, 30, self.transitions)

    def cli(self, *argv, path=""):
        env = dict(os.environ, PATH=path, PYTHONDONTWRITEBYTECODE="1")
        r = subprocess.run([sys.executable, os.path.abspath(__file__), *argv], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        return r.returncode, r.stdout.decode("utf-8")

    def test_complete_sequences(self):
        for source in SOURCES:
            self.frames(source, range(10, 20))
            self.assertEqual(check_frames(self.dir, source, 10, 19), [])

    def test_gaps_at_head_middle_tail(self):
        for source in SOURCES:
            self.frames(source, [1, 2, 5, 7])
            self.assertEqual(check_frames(self.dir, source, 0, 9), ["連番の欠け 6 枚: 0, 3-4, 6, 8-9"])

    def test_other_files_do_not_fill_gaps(self):
        self.frames("threejs", [0])
        for name in ("frame_00001.png.part", "xframe_00001.png", "frame_1.png", "dawn_cape.0001.exr"):
            with open(self.path(name), "wb") as f:
                f.write(fake_png())
        self.assertEqual(check_frames(self.dir, "threejs", 0, 1), ["連番の欠け 1 枚: 1"])

    def test_broken_and_wrong_size(self):
        self.frames("threejs", [0])
        self.frames("threejs", [1], fake_png()[:-12])
        self.frames("threejs", [2], fake_png(960, 540))
        self.frames("threejs", [3], b"")
        text = "\n".join(check_frames(self.dir, "threejs", 0, 3))
        for want in ("途中で切れている）: 1", "PNG ではない）: 3", "（960x540）: 2"):
            self.assertIn(want, text)
        self.frames("ue5", [0])
        self.frames("ue5", [1], fake_exr()[:30])
        self.frames("ue5", [2], fake_exr(960, 540))
        text = "\n".join(check_frames(self.dir, "ue5", 0, 2))
        self.assertIn("壊れている）: 1", text)
        self.assertIn("（960x540）: 2", text)

    def test_missing_folder(self):
        self.assertIn("フォルダがない", check_frames(self.path("none"), "ue5", 0, 1)[0])

    def test_audio(self):
        a = self.path("a.wav")
        for ext in (False, True):
            fake_wav(a, 2, extensible=ext)
            self.assertEqual(check_audio(a, 2), [])
        self.assertIn("短い", check_audio(a, 2.1)[0])
        fake_wav(a, 1, 44100, 16)
        self.assertIn("44100Hz/16bit", check_audio(a, 1)[0])
        self.assertIn("音声がない", check_audio(None, 1)[0])
        with open(a, "wb") as f:
            f.write(b"RIFF")
        self.assertIn("読めない", check_audio(a, 1)[0])

    def test_shared_spec(self):
        """入力の読み方と暗転以外は、両ソースで同じ条件になる"""
        a, b = self.commands("threejs"), self.commands("ue5")
        tail = lambda c: c[c.index("-frames:v"):]
        self.assertEqual(tail(a[0][2]), tail(b[0][2]))
        self.assertEqual(a[1][2], b[1][2])
        master, web = " ".join(a[0][2]), " ".join(a[1][2])
        for want in ("prores_ks -profile:v 3", "yuv422p10le", "pcm_s24le -ar 48000", "-frames:v 3150", "-t 105.000000", "-color_trc bt709"):
            self.assertIn(want, master)
        for want in ("libx264 -profile:v high", "-b:v 10M", "-pix_fmt yuv420p", "aac -b:a 320k", "+faststart", "-i /o/p_master.mov"):
            self.assertIn(want, web)

    def test_threejs_command(self):
        cmd = self.commands("threejs")[0][2]
        self.assertIn("/f/frame_%05d.png", cmd)
        self.assertNotIn("-apply_trc", cmd)
        self.assertNotIn("geq", " ".join(cmd))  # 暗転を二重に掛けない
        self.assertNotIn("-ss", cmd)

    def test_ue5_command(self):
        cmd = self.commands("ue5")[0][2]
        self.assertIn("/f/dawn_cape.%04d.exr", cmd)
        self.assertLess(cmd.index("-apply_trc"), cmd.index("-i"))
        vf = cmd[cmd.index("-vf") + 1]
        self.assertEqual(vf.count("geq="), 2)
        self.assertLess(vf.index("gbrp16le"), vf.index("geq="))
        self.assertIn("between(t,0,2.5)", vf)
        self.assertIn("between(t,100,105)", vf)
        self.assertIn("1285*(1-ld(1))", vf)  # #05 を 16bit に広げた値

    def test_clip_offsets(self):
        cmd = self.commands("ue5", 2100, 2189)[0][2]
        self.assertEqual(cmd[cmd.index("-start_number") + 1], "2100")
        self.assertEqual(cmd[cmd.index("-ss") + 1], "70.000000")
        self.assertLess(cmd.index("-ss"), cmd.index("/a.wav"))
        self.assertGreater(cmd.index("-ss"), cmd.index("/f/dawn_cape.%04d.exr"))  # 映像側には掛けない
        self.assertEqual(cmd[cmd.index("-t") + 1], "3.000000")
        self.assertNotIn("geq", " ".join(cmd))
        self.assertIn("(T-(-1))/5", " ".join(self.commands("ue5", 3030, 3149)[0][2]))  # 暗転の途中から始まる

    def test_percent_in_folder(self):
        self.assertIn("/50%%/frame_%05d.png", self.commands("threejs", folder="/50%")[0][2])

    def test_cli_without_ffmpeg(self):
        for source in SOURCES:
            self.frames(source, range(3))
            fake_wav(self.path("a b.wav"), 1)
            base = ["--source-type", source, "--frames-dir", self.dir, "--audio", self.path("a b.wav"), "--out-dir", self.path("out"), "--end-frame"]
            for extra in ([], ["--dry-run"]):
                code, text = self.cli(*base, "2", *extra)
                self.assertEqual(code, 0, text)
                self.assertIn("brew install ffmpeg", text)
                self.assertIn("prores_ks", text)
                self.assertIn("a b.wav'", text)  # 貼り付けて実行できる引用
            code, text = self.cli(*base, "3", "--dry-run")
            self.assertEqual(code, 1)
            self.assertIn("連番の欠け 1 枚: 3", text)
            self.assertFalse(os.path.exists(self.path("out")))

    def test_cli_bad_arguments(self):
        for argv in ([], ["--source-type", "threejs", "--start-frame", "5", "--end-frame", "4"], ["--source-type", "ue5", "--end-frame", "3150"], ["--source-type", "ue5", "--prefix", "../x"]):
            self.assertEqual(self.cli(*argv)[0], 2, argv)

    def test_execution_with_stub(self):
        """ffmpeg の代役で実行の流れ（仮名 → 改名、上書き防止、失敗の伝達）を確かめる"""
        os.mkdir(self.path("bin"))
        stub = self.path("bin", "ffmpeg")
        self.frames("threejs", range(3))
        fake_wav(self.path("a.wav"), 1)
        argv = ["--source-type", "threejs", "--frames-dir", self.dir, "--audio", self.path("a.wav"), "--out-dir", self.path("out"), "--prefix", "p", "--end-frame", "2"]

        def write(body):
            with open(stub, "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(stub, 0o755)

        write("exit 3\n")
        self.assertEqual(self.cli(*argv, path=self.path("bin"))[0], 1)
        self.assertEqual(os.listdir(self.path("out")), [])
        write('for a in "$@"; do last="$a"; done\necho x > "$last"\n')
        code, text = self.cli(*argv, path=self.path("bin"))
        self.assertEqual(code, 0, text)
        self.assertEqual(sorted(os.listdir(self.path("out"))), ["p_master.mov", "p_youtube.mp4"])
        self.assertEqual(self.cli(*argv, path=self.path("bin"))[0], 1)
        self.assertEqual(self.cli(*argv, "--overwrite", path=self.path("bin"))[0], 0)


def self_test():
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(SelfTest))
    print(f"自己テスト: {result.testsRun} 件中 {result.testsRun - len(result.failures) - len(result.errors)} 件成功")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
