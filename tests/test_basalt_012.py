from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Button, Input, Static

from basalt_launcher import paths
from basalt_launcher.config_io import load_jsonc
from basalt_launcher.flags_catalog import (
    FlagCatalog,
    normalize_adapter_paths,
    validate_adapter_spec,
)
from basalt_launcher.modals import ConfirmModal, FormModal
from basalt_launcher.process import _normalize_model_paths
from basalt_launcher.profiles import (
    ADAPTER_ENTRY_OPTIONS,
    MODEL_OPTIONS,
    ProfileStore,
    build_config,
    validate_profile,
)
from basalt_launcher.screens.dashboard import DashboardView
from basalt_launcher.screens.launch import LaunchView
from basalt_launcher.screens.models import ModelsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import EnvironmentProfile, ModelRecipe, RuntimeSnapshot

SYNTHETIC_FLAGS_TOML = """\
[server.port]
flag = { value = "N", type = "int" }
help = "Port"

[server.host]
flag = { value = "HOST" }
help = "Host"

[server.max-loaded-models]
flag = { value = "N", type = "int" }
help = "Max loaded models"

[server.lazy]
flag = { action = "switch" }
help = "Lazy"

[server.mock-engine]
flag = { action = "switch", by_hand = true }
help = "Mock"

[server.log-colors]
flag = { value = "MODE", choices = ["auto", "on", "off"], by_hand = true }
help = "Log colors"

[server.model]
flag = { value = "FILE", scope = "model-entry" }
help = "Model path"

[server.alias]
flag = { value = "NAME", scope = "model-entry" }
help = "Alias"

[server.api-key]
flag = { value = "KEY", scope = "command-line" }
help = "API key"

[server.temperature]
flag = { value = "N", type = "sampling", scope = "entry" }
help = "Sampling temperature"

[server.top-p]
flag = { value = "N", type = "sampling", scope = "entry" }
help = "Top P"

[server.top-k]
flag = { value = "N", type = "sampling", scope = "entry" }
help = "Top K"

[server.min-p]
flag = { value = "N", type = "sampling", scope = "entry" }
help = "Min P"

[server.reasoning-effort]
flag = { type = "lower", choices = ["none", "low", "medium", "high", "xhigh", "max"], scope = "entry" }
help = "Reasoning effort"

[server.reasoning-budget-tokens]
flag = { value = "N", type = "budget", scope = "entry" }
help = "Budget"

[server.answer-room]
flag = { value = "auto|N", type = "answer-room", default = "auto", scope = "entry" }
help = "Answer room"


[server.vision]
flag = { value = "MODE", action = "optional", scope = "entry" }
help = "Vision mode"

[server.terse]
flag = { action = "switch", scope = "entry" }
help = "Terse"

[server.max-running]
flag = { value = "N", type = "running-count", scope = "entry" }
help = "Slots"

[server.max-context]
flag = { value = "N", type = "int", scope = "entry" }
help = "Context"

[server.gpu]
flag = { value = "N", scope = "entry" }
help = "GPU"

[engine.kv]
flag = { value = "FORMAT", type = "choice", choices = ["fp16", "int8", "nvfp4", "fp8"] }
help = "KV format"

[engine.spec]
flag = { value = "N", type = "int" }
help = "Draft window"

[engine.vram-reserve-mib]
flag = { value = "MIB", type = "int", min = 0 }
help = "VRAM reserve"

[engine.resident-experts]
flag = { action = "switch" }
help = "Resident experts"

[engine.kv-disk]
flag = { value = "DIR", type = "string", models = ["qwen4exp"] }
help = "KV disk dir"

[engine.kv-resident]
flag = { value = "N|host|auto", type = "custom", models = ["qwen4exp", "mistral5", "museglimmer"] }
help = "KV resident"

[engine.adapter]
flag = { value = "FILE[,...]", type = "string", models = ["qwen4exp", "museglimmer", "mistral5", "deepseek41"], by_hand = false }
help = "Adapter"
[engine.adapter.doc]
where = "entry only"
type = "a file or list"

[engine.temperature]
flag = { value = "F", type = "custom" }
help = "Same-name engine flag custom type must not leak into server MODEL_OPTIONS"
"""


