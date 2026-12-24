from __future__ import annotations

import importlib.util
import json
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from basalt_launcher import __version__


def _load_tool(name: str) -> ModuleType:
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(name, root / "tools" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pkg_mod = _load_tool("package_release")
man_mod = _load_tool("release_manifest")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def test_project_versions_match() -> None:
    root = _repo_root()
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["version"] == __version__
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    self_pkgs = [
        p for p in lock.get("package", [])
        if p.get("name") == "basalt-launcher" and isinstance(p.get("source"), dict) and p["source"].get("editable")
    ]
    assert len(self_pkgs) == 1, "uv.lock must record the editable self package"
    assert self_pkgs[0]["version"] == __version__, "run `uv lock` after bumping version"


def test_package_release_windows_zip_and_linux_tar(tmp_path: Path) -> None:
    root = _repo_root()
    version = __version__
    tag = f"v{version}"

    zp = pkg_mod.build_archive(tag, "windows-x64", root, tmp_path)
    assert zp.name == f"basalt-launcher-{tag}-windows-x64.zip"
    top = f"basalt-launcher-{tag}-windows-x64"
    with zipfile.ZipFile(zp) as z:
        names = z.namelist()
        assert all(n.startswith(f"{top}/") for n in names)
        assert f"{top}/basalt-launcher.bat" in names
        assert f"{top}/src/basalt_launcher/app.py" in names
        assert f"{top}/src/basalt_launcher/styles.tcss" in names
        assert f"{top}/pyproject.toml" in names and f"{top}/uv.lock" in names
        assert f"{top}/LICENSE" in names and f"{top}/README.md" in names
        assert not any("/.venv/" in n or "/data/" in n or "__pycache__" in n for n in names)
        assert not any(n.endswith(".pyc") for n in names)


def test_package_release_tar_modes_and_root_metadata(tmp_path: Path) -> None:
    root = _repo_root()
    tag = f"v{__version__}"
    tp = pkg_mod.build_archive(tag, "linux-x64", root, tmp_path)
    assert tp.name == f"basalt-launcher-{tag}-linux-x64.tar.gz"
    top = f"basalt-launcher-{tag}-linux-x64"
    with tarfile.open(tp, "r:gz") as t:
        members = t.getmembers()
        names = [m.name for m in members]
        assert all(n.startswith(f"{top}/") for n in names)
        by_name = {m.name: m for m in members}
        sh = by_name[f"{top}/basalt-launcher.sh"]
        assert sh.mode == 0o755 and sh.uid == 0 and sh.gid == 0 and sh.uname == "root"
        py = by_name[f"{top}/src/basalt_launcher/__init__.py"]
        assert py.mode == 0o644 and py.uid == 0 and py.gid == 0
        assert not any("/.venv/" in n or "/data/" in n for n in names)


def test_package_release_rejects_version_tag_mismatch(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        pkg_mod.build_archive("v99.99.99", "windows-x64", _repo_root(), tmp_path)


def test_manifest_schema_fields_order_and_hashes(tmp_path: Path) -> None:
    root = _repo_root()
    tag = f"v{__version__}"
    commit = "a" * 40
    out_dir = tmp_path / "dist"
    for platform in reversed(pkg_mod.PLATFORMS):
        pkg_mod.build_archive(tag, platform, root, out_dir)
    (out_dir / "release.json").write_text("stale", encoding="ascii")

    doc = man_mod.manifest(tag, commit, out_dir)
    assert doc["schema"] == 1
    assert doc["version"] == __version__
    assert doc["tag"] == tag
    assert doc["commit"] == commit
    assert "min_driver" not in doc

    names = [a["name"] for a in doc["assets"]]
    assert names == sorted(names)
    assert len(doc["assets"]) == 4
    for a in doc["assets"]:
        assert a["platform"] in man_mod.PLATFORM_EXT
        p = out_dir / a["name"]
        assert a["size"] == p.stat().st_size
        assert a["sha256"] == man_mod.sha256_of(p)
        assert len(a["sha256"]) == 64


def test_manifest_validation_errors(tmp_path: Path) -> None:
    out_dir = tmp_path / "dist"
    out_dir.mkdir()
    with pytest.raises(ValueError):
        man_mod.manifest("0.11.0", "a" * 40, out_dir)
    with pytest.raises(ValueError):
        man_mod.manifest("v0.11.0", "short", out_dir)
    with pytest.raises(ValueError):
        man_mod.manifest("v0.11.0", "a" * 40, out_dir)  # no files

    (out_dir / "basalt-launcher-v0.11.0-linux-x64.zip").write_bytes(b"x")
    with pytest.raises(ValueError):
        man_mod.manifest("v0.11.0", "a" * 40, out_dir)  # linux-x64 must be tar.gz

    (out_dir / "basalt-launcher-v0.11.0-linux-x64.zip").unlink()
    (out_dir / "basalt-launcher-v0.11.0-linux-x64.tar.gz").write_bytes(b"ok")
    with pytest.raises(ValueError):
        man_mod.manifest("v0.12.0", "a" * 40, out_dir)  # version mismatch with --tag


def test_manifest_cli_writes_json(tmp_path: Path) -> None:
    out_dir = tmp_path / "archives"
    out_dir.mkdir()
    (out_dir / "basalt-launcher-v0.11.0-linux-x64.tar.gz").write_bytes(b"archive-bytes")
    target = tmp_path / "out" / "release.json"
    import sys

    old_argv = sys.argv[:]
    try:
        sys.argv = [
            "release_manifest.py",
            "--tag", "v0.11.0",
            "--commit", "b" * 40,
            "--assets", str(out_dir),
            "--out", str(target),
        ]
        assert man_mod.main() == 0
    finally:
        sys.argv = old_argv
    doc = json.loads(target.read_text(encoding="ascii"))
    assert doc["assets"][0]["sha256"] == man_mod.sha256_of(out_dir / doc["assets"][0]["name"])
