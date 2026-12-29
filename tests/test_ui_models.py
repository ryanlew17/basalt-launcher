from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Button, Input, Markdown, Select, Static, Tree

import basalt_launcher.screens.models as models_mod
from basalt_launcher.flags_catalog import FlagCatalog
from basalt_launcher.modals import ConfirmModal, FormModal, TextPromptModal
from basalt_launcher.screens.models import AddModelModal, GpuPlanModal, ModelsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ApiError, FamilyInfo, GpuPlanResult, ModelMeta
from basalt_launcher.widgets import fmt_bytes

def _require_real_flags() -> None:
    if not (_real_basalt_root() / "data" / "flags.toml").is_file():
        pytest.skip("Basalt data/flags.toml is not available for model flag tests")


def _real_basalt_root() -> Path:
    import os
    from basalt_launcher import paths as launcher_paths

    override = os.environ.get("BASALT_TEST_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return launcher_paths.resolve_basalt_root(use_saved=False) or Path("__missing_basalt_root__")


async def settle(pilot: Any, pred: Any, timeout: float = 3.5) -> bool:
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


def _sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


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
        if n is not tree.root and not n.children and isinstance(n.data, str)
    ]


def _leaf_labels(tree: Tree) -> list[str]:
    return [getattr(n.label, "plain", str(n.label)) for n in _leaf_nodes(tree)]


def _plain(widget: Static) -> str:
    return str(widget.content)


class _StubCatalog:
    def __init__(self, metas: list[ModelMeta], guide_map: dict[str, Path | None]) -> None:
        self._metas = {_np(m.path): m for m in metas}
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
        return ModelMeta(path=str(path), exists=Path(path).is_file(), size_bytes=123)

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
    for f in (qwen1, qwen2, muse):
        f.write_bytes(b"dummy-basalt-pack")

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
            exists=True,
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
            exists=True,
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
            exists=True,
            size_bytes=16 * 1024 ** 3,
            arch="museglimmer",
            layers=52,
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
    flag_root = _real_basalt_root()
    if (flag_root / "data" / "flags.toml").is_file():
        ctx._flags[str(tmp_root)] = FlagCatalog(flag_root)

    ctx.current_client().models_data = [
        {
            "id": "qwen-alpha",
            "object": "model",
            "status": {"value": "loaded"},
            "asleep": False,
            "context_length": 262144,
            "kv": {"supported": ["fp16", "int8", "nvfp4"], "default": "fp16"},
            "reasoning": {"supported_efforts": ["low", "high", "xhigh"], "default_effort": "high"},
            "architecture": {"input_modalities": ["text", "image"]},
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
            "running": 0,
            "queued": 0,
        },
    ]
    paths = {"root": tmp_root, "qwen1": qwen1, "qwen2": qwen2, "muse": muse, "guide": guide}
    return ctx, stub, cfg_path, paths


def _status_line(view: ModelsView, pilot: Any) -> str:
    ov = pilot.app.query_one("#model-overview", Static)
    for line in _plain(ov).splitlines():
        if line.startswith("Live status"):
            return line
    return ""


def test_geometry_and_bottom_bar_at_wide_and_compact(tmp_path: Path) -> None:
    for size in ((140, 38), (120, 30)):
        async def run(sz: tuple[int, int] = size) -> None:
            ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
            view = ModelsView()
            async with HostApp(view, context=ctx).run_test(size=sz) as pilot:
                assert await settle(pilot, lambda: len(view._items) == 2)
                tree = pilot.app.query_one("#models-tree", Tree)
                detail = pilot.app.query_one("#detail-pane")
                assert tree.region.height >= 10
                assert detail.region.height >= 10
                assert tree.region.width >= 30
                assert tree.region.y + tree.region.height <= pilot.app.size.height

                group_sel = pilot.app.query_one("#group-mode", Select)
                assert group_sel.region.width >= 20
                assert group_sel.region.height == 3
                filt = pilot.app.query_one("#model-filter", Input)
                assert filt.region.width >= 30 and filt.region.height == 3
                for bid in ("#btn-scan", "#btn-reload"):
                    bw = pilot.app.query_one(bid, Button)
                    assert bw.region.width >= len(str(bw.label)) + 2
                    assert bw.region.height == 3

                for bid, expected in (
                    ("#btn-load", "Load"),
                    ("#btn-unload", "Unload"),
                    ("#btn-edit-entry", "Edit"),
                    ("#btn-gpu-plan", "GPU Plan"),
                    ("#btn-add", "Add model"),
                    ("#btn-remove", "Remove"),
                ):
                    b = pilot.app.query_one(bid, Button)
                    r = b.region
                    assert str(b.label) == expected
                    assert r.width > 0 and r.width >= len(str(b.label))
                    assert r.height >= 2 and r.height == 3
                    assert 0 <= r.y and r.y + r.height <= pilot.app.size.height
            ctx.close()

        asyncio.run(run())


