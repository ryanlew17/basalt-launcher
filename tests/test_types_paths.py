from __future__ import annotations

from pathlib import Path

import pytest

from basalt_launcher import paths
from basalt_launcher.types import EnvironmentProfile, InstanceInfo, ModelRecipe, RuntimeSnapshot


def test_profile_and_instance_roundtrip() -> None:
    prof = EnvironmentProfile(
        id="demo",
        name="Demo",
        port=18080,
        server={"max-loaded-models": 1},
        models=[ModelRecipe(model="/tmp/a.basalt", alias="a", overrides={"kv": "int8"})],
        lazy=False,
    )
    clone = EnvironmentProfile.from_dict(prof.to_dict())
    assert clone == prof

    inst = InstanceInfo(instance_id="i1", name="One", root="E:/b", host="0.0.0.0", port=8080, web_port=8081)
    assert inst.base_url == "http://127.0.0.1:8080"
    assert inst.web_url == "http://127.0.0.1:8081"
    assert InstanceInfo.from_dict(inst.to_dict()) == inst

    snap = RuntimeSnapshot(metrics={"live": {"tok_s": 42.5, "queued": 3}})
    assert snap.tok_s == 42.5 and snap.queued == 3


def test_paths_root_resolution_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r1 = tmp_path / "basalt-v0.11.0-windows-x64"
    r2 = tmp_path / "basalt-v0.12.0-windows-x64"
    for r in (r1, r2):
        (r / "bin").mkdir(parents=True)
        exe = r / "bin" / paths.binary_name()
        exe.write_bytes(b"MZ")
    monkeypatch.setattr(paths, "LAUNCHER_ROOT", r1.parent / "basalt-launcher")
    paths.save_settings({"root": str(r1)})

    assert paths.resolve_basalt_root() == r1.resolve()
    assert paths.resolve_basalt_root(use_saved=False) == r2.resolve()

    monkeypatch.setenv("BASALT_ROOT", str(r1))
    assert paths.resolve_basalt_root(cli_root=r2) == r2.resolve()
    assert paths.resolve_basalt_root() == r1.resolve()
    monkeypatch.delenv("BASALT_ROOT")
    assert paths.resolve_basalt_root(config_path=r1 / "basalt_config.json", use_saved=False) == r1.resolve()


def test_instance_dir_rejects_traversal() -> None:
    with pytest.raises(ValueError):
        paths.instance_dir("..")
    with pytest.raises(ValueError):
        paths.instance_dir("   ")