def _make_basalt_fixture_root(tmp_path: Path) -> Path:
    root = tmp_path / "basalt-root"
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "flags.toml").write_bytes(SYNTHETIC_FLAGS_TOML.encode("ascii"))
    (root / "models").mkdir(exist_ok=True)
    return root


async def settle(pilot: Any, pred: Any, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        try:
            if pred():
                return True
        except Exception:
            pass
    return bool(pred())


def _plain(widget: Static) -> str:
    c = widget.content
    return str(getattr(c, "plain", c))


def test_model_options_includes_terse() -> None:
    assert "terse" in MODEL_OPTIONS and len(MODEL_OPTIONS) == 31
    assert len(ADAPTER_ENTRY_OPTIONS) == 16
    assert "terse" not in ADAPTER_ENTRY_OPTIONS and "kv" not in ADAPTER_ENTRY_OPTIONS


def test_flag_catalog_012_adapter_entry_only_and_types(tmp_path: Path) -> None:
    root = _make_basalt_fixture_root(tmp_path)
    fc = FlagCatalog(root)

    ad = fc.get("adapter")
    assert ad is not None and ad.in_model and not ad.in_engine and not ad.in_server
    assert "adapter" not in {s.key for s in fc.engine_specs()}
    assert "adapter" not in {s.key for s in fc.engine_specs("qwen4exp", include_unapplicable=True)}
    assert "adapter" in {s.key for s in fc.entry_specs("qwen4exp")}
    assert "adapter" not in {s.key for s in fc.entry_specs("gemma4")}
    assert "control-vector" not in {s.key for s in fc.all_specs()}

    terse = fc.get("terse")
    assert terse is not None and terse.in_engine and terse.in_model and not terse.in_server
    assert "terse" in {s.key for s in fc.model_options_specs()}

    assert fc.validate_section_values("engine", {"adapter": "x.gguf"}) != []
    assert fc.validate_section_values("model", {"adapter": "x.gguf"}, arch="qwen4exp") == []
    assert fc.validate_section_values("model", {"adapter": "x.gguf"}, arch="gemma4") != []

    for good in (0, 20480, "32768", "host", "auto"):
        assert fc.validate_value("kv-resident", good) is None
    for bad in (True, -1, 0.7, "banana", "", None):
        assert fc.validate_value("kv-resident", bad) is not None

    assert fc.validate_value("temperature", 0.7) is None
    assert fc.validate_value("temperature", True) is not None
    assert fc.validate_value("top-k", 5) is None and fc.validate_value("top-k", "5") is None
    assert fc.validate_value("top-k", 5.5) is not None and fc.validate_value("top-k", True) is not None
    assert fc.validate_value("min-p", 0.05) is None and fc.validate_value("min-p", 1.5) is not None
    assert fc.validate_value("reasoning-budget-tokens", 2048) is None
    assert fc.validate_value("reasoning-budget-tokens", "8k") is not None
    assert fc.validate_value("answer-room", "auto") is None and fc.validate_value("answer-room", 512) is None
    assert fc.get("log-colors").choices == ("auto", "on", "off")  # type: ignore[union-attr]


def test_adapter_spec_and_path_normalization(tmp_path: Path) -> None:
    assert validate_adapter_spec("lora.safetensors") is None
    assert validate_adapter_spec({"file": "v.gguf", "scale": 0.8, "layers": [3, 9], "mode": "project", "decode-only": True}) is None
    assert validate_adapter_spec([{"file": "a.gguf", "decode-only": True}, "b.gguf"]) is not None
    assert validate_adapter_spec([{"file": "a.gguf", "decode-only": True}, {"file": "b.gguf", "decode-only": True}]) is None

    assert validate_adapter_spec([]) is not None
    assert validate_adapter_spec({"file": "x.gguf", "scale": 0}) is not None
    assert validate_adapter_spec({"file": "x.gguf", "scale": True}) is not None
    assert validate_adapter_spec({"file": "x.gguf", "layers": [5, 2]}) is not None
    assert validate_adapter_spec({"file": "x.gguf", "layers": [0, 1.0]}) is not None
    assert validate_adapter_spec({"file": "x.gguf", "mode": "mul"}) is not None
    assert validate_adapter_spec({"file": "x.gguf", "extra": 1}) is not None
    assert validate_adapter_spec({"file": "x.gguf,scale=2"}) is not None
    assert validate_adapter_spec("") is not None

    norm = normalize_adapter_paths([{"file": "rel/a.gguf", "scale": 0.5}, "rel/b.gguf"], tmp_path)
    assert norm[0]["scale"] == 0.5 and Path(norm[0]["file"]).is_absolute()
    assert Path(norm[1]).is_absolute()


def test_model_recipe_serialization_and_build_config(tmp_path: Path) -> None:
    root = _make_basalt_fixture_root(tmp_path)
    base_model = root / "models" / "q4.basalt"
    normal = ModelRecipe(model=str(base_model), alias="q4", overrides={"kv": "int8"})
    assert "base" not in normal.to_dict() and "adapter" not in normal.to_dict()
    assert ModelRecipe.from_dict(normal.to_dict()) == normal

    ad = ModelRecipe(model="", base="q4", alias="q4-steered", adapter="vec.gguf", overrides={"temperature": 0.4})
    ad_clone = ModelRecipe.from_dict(ad.to_dict())
    assert ad_clone == ad and ad_clone.is_adapter
    lifted = ModelRecipe.from_dict({"overrides": {"base": "q4", "adapter": "vec.gguf"}})
    assert lifted.base == "q4" and lifted.adapter == "vec.gguf" and "base" not in lifted.overrides

    prof = EnvironmentProfile(
        id="p1",
        name="P1",
        basalt_root=str(root),
        port=18080,
        server={"host": "127.0.0.1", "terse": True},
        engine={"resident-experts": True, "adapter": "ignored-in-engine.gguf"},
        models=[
            ModelRecipe(model="models/q4.basalt", alias="q4", overrides={"kv": "int8"}),
            ModelRecipe(
                base="q4",
                alias="q4-lora",
                adapter=[{"file": "adapters/a.safetensors", "scale": 0.8}, "adapters/b.gguf"],
                overrides={"temperature": 0.5, "top-k": 20},
            ),
        ],
    )
    fc = FlagCatalog(root)
    errs = validate_profile(prof, fc)
    assert "engine: adapter: not allowed in engine section" in errs
    assert any("terse" in e and e.startswith("server:") for e in errs)

    # Emission safety net moves misplaced MODEL_OPTIONS out of server and drops adapter from engine.
    cfg_misplaced = build_config(prof, base_dir=root)
    assert cfg_misplaced["engine"]["terse"] is True and "terse" not in cfg_misplaced["server"]
    assert "adapter" not in cfg_misplaced["engine"]

    prof_clean = EnvironmentProfile.from_dict(prof.to_dict())
    prof_clean.server.pop("terse", None)
    prof_clean.engine.pop("adapter", None)
    prof_clean.engine["terse"] = True
    assert validate_profile(prof_clean, fc) == []

    cfg = build_config(prof_clean, base_dir=root)
    assert cfg["engine"]["terse"] is True and "adapter" not in cfg["engine"]
    assert cfg["engine"]["resident-experts"] is True
    assert "terse" not in cfg["server"]
    m0, m1 = cfg["models"]
    assert Path(m0["model"]).is_absolute() and m0["alias"] == "q4"
    assert "model" not in m1 and m1["base"] == "q4" and m1["alias"] == "q4-lora"
    assert m1["temperature"] == 0.5 and m1["top-k"] == 20
    assert Path(m1["adapter"][0]["file"]).is_absolute()
    assert Path(m1["adapter"][1]).is_absolute()
    assert not ({"kv", "gpu", "max-context"} & set(m1))


def test_profile_from_config_and_negative_validation(tmp_path: Path) -> None:
    root = _make_basalt_fixture_root(tmp_path)
    fc = FlagCatalog(root)
    cfg_dir = tmp_path / "cfgdir"
    cfg_dir.mkdir()
    cfg = {
        "version": 2,
        "server": {"host": "127.0.0.1", "port": 18081},
        "engine": {"kv": "int8"},
        "models": [
            {"model": "models/q4.basalt", "alias": "q4"},
            {
                "alias": "q4-steered",
                "base": "q4",
                "adapter": {"file": "vec.gguf", "mode": "project", "decode-only": True},
                "temperature": 0.6,
            },
            {
                "model": "models/muse.basalt",
                "alias": "muse",
                "adapter": "always-on.safetensors",
            },
        ],
    }
    cfg_file = cfg_dir / "basalt_config.json"
    cfg_file.write_bytes(json.dumps(cfg).encode("utf-8"))
    prof = ProfileStore(directory=tmp_path / "store").profile_from_config("P", cfg_file)
    assert prof.models[1].is_adapter and prof.models[1].base == "q4"
    assert str(prof.models[1].adapter["file"]).endswith("vec.gguf")
    assert str(prof.models[2].overrides["adapter"]).endswith("always-on.safetensors")
    out_cfg = build_config(prof, base_dir=prof.basalt_root)
    assert out_cfg["models"][1]["adapter"]["file"] == prof.models[1].adapter["file"]
    assert validate_profile(prof, fc) == []

    bad = EnvironmentProfile(
        id="bad",
        name="Bad",
        models=[
            ModelRecipe(model="a.basalt", alias="q4", arch="qwen4exp"),
            ModelRecipe(base="missing-base", alias="q4-lora", adapter="x.gguf"),
        ],
    )
    errs = validate_profile(bad, fc)
    assert any("base" in e and "alias" in e for e in errs)

    bad2 = EnvironmentProfile(
        id="bad2",
        name="Bad2",
        models=[
            ModelRecipe(model="a.basalt", alias="q4", arch="qwen4exp"),
            ModelRecipe(base="q4", alias="ad1", adapter="x.gguf", overrides={"kv": "int8", "terse": True}),
        ],
    )
    errs2 = validate_profile(bad2, fc)
    assert sum("not allowed on an adapter entry" in e for e in errs2) == 2

    mistral_host = EnvironmentProfile(
        id="m",
        name="M",
        engine={"max-running": 4},
        models=[ModelRecipe(model="m.basalt", alias="m", arch="mistral5", overrides={"kv-resident": "host"})],
    )
    assert validate_profile(mistral_host, fc) == []

    qwen_host = EnvironmentProfile(
        id="q",
        name="Q",
        models=[ModelRecipe(model="q.basalt", alias="q", arch="qwen4exp", overrides={"kv-resident": "host"})],
    )
    assert any("kv-resident='host'" in e for e in validate_profile(qwen_host, fc))


def test_process_normalizes_adapter_and_relative_paths(tmp_path: Path) -> None:
    cfg = {
        "version": 2,
        "server": {"image-dir": "rel-img"},
        "models": [
            {"model": "models/a.basalt", "alias": "a", "tokenizer": "tok/dir"},
            {"alias": "ad", "base": "a", "adapter": [{"file": "adapters/v.gguf", "scale": 0.5}]},
        ],
    }
    _normalize_model_paths(cfg, tmp_path)
    assert Path(cfg["models"][0]["model"]) == (tmp_path / "models" / "a.basalt").resolve()
    assert Path(cfg["models"][0]["tokenizer"]) == (tmp_path / "tok" / "dir").resolve()
    assert Path(cfg["server"]["image-dir"]) == (tmp_path / "rel-img").resolve()
    assert "model" not in cfg["models"][1]
    assert Path(cfg["models"][1]["adapter"][0]["file"]) == (tmp_path / "adapters" / "v.gguf").resolve()


def test_real_basalt_012_config_check_parity(basalt_root: Path, qwen_model_file: Path, tmp_path: Path) -> None:
    exe = paths.basalt_executable(basalt_root)
    if not exe.is_file() or not qwen_model_file.is_file():
        pytest.skip("Real Basalt binary and Qwen4 pack not available")
    vout = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=20).stdout
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", vout)
    if not m or tuple(int(x) for x in m.groups()) < (0, 12, 0):
        pytest.skip("Requires Basalt >= 0.12.0 for adapter config schema")

    fc = FlagCatalog(basalt_root)
    prof = EnvironmentProfile(
        id="live-check",
        name="Live Check",
        basalt_root=str(basalt_root),
        port=18080,
        server={"host": "127.0.0.1"},
        engine={"kv": "int8", "terse": True},
        models=[
            ModelRecipe(model=str(qwen_model_file), alias="q4", overrides={"kv": "int8", "mmap-experts": True}),
            ModelRecipe(
                base="q4",
                alias="q4-plain-adapter",
                adapter={"file": str(tmp_path / "nonexistent-cvec.gguf"), "mode": "add", "decode-only": True},
                overrides={"temperature": 0.5, "top-k": 20},
            ),
        ],
    )
    assert validate_profile(prof, fc) == []
    cfg_path = tmp_path / "ok_config.json"
    cfg_path.write_bytes(json.dumps(build_config(prof, base_dir=basalt_root), indent=2).encode("utf-8"))
    r = subprocess.run([str(exe), "config", "check", str(cfg_path), "--json"], capture_output=True, text=True, encoding="utf-8", timeout=60)
    payload = json.loads(r.stdout)
    assert r.returncode == 0 and payload.get("ok") is True, payload

    bad_cfg = build_config(prof, base_dir=basalt_root)
    bad_cfg["models"][1]["kv"] = "int8"
    bad_path = tmp_path / "bad_config.json"
    bad_path.write_bytes(json.dumps(bad_cfg, indent=2).encode("utf-8"))
    r2 = subprocess.run([str(exe), "config", "check", str(bad_path), "--json"], capture_output=True, text=True, encoding="utf-8", timeout=60)
    p2 = json.loads(r2.stdout)
    assert r2.returncode == 1 and p2.get("ok") is False
    assert any(e.get("path") == "models[1].kv" for e in p2.get("errors", []))


