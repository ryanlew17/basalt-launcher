from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

from textual.widgets import Input, Markdown, Select, Static, Tree

import basalt_launcher.screens.models as models_mod
from basalt_launcher.flags_catalog import FlagCatalog
from basalt_launcher.modals import ConfirmModal, FormModal
from basalt_launcher.screens.models import GpuPlanModal, ModelsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ApiError, FamilyInfo, GpuPlanResult, ModelMeta

REAL_BASALT_ROOT = Path("E:/Text_Generation/basalt-v0.11.0-windows-x64")
REAL_BASALT_CONFIG = REAL_BASALT_ROOT / "basalt_config.json"


async def settle(pilot: Any, pred: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        try:
            if pred():
                return True
        except Exception:
            pass
    return bool(pred())


def _np(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _iter_nodes(node: Any) -> list[Any]:
    out = [node]
    for child in list(node.children):
        out.extend(_iter_nodes(child))
    return out


def _all_labels(tree: Tree) -> list[str]:
    return [getattr(n.label, "plain", str(n.label)) for n in _iter_nodes(tree.root)]


def _leaf_nodes(tree: Tree) -> list[Any]:
    return [
        n for n in _iter_nodes(tree.root)
        if isinstance(n.data, tuple) and len(n.data) == 2 and n.data[0] == "model"
    ]


def _leaf_labels(tree: Tree) -> list[str]:
    return [getattr(n.label, "plain", str(n.label)) for n in _leaf_nodes(tree)]


class _StubCatalog:
    def __init__(self, metas: list[ModelMeta], guide_map: dict[str, Path | None]) -> None:
        self._metas = { _np(m.path): m for m in metas }
        self._guide_map = guide_map
        self.scan_calls: list[list[str]] = []
        self._fams = [
            FamilyInfo(
                id="Qwen4-35B-A3B",
                name="Qwen4 35B A3B",
                category="moe",
                arch="qwen4exp",
                max_context=262144,
                inputs=("text", "image", "video"),
                guide="qwen4.md",
                recommend_kv=("int8", "nvfp4"),
                recommend_context=262144,
            ),
            FamilyInfo(
                id="Muse-Glimmer-1.5-30B",
                name="Muse Glimmer 1.5",
                category="dense",
                arch="museglimmer",
                max_context=262144,
                inputs=("text", "image"),
                guide="",
                recommend_kv=("int8", "fp8"),
                recommend_context=131072,
            ),
        ]

    def families(self) -> list[FamilyInfo]:
        return list(self._fams)

    def get_family(self, family_id: str) -> FamilyInfo | None:
        return next((f for f in self._fams if f.id == family_id), None)

    def families_by_category(self) -> dict[str, list[FamilyInfo]]:
        return {
            "moe": [f for f in self._fams if f.category == "moe"],
            "dense": [f for f in self._fams if f.category == "dense"],
        }

    def guide_path(self, family_id: str) -> Path | None:
        return self._guide_map.get(family_id)

    def inspect_model(self, path: Path | str) -> ModelMeta:
        m = self._metas.get(_np(path))
        if m is not None:
            return m
        return ModelMeta(path=str(path), exists=False)

    def default_recipe_overrides(self, family_id: str, arch: str = "") -> dict[str, Any]:
        if family_id == "Muse-Glimmer-1.5-30B":
            return {"kv": "int8", "max-context": 131072}
        return {"kv": "int8", "max-context": 262144}

    def scan_model_files(self, directories: Any, max_depth: int = 3, max_files: int = 500) -> list[ModelMeta]:
        self.scan_calls.append([str(d) for d in directories])
        return list(self._metas.values())[:max_files]


def _setup_env(tmp_path: Path) -> tuple[FakeAppContext, _StubCatalog, Path, dict[str, Path]]:
    tmp_root = tmp_path / "basalt_root"
    (tmp_root / "models").mkdir(parents=True, exist_ok=True)
    guide = tmp_root / "qwen4-guide.md"
    guide.write_text("# Qwen4 Official Guide\n\nRecommended KV: int8, context 262144.\n", encoding="ascii")

    qwen1 = tmp_root / "models" / "Qwen4-35B-A3B-main.basalt"
    qwen2 = tmp_root / "models" / "Qwen4-35B-A3B-abliterated.basalt"
    muse = tmp_root / "models" / "Muse-Glimmer-1.5-30B-pack.basalt"
    cfg_path = tmp_path / "config.json"
    cfg_data = {
        "version": 2,
        "server": {"host": "127.0.0.1", "port": 18080},
        "engine": {"resident-experts": True},
        "models": [
            {
                "model": str(qwen1),
                "alias": "qwen-alpha",
                "kv": "int8",
                "max-context": 262144,
                "gpu": "0",
            },
            {
                "model": str(qwen2),
                "alias": "qwen-beta",
                "kv": "fp16",
                "max-context": 131072,
                "gpu": "1",
            },
        ],
    }
    cfg_path.write_text(json.dumps(cfg_data, indent=2), encoding="ascii")

    metas = [
        ModelMeta(
            path=str(qwen1),
            exists=False,
            size_bytes=20 * 1024 ** 3,
            arch="qwen4exp",
            layers=40,
            experts=256,
            context_length=262144,
            meta_name="Qwen4-35B-A3B",
            family_id="Qwen4-35B-A3B",
        ),
        ModelMeta(
            path=str(qwen2),
            exists=False,
            size_bytes=19 * 1024 ** 3,
            arch="qwen4exp",
            layers=40,
            experts=256,
            context_length=262144,
            meta_name="Qwen4-35B-A3B-abl",
            family_id="Qwen4-35B-A3B",
        ),
        ModelMeta(
            path=str(muse),
            exists=False,
            size_bytes=16 * 1024 ** 3,
            arch="museglimmer",
            layers=32,
            context_length=131072,
            meta_name="Muse Glimmer 1.5",
            family_id="Muse-Glimmer-1.5-30B",
        ),
    ]
    stub = _StubCatalog(metas, {"Qwen4-35B-A3B": guide, "Muse-Glimmer-1.5-30B": None})

    ctx = FakeAppContext(root=tmp_root)
    inst = ctx.supervisor.get_instance()
    inst.info.config_path = str(cfg_path)
    inst.info.root = str(tmp_root)
    inst.info.status = "running"
    inst.snapshot_obj.config_path = str(cfg_path)
    inst.snapshot_obj.mode = "runtime"
    inst.snapshot_obj.phase = "running"
    ctx._families[str(tmp_root)] = stub
    if REAL_BASALT_ROOT.is_dir():
        ctx._flags[str(tmp_root)] = FlagCatalog(REAL_BASALT_ROOT)

    ctx.current_client().models_data = [
        {
            "id": "qwen-alpha",
            "object": "model",
            "status": {"value": "loaded"},
            "asleep": False,
            "context_length": 262144,
            "kv": {"supported": ["fp16", "int8", "nvfp4"], "default": "int8"},
            "reasoning": {"supported_efforts": ["low", "high", "xhigh"], "default_effort": "high"},
            "architecture": {"input_modalities": ["text", "image"]},
            "basalt": {"gpu": "0"},
            "running": 1,
            "queued": 2,
        },
        {
            "id": "qwen-beta",
            "object": "model",
            "status": {"value": "unloaded"},
            "asleep": False,
            "context_length": 131072,
            "kv": {"supported": ["fp16", "int8"], "default": "int8"},
            "reasoning": {"supported_efforts": ["none", "high"], "default_effort": "none"},
            "architecture": {"input_modalities": ["text"]},
            "basalt": {"gpu": "1"},
            "running": 0,
            "queued": 0,
        },
    ]
    paths = {"root": tmp_root, "qwen1": qwen1, "qwen2": qwen2, "muse": muse, "guide": guide}
    return ctx, stub, cfg_path, paths


def test_family_grouping_and_group_modes(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            tree = pilot.app.query_one("#models-tree", Tree)
            assert await settle(pilot, lambda: len(view._items) == 2)
            await pilot.click("#btn-scan")
            assert await settle(pilot, lambda: any(it["family_id"] == "Muse-Glimmer-1.5-30B" for it in view._items))
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 3)

            labels = _all_labels(tree)
            assert "MoE families" in labels
            assert "Dense families" in labels
            assert "Qwen4-35B-A3B" in labels
            assert "Muse-Glimmer-1.5-30B" in labels
            leaves = _leaf_labels(tree)
            assert any("qwen-alpha" in lbl for lbl in leaves)
            assert any("qwen-beta" in lbl for lbl in leaves)
            assert any("Muse-Glimmer" in lbl for lbl in leaves)
            for node in _leaf_nodes(tree):
                assert isinstance(node.data, tuple) and node.data[0] == "model"

            sel = pilot.app.query_one("#group-mode", Select)
            sel.value = "gpu"
            assert await settle(pilot, lambda: str(tree.root.label) == "Models by GPU")
            assert await settle(pilot, lambda: "0" in _all_labels(tree) and "1" in _all_labels(tree))

            pilot.app.query_one("#model-filter", Input).value = "muse"
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 1)
            assert "muse" in _leaf_labels(tree)[0].lower()

            sel.value = "state"
            assert await settle(pilot, lambda: str(tree.root.label) == "Models by State")
            assert await settle(pilot, lambda: "not configured" in _all_labels(tree))
            assert all(isinstance(n.data, tuple) for n in _leaf_nodes(tree))

    asyncio.run(run())


def test_filter_input_typing_narrows_leaves(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            tree = pilot.app.query_one("#models-tree", Tree)
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 2)
            inp = pilot.app.query_one("#model-filter", Input)
            await pilot.click("#model-filter")
            await pilot.press("q", "w", "e", "n", "-", "b", "e", "t", "a")
            assert inp.value == "qwen-beta"
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 1)
            assert any("qwen-beta" in lbl for lbl in _leaf_labels(tree))
            assert not any("qwen-alpha" in lbl for lbl in _leaf_labels(tree))

            inp.value = "alpha"
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 1 and "qwen-alpha" in _leaf_labels(tree)[0])
            inp.value = "zzz-no-such-model"
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 0)
            inp.value = ""
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 2)

    asyncio.run(run())