def test_family_grouping_scan_modes_and_filter(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, stub, _cfg, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            tree = pilot.app.query_one("#models-tree", Tree)
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 2)
            labels = _all_labels(tree)
            assert "Qwen4-35B-A3B" in labels
            assert "MoE families" in labels
            assert all(isinstance(n.data, str) for n in _leaf_nodes(tree))

            await pilot.click("#btn-scan")
            assert await settle(pilot, lambda: any(it["family_id"] == "Muse-Glimmer-1.5-30B" for it in view._items))
            assert stub.scan_calls
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 3)
            labels2 = _all_labels(tree)
            assert "Muse-Glimmer-1.5-30B" in labels2
            assert any("Muse-Glimmer" in lbl for lbl in _leaf_labels(tree))

            sel = pilot.app.query_one("#group-mode", Select)
            sel.value = "gpu"
            assert await settle(pilot, lambda: str(tree.root.label) == "Models by GPU")
            assert "0" in _all_labels(tree) and "1" in _all_labels(tree)

            sel.value = "state"
            assert await settle(pilot, lambda: str(tree.root.label) == "Models by State")
            assert "not configured" in _all_labels(tree)

            sel.value = "family"
            assert await settle(pilot, lambda: str(tree.root.label) == "Models by Family")
            inp = pilot.app.query_one("#model-filter", Input)
            inp.value = "muse"
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 1)
            assert "muse" in _leaf_labels(tree)[0].lower()
            inp.value = "zz-no-such"
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 0)
            inp.value = ""
            assert await settle(pilot, lambda: len(_leaf_nodes(tree)) == 3)
        ctx.close()

    asyncio.run(run())