def _models_ui_setup(tmp_path: Path) -> tuple[FakeAppContext, Path, Path]:
    root = _make_basalt_fixture_root(tmp_path)
    q1 = root / "models" / "q4.basalt"
    q1.write_bytes(b"dummy-pack")
    cfg_path = tmp_path / "basalt_config.json"
    cfg = {
        "version": 2,
        "server": {"host": "127.0.0.1", "port": 18080},
        "models": [
            {"model": str(q1), "alias": "qwen-alpha", "kv": "int8"},
            {
                "alias": "qwen-steered",
                "base": "qwen-alpha",
                "adapter": {"file": "vec.gguf", "mode": "project", "scale": 0.8},
            },
        ],
    }
    cfg_path.write_bytes(json.dumps(cfg, indent=2).encode("utf-8"))

    ctx = FakeAppContext(root=root)
    inst = ctx.supervisor.get_instance()
    inst.info.config_path = str(cfg_path)
    inst.info.root = str(root)
    inst.info.status = "running"
    inst.snapshot_obj.config_path = str(cfg_path)
    inst.snapshot_obj.mode = "runtime"
    inst.snapshot_obj.phase = "running"
    ctx._flags[str(root)] = FlagCatalog(root)
    ctx.current_client().models_data = [
        {"id": "qwen-alpha", "object": "model", "status": {"value": "loaded"}, "asleep": False, "kv": {"default": "int8"}},
        {"id": "qwen-steered", "object": "model", "parent": "qwen-alpha", "status": {"value": "loaded"}, "asleep": False},
    ]
    return ctx, root, cfg_path


