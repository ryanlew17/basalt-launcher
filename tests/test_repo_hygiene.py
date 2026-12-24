from __future__ import annotations

import subprocess
from pathlib import Path


def tracked_text_files(repo_root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        files = [repo_root / line for line in out if line.strip()]
    except (OSError, subprocess.CalledProcessError):
        skip = {".git", ".venv", "data", "__pycache__", ".pytest_cache"}
        files = [p for p in repo_root.rglob("*") if p.is_file() and not (skip & set(p.parts))]
    return [p for p in files if p.name != "uv.lock" and p.is_file()]


def test_repository_files_are_pure_ascii(repo_root: Path) -> None:
    offenders: list[str] = []
    for path in tracked_text_files(repo_root):
        raw = path.read_bytes()
        if b"\x00" in raw:
            continue
        try:
            raw.decode("ascii")
        except UnicodeDecodeError as exc:
            offenders.append(f"{path.relative_to(repo_root)}: non-ASCII byte at offset {exc.start}")
    assert not offenders, "Repository must be 100% ASCII English:\n" + "\n".join(offenders)


def test_license_and_readme_uv_instructions(repo_root: Path) -> None:
    license_text = (repo_root / "LICENSE").read_text(encoding="ascii")
    assert license_text.startswith("MIT License\n")
    readme = (repo_root / "README.md").read_text(encoding="ascii")
    assert "astral.sh/uv/install.ps1" in readme
    assert "astral.sh/uv/install.sh" in readme
    assert "brew install uv" in readme
    assert "Prerequisites: uv" in readme
    bat = (repo_root / "basalt-launcher.bat").read_text(encoding="ascii")
    assert "uv run" in bat
