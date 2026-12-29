from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Button, Input

from basalt_launcher import profiles as prof_mod
from basalt_launcher.flags_catalog import FlagCatalog
from basalt_launcher.modals import ConfirmModal, FormModal
from basalt_launcher.planner import build_gpu_plan_command
from basalt_launcher.process import _normalize_config_paths
from basalt_launcher.profiles import ProfileStore, build_config, validate_profile
from basalt_launcher.screens.models import GpuPlanModal, ModelsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import EnvironmentProfile, ModelRecipe

FORBIDDEN_DEFAULT_KEYS = {"gpu", "kv", "spec", "mtp-window", "mtp-max-t", "resident-experts", "max-context"}


def _fixture_root(tmp_path: Path) -> tuple[Path, FlagCatalog]:
    import test_basalt_012 as t012

    root = t012._make_basalt_fixture_root(tmp_path)
    return root, FlagCatalog(root)


def test_minimal_config_never_gains_hardcoded_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, fc = _fixture_root(tmp_path)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    raw = {
        "version": 2,
        "server": {"host": "127.0.0.1", "port": 8080},
        "models": [
            {"model": "models/qwen4.basalt", "alias": "claude-haiku-5.5"},
            {"model": "models/qwen4-abl.basalt", "alias": "claude-haiku-5.5-abliterated"},
            {"model": "models/muse-stq.basalt", "alias": "claude-sonnet-5.5"},
        ],
    }
    p = cfg_dir / "basalt_config.json"
    p.write_bytes(json.dumps(raw, indent=2).encode("ascii"))
    prof = ProfileStore(directory=tmp_path / "profiles").profile_from_config("Imported", p)
    prof.basalt_root = str(root)
    assert prof.engine == {} and prof.server == {"host": "127.0.0.1"}
    assert all(m.overrides == {} for m in prof.models)
    assert validate_profile(prof, fc) == []

    built = build_config(prof, base_dir=root)
    _normalize_config_paths(built, root)
    assert built["engine"] == {}
    for m in built["models"]:
        assert FORBIDDEN_DEFAULT_KEYS.isdisjoint(m), m

    # Seed builtins on an empty directory mirrors current minimal config verbatim (no invented variants).
    store = ProfileStore(directory=tmp_path / "seeded")
    monkeypatch.setattr(prof_mod.paths, "resolve_basalt_root", lambda *a, **kw: root)
    (root / "basalt_config.json").write_bytes(p.read_bytes())
    seeded = store.list(seed=True)
    assert [x.id for x in seeded] == ["imported-current-config"]
    assert seeded[0].engine == {}
    assert all(m.overrides == {} for m in seeded[0].models)


def test_gpu_mode_and_validate_do_not_assume_gpu_zero(tmp_path: Path) -> None:
    root, fc = _fixture_root(tmp_path)
    # gpu unset: Basalt resolves its own gpu default, launcher must not fail 'gpu-mode on gpu 0' checks.
    prof = EnvironmentProfile(
        id="gpu-unset",
        name="GPU Unset",
        engine={"gpu-mode": "peer"},
        models=[
            ModelRecipe(model="models/a.basalt", alias="a", arch="qwen4exp"),
            ModelRecipe(model="models/b.basalt", alias="b", arch="qwen4exp"),
        ],
    )
    errs = validate_profile(prof, fc)
    assert not any("two or more cards" in e for e in errs), errs

    # Explicit gpu="0" with gpu-mode still triggers mismatch error (existing rule kept).
    prof.models[0].overrides["gpu"] = "0"
    errs2 = validate_profile(prof, fc)
    assert any("two or more cards" in e for e in errs2)


def test_planner_command_omits_gpu_when_unset(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    m = tmp_path / "m.basalt"
    m.write_bytes(b"x")
    cmd = build_gpu_plan_command(m, root, gpu=None)
    assert "--gpu" not in cmd and "--kv" not in cmd and "--max-context" not in cmd
    cmd2 = build_gpu_plan_command(m, root, gpu="", kv=None, max_context=None)
    assert "--gpu" not in cmd2
    modal = GpuPlanModal(model_path=str(m), root=str(root))
    assert modal.default_kv == "" and modal.default_context is None and modal.gpu_default == ""
    assert "" not in modal.kv_choices


async def _settle(pilot: Any, pred: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        if pred():
            return True
    return bool(pred())


def test_edit_entry_preserves_unset_gpu_and_kv(tmp_path: Path) -> None:
    root, _fc = _fixture_root(tmp_path)
    q1 = root / "models" / "muse-stq.basalt"
    q1.write_bytes(b"dummy")
    cfg_path = tmp_path / "basalt_config.json"
    cfg_path.write_bytes(
        json.dumps(
            {
                "version": 2,
                "server": {"port": 8080},
                "models": [{"model": str(q1), "alias": "claude-sonnet-5.5"}],
            },
            indent=2,
        ).encode("ascii")
    )
    ctx = FakeAppContext(root=root)
    inst = ctx.supervisor.get_instance()
    inst.info.config_path = str(cfg_path)
    inst.info.root = str(root)
    inst.info.status = "stopped"
    ctx._flags[str(root)] = _fixture_root(tmp_path / "root2")[1]
    ctx.current_client().models_data = []

    async def run() -> None:
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(140, 38)) as pilot:
            assert await _settle(pilot, lambda: len(view._items) == 1 and not view._in_flight)
            assert view.select_model("claude-sonnet-5.5")
            view.open_edit_entry()
            assert await _settle(pilot, lambda: isinstance(pilot.app.screen, FormModal))
            modal = pilot.app.screen
            assert isinstance(modal, FormModal)
            gpu_inp = modal.query_one("#field-gpu", Input)
            assert gpu_inp.value == ""
            # Save untouched -> no gpu/kv injected into config entry.
            modal.query_one("#submit", Button).press()
            assert await _settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            pilot.app.screen.query_one("#confirm", Button).press()
            assert await _settle(
                pilot,
                lambda: load_entry(cfg_path).get("alias") == "claude-sonnet-5.5"
                and "gpu" not in load_entry(cfg_path),
            )
            saved = load_entry(cfg_path)
            assert FORBIDDEN_DEFAULT_KEYS.isdisjoint(saved), saved


def load_entry(cfg_path: Path) -> dict[str, Any]:
    data = json.loads(cfg_path.read_text(encoding="ascii"))
    return data["models"][0]