def test_shortcuts_private_clients_and_unload_overview_freshness(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        shared_client = ctx.current_client()
        created: list[Any] = []
        orig_new = ctx.new_client

        def tracking_new_client(instance_id: Any = None, timeout: Any = None) -> Any:
            c = orig_new(instance_id, timeout=timeout)
            created.append(c)
            return c

        ctx.new_client = tracking_new_client  # type: ignore[method-assign]
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-alpha")

            assert view.handle_shortcut("z") is False
            assert view.handle_shortcut("q") is False
            assert view.handle_shortcut("?") is False

            before_load = len(shared_client.called("load_model"))
            assert view.handle_shortcut("l") is True
            assert await settle(pilot, lambda: len(shared_client.called("load_model")) > before_load)
            assert shared_client.called("load_model")[-1][0][0] == "qwen-alpha"
            assert await settle(pilot, lambda: "loaded" in _status_line(view, pilot) and "unloaded" not in _status_line(view, pilot))

            before_unload = len(shared_client.called("unload_model"))
            assert view.handle_shortcut("u") is True
            assert await settle(pilot, lambda: len(shared_client.called("unload_model")) > before_unload)
            assert await settle(
                pilot,
                lambda: "unloaded" in _status_line(view, pilot).lower(),
            )
            await pilot.pause(0.2)
            line = _status_line(view, pilot)
            assert "unloaded" in line
            assert "loaded" not in line.replace("unloaded", "")
            assert not any("failed" in n.lower() for n in ctx.notifications)
            assert len(created) >= 3
            assert all(c.closed for c in created)
            assert shared_client.closed is False
        ctx.close()

    asyncio.run(run())


def test_sleep_unsupported_and_stopped_server_start_load(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        client = ctx.current_client()
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-alpha")
            assert view.handle_shortcut("s") is True
            assert await settle(pilot, lambda: len(client.called("sleep")) >= 1)
            assert await settle(
                pilot,
                lambda: any("Sleep unsupported:" in n and "Use Unload instead." in n for n in ctx.notifications),
            )

            inst = ctx.supervisor.get_instance()
            inst.info.status = "stopped"
            inst.info.pid = None
            inst.snapshot_obj.mode = "stopped"
            before_load = len(client.called("load_model"))
            await pilot.click("#btn-load")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            assert "Server is stopped" in _plain(pilot.app.screen.query_one(".modal-message", Static))
            await pilot.click("#confirm")
            assert await settle(pilot, lambda: len(client.called("load_model")) > before_load, timeout=5.0)
            assert inst.info.status == "running"
            assert await settle(pilot, lambda: "loaded" in _status_line(view, pilot).lower() and "unloaded" not in _status_line(view, pilot).lower(), timeout=5.0)
            status_txt = _plain(pilot.app.query_one("#model-action-status", Static))
            assert status_txt.strip()
        ctx.close()

    asyncio.run(run())


def test_add_model_button_always_opens_wizard_and_writes_backup(tmp_path: Path) -> None:
    _require_real_flags()
    real_before = _sha256(_real_basalt_root() / "basalt_config.json")

    async def run() -> None:
        ctx, _stub, cfg_path, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            muse_file = tmp_path / "Muse.basalt"
            muse_file.write_bytes(b"fake-pack")
            # Stub inspect for the exact new Muse file.
            stub = ctx.family_catalog_for(ctx.root)
            orig_inspect = stub.inspect_model

            def custom_inspect(path: Any) -> ModelMeta:
                if Path(path).name == "Muse.basalt":
                    return ModelMeta(
                        path=str(path),
                        exists=True,
                        size_bytes=123,
                        arch="museglimmer",
                        layers=52,
                        family_id="Muse-Glimmer-1.5-30B",
                    )
                return orig_inspect(path)

            stub.inspect_model = custom_inspect  # type: ignore[method-assign]

            await pilot.click("#btn-add")
            assert isinstance(pilot.app.screen, AddModelModal)
            modal = pilot.app.screen
            assert isinstance(modal, AddModelModal)
            assert not any("scan first" in n.lower() for n in ctx.notifications)
            assert f"Writes to: {cfg_path}" in _plain(modal.query_one("#wiz-target", Static))

            # Nonexistent path rejected inline without closing modal.
            modal.query_one("#wiz-model", Input).value = str(tmp_path / "does-not-exist.basalt")
            modal.query_one("#wiz-alias", Input).value = "muse-added"
            err0 = _plain(modal.query_one("#wiz-error", Static))
            await pilot.click("#wiz-submit")
            assert await settle(
                pilot,
                lambda: _plain(modal.query_one("#wiz-error", Static)).strip() != ""
                and _plain(modal.query_one("#wiz-error", Static)) != err0,
            )
            assert pilot.app.screen is modal
            err1 = _plain(modal.query_one("#wiz-error", Static))

            # Duplicate alias rejected inline.
            modal.query_one("#wiz-model", Input).value = f'"{muse_file}"'
            modal.query_one("#wiz-alias", Input).value = "qwen-alpha"
            await pilot.click("#wiz-submit")
            assert await settle(
                pilot,
                lambda: _plain(modal.query_one("#wiz-error", Static)) != err1
                and "qwen-alpha" in _plain(modal.query_one("#wiz-error", Static)),
            )
            assert pilot.app.screen is modal

            # Valid submit: alias manually set stays manual; kv/context/gpu left unset for model defaults.
            modal.query_one("#wiz-model", Input).value = f'"{muse_file}"'
            modal.query_one("#wiz-alias", Input).value = "muse-added"
            await pilot.click("#wiz-inspect")
            assert await settle(pilot, lambda: "museglimmer" in _plain(modal.query_one("#wiz-info", Static)))
            assert modal.query_one("#wiz-alias", Input).value == "muse-added"
            await pilot.click("#wiz-submit")
            assert await settle(pilot, lambda: not isinstance(pilot.app.screen, AddModelModal))

            backup = cfg_path.with_name("config.prev.json")
            assert await settle(pilot, lambda: backup.is_file() and len(json.loads(cfg_path.read_text(encoding="ascii"))["models"]) == 3)
            data = json.loads(cfg_path.read_text(encoding="ascii"))
            added = next(e for e in data["models"] if e.get("alias") == "muse-added")
            assert Path(added["model"]).name == "Muse.basalt"
            assert Path(added["model"]).is_absolute()
            assert "kv" not in added
            assert "max-context" not in added
            assert "gpu" not in added
            assert data["server"]["port"] == 18080
            assert data["engine"] == {"resident-experts": True}
            assert await settle(pilot, lambda: any(it.get("alias") == "muse-added" for it in view._items))
            assert view._selected_item() is not None and view._selected_item()["alias"] == "muse-added"

        ctx.close()

    asyncio.run(run())
    assert _sha256(_real_basalt_root() / "basalt_config.json") == real_before


def test_wizard_known_select_and_scan_folder_updates_tree_and_settings(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, stub, _cfg, paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(140, 38)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view._discovered = [
                ModelMeta(path=str(paths["muse"]), exists=True, family_id="Muse-Glimmer-1.5-30B", arch="museglimmer")
            ]
            view.refresh_data(force=True)
            assert await settle(pilot, lambda: any(it["model"] == str(paths["muse"]) for it in view._items))

            modal = view.open_add_model()
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, AddModelModal) and len(modal.query("#wiz-known")) > 0)
            known = modal.query_one("#wiz-known", Select)
            vals = [v for _, v in known._options]
            assert str(paths["muse"]) in vals
            known.value = str(paths["muse"])
            assert await settle(pilot, lambda: modal.query_one("#wiz-model", Input).value == str(paths["muse"]))
            modal.dismiss(None)
            assert await settle(pilot, lambda: pilot.app.screen is not modal)
            await pilot.pause(0.1)

            view.open_add_model()
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, AddModelModal))
            modal2 = pilot.app.screen
            await pilot.click("#wiz-scan-folder")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, TextPromptModal))
            prompt = pilot.app.screen
            prompt.query_one("#prompt-input", Input).value = str(paths["root"] / "models")
            await pilot.click("#confirm")
            assert await settle(pilot, lambda: any(str(paths["root"] / "models") in call for call in stub.scan_calls))
            assert await settle(pilot, lambda: len(view._discovered) >= 1)
            assert await settle(pilot, lambda: "Muse-Glimmer-1.5-30B" in _all_labels(pilot.app.query_one("#models-tree", Tree)))
            from basalt_launcher import paths as paths_mod
            roots = paths_mod.load_settings().get("scan_roots") or []
            assert any("models" in r for r in roots)
        ctx.close()

    asyncio.run(run())


