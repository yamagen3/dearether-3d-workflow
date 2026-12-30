#!/usr/bin/env python3
"""prepare_audio_pool.py の単体テスト。一時フォルダに小さな原音と台帳を作り、CLI と同じ入口 main() を通す。

  <素材集>/.venv/bin/python tools/test_prepare_audio_pool.py
"""
import contextlib
import copy
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare_audio_pool as pap  # noqa: E402

SR = 8000
WIND, WALK, SEA = "dawn_cape_ambience/01_wind", "dawn_cape_footsteps_boots/01_rock", "dawn_cape_ambience/02_sea"
SOURCES = {"1": (WIND, 20), "2": (WALK, 3), "3": (SEA, 50), "4": (WIND, 20), "5": (WIND, 20)}


def heard(span, verdict="approve", **extra):
    return {"by": "tester", "method": "direct_listening", "span_sec": span, "listened_at": "2026-01-01T09:00:00+09:00",
            "verdict": verdict, "note": "", **extra}


def segment(name, span, status):
    return {"id": name, "source_span_sec": span, "status": status}


class PoolTest(unittest.TestCase):
    """1=承認済み全長, 2=未試聴全長, 3=区間使用 (s01 承認 / s02 候補 / s03 不採用), 4=HOLD, 5=REJECT"""

    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory()
        cls.library = Path(cls.shared.name).resolve() / "library"
        rng, lines, base = np.random.default_rng(1), {}, {}
        for i, (slot, sec) in SOURCES.items():
            theme, name = slot.split("/")
            path = cls.library / slot / f"{i}_x_8k24b_cc0.wav"
            path.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(path), rng.uniform(-0.1, 0.1, sec * SR), SR, subtype="PCM_24")
            digest = pap.sha256(path)
            lines.setdefault(theme, []).append(json.dumps({
                "theme": theme, "slot": name, "file": f"{name}/{path.name}", "sha256": digest, "source": "test", "source_id": i,
                "source_url": "", "title": i, "author": "", "license_tier": "cc0", "license_name": "CC0",
                "license_url": "https://creativecommons.org/publicdomain/zero/1.0/", "dsp": {"bit_depth": 24}}))
            base[i] = {"source_id": i, "original_file": f"{slot}/{path.name}", "original_sha256": digest, "decision": "USE_FULL",
                       "audit_status": "pending_listen", "reason": None, "listened": [], "masked": [], "segments": []}
        for theme, rows in lines.items():
            (cls.library / theme / "manifest.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
        base["1"].update(audit_status="approved", listened=[heard([0, 20])])
        base["3"].update(decision="USE_SEGMENTS", audit_status="partially_approved", listened=[heard([0, 16])], segments=[
            segment("s01", [0, 16], "approved"), segment("s02", [17, 33], "proposed"), segment("s03", [34, 50], "rejected")])
        base["4"].update(decision="HOLD", reason="保留")
        base["5"].update(decision="REJECT", audit_status="rejected", reason="不採用")
        cls.base = base

    @classmethod
    def tearDownClass(cls):
        cls.shared.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name).resolve()
        self.pool = self.dir / "pool"
        self.e = copy.deepcopy(self.base)

    def run_tool(self, *args):
        ledger = self.dir / "audio_selection.json"
        ledger.write_text(json.dumps({"sources": list(self.e.values())}), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = pap.main(["--library", str(self.library), "--selection", str(ledger), "--pool", str(self.pool),
                             "--preview-dir", str(self.dir / "preview"), *args])
        return code, out.getvalue()

    def ok(self, *args):
        code, out = self.run_tool(*args)
        self.assertEqual(code, 0, out)
        return out

    def rejected(self, message, *args):
        code, out = self.run_tool(*args)
        self.assertEqual(code, 1, out)
        self.assertIn(message, out)
        return out

    def refused(self, message):
        """台帳の誤りとして止まり、プールには何も書かれない。"""
        self.rejected(message)
        self.assertFalse(self.pool.exists())

    def pool_ids(self):
        return sorted(p.stem.split("_fs")[1] for p in self.pool.rglob("*.wav"))

    def manifest(self):
        return json.loads((self.pool / "pool_manifest.json").read_text(encoding="utf-8"))

    # ------------------------------------------------ 試聴証跡 (I-1, L-3)

    def test_bad_evidence_is_refused(self):
        """全長使用と区間使用の両方で、不正な試聴記録を拒否する。"""
        cases = [("by", "", "by"), ("by", "  ", "by"), ("by", None, "by"), ("method", "spectrogram", "method"), ("method", "", "method"),
                 ("listened_at", "someday", "listened_at"), ("listened_at", "", "listened_at"),
                 ("listened_at", "2026-01-01T09:00:00", "listened_at"), ("listened_at", "2026-01-01", "listened_at"),
                 ("listened_at", 20260101, "listened_at"), ("verdict", "clean", "verdict"),
                 ("span_sec", None, "span_sec"), ("span_sec", [5, 1], "span_sec"), ("span_sec", [0, 999], "区間が不正"),
                 ("span_sec", [0, 1], "覆っていない"), ("span_sec", [0.2, 16], "覆っていない"), ("span_sec", [0, 15.8], "覆っていない")]
        for source in ("1", "3"):
            for key, value, message in cases:
                with self.subTest(source=source, key=key, value=value):
                    self.e = copy.deepcopy(self.base)
                    self.e[source]["listened"][0][key] = value
                    self.refused(message)

    def test_missing_keys_are_refused(self):
        for source in ("1", "3"):
            for key in ("by", "method", "span_sec", "listened_at", "verdict"):
                with self.subTest(source=source, key=key):
                    self.e = copy.deepcopy(self.base)
                    del self.e[source]["listened"][0][key]
                    self.refused(f"{key} がない")
        for key in ("source_id", "original_file", "original_sha256", "decision", "audit_status", "reason", "listened", "masked", "segments"):
            with self.subTest(key=key):
                self.e = copy.deepcopy(self.base)
                del self.e["1"][key]
                self.refused(key)
        for key in ("id", "source_span_sec", "status"):
            with self.subTest(key=key):
                self.e = copy.deepcopy(self.base)
                del self.e["3"]["segments"][0][key]
                self.refused(f"{key} がない")

    def test_approved_without_any_record_is_refused(self):
        for source in ("1", "3"):
            self.e = copy.deepcopy(self.base)
            self.e[source]["listened"] = []
            self.refused("覆っていない")

    def test_unreadable_ledger_is_a_clean_error(self):
        for text in ("{broken", "[]", "{}", '{"sources": [1]}'):
            path = self.dir / "bad.json"
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text):
                self.rejected("[NG]", "--selection", str(path))

    def test_edges_may_be_rounded_by_a_tenth(self):
        self.e["1"]["listened"][0]["span_sec"] = [0.05, 19.95]
        self.e["3"]["listened"][0]["span_sec"] = [0.05, 15.95]
        self.ok()

    def test_records_are_combined(self):
        self.e["1"]["listened"] = [heard([8, 20]), heard([0, 9])]
        self.ok()
        self.e["1"]["listened"] = [heard([0, 9]), heard([9.05, 20])]
        self.rejected("覆っていない")

    def test_utc_z_is_a_timezone(self):
        self.e["1"]["listened"][0]["listened_at"] = "2026-01-01T00:00:00Z"
        self.ok()

    def test_reject_record_in_used_range_is_refused(self):
        for source, extra in (("1", [5, 6]), ("3", [15, 20])):
            with self.subTest(source=source):
                self.e = copy.deepcopy(self.base)
                self.e[source]["listened"].append(heard(extra, "reject"))
                self.refused("不可とした範囲")

    def test_reject_record_blocks_unheard_source_too(self):
        self.e["2"]["listened"] = [heard([0, 1], "reject")]
        self.rejected("不可とした範囲", "--allow-pending-listen")

    def test_reject_record_outside_used_range_is_fine(self):
        self.e["3"]["listened"].append(heard([34, 50], "reject"))
        self.ok()

    def test_partial_counts_only_its_clean_part(self):
        records = self.e["3"]["listened"]
        records[:] = [heard([0, 10]), heard([10, 30], "partial", clean_spans_sec=[[10, 16]])]
        self.e["3"]["segments"] = [segment("s01", [0, 16], "approved")]
        self.e["3"]["audit_status"] = "approved"
        self.ok()
        records[1]["clean_spans_sec"] = [[10, 15]]
        self.rejected("不可とした範囲")
        for wrong in ([], [[5, 16]], [[10, 31]]):
            records[1]["clean_spans_sec"] = wrong
            self.rejected("clean_spans_sec")
        del records[1]["clean_spans_sec"]
        self.rejected("clean_spans_sec")

    def test_masked_range_is_refused(self):
        mask = {"span_sec": [5, 6], "category": "human_voice", "evidence": "scan"}
        for source in ("1", "3"):
            self.e = copy.deepcopy(self.base)
            self.e[source]["masked"] = [mask]
            self.refused("マスク区間")

    def test_mask_cannot_claim_listening_without_a_record(self):
        mask = {"span_sec": [40, 41], "category": "human_voice", "evidence": "scan+direct_listening"}
        self.e["3"]["masked"] = [mask]
        self.refused("試聴記録の範囲外")
        mask["evidence"] = "scan"
        self.ok()

    def test_file_status_must_match_segments(self):
        self.e["3"]["audit_status"] = "approved"
        self.refused("partially_approved")

    # ------------------------------------------------ 未試聴の扱い (I-2)

    def test_default_pool_has_only_approved(self):
        self.ok()
        self.assertEqual(self.pool_ids(), ["1", "3_s01"])
        m = self.manifest()
        self.assertIs(m["provisional_pending_included"], False)
        self.assertEqual(m["audit_summary"]["files_pending_listen"], 0)
        self.assertEqual(m["audit_summary"]["withheld_pending_listen"], [self.e["2"]["original_file"]])
        self.ok("--check")
        self.ok("--check", "--allow-pending-listen")

    def test_pending_is_provisional_and_opt_in(self):
        self.ok("--allow-pending-listen")
        self.assertEqual(self.pool_ids(), ["1", "2", "3_s01"])
        m = self.manifest()
        self.assertIs(m["provisional_pending_included"], True)
        self.assertEqual(m["audit_summary"]["files_pending_listen"], 1)
        self.ok("--check", "--allow-pending-listen")
        self.rejected("未試聴の素材がプールに混入", "--check")
        self.ok()  # 既定で作り直すと、未試聴のファイルはプールから消える
        self.assertEqual(self.pool_ids(), ["1", "3_s01"])

    def test_forged_manifest_flag_does_not_hide_pending(self):
        self.ok("--allow-pending-listen")
        m = self.manifest()
        m["provisional_pending_included"] = False
        (self.pool / "pool_manifest.json").write_text(json.dumps(m), encoding="utf-8")
        self.rejected("未試聴の素材がプールに混入", "--check")
        self.rejected("未試聴の素材がプールに混入", "--check", "--allow-pending-listen")

    def test_strict_audit_needs_zero_pending(self):
        self.rejected("未試聴の USE_FULL", "--strict-audit")
        self.assertFalse(self.pool.exists())
        self.ok()
        self.rejected("未試聴の USE_FULL", "--check", "--strict-audit")
        self.e["2"].update(audit_status="approved", listened=[heard([0, 3])])
        self.ok()
        self.ok("--check", "--strict-audit")

    def test_check_finds_changed_and_extra_files(self):
        self.ok()
        extra = self.pool / WIND / "extra.wav"
        extra.write_bytes(b"x")
        self.rejected("マニフェスト外", "--check")
        extra.unlink()
        next(self.pool.rglob("*_fs1.wav")).write_bytes(b"x")
        self.rejected("プールのファイルが不一致", "--check")

    def test_changed_original_voids_approval(self):
        self.e["1"]["original_sha256"] = "0" * 64
        self.refused("SHA-256")

    def test_preview_writes_only_proposed_and_leaves_pool(self):
        self.ok("--preview")
        self.assertEqual([p.name for p in (self.dir / "preview").iterdir()], ["3_x_fs3_s02.wav"])
        self.assertFalse(self.pool.exists())


if __name__ == "__main__":
    unittest.main()
