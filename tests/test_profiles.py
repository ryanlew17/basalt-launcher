from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from basalt_launcher import config_io, paths
from basalt_launcher.profiles import (
    ProfileStore,
    build_config,
    build_launch_command,
    slugify,
    validate_profile,
)
from basalt_launcher.types import EnvironmentProfile, FlagSpec, ModelRecipe


class FakeFlagCatalog:
    """Minimal in-memory flag catalog for A2 unit tests (never instantiates real FlagCatalog)."""

    def __init__(self) -> None:
        self._specs: dict[str, FlagSpec] = {}
        for key, vt, extra in [
            ("host", "string", {}),
            ("port", "int", {"min_value": 1}),
            ("max-loaded-models", "int", {"min_value": 1}),
            ("max-queue", "int", {"min_value": 0}),
            ("lazy", "switch", {}),
            ("model-cache-mib", "int", {"min_value": 0}),
        ]:
            self._specs[key] = FlagSpec(key=key, in_server=True, value_type=vt, **extra)
        for key, vt, extra in [
            ("max-running", "int", {"min_value": 1}),
            ("kv-pool", "string", {}),
            ("temperature", "float", {}),
            ("gpu", "string", {}),
            ("gpu-mode", "choice", {"choices": ("peer", "split", "tensor", "pool")}),
            ("reasoning-effort", "choice", {"choices": ("none", "low", "medium", "high")}),
        ]:
            self._specs[key] = FlagSpec(
                key=key, in_engine=True, in_model=True, value_type=vt, **extra
            )
        for key, vt, extra in [
            ("kv", "choice", {"choices": ("fp16", "int8", "nvfp4")}),
            ("max-context", "int", {"min_value": 1}),
            ("spec", "int", {"min_value": 0}),
            ("kv-resident", "int", {"min_value": 0}),
            ("kv-disk", "string", {"models": ("qwen4exp",)}),
            ("vram-reserve-mib", "int", {"min_value": 0}),
        ]:
            self._specs[key] = FlagSpec(
                key=key, in_engine=True, in_model=True, value_type=vt, **extra
            )

    def get(self, key: str) -> FlagSpec | None:
        return self._specs.get(key)

    def supports_arch(self, key: str, arch: str | None) -> bool:
        spec = self.get(key)
        if spec is None:
            return True
        return spec.supports_arch(arch)

    def validate_value(self, key: str, value: Any) -> str | None:
        spec = self.get(key)
        if spec is None:
            return f"unknown flag '{key}'"
        if spec.value_type == "int":
            if isinstance(value, bool):
                return f"{key} must be an integer"
            try:
                iv = int(value)
            except (TypeError, ValueError):
                return f"{key} must be an integer"
            if spec.min_value is not None and iv < spec.min_value:
                return f"{key} must be >= {spec.min_value}"
        elif spec.value_type == "float":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"{key} must be a number"
        elif spec.value_type == "choice":
            if value not in spec.choices:
                return f"{key} must be one of {list(spec.choices)}"
        elif spec.value_type == "switch":
            if not isinstance(value, bool):
                return f"{key} must be a boolean"
        return None

    def validate_section_values(
        self, section: str, values: dict[str, Any], arch: str | None = None
    ) -> list[str]:
        out: list[str] = []
        for key, value in values.items():
            spec = self.get(key)
            if spec is None:
                out.append(f"{key}: unknown flag for {section}")
                continue
            if section == "server" and not spec.in_server:
                out.append(f"{key} is not allowed in server section")
            elif section == "engine" and not spec.in_engine:
                out.append(f"{key} is not allowed in engine section")
            elif section == "model" and not spec.in_model:
                out.append(f"{key} is not allowed in model section")
            if section == "model" and arch and not self.supports_arch(key, arch):
                out.append(f"{key}: not supported on arch '{arch}'")
            err = self.validate_value(key, value)
            if err:
                out.append(err)
        return out


def _valid_profile(tmp_path: Path, **kwargs: Any) -> EnvironmentProfile:
    base: dict[str, Any] = {
        "id": "test-profile",
        "name": "Test Profile",
        "port": 18123,
        "server": {},
        "engine": {},
        "models": [ModelRecipe(model=str(tmp_path / "m.basalt"), alias="alpha")],
    }
    base.update(kwargs)
    return EnvironmentProfile(**base)


