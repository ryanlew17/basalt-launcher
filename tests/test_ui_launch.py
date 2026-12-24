from __future__ import annotations

import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable

import pytest
from textual.widgets import Button, DataTable, Input, OptionList, Select, Static

import basalt_launcher.screens.launch as launch_mod
from basalt_launcher.modals import ConfirmModal, FormModal, KeyValueEditModal, TextPromptModal
from basalt_launcher.profiles import ProfileStore
from basalt_launcher.screens.launch import LaunchView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ActionResult, EnvironmentProfile, ModelRecipe


async def settle(pilot: Any, predicate: Callable[[], bool], timeout: float = 4.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception:
            pass
        await pilot.pause(0.05)
    assert predicate(), "Condition was not met before timeout"


def _row_keys(table: DataTable) -> list[str]:
    return [str(rk.value) for rk in table.rows]


def _text(widget: Static) -> str:
    return str(widget.content)


def _write_profile_fixtures(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[FakeAppContext, ProfileStore, Path, dict[str, Any]]:
    tmp_root = tmp_path / "basalt-root"
    (tmp_root / "bin").mkdir(parents=True)
    (tmp_root / "data").mkdir(parents=True)
    shutil.copy2(basalt_root / "data" / "flags.toml", tmp_root / "data" / "flags.toml")
    schema_rel = Path("docs/configuration/basalt_config.schema.json")
    if (basalt_root / schema_rel).is_file():
        (tmp_root / schema_rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(basalt_root / schema_rel, tmp_root / schema_rel)

    orig_cfg: dict[str, Any] = {
        "version": 2,
        "server": {"port": 9090},
        "models": [{"model": "orig.basalt", "alias": "orig"}],
    }
    cfg_file = tmp_root / "basalt_config.json"
    cfg_file.write_text(json.dumps(orig_cfg, indent=2) + "\n", encoding="utf-8")

    ctx = FakeAppContext(root=tmp_root)
    ctx.supervisor.root = tmp_root
    default_inst = ctx.supervisor.get_instance("default")
    default_inst.info.root = str(tmp_root)
    default_inst.info.config_path = str(cfg_file)
    default_inst.info.status = "stopped"
    default_inst.info.pid = None

    store = ProfileStore(directory=tmp_path / "profiles")
    prof_a = EnvironmentProfile(
        id="prof-a",
        name="Alpha Env",
        basalt_root=str(basalt_root),
        port=8181,
        server={"host": "127.0.0.1", "max-loaded-models": 1},
        engine={"kv": "fp16", "gpu": "0"},
        models=[
            ModelRecipe(
                model=str(tmp_path / "qwen.basalt"),
                alias="qwen-main",
                overrides={"max-context": 32768, "gpu": "0"},
                family_id="Qwen4-35B-A3B",
                arch="qwen4exp",
            ),
            ModelRecipe(
                model=str(tmp_path / "muse.basalt"),
                alias="muse-alt",
                overrides={"max-context": 16384, "gpu": "0"},
                family_id="",
                arch="museglimmer",
            ),
        ],
    )
    prof_b = EnvironmentProfile(
        id="prof-b",
        name="Beta Env",
        basalt_root=str(basalt_root),
        port=8282,
        server={"host": "127.0.0.1"},
        engine={},
        models=[ModelRecipe(model=str(tmp_path / "solo.basalt"), alias="solo", arch="qwen4exp")],
    )
    store.save(prof_a)
    store.save(prof_b)
    ctx.profile_store = store

    def fake_check_ok(root: Path | str, config_path: Path | str, timeout: float = 30.0) -> ActionResult:
        return ActionResult(ok=True, message="ok", data={"file": str(config_path), "ok": True, "errors": []})

    monkeypatch.setattr(launch_mod, "run_config_check", fake_check_ok)
    return ctx, store, tmp_root, orig_cfg


async def _open_view(ctx: FakeAppContext, size: tuple[int, int] = (140, 40)):
    view = LaunchView()
    app = HostApp(view, context=ctx)
    return app, view


def test_profiles_populate_and_edit_updates_preview(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, store, _tmp_root, _orig = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None and view._working_profile.id == "prof-a" and view.query_one("#profile-list", OptionList).option_count == 2)

            cmd_text = _text(view.query_one("#cmd-preview", Static))
            cfg_text = _text(view.query_one("#config-preview", Static))
            assert "serve" in cmd_text and "--config" in cmd_text
            assert "models" in cfg_text and "qwen.basalt" in cfg_text

            sel = view.query_one("#recipe-select", Select)
            assert sel.value == "0"
            view.set_layer("models")
            sel.value = "1"
            await pilot.pause(0.05)
            assert view._recipe_index == 1
            assert view._current_recipe() is not None and view._current_recipe().alias == "muse-alt"

            view._edit_server_key("host")
            await pilot.pause(0.1)
            assert isinstance(app.screen, KeyValueEditModal)
            app.screen.query_one("#kv-input", Input).value = "127.0.0.2"
            app.screen.query_one("#save", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile is not None
            assert view._working_profile.server["host"] == "127.0.0.2"
            assert "127.0.0.2" in _text(view.query_one("#config-preview", Static))
            assert "*" in _text(view.query_one("#working-title", Static))
            stored = store.get("prof-a")
            assert stored is not None and stored.server["host"] == "127.0.0.1"

            assert view.select_profile("prof-b") is True
            assert view._working_profile is not None and len(view._working_profile.models) == 1
            assert view.select_profile("prof-a") is True
            assert view._working_profile.server["host"] == "127.0.0.2"
            view.refresh_data()
            await pilot.pause(0.2)
            assert view._working_profile.server["host"] == "127.0.0.2"

    asyncio.run(run())


def test_clear_removes_server_and_recipe_overrides(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None)

            view._edit_server_key("host")
            await pilot.pause(0.1)
            assert isinstance(app.screen, KeyValueEditModal)
            app.screen.query_one("#clear", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile is not None
            assert "host" not in view._working_profile.server

            view.set_layer("models")
            recipe = view._working_profile.models[0]
            assert "max-context" in recipe.overrides
            view._edit_recipe_key("max-context")
            await pilot.pause(0.1)
            assert isinstance(app.screen, KeyValueEditModal)
            await pilot.click("#clear")
            await pilot.pause(0.1)
            assert "max-context" not in recipe.overrides
            keys = _row_keys(view.query_one("#recipe-params-table", DataTable))
            assert "max-context" in keys

    asyncio.run(run())


def test_param_filter_and_arch_specific_recipe_rows(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None)
            table = view.query_one("#params-table", DataTable)
            assert len(_row_keys(table)) >= 40

            filt = view.query_one("#param-filter", Input)
            filt.value = "max-loaded"
            await pilot.pause(0.05)
            keys = _row_keys(table)
            assert keys == ["max-loaded-models"]

            filt.value = ""
            await pilot.pause(0.05)
            view.set_layer("engine")
            assert len(_row_keys(table)) > 150
            assert "Shared engine defaults apply to all models" in _text(view.query_one("#layer-note", Static))

            view.set_layer("models")
            view.query_one("#recipe-select", Select).value = "1"
            await pilot.pause(0.05)
            muse_keys = _row_keys(view.query_one("#recipe-params-table", DataTable))
            assert "kv-disk" not in muse_keys
            assert "kv" in muse_keys

            view.query_one("#recipe-select", Select).value = "0"
            await pilot.pause(0.05)
            qwen_keys = _row_keys(view.query_one("#recipe-params-table", DataTable))
            assert "kv-disk" in qwen_keys

    asyncio.run(run())


def test_validation_errors_block_start_and_valid_starts(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, store, _tmp_root, _orig = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    inst = ctx.supervisor.get_instance("default")

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None)
            inst.info.status = "stopped"

            view._edit_server_key("max-loaded-models")
            await pilot.pause(0.1)
            modal = app.screen
            assert isinstance(modal, KeyValueEditModal)
            modal.query_one("#kv-input", Input).value = "2"
            modal.query_one("#save", Button).press()
            await pilot.pause(0.1)

            err_text = _text(view.query_one("#validation-errors", Static))
            assert "issue(s)" in err_text
            assert "overlap" in err_text.lower()

            before_notes = len(ctx.notifications)
            view.query_one("#btn-start-profile", Button).press()
            await pilot.pause(0.2)
            assert inst.info.status == "stopped"
            assert len(ctx.notifications) > before_notes
            assert "Start blocked" in ctx.notifications[-1]

            view._apply_param_result("server", "max-loaded-models", 1)
            await pilot.pause(0.05)
            assert "Rules check: OK" in _text(view.query_one("#validation-errors", Static))

            count_before = len(ctx.supervisor.list_instances())
            view.query_one("#btn-start-profile", Button).press()
            await settle(pilot, lambda: inst.info.status == "running" and bool(ctx.instance_switches))
            assert view.query_one("#cmd-preview", Static) is not None
            await pilot.pause(0.2)
            assert len(ctx.supervisor.list_instances()) == count_before
            saved = store.get("prof-a")
            assert saved is not None and saved.server.get("max-loaded-models", 1) == 1

    asyncio.run(run())


def test_config_check_success_errors_and_tool_failure(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    calls: list[Path] = []

    def ok_check(root: Path | str, config_path: Path | str, timeout: float = 30.0) -> ActionResult:
        calls.append(Path(config_path))
        assert Path(config_path).is_file()
        return ActionResult(ok=True, message="ok", data={"ok": True, "errors": []})

    monkeypatch.setattr(launch_mod, "run_config_check", ok_check)

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None)
            view.query_one("#btn-config-check", Button).press()
            await settle(pilot, lambda: "config check: OK" in view._last_config_check)
            assert "config check: OK" in _text(view.query_one("#config-check-result", Static))
            assert "config check: OK" in _text(view.query_one("#validation-errors", Static))
            assert calls and not calls[0].exists()

            def err_check(root: Path | str, config_path: Path | str, timeout: float = 30.0) -> ActionResult:
                return ActionResult(ok=False, message="invalid", data={"ok": False, "errors": [{"path": "server.bogus", "message": "not a server option"}]})

            monkeypatch.setattr(launch_mod, "run_config_check", err_check)
            view.check_config()
            await settle(pilot, lambda: "server.bogus: not a server option" in view._last_config_check)
            assert "server.bogus" in _text(view.query_one("#config-check-result", Static))

            monkeypatch.setattr(launch_mod, "run_config_check", lambda *a, **k: ActionResult.failure("binary missing", data=None))
            view.check_config(in_thread=False)
            assert "binary missing" in _text(view.query_one("#config-check-result", Static))

    asyncio.run(run())


def test_apply_to_config_file_backs_up_and_never_touches_real_root(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, tmp_root, orig_cfg = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    real_cfg = basalt_root / "basalt_config.json"
    real_stat = real_cfg.stat().st_mtime_ns if real_cfg.exists() else None

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None and view._working_profile.id == "prof-a")
            view._apply_param_result("server", "host", "127.0.0.9")
            view.query_one("#btn-apply-config", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#confirm")
            target = tmp_root / "basalt_config.json"
            await settle(pilot, lambda: json.loads(target.read_text(encoding="utf-8")).get("server", {}).get("host") == "127.0.0.9")
            data = json.loads(target.read_text(encoding="utf-8"))
            assert len(data["models"]) == 2 and data["server"]["port"] == 8181
            backup = tmp_root / "basalt_config.prev.json"
            assert backup.is_file()
            assert json.loads(backup.read_text(encoding="utf-8")) == orig_cfg

    asyncio.run(run())
    if real_stat is not None:
        assert real_cfg.stat().st_mtime_ns == real_stat


def test_duplicate_delete_import_export_crud(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, store, _tmp_root, _orig = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None)
            opt_list = view.query_one("#profile-list", OptionList)
            assert opt_list.option_count == 2

            view.query_one("#btn-prof-dup", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, TextPromptModal)
            app.screen.query_one("#prompt-input", Input).value = "Gamma Copy"
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: store.get("gamma-copy") is not None and view._working_profile is not None and view._working_profile.id == "gamma-copy" and opt_list.option_count == 3)

            view.duplicate_profile("Delta Copy")
            await settle(pilot, lambda: store.get("delta-copy") is not None and view._working_profile is not None and view._working_profile.id == "delta-copy" and opt_list.option_count == 4)

            view.query_one("#btn-prof-del", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, ConfirmModal)
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: store.get("delta-copy") is None and opt_list.option_count == 3)

            view.select_profile("gamma-copy")
            export_path = tmp_path / "exported-profile.json"
            view.query_one("#btn-prof-export", Button).press()
            await pilot.pause(0.1)
            app.screen.query_one("#prompt-input", Input).value = str(export_path)
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: export_path.is_file())
            assert json.loads(export_path.read_text(encoding="utf-8"))["id"] == "gamma-copy"

            view.query_one("#btn-prof-import", Button).press()
            await pilot.pause(0.1)
            app.screen.query_one("#prompt-input", Input).value = str(export_path)
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: opt_list.option_count == 4 and any("gamma-copy" in p.id and p.id != "gamma-copy" for p in store.list(seed=False)))

    asyncio.run(run())


def test_model_recipe_add_remove_and_cli_controls(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        app, view = await _open_view(ctx)
        async with app.run_test(size=(140, 40)) as pilot:
            await settle(pilot, lambda: view._working_profile is not None)
            view.set_layer("models")

            view.query_one("#btn-add-model-recipe", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, FormModal)
            app.screen.query_one("#field-model", Input).value = str(tmp_path / "extra.basalt")
            app.screen.query_one("#field-alias", Input).value = "extra-one"
            app.screen.query_one("#submit", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile is not None and len(view._working_profile.models) == 3
            added = view._working_profile.models[-1]
            assert added.alias == "extra-one" and added.arch and added.family_id

            view.query_one("#btn-remove-recipe", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, ConfirmModal)
            app.screen.query_one("#confirm", Button).press()
            await pilot.pause(0.1)
            assert len(view._working_profile.models) == 2

            view._working_profile.models = [view._working_profile.models[0]]
            view._refresh_recipe_select()
            view.query_one("#btn-remove-recipe", Button).press()
            await pilot.pause(0.05)
            assert not isinstance(app.screen, ConfirmModal)
            assert len(view._working_profile.models) == 1
            assert any("at least one model" in n for n in ctx.notifications)

            view.set_layer("cli")
            view.query_one("#cli-port", Button).press()
            await pilot.pause(0.1)
            app.screen.query_one("#prompt-input", Input).value = "9191"
            app.screen.query_one("#confirm", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile.port == 9191
            assert "--port 9191" in _text(view.query_one("#cmd-preview", Static))

            view.query_one("#cli-extra", Button).press()
            await pilot.pause(0.1)
            app.screen.query_one("#prompt-input", Input).value = '"unbalanced'
            app.screen.query_one("#confirm", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile.extra_cli == []
            assert any("quoting" in n for n in ctx.notifications)

            view.query_one("#cli-extra", Button).press()
            await pilot.pause(0.1)
            app.screen.query_one("#prompt-input", Input).value = '--foo bar "hello world"'
            app.screen.query_one("#confirm", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile.extra_cli == ["--foo", "bar", "hello world"]

            await pilot.resize_terminal(100, 32)
            await pilot.pause(0.05)
            assert "compact" in view.classes
            view.query_one("#btn-apply-config", Button)
            view.query_one("#params-table", DataTable)
            view.query_one("#recipe-params-table", DataTable)

    asyncio.run(run())