def test_load_unconfigured_guard_opens_add_wizard(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, paths = _setup_env(tmp_path)
        view = ModelsView()
        client = ctx.current_client()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            await pilot.click("#btn-scan")
            assert await settle(pilot, lambda: len(view._items) == 3)
            assert view.select_model(str(paths["muse"]))
            before = len(client.called("load_model"))
            await pilot.click("#btn-load")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, AddModelModal))
            assert any("Add model to config before loading" in n for n in ctx.notifications)
            assert len(client.called("load_model")) == before
        ctx.close()

    asyncio.run(run())


def test_edit_entry_inline_validation_and_confirmed_save(tmp_path: Path) -> None:
    _require_real_flags()
    real_before = _sha256(_real_basalt_root() / "basalt_config.json")

    async def run() -> None:
        ctx, _stub, cfg_path, _paths = _setup_env(tmp_path)
        fc = ctx.flag_catalog_for(ctx.root)
        orig_validate = fc.validate_section_values
        monkey_flag = {"on": True}

        def fake_validate(section: str, values: dict[str, Any], arch: Any = None) -> list[str]:
            errs = list(orig_validate(section, values, arch=arch))
            if monkey_flag["on"] and values.get("kv") == "nvfp4":
                errs.append("kv: simulated arch restriction")
            return errs

        fc.validate_section_values = fake_validate  # type: ignore[method-assign]
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-beta")
            await pilot.click("#btn-edit-entry")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, FormModal))
            modal = pilot.app.screen
            assert isinstance(modal, FormModal)
            await pilot.pause(0.05)

            modal.query_one("#field-kv", Select).value = "nvfp4"
            await pilot.click("#submit")
            await pilot.pause(0.3)
            assert pilot.app.screen is modal
            assert "kv" in _plain(modal.query_one("#form-error", Static))

            monkey_flag["on"] = False
            modal.query_one("#field-kv", Select).value = ""
            modal.query_one("#field-max-context", Input).value = "262144"
            modal.query_one("#field-reasoning-effort", Input).value = "bogus-effort"
            await pilot.click("#submit")
            assert await settle(pilot, lambda: "reasoning-effort" in _plain(modal.query_one("#form-error", Static)))
            assert pilot.app.screen is modal

            modal.query_one("#field-reasoning-effort", Input).value = "low"
            await pilot.pause(0.3)
            await pilot.click("#submit")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            assert str(cfg_path) in _plain(pilot.app.screen.query_one(".modal-message", Static))
            await pilot.click("#confirm")

            def _saved() -> bool:
                data = json.loads(cfg_path.read_text(encoding="ascii"))
                beta = next(e for e in data["models"] if e.get("alias") == "qwen-beta")
                return (
                    beta.get("max-context") == 262144
                    and beta.get("reasoning-effort") == "low"
                    and "kv" not in beta
                    and "gpu-mode" not in beta
                )

            assert await settle(pilot, _saved)
            assert cfg_path.with_name("config.prev.json").is_file()
            data = json.loads(cfg_path.read_text(encoding="ascii"))
            assert data["server"]["port"] == 18080 and data["engine"]["resident-experts"] is True
            assert await settle(pilot, lambda: '"max-context": 262144' in _plain(pilot.app.query_one("#model-overrides", Static)))
        ctx.close()

    asyncio.run(run())
    assert _sha256(_real_basalt_root() / "basalt_config.json") == real_before