@pytest.fixture
def flags() -> FakeFlagCatalog:
    return FakeFlagCatalog()


def test_slugify() -> None:
    assert slugify("Stable 256K (recommended)") == "stable-256k-recommended"
    assert slugify("  Hello__World--42  ") == "hello-world-42"
    assert slugify("___") == "profile"
    assert slugify("") == "profile"


def test_build_config_non_mutation_and_layers(tmp_path: Path) -> None:
    profile = EnvironmentProfile(
        id="p1",
        name="P1",
        port=18234,
        basalt_root=str(tmp_path),
        server={
            "host": "127.0.0.1",
            "port": 9999,
            "lazy": True,
            "max-running": 4,
            "temperature": 0.7,
            "api-key": "secret",
            "api_key": "secret2",
            "api-key-file": "k.txt",
            "model": "bad",
            "alias": "bad",
        },
        engine={"vram-reserve-mib": 1024, "api-key": "nope", "alias": "x"},
        models=[
            ModelRecipe(
                model="models/rel.basalt",
                alias="  my-alias  ",
                overrides={"max-context": 32768, "api-key": "never", "model": "evil"},
            )
        ],
        lazy=False,
        mock_engine=True,
        api_key="cli-secret",
    )
    snapshot = copy.deepcopy(profile.to_dict())
    cfg = build_config(profile)

    assert profile.to_dict() == snapshot
    assert cfg["version"] == 2
    assert cfg["server"]["port"] == 18234
    assert cfg["server"]["lazy"] is False
    assert cfg["server"]["mock-engine"] is True
    assert cfg["server"]["host"] == "127.0.0.1"
    assert "max-running" not in cfg["server"]
    assert "temperature" not in cfg["server"]
    assert cfg["engine"]["max-running"] == 4
    assert cfg["engine"]["temperature"] == 0.7
    assert cfg["engine"]["vram-reserve-mib"] == 1024

    dumped = json.dumps(cfg)
    assert "secret" not in dumped
    assert "never" not in dumped
    assert "cli-secret" not in dumped

    expected_model = os.path.normpath(os.path.abspath(str(tmp_path / "models" / "rel.basalt")))
    assert cfg["models"] == [
        {"model": expected_model, "alias": "my-alias", "max-context": 32768}
    ]

    lazy_absent = EnvironmentProfile(id="p2", name="P2", models=[], server={"lazy": False}, lazy=None)
    assert build_config(lazy_absent)["server"]["lazy"] is False


def test_build_config_base_dir_relative_resolution(tmp_path: Path) -> None:
    profile = EnvironmentProfile(
        id="rel",
        name="Rel",
        basalt_root=str(tmp_path / "ignored"),
        models=[ModelRecipe(model="sub/a.basalt")],
    )
    cfg = build_config(profile, base_dir=tmp_path)
    assert cfg["models"][0]["model"] == os.path.normpath(
        os.path.abspath(str(tmp_path / "sub" / "a.basalt"))
    )


def test_build_launch_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "basalt-root"
    exe_dir = root / "bin"
    exe_dir.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    profile = EnvironmentProfile(
        id="cmd",
        name="Cmd",
        port=18345,
        lazy=False,
        api_key="prof-key",
        extra_cli=["--verbose", "--foo=bar"],
        models=[ModelRecipe(model="m.basalt", overrides={"max-context": 1000})],
    )
    cfg_path = tmp_path / "configs" / "env.json"

    cmd = build_launch_command(profile, cfg_path, root, port=18456)
    assert cmd[0] == str(paths.basalt_executable(root))
    assert "serve" in cmd
    assert cmd[cmd.index("--config") + 1] == os.path.abspath(str(cfg_path))
    assert cmd[cmd.index("--port") + 1] == "18456"
    assert cmd[-2:] == ["--verbose", "--foo=bar"]
    assert "--no-lazy" not in cmd
    assert "--kv" not in cmd and "--max-context" not in cmd
    assert "--python" not in cmd
    assert cmd[cmd.index("--api-key") + 1] == "prof-key"

    py_rel = Path(".venv/Scripts/python.exe") if os.name == "nt" else Path(".venv/bin/python")
    py_file = root / py_rel
    py_file.parent.mkdir(parents=True)
    py_file.write_text("", encoding="ascii")
    cmd2 = build_launch_command(profile, cfg_path, root)
    assert cmd2[cmd2.index("--port") + 1] == "18345"
    assert cmd2[cmd2.index("--python") + 1] == str(py_file)

    cmd3 = build_launch_command(profile, cfg_path, root, api_key="override-key")
    assert cmd3[cmd3.index("--api-key") + 1] == "override-key"
    no_key = EnvironmentProfile(id="nk", name="NK", api_key="")
    cmd4 = build_launch_command(no_key, cfg_path, root, api_key="")
    assert "--api-key" not in cmd4