def test_models_view_adapter_entries_crud_and_guards(tmp_path: Path) -> None:
    ctx, _root, cfg_path = _models_ui_setup(tmp_path)
    orig_bytes = cfg_path.read_bytes()

    async def run() -> None:
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(140, 38)) as pilot:
            assert await settle(pilot, lambda: len(view._items) >= 2 and not view._in_flight)
            base_item = next(x for x in view._items if x["alias"] == "qwen-alpha")
            ad_item = next((x for x in view._items if x.get("is_adapter")), None)
            assert ad_item is not None
            assert ad_item["key"] != base_item["key"] and ad_item["key"] == "adapter:qwen-steered"
            assert ad_item["base_alias"] == "qwen-alpha" and ad_item["state"] == "loaded"
            assert view._engine_target_alias(ad_item) == "qwen-alpha"
            assert sum(1 for x in view._items if x["alias"] == "qwen-alpha") == 1
            tree = view.query_one("#models-tree")

            def _all_nodes(node: Any) -> list[Any]:
                out = [node]
                for ch in list(node.children):
                    out.extend(_all_nodes(ch))
                return out

            node_labels = [str(getattr(n.label, "plain", n.label)) for n in _all_nodes(tree.root)]
            # adapter label is plain text, never swallowed as Rich markup
            assert "qwen-steered (adapter)" in node_labels, node_labels

            assert view.select_model("qwen-steered")
            await pilot.pause(0.1)
            overview = _plain(pilot.app.query_one("#model-overview", Static))
            assert "Adapter entry" in overview and "qwen-alpha" in overview

            # Removing base model while adapter depends on it is blocked.
            view.select_model("qwen-alpha")
            view.open_remove()
            await pilot.pause(0.1)
            assert not isinstance(pilot.app.screen, ConfirmModal)
            assert cfg_path.read_bytes() == orig_bytes

            # Remove adapter via ConfirmModal works and keeps backup.
            view.select_model("qwen-steered")
            view.open_remove()
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            pilot.app.screen.query_one("#confirm", Button).press()
            assert await settle(pilot, lambda: all(x["alias"] != "qwen-steered" for x in load_jsonc(cfg_path).get("models", [])))
            after_rm = load_jsonc(cfg_path)["models"]
            assert len(after_rm) == 1 and after_rm[0]["alias"] == "qwen-alpha"

            # Restore fixture and add an adapter through FormModal + ConfirmModal.
            cfg_path.write_bytes(orig_bytes)
            view.refresh_data(force=True)
            assert await settle(pilot, lambda: len(view._items) >= 2 and not view._in_flight)
            modal = view.open_add_adapter()
            assert modal is not None
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, FormModal))
            screen = pilot.app.screen
            screen.query_one("#field-alias", Input).value = "qwen-lora"
            screen.query_one("#field-adapter", Input).value = '{"file": "lora.safetensors", "scale": 0.5}'
            screen.query_one("#submit", Button).press()
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            pilot.app.screen.query_one("#confirm", Button).press()
            assert await settle(
                pilot,
                lambda: any(e.get("alias") == "qwen-lora" for e in load_jsonc(cfg_path).get("models", [])),
            )
            saved = [e for e in load_jsonc(cfg_path)["models"] if e.get("alias") == "qwen-lora"][0]
            assert saved == {
                "alias": "qwen-lora",
                "base": "qwen-alpha",
                "adapter": {"file": "lora.safetensors", "scale": 0.5},
            }
            assert await settle(pilot, lambda: any(x.get("is_adapter") and x["alias"] == "qwen-lora" for x in view._items))

            # Shortcut n opens the adapter form; invalid values are rejected inline.
            view._selected_key = None
            assert view.handle_shortcut("n")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, FormModal))
            s2 = pilot.app.screen
            assert isinstance(s2, FormModal)
            s2.query_one("#field-alias", Input).value = "qwen-alpha"
            s2.query_one("#field-adapter", Input).value = '{"file": "a.gguf", "scale": 0}'
            before_bad = cfg_path.read_bytes()
            s2.query_one("#submit", Button).press()
            await pilot.pause(0.1)
            assert isinstance(pilot.app.screen, FormModal)
            assert _plain(s2.query_one("#form-error", Static)) != ""
            assert cfg_path.read_bytes() == before_bad
            s2.dismiss(None)
            await pilot.pause(0.05)


