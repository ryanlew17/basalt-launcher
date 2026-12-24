#!/usr/bin/env python3
"""Write release.json, the Basalt-style manifest of a Basalt Launcher release.

Schema-1 compatible core fields (version, tag, commit, and per-asset name, platform, size,
SHA-256). GPU-specific fields (min_driver, cuda_version) and Basalt's private minisign signature
do not apply to this pure-Python launcher; see docs/release-manifest.md.

    python tools/release_manifest.py --tag v0.11.0 --commit SHA --assets DIR --out release.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

TAG = re.compile(r"v(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)")
ARCHIVE_BODY = r"(?P<platform>[a-z0-9-]+)\.(?P<ext>tar\.gz|zip)"
PLATFORM_EXT = {
    "linux-arm64": "tar.gz",
    "linux-x64": "tar.gz",
    "windows-arm64": "zip",
    "windows-x64": "zip",
}
NON_ARCHIVE_NAMES = {"release.json", "release.json.minisig"}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def manifest(tag: str, commit: str, assets: Path) -> dict:
    m = TAG.fullmatch(tag)
    if not m:
        raise ValueError(f"tag {tag!r} is not v<major>.<minor>.<patch>")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError(f"commit {commit!r} is not a full SHA-1")
    if not assets.is_dir():
        raise ValueError(f"{assets} is not a directory")

    files = sorted(
        (p for p in assets.iterdir() if p.is_file() and p.name not in NON_ARCHIVE_NAMES),
        key=lambda p: p.name,
    )
    if not files:
        raise ValueError(f"{assets} holds no release archives")

    archive_re = re.compile(r"\A" + re.escape(f"basalt-launcher-{tag}-") + ARCHIVE_BODY + r"\Z")
    seen_platforms: set[str] = set()
    out: list[dict] = []
    for p in files:
        a = archive_re.match(p.name)
        if not a:
            raise ValueError(f"{p.name} is not a release archive for {tag}")
        platform = a["platform"]
        if platform not in PLATFORM_EXT or PLATFORM_EXT[platform] != a["ext"]:
            raise ValueError(f"{p.name} has wrong platform/extension pairing")
        if platform in seen_platforms:
            raise ValueError(f"duplicate archive for platform {platform}")
        seen_platforms.add(platform)
        out.append(
            {
                "name": p.name,
                "platform": platform,
                "size": p.stat().st_size,
                "sha256": sha256_of(p),
            }
        )
    return {"schema": 1, "version": m[1], "tag": tag, "commit": commit, "assets": out}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--assets", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    try:
        doc = manifest(args.tag, args.commit, args.assets)
    except (ValueError, OSError) as e:
        sys.exit(f"release_manifest: {e}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