def test_validate_profile_valid(flags: FakeFlagCatalog, tmp_path: Path) -> None:
    assert validate_profile(_valid_profile(tmp_path), flags, platform_name="win32") == []


def test_validate_profile_port_and_models(flags: FakeFlagCatalog, tmp_path: Path) -> None:
    for bad_port in (0, 70000):
        errs = validate_profile(_valid_profile(tmp_path, port=bad_port), flags, "win32")
        assert any("port" in e for e in errs)
    empty = _valid_profile(tmp_path, models=[])
    assert validate_profile(empty, flags, "win32")
    mock_empty = _valid_profile(tmp_path, models=[], mock_engine=True)
    assert validate_profile(mock_empty, flags, "win32")


def test_validate_profile_model_cache_mib(flags: FakeFlagCatalog, tmp_path: Path) -> None:
    p_win = _valid_profile(tmp_path, server={"model-cache-mib": 4096})
    assert any("model-cache-mib" in e or "parking" in e.lower() for e in validate_profile(p_win, flags, "win32"))
    p_lin_one = _valid_profile(tmp_path, server={"model-cache-mib": 4096})
    errs = validate_profile(p_lin_one, flags, "linux")
    assert any("model-cache-mib" in e for e in errs)


def test_validate_profile_max_loaded_models(flags: FakeFlagCatalog, tmp_path: Path) -> None:
    models_same = [
        ModelRecipe(model=str(tmp_path / "a.basalt"), alias="a", overrides={"gpu": "0"}),
        ModelRecipe(model=str(tmp_path / "b.basalt"), alias="b", overrides={"gpu": "0"}),
    ]
    p_same = _valid_profile(tmp_path, server={"max-loaded-models": 2}, models=models_same)
    errs = validate_profile(p_same, flags, "win32")
    assert any("overlap" in e.lower() and "swap" in e.lower() and "max-loaded-models" in e for e in errs)

    models_diff = [
        ModelRecipe(model=str(tmp_path / "a.basalt"), alias="a", overrides={"gpu": "0"}),
        ModelRecipe(model=str(tmp_path / "b.basalt"), alias="b", overrides={"gpu": "1"}),
    ]
    p_diff = _valid_profile(tmp_path, server={"max-loaded-models": 2}, models=models_diff)
    errs2 = validate_profile(p_diff, flags, "win32")
    assert not any("max-loaded-models" in e for e in errs2)


def test_validate_profile_gpu_rules(flags: FakeFlagCatalog, tmp_path: Path) -> None:
    m_multi = [ModelRecipe(model=str(tmp_path / "a.basalt"), overrides={"gpu": "0,1"})]
    errs = validate_profile(_valid_profile(tmp_path, models=m_multi), flags, "win32")
    assert any("gpu-mode is required" in e for e in errs)

    m_auto = [ModelRecipe(model=str(tmp_path / "a.basalt"), overrides={"gpu": "auto"})]
    errs_auto = validate_profile(_valid_profile(tmp_path, models=m_auto), flags, "win32")
    assert any("auto" in e for e in errs_auto)


