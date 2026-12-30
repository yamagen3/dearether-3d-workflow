#!/usr/bin/env python3
"""
Fetch CC0 PBR textures declared in a scene's texture_sources.json (Poly Haven API)
and record license provenance + SHA-256 hashes in textures_manifest.json.

Standard library only (Python 3.9+). Idempotent: skips already verified files.
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

USER_AGENT = "DearEtherPipeline/1.0 (+CC0-PBR-Fetcher)"


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def download_file(url: str, dest: Path, expected_md5: str | None = None) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and expected_md5 and md5_file(dest) == expected_md5:
        return dest.stat().st_size
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=60) as resp, tmp.open("wb") as out:
        while True:
            buf = resp.read(65536)
            if not buf:
                break
            out.write(buf)
    if expected_md5 and md5_file(tmp) != expected_md5:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"MD5 mismatch for {url}")
    tmp.replace(dest)
    return dest.stat().st_size


def resolve_map_entry(files_meta: dict, polyhaven_key: str, res: str, fmt: str) -> tuple[str, dict]:
    """Return (actual_key, entry_dict) with graceful fallback if exact key/format differs."""
    candidates = [polyhaven_key]
    if polyhaven_key == "Rough":
        candidates.extend(["rough", "arm"])
    elif polyhaven_key == "AO":
        candidates.extend(["ao", "arm"])
    elif polyhaven_key == "Displacement":
        candidates.extend(["displacement", "Bump"])
    elif polyhaven_key == "Diffuse":
        candidates.extend(["diffuse", "col_1", "col_01"])

    for key in candidates:
        block = files_meta.get(key)
        if not isinstance(block, dict):
            continue
        res_block = block.get(res) or block.get("2k") or block.get("1k")
        if not isinstance(res_block, dict):
            continue
        for f_try in [fmt, "png", "jpg"]:
            entry = res_block.get(f_try)
            if isinstance(entry, dict) and "url" in entry:
                return f"{key}:{f_try}", entry
    raise KeyError(f"Could not resolve map '{polyhaven_key}' ({res}/{fmt}) in Poly Haven files metadata")


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python3 tools/fetch_pbr_textures.py <path/to/texture_sources.json>", file=sys.stderr)
        return 2

    spec_path = Path(sys.argv[1]).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    out_root = spec_path.parent
    default_res = spec.get("default_resolution", "2k")

    manifest = {
        "schema_version": "1.0",
        "scene_id": spec["scene_id"],
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "license_policy": spec.get("license_policy", "CC0-1.0"),
        "materials": {},
    }

    total_bytes = 0
    total_files = 0

    for mat in spec["materials"]:
        mat_id = mat["material_id"]
        asset_id = mat["asset_id"]
        res = mat.get("resolution", default_res)
        if mat.get("source") != "polyhaven":
            raise ValueError(f"Unsupported source: {mat.get('source')}")

        print(f"[{mat_id}] querying Poly Haven asset '{asset_id}' ({res})...")
        info = fetch_json(f"https://api.polyhaven.com/info/{asset_id}")
        files_meta = fetch_json(f"https://api.polyhaven.com/files/{asset_id}")

        mat_dir = out_root / mat_id
        mat_record = {
            "material_id": mat_id,
            "usage": mat.get("usage", ""),
            "source": "polyhaven",
            "asset_id": asset_id,
            "asset_name": info.get("name", asset_id),
            "asset_url": f"https://polyhaven.com/a/{asset_id}",
            "license": "CC0-1.0",
            "authors": info.get("authors", {}),
            "resolution": res,
            "tiling_m": mat.get("tiling_m", 2.0),
            "maps": {},
        }

        for map_role, map_cfg in mat["maps"].items():
            resolved_label, entry = resolve_map_entry(
                files_meta, map_cfg["polyhaven_key"], res, map_cfg["format"]
            )
            actual_ext = resolved_label.split(":")[-1]
            dest_name = f"{map_role}.{actual_ext}"
            dest_path = mat_dir / dest_name
            size = download_file(entry["url"], dest_path, expected_md5=entry.get("md5"))
            total_bytes += size
            total_files += 1
            mat_record["maps"][map_role] = {
                "path": f"{mat_id}/{dest_name}",
                "polyhaven_resolved": resolved_label,
                "url": entry["url"],
                "size_bytes": size,
                "sha256": sha256_file(dest_path),
            }
            print(f"  - {map_role:12s} -> {mat_id}/{dest_name} ({size / 1024:.0f} KB)")

        manifest["materials"][mat_id] = mat_record

    manifest_path = out_root / "textures_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nDone: {total_files} files ({total_bytes / (1024 * 1024):.1f} MB) -> {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