def test_dashboard_and_launch_adapter_rows(tmp_path: Path) -> None:
    ctx, root, _cfg_path = _models_ui_setup(tmp_path)

    dv = DashboardView()
    dv._engine_cfg = {"kv": "int8"}
    dv._cfg_models = [
        {"model": "models/q4.basalt", "alias": "qwen-alpha", "kv": "int8"},
        {"alias": "qwen-steered", "base": "qwen-alpha"},
    ]
    snap = RuntimeSnapshot(mode="runtime", status="Running")
    snap.models = [
        {"id": "qwen-alpha", "status": {"value": "loaded"}, "context_length": 262144},
        {"id": "qwen-steered", "parent": "qwen-alpha", "status": {"value": "loaded"}, "context_length": 262144},
    ]
    rows = dv._merged_model_rows(snap, running=True)
    labels = [r[0] for r in rows]
    assert labels.count("qwen-alpha") == 1 and labels.count("qwen-steered") == 1
    ad_row = next(r for r in rows if r[0] == "qwen-steered")
    assert ad_row[1] == "loaded" and ad_row[4] == "int8"

    async def run() -> None:
        view = LaunchView()
        app = HostApp(view, context=ctx)
        async with app.run_test(size=(140, 38)) as pilot:
            await pilot.pause(0.2)
            prof = EnvironmentProfile(
                id="lp",
                name="LP",
                basalt_root=str(root),
                engine={"temperature": 0.7},
                models=[
                    ModelRecipe(model=str(root / "models" / "q4.basalt"), alias="qwen-alpha", arch="qwen4exp"),
                    ModelRecipe(base="qwen-alpha", alias="qwen-lora", adapter="a.gguf", overrides={"temperature": 0.4}),
                ],
            )
            view._working_profile = prof
            view._recipe_index = 1
            view._rebuild_recipe_table()
            row_keys = set(view._recipe_row_keys)
            assert {"base", "adapter", "temperature", "top-k"} <= row_keys
            assert "kv" not in row_keys and "gpu" not in row_keys

            assert view._apply_recipe_result("adapter", '{"file": "b.gguf", "scale": 0.7}') is True
            assert prof.models[1].adapter == {"file": "b.gguf", "scale": 0.7}
            assert view._apply_recipe_result("adapter", '{"file": "b.gguf", "scale": 0}') is False
            assert view._apply_recipe_result("kv", "int8") is False
            assert view._apply_recipe_result("top-k", 15) is True

            view._recipe_index = 0
            assert view._apply_recipe_result("adapter", "model-wide.gguf") is True
            assert prof.models[0].overrides["adapter"] == "model-wide.gguf"

            view._recipe_index = 0
            view._on_remove_recipe_pressed()
            await pilot.pause(0.05)
            assert len(prof.models) == 2