def test_remove_config_never_deletes_file_and_last_model_guard(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, cfg_path, paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-beta")
            assert view.handle_shortcut("x") is True
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            assert str(cfg_path) in _plain(pilot.app.screen.query_one(".modal-message", Static))
            await pilot.click("#confirm")
            assert await settle(pilot, lambda: len(json.loads(cfg_path.read_text(encoding="ascii"))["models"]) == 1)
            assert paths["qwen2"].is_file()
            assert await settle(pilot, lambda: sum(1 for it in view._items if it["in_config"]) == 1)

            view.select_model("qwen-alpha")
            assert view.handle_shortcut("x") is True
            assert await settle(pilot, lambda: any("at least one model" in n for n in ctx.notifications))
            await pilot.pause(0.1)
            assert not isinstance(pilot.app.screen, ConfirmModal)
            assert len(json.loads(cfg_path.read_text(encoding="ascii"))["models"]) == 1
        ctx.close()

    asyncio.run(run())


def _plan_result_ram(fits_map: dict[str, dict[str, int]]) -> GpuPlanResult:
    return GpuPlanResult(
        ok=True,
        verdict="ram",
        why="KV cache takes room",
        memory={
            "verdict": "ram",
            "cards": [{"device": 0, "used": 15 * 1024 ** 3, "total": 16 * 1024 ** 3}],
            "host": {"expert_bytes": 4 * 1024 ** 3, "total": 64 * 1024 ** 3},
            "largest_context": fits_map,
        },
        largest_context=fits_map,
        kv="int8",
        context=131072,
    )


def test_gpu_plan_modal_verdicts_suggested_values_and_apply(tmp_path: Path, monkeypatch: Any) -> None:
    _require_real_flags()
    calls: list[dict[str, Any]] = []
    fits_map = {
        "int8": {"starts": 849920, "fits": 0},
        "nvfp4": {"starts": 900000, "fits": 524288},
    }

    def fake_plan(model_path: Any, root: Any, **kwargs: Any) -> GpuPlanResult:
        calls.append({"model": str(model_path), "root": str(root), **kwargs})
        return _plan_result_ram(fits_map)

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
            assert modal.query_one("#btn-plan-use", Button).disabled is True
            notice = _plain(modal.query_one("#gpu-plan-notice", Static))
            assert "Dry run (no weights loaded)" in notice
            assert "A model is currently loaded; measured free VRAM is reduced." in notice

            await pilot.click("#btn-plan-run")
            assert await settle(pilot, lambda: "VERDICT: SPILLS EXPERTS TO RAM" in modal.result_text)
            assert "VERDICT: SPILLS EXPERTS TO RAM" in _plain(modal.query_one("#gpu-plan-result", Static))
            assert "card 0: used" in modal.result_text and fmt_bytes(15 * 1024 ** 3) in modal.result_text
            assert "849920" in modal.result_text and "524288" in modal.result_text
            assert "fits=0 means no context keeps all experts in VRAM - experts stream from RAM" in modal.result_text
            assert calls and calls[-1]["kv"] == "int8"
            assert modal.query_one("#btn-plan-use", Button).disabled is False

            captured: list[Any] = []
            modal2 = GpuPlanModal(str(_paths["muse"]), _paths["root"], default_kv="int8", default_context=131072)
            pilot.app.push_screen(modal2, captured.append)
            assert await settle(pilot, lambda: pilot.app.screen is modal2)
            await pilot.click("#btn-plan-run")
            assert await settle(pilot, lambda: "VERDICT: SPILLS EXPERTS TO RAM" in modal2.result_text)
            await pilot.click("#btn-plan-use")
            assert await settle(pilot, lambda: captured == [{"kv": "nvfp4", "max-context": 524288}])
            assert await settle(pilot, lambda: pilot.app.screen is not modal2)
            modal.dismiss(None)
            assert await settle(pilot, lambda: pilot.app.screen is not modal)
            await pilot.pause(0.1)

            # Parent flow applies via ConfirmModal.
            view.select_model("qwen-alpha")
            await pilot.click("#btn-gpu-plan")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, GpuPlanModal) and pilot.app.screen is not modal)
            modal3 = pilot.app.screen
            await pilot.click("#btn-plan-run")
            assert await settle(pilot, lambda: modal3.query_one("#btn-plan-use", Button).disabled is False)
            await pilot.click("#btn-plan-use")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.click("#confirm")

            def _applied() -> bool:
                data = json.loads(cfg_path.read_text(encoding="ascii"))
                q = next(e for e in data["models"] if e.get("alias") == "qwen-alpha")
                return q.get("kv") == "nvfp4" and q.get("max-context") == 524288

            assert await settle(pilot, _applied)
            assert cfg_path.with_name("config.prev.json").is_file()

            # Verdict mapping coverage via module-level formatter.
            for verdict, label in (
                ("fits", "VERDICT: FITS ALL IN VRAM"),
                ("ram", "VERDICT: SPILLS EXPERTS TO RAM"),
                ("no", "VERDICT: CANNOT START"),
                ("error", "VERDICT: PLANNER ERROR"),
            ):
                r = GpuPlanResult(ok=(verdict != "error"), verdict=verdict, error="boom" if verdict == "error" else "")
                plain, _rt = modal3._format_result(r)
                assert label in plain
        ctx.close()

    asyncio.run(run())