def test_details_overview_overrides_and_family_guide(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            tree = pilot.app.query_one("#models-tree", Tree)
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 2)
            assert view.select_model("qwen-alpha")
            overview = pilot.app.query_one("#model-overview", Static)
            assert await settle(pilot, lambda: str(paths["qwen1"]) in str(overview.content))
            ov_text = str(overview.content)
            assert "Qwen4-35B-A3B" in ov_text
            assert "qwen4exp" in ov_text
            assert "40 x 256" in ov_text
            assert "262144" in ov_text
            assert "low, high, xhigh" in ov_text
            assert "1" in ov_text and "2" in ov_text

            overrides = pilot.app.query_one("#model-overrides", Static)
            ov_override_text = str(overrides.content)
            assert '"kv": "int8"' in ov_override_text
            assert '"max-context": 262144' in ov_override_text
            assert '"gpu": "0"' in ov_override_text

            md = pilot.app.query_one("#model-guide", Markdown)
            assert await settle(pilot, lambda: "# Qwen4 Official Guide" in md.source)
            assert "262144" in md.source

            assert view.select_model("qwen-beta")
            assert await settle(pilot, lambda: str(paths["qwen2"]) in str(overview.content))
            assert await settle(pilot, lambda: '"kv": "fp16"' in str(overrides.content))

            view._discovered = [ModelMeta(
                path=str(paths["muse"]), exists=False, arch="museglimmer",
                family_id="Muse-Glimmer-1.5-30B", context_length=131072,
            )]
            view.refresh_data(force=True)
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 3)
            assert view.select_model(str(paths["muse"]))
            assert await settle(pilot, lambda: "Not in config file" in str(overrides.content))
            assert await settle(
                pilot,
                lambda: "No official guide found for family Muse-Glimmer-1.5-30B" in md.source,
            )

    asyncio.run(run())


