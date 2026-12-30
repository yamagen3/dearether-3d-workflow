#!/usr/bin/env python3
"""CC0 原音 (library/originals) から承認済みの音だけを、48kHz / 24-bit PCM WAV の作業プールへ書き出す。原音は読むだけで変更しない。

  <素材集>/.venv/bin/python tools/prepare_audio_pool.py                 # プール作成（試聴承認済みだけ）
  <素材集>/.venv/bin/python tools/prepare_audio_pool.py --preview       # 未承認 (proposed) の区間を試聴用に書き出すだけ
  <素材集>/.venv/bin/python tools/prepare_audio_pool.py --check         # 原音・台帳・プールを照合（書き込みなし）
  ... --allow-pending-listen                                            # 未試聴 (pending_listen) の USE_FULL も暫定で含める（作成・--check 共通）
  ... --strict-audit                                                    # 台帳に未試聴の USE_FULL が残っていれば停止（作成・--check 共通）

採否・区間・マスク・試聴証跡は scenes/<scene>/audio_selection.json で管理する。原音は全件の登録が必要。
既定で書き出すのは approved だけ。proposed / rejected の区間と HOLD / REJECT は、どのオプションでもプールに入らない。
approved には、使用範囲を覆う直接試聴の記録（試聴者・方法・範囲・タイムゾーン付き日時）が要る。継ぎ目のクロスフェードは render_audio.py の loop_extend が行う。
音量は触らない（正規化は render_audio.py の担当）。変換後に 0dBFS を超える場合だけ下げ、量を gain_db に残す。
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

ROOT = Path(__file__).resolve().parent.parent
SCENE = ROOT / "scenes" / "01_dawn_cape"
LIBRARY = Path.home() / "Downloads" / "素材集" / "library" / "originals"
THEMES = ("dawn_cape_ambience", "dawn_cape_footsteps_boots")
NOT_BED = {"dawn_cape_ambience/05_wood_boat_creak"}  # ambience テーマだがワンショットとして鳴らすスロット
SR = 48000
PEAK_LIMIT = 10 ** (-0.1 / 20)
EDGE_FADE_SEC = 0.015
BED_MIN_SEC = 15.0  # loop_extend のクロスフェードは素材長の 1/3 まで。5 秒かけるにはこの長さが要る
BED_MAX_SEC = 60.0  # render_audio.py の BED_CLIP_MAX_SEC。これより後ろは使われない

FILE_STATUS = {"USE_FULL": {"approved", "pending_listen"}, "USE_SEGMENTS": {"approved", "partially_approved", "pending_listen"},
               "HOLD": {"hold", "pending_listen"}, "REJECT": {"rejected"}}
SEGMENT_STATUS = {"proposed", "approved", "rejected"}
VERDICTS = {"approve", "partial", "reject"}
EVIDENCE = {"scan", "direct_listening", "scan+direct_listening"}
SPAN_TOLERANCE_SEC = 0.1  # 試聴範囲の両端で許す端数

TEXT, SPAN = "空でない文字列", "[開始秒, 終了秒]"
ENTRY_FIELDS = {"source_id": TEXT, "original_file": TEXT, "original_sha256": TEXT, "decision": TEXT, "audit_status": TEXT}
ITEM_FIELDS = {
    "listened": {"by": TEXT, "method": TEXT, "span_sec": SPAN, "listened_at": TEXT, "verdict": TEXT},
    "masked": {"span_sec": SPAN, "category": TEXT, "evidence": TEXT},
    "segments": {"id": TEXT, "source_span_sec": SPAN, "status": TEXT},
}


class SelectionError(ValueError):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def overlaps(a, b):
    return a[0] < b[1] and b[0] < a[1]


# ================================================================ 台帳

def load_library(library):
    records = {}
    for theme in THEMES:
        with open(library / theme / "manifest.jsonl", encoding="utf-8") as f:
            for rec in (json.loads(line) for line in f if line.strip()):
                if rec["source_id"] in records:
                    raise SelectionError(f"原音の ID が重複: {rec['source_id']}")
                records[rec["source_id"]] = rec
    return records


def is_span(span, duration=math.inf):
    return (isinstance(span, list) and len(span) == 2 and all(type(v) in (int, float) for v in span)
            and 0 <= span[0] < span[1] <= duration + 1e-6)


def field_errors(obj, fields, where):
    if not isinstance(obj, dict):
        return [f"{where}オブジェクトではない: {obj!r}"]
    bad = []
    for key, kind in fields.items():
        value = obj.get(key)
        if key not in obj:
            bad.append(f"{where}{key} がない")
        elif not (is_span(value) if kind == SPAN else isinstance(value, str) and value.strip()):
            bad.append(f"{where}{key} は{kind}にする: {value!r}")
    return bad


def shape_errors(e):
    """必須キーと型。ここを通った台帳だけを以降の処理が読む。"""
    bad = field_errors(e, ENTRY_FIELDS, "")
    if not isinstance(e, dict):
        return bad
    if "reason" not in e or not isinstance(e["reason"], (str, type(None))):
        bad.append("reason は文字列か null にする")
    for key, fields in ITEM_FIELDS.items():
        if not isinstance(e.get(key), list):
            bad.append(f"{key} がない、またはリストではない")
            continue
        for n, item in enumerate(e[key]):
            bad += field_errors(item, fields, f"{key}[{n}]: ")
    return bad


def has_timezone(text):
    try:
        return datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", text)).tzinfo is not None
    except ValueError:
        return False


def listened_errors(x, where):
    """試聴記録 1 件の誤り。partial は、問題のなかった範囲を clean_spans_sec に書く。"""
    bad = []
    if x["method"] != "direct_listening":
        bad.append(f"{where}method は direct_listening にする: {x['method']!r}")
    if not has_timezone(x["listened_at"]):
        bad.append(f"{where}listened_at はタイムゾーン付きの ISO 8601 日時にする: {x['listened_at']!r}")
    if x["verdict"] not in VERDICTS:
        bad.append(f"{where}verdict は {' / '.join(sorted(VERDICTS))} のどれかにする: {x['verdict']!r}")
    if x["verdict"] == "partial":
        clean, (a, b) = x.get("clean_spans_sec"), x["span_sec"]
        if not (isinstance(clean, list) and clean and all(is_span(c) and a <= c[0] and c[1] <= b for c in clean)):
            bad.append(f"{where}partial には span_sec 内の clean_spans_sec が要る: {clean!r}")
    elif "clean_spans_sec" in x:
        bad.append(f"{where}clean_spans_sec は partial だけに書く")
    return bad


def subtract(span, holes):
    """span から holes を除いた残り。"""
    out, at = [], span[0]
    for a, b in sorted(holes):
        if a > at:
            out.append([at, min(a, span[1])])
        at = max(at, b)
        if at >= span[1]:
            break
    if at < span[1]:
        out.append([at, span[1]])
    return out


def usage_errors(span, e, approved):
    """使用範囲 span の誤り。approved なら、試聴記録の和集合が span 全体を覆うことも求める（端数は両端だけ許す）。"""
    bad = [f"マスク区間 {m['span_sec']} と重なる" for m in e["masked"] if overlaps(span, m["span_sec"])]
    clean = []
    for x in e["listened"]:
        ok = {"approve": [x["span_sec"]], "partial": x.get("clean_spans_sec")}.get(x["verdict"], [])
        clean += ok
        bad += [f"試聴で不可とした範囲 {r} と重なる" for r in subtract(x["span_sec"], ok) if overlaps(span, r)]
    if approved:
        core = [span[0] + SPAN_TOLERANCE_SEC, span[1] - SPAN_TOLERANCE_SEC]
        missing = subtract(core, clean) if core[0] < core[1] else subtract(span, clean)
        if missing:
            bad.append(f"approved なのに試聴証跡が使用範囲 {span} を覆っていない（未試聴: {missing}）")
    return bad


def entry_errors(e, rec, library):
    """台帳 1 件の誤り。承認は、台帳のハッシュと実際の原音が一致する場合だけ有効。"""
    path = library / rec["theme"] / rec["file"]
    if e["original_file"] != f"{rec['theme']}/{rec['file']}":
        return [f"original_file が収集記録と違う: {e['original_file']}"]
    if not path.is_file():
        return [f"原音がない: {path}"]
    actual = sha256(path)
    if not e["original_sha256"] == rec["sha256"] == actual:
        return [f"原音の SHA-256 が不一致のため承認は無効: 台帳 {e['original_sha256'][:12]} / 収集記録 {rec['sha256'][:12]} / 実物 {actual[:12]}"]
    if e["decision"] not in FILE_STATUS:
        return [f"decision が不正: {e['decision']}"]
    bad, duration = [], sf.info(str(path)).duration
    if e["audit_status"] not in FILE_STATUS[e["decision"]]:
        bad.append(f"decision={e['decision']} に audit_status={e['audit_status']} は使えない")
    spans = [x["span_sec"] for x in e["masked"] + e["listened"]] + [s["source_span_sec"] for s in e["segments"]]
    wrong = [s for s in spans if not is_span(s, duration)]
    if wrong:
        return bad + [f"区間が不正（原音は {duration:.3f} 秒）: {wrong}"]
    records = [m for n, x in enumerate(e["listened"]) for m in listened_errors(x, f"listened[{n}]: ")]
    if records:
        return bad + records
    for m in e["masked"]:
        if m["evidence"] not in EVIDENCE:
            bad.append(f"masked {m['span_sec']}: evidence は {' / '.join(sorted(EVIDENCE))} のどれかにする: {m['evidence']!r}")
        elif "direct_listening" in m["evidence"] and subtract(m["span_sec"], [x["span_sec"] for x in e["listened"]]):
            bad.append(f"masked {m['span_sec']}: 試聴記録の範囲外なのに evidence={m['evidence']}")
    if e["decision"] in ("REJECT", "HOLD") and not e["reason"]:
        bad.append("不採用・保留の理由がない")
    if e["decision"].startswith("USE_") and (rec.get("license_tier") != "cc0" or "publicdomain/zero" not in rec.get("license_url", "")):
        bad.append("CC0 と確認できない")
    if e["decision"] == "USE_FULL":
        if e["masked"] or e["segments"]:
            bad.append("masked / segments があるのに USE_FULL")
        bad += usage_errors([0.0, duration], e, e["audit_status"] == "approved")
    if e["decision"] == "USE_SEGMENTS":
        approved = [s["status"] == "approved" for s in e["segments"]]
        status = "approved" if all(approved) else "partially_approved" if any(approved) else "pending_listen"
        if not approved:
            bad.append("segments がない")
        elif e["audit_status"] != status:
            bad.append(f"区間の判定から決まる audit_status は {status}: {e['audit_status']}")
    ids = [s["id"] for s in e["segments"]]
    if len(set(ids)) != len(ids) or not all(re.fullmatch(r"s\d{2}", i) for i in ids):
        bad.append(f"区間 ID は重複のない s01 形式にする: {ids}")
    bed = is_bed(rec)
    for s in e["segments"]:
        span, name = s["source_span_sec"], s["id"]
        if s["status"] not in SEGMENT_STATUS:
            bad.append(f"{name}: status が不正: {s['status']}")
        if s["status"] == "rejected":
            continue
        bad += [f"{name}: {m}" for m in usage_errors(span, e, s["status"] == "approved")]
        if bed and not BED_MIN_SEC <= span[1] - span[0] <= BED_MAX_SEC:
            bad.append(f"{name}: 環境音の区間は {BED_MIN_SEC:g}〜{BED_MAX_SEC:g} 秒にする（{span[1] - span[0]:.2f} 秒）")
    return bad


def is_bed(rec):
    return rec["theme"].endswith("_ambience") and f"{rec['theme']}/{rec['slot']}" not in NOT_BED


def load_selection(path, library):
    """台帳と収集記録を読み、1 件でも誤りがあれば何も書かずに止める。戻り値 [(台帳, 収集記録), ...]"""
    try:
        ledger = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SelectionError(f"台帳を読めない: {path}: {e}")
    entries = ledger.get("sources") if isinstance(ledger, dict) else None
    if not isinstance(entries, list):
        raise SelectionError(f"台帳に sources のリストがない: {path}")
    bad = [f"{'fs' + str(e['source_id']) if isinstance(e, dict) and 'source_id' in e else f'sources[{n}]'}: {m}"
           for n, e in enumerate(entries) for m in shape_errors(e)]
    if bad:
        raise SelectionError("\n".join(bad))
    records = load_library(library)
    ids = [e["source_id"] for e in entries]
    bad = [f"fs{i}: 台帳に重複" for i, n in Counter(ids).items() if n > 1]
    bad += [f"fs{i}: 台帳に未登録" for i in records if i not in ids] + [f"fs{i}: 原音にない" for i in ids if i not in records]
    pairs = [(e, records[e["source_id"]]) for e in entries if e["source_id"] in records]
    with ThreadPoolExecutor(4) as ex:
        for (e, _), errors in zip(pairs, ex.map(lambda p: entry_errors(*p, library), pairs)):
            bad += [f"fs{e['source_id']}: {m}" for m in errors]
    if bad:
        raise SelectionError("\n".join(bad))
    return pairs


# ================================================================ 書き出し

def pool_clips(pairs, allow_pending):
    """プールに入れる [(台帳, 収集記録, 区間 or None), ...]。未試聴は、許可されたときの USE_FULL だけ。"""
    full = {"approved", "pending_listen"} if allow_pending else {"approved"}
    out = []
    for e, rec in pairs:
        if e["decision"] == "USE_FULL" and e["audit_status"] in full:
            out.append((e, rec, None))
        out += segment_clips([(e, rec)], "approved")
    return out


def segment_clips(pairs, status):
    return [(e, rec, s) for e, rec in pairs if e["decision"] == "USE_SEGMENTS" for s in e["segments"] if s["status"] == status]


def pending_sources(pairs):
    return [e["original_file"] for e, _ in pairs if e["decision"] == "USE_FULL" and e["audit_status"] == "pending_listen"]


def clip_name(rec, segment):
    stem = re.sub(r"_\d+k\w*_cc0$", "", Path(rec["file"]).stem)
    return f"{stem}_fs{rec['source_id']}{'_' + segment['id'] if segment else ''}.wav"


def convert(clip, library, out_dir, rel):
    """1 本を切り出して out_dir/rel に書き、マニフェストの 1 件を返す。"""
    e, rec, segment = clip
    src = library / rec["theme"] / rec["file"]
    total, rate = sf.info(str(src)).frames, sf.info(str(src)).samplerate
    start, stop = [min(total, round(t * rate)) for t in segment["source_span_sec"]] if segment else (0, total)
    data, _ = sf.read(str(src), start=start, stop=stop, dtype="float64", always_2d=True)
    edits = []
    if segment:
        edits.append({"op": "trim", "source_span_frames": [start, stop]})
    if rate != SR:
        g = math.gcd(SR, rate)
        data = resample_poly(data, SR // g, rate // g, axis=0, window=("kaiser", 10.0))
        edits.append({"op": "resample", "from_hz": rate, "to_hz": SR})
    if segment:
        n = int(EDGE_FADE_SEC * SR)
        ramp = np.linspace(0.0, 1.0, n, endpoint=False)[:, None]
        data[:n] *= ramp
        data[-n:] *= ramp[::-1]
        edits.append({"op": "edge_fade", "in_ms": EDGE_FADE_SEC * 1000, "out_ms": EDGE_FADE_SEC * 1000})
    peak = float(np.max(np.abs(data)))
    gain = min(1.0, PEAK_LIMIT / peak) if peak > 0 else 1.0
    if gain < 1.0:
        edits.append({"op": "peak_gain", "gain_db": round(20 * math.log10(gain), 3)})
    out = out_dir / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), data * gain, SR, subtype="PCM_24", format="WAV")
    info = sf.info(str(out))
    return {
        "file": rel, "theme": rec["theme"], "slot": rec["slot"], "sha256": sha256(out),
        "sample_rate_hz": info.samplerate, "bit_depth": 24, "channels": info.channels,
        "duration_sec": round(info.duration, 3), "frames": info.frames, "gain_db": round(20 * math.log10(gain), 3),
        "segment_id": segment["id"] if segment else None,
        "source_span_sec": segment["source_span_sec"] if segment else [0.0, round(total / rate, 6)],
        "source_span_frames": [start, stop], "masked": e["masked"], "edits": edits,
        "audit": {"decision": e["decision"], "audit_status": segment["status"] if segment else e["audit_status"], "listened": e["listened"]},
        "original": {
            "file": e["original_file"], "sha256": rec["sha256"], "source": rec["source"], "source_id": rec["source_id"],
            "source_url": rec["source_url"], "title": rec["title"], "author": rec["author"], "license": "CC0-1.0",
            "license_name": rec["license_name"], "license_url": rec["license_url"],
            "sample_rate_hz": rate, "bit_depth": rec["dsp"]["bit_depth"],
        },
    }


def compose(pairs, library, stage, allow_pending):
    """プールに入れる全素材を stage に書き、台帳から決まるマニフェストを返す。build と --check が共用する。"""
    clips = pool_clips(pairs, allow_pending)
    rels = [f"{rec['theme']}/{rec['slot']}/{clip_name(rec, s)}" for _, rec, s in clips]
    with ThreadPoolExecutor(4) as ex:
        files = list(ex.map(lambda c, rel: convert(c, library, stage, rel), clips, rels))
    used = {f["original"]["source_id"] for f in files}
    warnings = [f"{f['file']}: {f['duration_sec']:.1f} 秒のうち先頭 {BED_MAX_SEC:g} 秒だけがミックスに使われる"
                for f, (_, rec, _) in zip(files, clips) if is_bed(rec) and f["duration_sec"] > BED_MAX_SEC + 0.01]
    warnings += [f"{f['file']}: 環境音として短い（{f['duration_sec']:.1f} 秒）"
                 for f, (_, rec, _) in zip(files, clips) if is_bed(rec) and f["duration_sec"] < BED_MIN_SEC]
    pending = [f["file"] for f in files if f["audit"]["audit_status"] == "pending_listen"]
    slots = Counter(f"{f['theme']}/{f['slot']}" for f in files)
    empty = {f"{rec['theme']}/{rec['slot']}" for e, rec in pairs if e["decision"] != "REJECT"} - slots.keys()
    warnings += [f"{slot}: 承認済みの素材がなく、スロットが空" for slot in sorted(empty)]
    return {
        "schema_version": "2.1", "provisional_pending_included": bool(pending), "format": {"sample_rate_hz": SR, "bit_depth": 24, "container": "WAV", "encoding": "PCM"},
        "license": "CC0-1.0",
        "audit_summary": {
            "strict_audit_ok": not pending_sources(pairs),
            "decisions": dict(Counter(e["decision"] for e, _ in pairs)),
            "files_approved": len(files) - len(pending), "files_pending_listen": len(pending), "pending_listen": pending,
            "withheld_pending_listen": [] if allow_pending else pending_sources(pairs),
            "withheld_segments": [{"source_id": e["source_id"], "segment_id": s["id"], "source_span_sec": s["source_span_sec"], "status": s["status"]}
                                  for e, _ in pairs if e["decision"] == "USE_SEGMENTS" for s in e["segments"] if s["status"] != "approved"],
            "warnings": warnings,
        },
        "slots": dict(slots), "files": files,
        "excluded": [{"original": e["original_file"], "source_id": e["source_id"], "title": rec["title"], "sha256": rec["sha256"],
                      "decision": e["decision"], "reason": e["reason"] or ("未試聴" if e["audit_status"] == "pending_listen" else "承認済みの区間がない"), "masked": e["masked"], "listened": e["listened"]}
                     for e, rec in pairs if e["source_id"] not in used],
    }


def build(pairs, library, pool, allow_pending):
    pool.mkdir(parents=True, exist_ok=True)
    manifest = pool / "pool_manifest.json"
    old = json.loads(manifest.read_text(encoding="utf-8"))["files"] if manifest.exists() else []
    with tempfile.TemporaryDirectory(prefix=".audio_pool_stage_", dir=pool.parent) as tmp:  # 全件の変換が済んでから置き換える
        stage = Path(tmp)
        new = compose(pairs, library, stage, allow_pending)
        (stage / manifest.name).write_text(json.dumps(new, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for f in new["files"]:
            (pool / f["file"]).parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / f["file"], pool / f["file"])
        for name in {f["file"] for f in old} - {f["file"] for f in new["files"]}:  # 前回このスクリプトが作り、今回は外れたファイルだけを消す
            (pool / name).unlink(missing_ok=True)
        os.replace(stage / manifest.name, manifest)


def preview(pairs, library, out_dir):
    clips = segment_clips(pairs, "proposed")
    for clip in clips:
        f = convert(clip, library, out_dir, clip_name(clip[1], clip[2]))
        a, b = f["source_span_sec"]
        print(f"[試聴用・未承認] {out_dir / f['file']}  原音 {a:g}〜{b:g} 秒 / {f['duration_sec']:.3f} 秒")
    print(f"{len(clips)} 区間を書き出した（プールは変更していない）")


# ================================================================ 検証

def check(pairs, library, pool, allow_pending):
    """台帳と原音から作り直した結果を正とし、プールの実体とマニフェストを照合する。

    allow_pending は暫定プールを許すだけで、承認済みだけのプールも合格にする。
    """
    path = pool / "pool_manifest.json"
    if not path.is_file():
        return None, [f"マニフェストがない: {path}"]
    m, bad = json.loads(path.read_text(encoding="utf-8")), []
    if m.get("schema_version") != "2.1":
        return None, [f"マニフェストの schema_version が 2.1 でない（プールを作り直す）: {m.get('schema_version')}"]
    with tempfile.TemporaryDirectory() as tmp:
        want = compose(pairs, library, Path(tmp), allow_pending and m.get("provisional_pending_included") is True)
    expected, listed = ({f["file"]: f for f in x["files"]} for x in (want, m))
    entries = {e["source_id"]: e for e, _ in pairs}
    bad += [f"承認済みなのにマニフェストにない: {n}" for n in expected.keys() - listed.keys()]
    waiting = set(pending_sources(pairs))
    for n in sorted(listed.keys() - expected.keys()):
        if listed[n]["original"]["file"] in waiting:
            bad.append(f"未試聴の素材がプールに混入（暫定運用なら --allow-pending-listen）: {n}")
        else:
            bad.append(f"未承認の素材がマニフェストにある: {n}")
    for name, f in listed.items():
        p = pool / name
        if not p.is_file() or sha256(p) != f["sha256"]:
            bad.append(f"プールのファイルが不一致: {name}")
        elif (sf.info(str(p)).samplerate, sf.info(str(p)).subtype, sf.info(str(p)).format) != (SR, "PCM_24", "WAV"):
            bad.append(f"形式が違う: {name}")
        if name in expected and f != expected[name]:
            keys = [k for k in expected[name].keys() | f.keys() if f.get(k) != expected[name].get(k)]
            bad.append(f"台帳・原音から作り直した結果と違う: {name} ({', '.join(sorted(keys))})")
        e = entries.get(f["original"]["source_id"])
        if e and any(overlaps(f["source_span_sec"], x["span_sec"]) for x in e["masked"]):
            bad.append(f"マスク区間を含む: {name}")
    bad += [f"マニフェストの {k} が台帳と違う" for k in want if k != "files" and m.get(k) != want[k]]
    bad += [f"マニフェスト外: {p.relative_to(pool)}" for p in sorted(pool.rglob("*"))
            if p.is_file() and p != path and not p.name.startswith(".") and p.relative_to(pool).as_posix() not in listed]
    return m, bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--library", type=Path, default=LIBRARY)
    ap.add_argument("--selection", type=Path, default=SCENE / "audio_selection.json")
    ap.add_argument("--pool", type=Path, default=SCENE / "audio_pool")
    ap.add_argument("--preview-dir", type=Path, default=ROOT / "outputs" / "audio_preview" / "proposed_segments")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="照合だけ行う")
    mode.add_argument("--preview", action="store_true", help="proposed の区間を試聴用に書き出すだけ")
    audit = ap.add_mutually_exclusive_group()
    audit.add_argument("--allow-pending-listen", action="store_true", help="未試聴の USE_FULL を暫定でプールに含める（納品には使わない）")
    audit.add_argument("--strict-audit", action="store_true", help="台帳に未試聴の USE_FULL が残っていれば失敗にする")
    args = ap.parse_args(argv)
    library, pool, preview_dir = (p.resolve() for p in (args.library, args.pool, args.preview_dir))
    if any(p.is_relative_to(library) for p in (pool, preview_dir)):
        ap.error("原音フォルダの中には書き出せない")
    if preview_dir.is_relative_to(pool):
        ap.error("--preview-dir をプールの中には置けない")
    try:
        pairs = load_selection(args.selection, library)
        if args.strict_audit and pending_sources(pairs):
            raise SelectionError("--strict-audit: 未試聴の USE_FULL がある\n  " + "\n  ".join(pending_sources(pairs)))
        if args.preview:
            preview(pairs, library, preview_dir)
            return 0
        if not args.check:
            build(pairs, library, pool, args.allow_pending_listen)
        m, bad = check(pairs, library, pool, args.allow_pending_listen)
    except SelectionError as e:
        print(f"[NG] プールを変更せずに停止:\n{e}", file=sys.stderr)
        return 1
    if m:
        s = m["audit_summary"]
        for slot, n in m["slots"].items():
            print(f"{slot}: {n}")
        for e in m["excluded"]:
            print(f"除外 {e['original']}: {e['reason']}")
        for w in s["withheld_segments"]:
            print(f"未採用区間 fs{w['source_id']}_{w['segment_id']} {w['source_span_sec']}: {w['status']}")
        for w in s["warnings"]:
            print(f"[注意] {w}")
        if s["pending_listen"]:
            print(f"[警告] 暫定プール: 未試聴のまま採用 {s['files_pending_listen']} 件:\n  " + "\n  ".join(s["pending_listen"]))
        if s["withheld_pending_listen"]:
            print(f"未試聴のため書き出していない素材 {len(s['withheld_pending_listen'])} 件")
    print("\n".join("[NG] " + b for b in bad)
          or f"[OK] プール {len(m['files'])} ファイル・原音 {len(pairs)} 件が台帳と一致、未承認区間・マスク区間の混入なし"
          + (f"（暫定: 未試聴 {m['audit_summary']['files_pending_listen']} 件を含む）" if m["provisional_pending_included"] else "・未試聴 0 件"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