def test_gpu_plan_double_click_guard_and_transport_verify(tmp_path: Path, monkeypatch: Any) -> None:
    import threading

    gate = threading.Event()
    entered = threading.Event()
    count = {"n": 0}

    def slow_plan(model_path: Any, root: Any, **kwargs: Any) -> GpuPlanResult:
        count["n"] += 1
        entered.set()
        gate.wait(timeout=3.0)
        return _plan_result_ram({"int8": {"starts": 500000, "fits": 262144}})

    monkeypatch.setattr(models_mod, "run_gpu_plan", slow_plan)

    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-alpha")
            modal = GpuPlanModal(str(_paths["qwen1"]), _paths["root"], default_kv="int8", default_context=262144)
            pilot.app.push_screen(modal, lambda _v: None)
            assert await settle(pilot, lambda: pilot.app.screen is modal)
            modal.run_plan()
            assert await settle(pilot, lambda: entered.is_set())
            modal.run_plan()
            modal.run_plan()
            assert count["n"] == 1
            gate.set()
            assert await settle(pilot, lambda: "FITS" not in modal.result_text and "VERDICT" in modal.result_text)
        ctx.close()

    asyncio.run(run())


def test_failed_reason_parked_and_active_toggle_focus_hints(tmp_path: Path) -> None:
    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        shared = ctx.current_client()
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)

            shared.models_data[0]["status"] = {"value": "failed", "error": "Exact failure: CUDA out of memory"}
            view.refresh_data(force=True)
            assert await settle(pilot, lambda: "Exact failure: CUDA out of memory" in _plain(pilot.app.query_one("#model-overview", Static)))
            ov_txt = _plain(pilot.app.query_one("#model-overview", Static))
            assert "failed" in ov_txt

            shared.models_data[0]["status"] = {"value": "loaded"}
            shared.models_data[0]["asleep"] = True
            shared.models_data[0]["parked_mib"] = 512
            view.refresh_data(force=True)
            assert await settle(pilot, lambda: "asleep" in _status_line(view, pilot))
            assert "(parked)" in _status_line(view, pilot)

            view.select_model("qwen-alpha")
            assert await settle(pilot, lambda: "# Qwen4 Official Guide" in pilot.app.query_one("#model-guide", Markdown).source)
            assert '"kv": "int8"' in _plain(pilot.app.query_one("#model-overrides", Static))

            view.focus_default()
            await pilot.pause(0.05)
            assert pilot.app.focused is pilot.app.query_one("#models-tree", Tree)
            hints = view.key_hints()
            assert hints and len(hints) <= 7 and all(len(t) == 2 for t in hints)

            view.set_active(False)
            assert view._timer is None
            calls_before = len(shared.called("models"))
            view.refresh_data()
            await pilot.pause(0.4)
            assert len(shared.called("models")) == calls_before

            view.set_active(True)
            assert view._timer is not None
            assert await settle(pilot, lambda: len(shared.called("models")) > calls_before)
        ctx.close()

    asyncio.run(run())