def test_load_unload_and_unconfigured_guard(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, paths = _setup_env(tmp_path)
        view = ModelsView()
        client = ctx.current_client()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            tree = pilot.app.query_one("#models-tree", Tree)
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 2)
            view.select_model("qwen-alpha")
            await pilot.click("#btn-load")
            assert await settle(pilot, lambda: len(client.called("load_model")) >= 1)
            assert client.called("load_model")[0][0][0] == "qwen-alpha"

            await pilot.click("#btn-unload")
            assert await settle(pilot, lambda: len(client.called("unload_model")) >= 1)
            assert client.called("unload_model")[0][0][0] == "qwen-alpha"

            await pilot.click("#btn-sleep")
            assert await settle(pilot, lambda: any("Sleep not supported here" in n for n in ctx.notifications))

            view._discovered = [ModelMeta(
                path=str(paths["muse"]), exists=False, arch="museglimmer",
                family_id="Muse-Glimmer-1.5-30B", context_length=131072,
            )]
            view.refresh_data(force=True)
            assert await settle(pilot, lambda: len(view._items) == 3)
            assert view.select_model(str(paths["muse"]))
            sel = view._selected_item()
            assert sel is not None and sel["in_config"] is False
            before_load = len(client.called("load_model"))
            await pilot.click("#btn-load")
            assert await settle(
                pilot,
                lambda: any("Add model to configuration first before loading" in n for n in ctx.notifications),
            )
            assert len(client.called("load_model")) == before_load

    asyncio.run(run())


