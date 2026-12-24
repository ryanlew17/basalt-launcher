#!/usr/bin/env python3
"""Pack Basalt Launcher source into a Basalt-style platform release archive.

Writes basalt-launcher-<tag>-<platform>.zip (windows-*) or .tar.gz (linux-*) with a single
top-level folder named after the archive stem. Archives contain source, launch scripts,
docs, pyproject.toml and uv.lock (never .venv or runtime data/); the user's `uv sync` inside
the unpacked folder creates the environment, matching Basalt release archives.

    python tools/package_release.py --tag v0.11.0 --platform windows-x64 [--root DIR] [--out DIR]

Prints the archive path on success.
"""
from __future__ import annotations

import argparse
import re
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

PLATFORMS = ("linux-arm64", "linux-x64", "windows-arm64", "windows-x64")
FILES = ("pyproject.toml", "uv.lock", "LICENSE", "THIRD_PARTY_LICENSES", "README.md", "basalt-launcher.bat", "basalt-launcher.sh")
TREES = ("src/basalt_launcher", "docs")
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
SKIP_SUFFIXES = (".pyc", ".pyo")
TAG_RE = re.compile(r"v\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?")
VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)


def members(root: Path) -> list[tuple[Path, str, bool]]:
    """Return (source_path, archive_rel_path, executable) entries in fixed deterministic order."""
    out: list[tuple[Path, str, bool]] = []
    for rel in FILES:
        src = root / rel
        if not src.is_file():
            sys.exit(f"package_release: {src} is missing")
        out.append((src, rel, rel.endswith(".sh")))
    for tree in TREES:
        base = root / tree
        if not base.is_dir():
            sys.exit(f"package_release: {base} is missing")
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix in SKIP_SUFFIXES:
                continue
            below = p.relative_to(base)
            if any(part in SKIP_DIRS for part in below.parts[:-1]):
                continue
            out.append((p, p.relative_to(root).as_posix(), False))
    return out


def build_archive(tag: str, platform: str, root: Path, out_dir: Path) -> Path:
    if platform not in PLATFORMS:
        sys.exit(f"package_release: unknown platform {platform!r}")
    if not TAG_RE.fullmatch(tag):
        sys.exit(f"package_release: tag {tag!r} is not of the form v0.11.0")

    pyproject_path = root / "pyproject.toml"
    init_path = root / "src" / "basalt_launcher" / "__init__.py"
    if not pyproject_path.is_file() or not init_path.is_file():
        sys.exit("package_release: pyproject.toml or __init__.py is missing")
    version = str(tomllib.loads(pyproject_path.read_text(encoding="utf-8"))["project"]["version"])
    vm = VERSION_RE.search(init_path.read_text(encoding="utf-8"))
    pkg_init_version = vm.group(1) if vm else None
    if version != tag[1:] or pkg_init_version != version:
        sys.exit(
            f"package_release: tag {tag} does not match versions "
            f"(pyproject={version}, __init__={pkg_init_version})"
        )

    windows = platform.startswith("windows")
    top = f"basalt-launcher-{tag}-{platform}"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / (top + (".zip" if windows else ".tar.gz"))
    files = members(root.resolve())

    if windows:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for src, rel, exe in files:
                zi = zipfile.ZipInfo.from_file(src, arcname=f"{top}/{rel}")
                if exe:
                    zi.external_attr = (0o100755 << 16) | 0o600
                with src.open("rb") as fh:
                    z.writestr(zi, fh.read(), compress_type=zipfile.ZIP_DEFLATED)
    else:
        with tarfile.open(path, "w:gz") as t:
            for src, rel, exe in files:
                info = t.gettarinfo(str(src), f"{top}/{rel}")
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                info.mode = 0o755 if exe else 0o644
                with src.open("rb") as fh:
                    t.addfile(info, fh)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tag", required=True, help="release tag, e.g. v0.11.0 (matches Basalt release tag)")
    ap.add_argument("--platform", required=True, choices=PLATFORMS)
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="repository root")
    ap.add_argument("--out", type=Path, default=Path("dist"), help="output directory")
    args = ap.parse_args()
    path = build_archive(args.tag, args.platform, args.root, args.out)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