def test_add_wizard_minimal_path_only_submit_and_bad_context(tmp_path: Path) -> None:
    _require_real_flags()
    async def run() -> None:
        ctx, _stub, cfg_path, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            muse_file = tmp_path / "Muse.basalt"
            muse_file.write_bytes(b"fake-pack")
            stub = ctx.family_catalog_for(ctx.root)
            orig_inspect = stub.inspect_model

            def custom_inspect(path: Any) -> ModelMeta:
                if Path(path).name == "Muse.basalt":
                    return ModelMeta(
                        path=str(path), exists=True, size_bytes=123,
                        arch="museglimmer", layers=52, family_id="Muse-Glimmer-1.5-30B",
                    )
                return orig_inspect(path)

            stub.inspect_model = custom_inspect  # type: ignore[method-assign]
            view.open_add_model()
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, AddModelModal) and len(pilot.app.screen.query("#wiz-model")) > 0)
            modal = pilot.app.screen
            modal.query_one("#wiz-model", Input).value = str(muse_file)
            modal.query_one("#wiz-context", Input).value = "not-a-number"
            modal._try_submit()
            await pilot.pause(0.05)
            assert pilot.app.screen is modal
            assert "whole number" in _plain(modal.query_one("#wiz-error", Static))

            modal.query_one("#wiz-context", Input).value = "131072"
            modal._try_submit()
            assert await settle(pilot, lambda: pilot.app.screen is not modal)
            assert await settle(pilot, lambda: len(json.loads(cfg_path.read_text(encoding="ascii"))["models"]) == 3)
            data = json.loads(cfg_path.read_text(encoding="ascii"))
            added = data["models"][-1]
            assert added["alias"] == "muse"
            assert "kv" not in added
            assert added["max-context"] == 131072
            assert Path(added["model"]).name == "Muse.basalt"
        ctx.close()

    asyncio.run(run())


def test_transport_api_error_zero_verifies_post_state(tmp_path: Path, monkeypatch: Any) -> None:
    from basalt_launcher.testing import FakeClient

    orig_unload = FakeClient.unload_model

    def flaky_unload(self: Any, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        orig_unload(self, model=model, timeout=timeout)
        raise ApiError("connection reset after response", status=0)

    monkeypatch.setattr(FakeClient, "unload_model", flaky_unload)

    async def run() -> None:
        ctx, _stub, _cfg, _paths = _setup_env(tmp_path)
        view = ModelsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view._items) == 2)
            view.select_model("qwen-alpha")
            await pilot.click("#btn-unload")
            assert await settle(pilot, lambda: "unloaded" in _status_line(view, pilot).lower())
            assert await settle(pilot, lambda: any(n.startswith("Unloaded qwen-alpha") for n in ctx.notifications))
            assert not any("failed" in n.lower() or "reset after" in n.lower() for n in ctx.notifications)
        ctx.close()

    asyncio.run(run())