def test_add_model_wizard_writes_tmp_config_and_backup(tmp_path: Path) -> None:
    async def run() -> None:
        real_before = REAL_BASALT_CONFIG.read_bytes() if REAL_BASALT_CONFIG.is_file() else None
        ctx, stub, cfg_path, paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            tree = pilot.app.query_one("#models-tree", Tree)
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 2)
            await pilot.click("#btn-scan")
            assert await settle(
                pilot,
                lambda: any(it["family_id"] == "Muse-Glimmer-1.5-30B" for it in view._items),
            )
            assert stub.scan_calls
            assert await settle(pilot, lambda: len(view._items) == 3)
            assert view.select_model(str(paths["muse"]))
            await pilot.click("#btn-edit-entry")

            assert await settle(pilot, lambda: isinstance(pilot.app.screen, FormModal))
            assert isinstance(pilot.app.screen, FormModal)
            modal = pilot.app.screen
            await pilot.pause(0.05)
            assert str(modal.query_one("#field-kv", Select).value) == "int8"
            assert str(modal.query_one("#field-max-context", Input).value) == "131072"
            modal.query_one("#field-alias", Input).value = "muse-added"
            await pilot.click("#submit")

            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.click("#confirm")

            backup = cfg_path.with_name("config.prev.json")

            def _disk_has_new() -> bool:
                if not cfg_path.is_file() or not backup.is_file():
                    return False
                data = json.loads(cfg_path.read_text(encoding="ascii"))
                entries = data.get("models") or []
                return len(entries) == 3 and any(e.get("alias") == "muse-added" for e in entries)

            assert await settle(pilot, _disk_has_new)
            data = json.loads(cfg_path.read_text(encoding="ascii"))
            added = next(e for e in data["models"] if e.get("alias") == "muse-added")
            assert added["kv"] == "int8"
            assert added["max-context"] == 131072
            assert added["gpu"] == "0"
            assert added["max-running"] == 1
            assert Path(added["model"]).is_absolute()
            assert backup.is_file()

        real_after = REAL_BASALT_CONFIG.read_bytes() if REAL_BASALT_CONFIG.is_file() else None
        assert real_after == real_before

    asyncio.run(run())


def _fake_plan_result() -> GpuPlanResult:
    return GpuPlanResult(
        ok=True,
        verdict="ram",
        why="KV takes room",
        memory={
            "verdict": "ram",
            "cards": [{"device": 0, "used": 15 * 1024 ** 3, "total": 32 * 1024 ** 3}],
            "host": {"expert_bytes": 4 * 1024 ** 3, "total": 64 * 1024 ** 3},
            "largest_context": {
                "int8": {"starts": 400000, "fits": 262144},
                "nvfp4": {"starts": 700000, "fits": 524288},
            },
        },
        largest_context={
            "int8": {"starts": 400000, "fits": 262144},
            "nvfp4": {"starts": 700000, "fits": 524288},
        },
        kv="int8",
        context=262144,
    )


