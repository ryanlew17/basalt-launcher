from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from basalt_launcher.flags_catalog import FlagCatalog


@pytest.fixture(scope="module")
def catalog(basalt_root: Path) -> FlagCatalog:
    if not (basalt_root / "data" / "flags.toml").is_file():
        pytest.skip("flags.toml not present")
    return FlagCatalog(basalt_root)


def test_server_and_model_option_specs(catalog: FlagCatalog) -> None:
    srv_keys = {s.key for s in catalog.server_specs()}
    assert {"port", "host", "max-loaded-models", "lazy"} <= srv_keys
    assert not ({"max-running", "temperature", "model", "api-key"} & srv_keys)
    for s in catalog.server_specs():
        assert s.in_server and not s.in_model and not s.cli_only and s.source == "server"

    mo = catalog.model_options_specs()
    mo_keys = {s.key for s in mo}
    assert len(mo) in (30, 31)
    assert {"max-running", "temperature", "gpu"} <= mo_keys
    if "terse" in mo_keys:
        assert catalog.get("terse").value_type == "boolean"  # type: ignore[union-attr]
    for s in mo:
        assert s.in_engine and s.in_model and not s.in_server

    assert catalog.get("engine-bin") is not None and catalog.get("engine-bin").cli_only  # type: ignore[union-attr]
    assert catalog.get("engine-bin").value_type != "boolean"  # type: ignore[union-attr]
    assert catalog.get("api-key").cli_only  # type: ignore[union-attr]
    assert catalog.get("lazy").value_type == "boolean"  # type: ignore[union-attr]
    assert catalog.get("port").value_type == "int"  # type: ignore[union-attr]
    assert catalog.get("max-context").value_type == "int"  # type: ignore[union-attr]
    assert "model" not in {s.key for s in catalog.entry_specs()}
    assert "alias" not in {s.key for s in catalog.entry_specs()}


def test_entry_specs_arch_filtering_and_spec_key(catalog: FlagCatalog, basalt_root: Path) -> None:
    q4 = {s.key for s in catalog.entry_specs("qwen4exp")}
    assert {"kv-disk", "ple-io"} <= q4
    assert catalog.supports_arch("kv-disk", "qwen4exp") is True

    muse = {s.key for s in catalog.entry_specs("museglimmer")}
    assert "kv-disk" not in muse and "ple-io" not in muse
    assert catalog.supports_arch("kv-disk", "museglimmer") is False
    assert catalog.supports_arch("ple-io", "museglimmer") is False

    with open(basalt_root / "data" / "flags.toml", "rb") as fh:
        raw = tomllib.load(fh)
    spec_flag = raw["engine"]["spec"].get("flag", {})
    expected_spec = True
    if spec_flag.get("models"):
        expected_spec = "museglimmer" in spec_flag["models"]
    if spec_flag.get("except"):
        expected_spec = expected_spec and "museglimmer" not in spec_flag["except"]
    assert ("spec" in muse) == expected_spec
    assert catalog.supports_arch("spec", "museglimmer") == expected_spec

    all_engine = catalog.engine_specs("museglimmer", include_unapplicable=True)
    muse_engine = catalog.engine_specs("museglimmer")
    assert len(all_engine) > len(muse_engine)


def test_help_and_custom_types(catalog: FlagCatalog) -> None:
    kv = catalog.get("kv")
    assert kv is not None and kv.help_text and "{default}" not in kv.help_text
    ple = catalog.get("ple-row-cache")
    assert ple is not None and "1048576" in ple.help_text
    custom = catalog.get("exp")
    assert custom is not None and catalog.validate_value("exp", "a=1") is None
    assert catalog.validate_value("exp", True) is None
    assert catalog.validate_value("exp", ["not", "scalar"]) is not None


def test_validate_section_values_placement_and_types(catalog: FlagCatalog) -> None:
    assert catalog.validate_section_values("server", {"max-running": 2}) != []
    assert catalog.validate_section_values("server", {"max-loaded-models": 2}) == []
    assert catalog.validate_section_values("server", {"max_loaded_models": 2}) == []
    assert catalog.validate_section_values("engine", {"kv": "int8", "max-context": 8192}) == []
    assert catalog.validate_section_values("engine", {"port": 12345}) != []
    assert catalog.validate_section_values("server", {"max-loaded-models": True}) != []
    assert catalog.validate_section_values("server", {"port": True}) != []
    assert catalog.validate_section_values("server", {"lazy": True}) == []
    assert catalog.validate_section_values("server", {"lazy": 1}) != []
    assert catalog.validate_section_values("server", {"max-loaded-models": None}) != []
    assert catalog.validate_section_values("model", {"kv-disk": "C:/x"}, arch="museglimmer") != []
    assert catalog.validate_section_values("model", {"kv-disk": "C:/x"}, arch="qwen4exp") == []
    assert catalog.validate_section_values("model", {"model": "a.basalt"}) != []
    assert catalog.validate_section_values("model", {"alias": "foo"}) != []

    for section in ("server", "engine", "model"):
        errs = catalog.validate_section_values(section, {"api-key": "secret"})
        assert errs and any("CLI-only" in e or "CLI" in e for e in errs)

    assert catalog.validate_value("nonexistent-key-xyz", 1) == "Unknown setting: nonexistent-key-xyz"
    choices_err = catalog.validate_value("grammar", True)
    assert choices_err is None  # model-entry grammar is a boolean switch in config
    assert catalog.validate_value("reasoning-effort", "not-an-effort") is not None
    assert catalog.validate_value("reasoning-effort", "high") is None

    min_specs = [s for s in catalog.all_specs() if s.min_value is not None]
    if min_specs:
        s = min_specs[0]
        bad_val = int(s.min_value) - 1 if s.value_type == "int" else s.min_value - 1.0
        assert catalog.validate_value(s.key, bad_val) is not None


def test_strip_unsupported(catalog: FlagCatalog) -> None:
    src = {"kv": "int8", "kv-disk": "D:/kv", "port": 9000, "temperature": 0.5, "model": "x", "api-key": "k", "unknown-x": 1}
    original_copy = dict(src)
    kept, removed = catalog.strip_unsupported(src, "museglimmer")
    assert kept == {"kv": "int8", "temperature": 0.5}
    assert removed == sorted(["kv-disk", "port", "model", "api-key", "unknown-x"])
    assert src == original_copy

    kept_q4, removed_q4 = catalog.strip_unsupported({"kv-disk": "D:/kv", "ple-io": "ram"}, "qwen4exp")
    assert kept_q4 == {"kv-disk": "D:/kv", "ple-io": "ram"} and removed_q4 == []