def test_validate_profile_kv_disk_rules(flags: FakeFlagCatalog, tmp_path: Path) -> None:
    base_m = str(tmp_path / "a.basalt")

    m1 = [ModelRecipe(model=base_m, arch="qwen4exp", overrides={"kv-disk": "D:/kv", "kv": "fp16"})]
    errs1 = validate_profile(_valid_profile(tmp_path, models=m1), flags, "win32")
    assert any("kv-disk" in e and "int8" in e for e in errs1)

    m2 = [
        ModelRecipe(
            model=base_m,
            arch="qwen4exp",
            overrides={"kv-disk": "D:/kv", "kv": "int8", "kv-resident": 1000},
        )
    ]
    errs2 = validate_profile(_valid_profile(tmp_path, models=m2), flags, "win32")
    assert any("kv-resident" in e for e in errs2)

    m3 = [
        ModelRecipe(
            model=base_m,
            arch="qwen4exp",
            overrides={
                "kv-disk": "D:/kv",
                "kv": "int8",
                "kv-resident": 32768,
                "max-running": 1,
            },
        )
    ]
    assert validate_profile(_valid_profile(tmp_path, models=m3), flags, "win32") == []

    m4 = [
        ModelRecipe(
            model=base_m,
            arch="museglimmer",
            overrides={"kv-disk": "D:/kv", "kv": "int8", "kv-resident": 32768},
        )
    ]
    errs4 = validate_profile(_valid_profile(tmp_path, models=m4), flags, "win32")
    assert any("kv-disk" in e and ("museglimmer" in e or "arch" in e) for e in errs4)


def test_validate_profile_alias_apikey_and_placement(flags: FakeFlagCatalog, tmp_path: Path) -> None:
    m_dup = [
        ModelRecipe(model=str(tmp_path / "a.basalt"), alias="same"),
        ModelRecipe(model=str(tmp_path / "b.basalt"), alias="same"),
    ]
    errs = validate_profile(_valid_profile(tmp_path, models=m_dup), flags, "win32")
    assert any("alias" in e.lower() and "same" in e for e in errs)

    m_key = [ModelRecipe(model=str(tmp_path / "a.basalt"), overrides={"api-key": "x"})]
    errs_key = validate_profile(_valid_profile(tmp_path, models=m_key), flags, "win32")
    assert any("api-key" in e for e in errs_key)

    bad_place = _valid_profile(tmp_path, server={"max-running": 2})
    errs_place = validate_profile(bad_place, flags, "win32")
    assert any("max-running" in e for e in errs_place)