def test_gpu_plan_modal_run_and_suggested_values(tmp_path: Path, monkeypatch: Any) -> None:
    calls: list[dict[str, Any]] = []

    def fake_plan(model_path: Any, root: Any, **kwargs: Any) -> GpuPlanResult:
        calls.append({"model": str(model_path), "root": str(root), **kwargs})
        return _fake_plan_result()

    monkeypatch.setattr(models_mod, "run_gpu_plan", fake_plan)

    async def run() -> None:
        ctx, _stub, cfg_path, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-alpha")
            await pilot.click("#btn-gpu-plan")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, GpuPlanModal))
            modal = pilot.app.screen
            assert isinstance(modal, GpuPlanModal)
            await pilot.click("#btn-plan-run")
            result_static = modal.query_one("#gpu-plan-result", Static)

            def _has_plan_text() -> bool:
                txt = str(result_static.content)
                return ("ram" in txt or "RAM" in txt) and "262144" in txt and "VERDICT" in txt

            assert await settle(pilot, _has_plan_text)
            txt = str(result_static.content)
            assert "VERDICT: SPILLS EXPERTS TO RAM" in txt
            assert "400000" in txt and "524288" in txt
            assert calls and calls[-1]["kv"] == "int8"

            await pilot.click("#btn-plan-use")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.click("#confirm")
            assert await settle(
                pilot,
                lambda: '"max-context": 262144' in cfg_path.read_text(encoding="ascii"),
            )

            await pilot.pause(0.1)
            captured: list[Any] = []
            modal2 = GpuPlanModal(str(_paths["muse"]), _paths["root"], default_kv="int8", default_context=131072)
            pilot.app.push_screen(modal2, captured.append)
            assert await settle(pilot, lambda: pilot.app.screen is modal2)
            await pilot.pause(0.05)
            await pilot.click("#btn-plan-run")
            assert await settle(pilot, lambda: "262144" in str(modal2.query_one("#gpu-plan-result", Static).content))
            await pilot.click("#btn-plan-use")
            assert await settle(pilot, lambda: len(captured) == 1)
            assert captured[0] == {"kv": "int8", "max-context": 262144}

    asyncio.run(run())


def test_live_load_api_error_shows_notification(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        view = ModelsView()
        client = ctx.current_client()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-alpha")
            client.fail_with = ApiError("busy", status=409)
            before = len(client.called("load_model"))
            await pilot.click("#btn-load")
            assert await settle(pilot, lambda: len(client.called("load_model")) > before)
            assert await settle(pilot, lambda: any("busy" in n for n in ctx.notifications))
            client.fail_with = None
            assert pilot.app.query_one("#models-tree", Tree).is_mounted

    asyncio.run(run())


def test_edit_entry_overrides_saves_with_validation(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, cfg_path, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-beta")
            await pilot.click("#btn-edit-entry")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, FormModal))
            modal = pilot.app.screen
            assert isinstance(modal, FormModal)
            await pilot.pause(0.05)

            modal.query_one("#field-kv", Select).value = ""
            modal.query_one("#field-max-context", Input).value = "262144"
            modal.query_one("#field-reasoning-effort", Input).value = "bogus-effort"
            await pilot.click("#submit")
            assert await settle(pilot, lambda: "reasoning-effort" in str(modal.query_one("#form-error", Static).content))
            assert pilot.app.screen is modal

            modal.query_one("#field-reasoning-effort", Input).value = "low"
            await pilot.pause(0.3)
            await pilot.click("#submit")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.click("#confirm")

            def _saved() -> bool:
                data = json.loads(cfg_path.read_text(encoding="ascii"))
                beta = next(e for e in data["models"] if e.get("alias") == "qwen-beta")
                return beta.get("max-context") == 262144 and beta.get("reasoning-effort") == "low" and "kv" not in beta

            assert await settle(pilot, _saved)
            assert cfg_path.with_name("config.prev.json").is_file()

    asyncio.run(run())


def test_remove_from_config_and_last_model_guard(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, cfg_path, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-beta")
            await pilot.click("#btn-remove")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.click("#confirm")
            assert await settle(pilot, lambda: len(json.loads(cfg_path.read_text(encoding="ascii"))["models"]) == 1)
            assert await settle(pilot, lambda: len(view._items) == 1 and view._items[0]["alias"] == "qwen-alpha")

            view.select_model("qwen-alpha")
            await pilot.click("#btn-remove")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.click("#confirm")
            assert await settle(
                pilot,
                lambda: any("at least one model" in n for n in ctx.notifications),
            )
            data = json.loads(cfg_path.read_text(encoding="ascii"))
            assert len(data["models"]) == 1

    asyncio.run(run())