def test_store_seed_once_and_preserve_edits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_root = tmp_path / "fake-basalt"
    fake_root.mkdir()
    model_a = tmp_path / "models" / "a.basalt"
    model_b = tmp_path / "models" / "b.basalt"
    (fake_root / "basalt_config.json").write_text(
        json.dumps(
            {
                "version": 2,
                "server": {"port": 18080, "host": "127.0.0.1"},
                "engine": {"resident-experts": True},
                "models": [
                    {"model": str(model_a), "alias": "model-a", "gpu": "0"},
                    {"model": str(model_b), "alias": "model-b", "gpu": "0"},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "resolve_basalt_root", lambda *a, **kw: fake_root)
    store = ProfileStore(tmp_path / "store")

    first = store.list(seed=True)
    ids = {p.id for p in first}
    assert "imported-current-config" in ids
    assert ids == {"imported-current-config"}
    assert all(p.builtin for p in first)

    target = store.get("imported-current-config")
    assert target is not None
    assert target.engine == {"resident-experts": True}
    assert target.models[0].overrides == {"gpu": "0"}
    target.description = "User customized description"
    store.save(target)

    second = store.list(seed=True)
    again = store.get("imported-current-config")
    assert again is not None
    assert again.description == "User customized description"
    assert len(second) == len(first)


def test_store_seed_fallback_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "resolve_basalt_root", lambda *a, **kw: None)
    store = ProfileStore(tmp_path / "empty-store")
    seeded = store.list(seed=True)
    assert len(seeded) == 1
    assert seeded[0].id == "multi-model-swap-template"
    assert seeded[0].server["max-loaded-models"] == 1


def test_store_crud_and_list_skips_bad_files(tmp_path: Path) -> None:
    d = tmp_path / "store"
    store = ProfileStore(d)
    (d / "broken.json").write_text("{ not json", encoding="utf-8")
    (d / "notes.txt").write_text("ignore me", encoding="utf-8")
    assert store.list(seed=False) == []

    p = EnvironmentProfile(id="", name="My Cool Profile!", port=18555)
    path = store.save(p)
    assert path.name == "my-cool-profile.json"
    assert p.id == "my-cool-profile"
    assert store.get("my-cool-profile") is not None
    assert store.get("My Cool Profile!") is not None

    dup = store.duplicate("my-cool-profile", "My Copy")
    assert dup.id == "my-copy"
    assert dup.name == "My Copy"
    assert dup.builtin is False
    dup2 = store.duplicate("my-cool-profile", "My Copy")
    assert dup2.id == "my-copy-2"

    assert store.delete("my-copy-2") is True
    assert store.delete("my-copy-2") is False
    assert store.get("my-copy-2") is None


def test_store_profile_from_config_export_import(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    cfg_path = cfg_dir / "basalt_config.json"
    cfg_path.write_text(
        '{\n'
        '  // comment line\n'
        '  "server": {"port": 18666, "host": "127.0.0.1"},\n'
        '  "engine": {"vram-reserve-mib": 1500},\n'
        '  "models": [\n'
        '    {"model": "../models/a.basalt", "alias": "a", "kv": "int8", "max-context": 4096} /* block */\n'
        '  ]\n'
        '}\n',
        encoding="utf-8",
    )
    store = ProfileStore(tmp_path / "store")
    imported = store.profile_from_config("Imported", cfg_path)
    assert imported.port == 18666
    assert imported.server == {"host": "127.0.0.1"}
    assert imported.engine == {"vram-reserve-mib": 1500}
    assert imported.id == "imported"
    expected = os.path.normpath(os.path.abspath(str(tmp_path / "models" / "a.basalt")))
    assert imported.models[0].model == expected
    assert imported.models[0].alias == "a"
    assert imported.models[0].overrides == {"kv": "int8", "max-context": 4096}

    store.save(imported)
    exp_path = tmp_path / "export.json"
    assert store.export_file("imported", exp_path) == exp_path
    assert json.loads(exp_path.read_text(encoding="utf-8"))["id"] == "imported"

    reimported = store.import_file(exp_path)
    assert reimported.id != "imported"
    assert reimported.id.startswith("imported-imported")
    assert reimported.builtin is False
    assert reimported.models[0].model == expected


def test_store_write_environment_config(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path / "profiles")
    profile = EnvironmentProfile(
        id="env-out",
        name="Env Out",
        port=18777,
        server={"lazy": True},
        engine={"vram-reserve-mib": 1200},
        models=[ModelRecipe(model="rel/model.basalt", overrides={"max-context": 8192})],
    )
    dest = tmp_path / "envs" / "out.json"
    written = store.write_environment_config(profile, dest)
    assert written == dest.resolve()
    on_disk = json.loads(written.read_text(encoding="utf-8"))
    assert on_disk == build_config(profile, base_dir=dest.parent)


def test_real_basalt_config_check(tmp_path: Path, basalt_root: Path) -> None:
    binary = paths.basalt_executable(basalt_root)
    src_cfg = basalt_root / "basalt_config.json"
    if not binary.is_file() or not src_cfg.is_file():
        pytest.skip("Basalt binary or basalt_config.json not available")

    raw = config_io.load_jsonc(src_cfg)
    existing = [m for m in raw.get("models", []) if Path(str(m.get("model", ""))).is_file()]
    if not existing:
        pytest.skip("Real model files from basalt_config.json are not present")

    models = [
        ModelRecipe(
            model=str(m["model"]),
            alias=str(m.get("alias") or ""),
            overrides={k: v for k, v in m.items() if k not in ("model", "alias")},
        )
        for m in existing
    ]
    profile = EnvironmentProfile(
        id="real-check",
        name="Real Check",
        basalt_root=str(basalt_root),
        port=18788,
        server={k: v for k, v in (raw.get("server") or {}).items() if k != "port"},
        engine=dict(raw.get("engine") or {}),
        models=models,
    )
    cfg = build_config(profile)
    cfg_path = tmp_path / "basalt_config.json"
    config_io.atomic_write_text(cfg_path, json.dumps(cfg, indent=2) + "\n")

    proc = subprocess.run(
        [str(binary), "config", "check", str(cfg_path), "--json"],
        cwd=str(basalt_root),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
