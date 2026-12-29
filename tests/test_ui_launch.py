from __future__ import annotations

import asyncio
import hashlib
from contextlib import asynccontextmanager
import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable

import pytest
from textual.coordinate import Coordinate
from textual.widgets import Button, DataTable, Input, OptionList, Select, Static

import basalt_launcher.screens.launch as launch_mod
from basalt_launcher.modals import ConfirmModal, FormModal, KeyValueEditModal, TextPromptModal
from basalt_launcher.profiles import ProfileStore
from basalt_launcher.screens.launch import LaunchView, StartupErrorModal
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


def _text(widget: Static) -> str:
    content = widget.content
    plain = getattr(content, "plain", None)
    return str(plain if plain is not None else content)


def _cell(value: Any) -> str:
    plain = getattr(value, "plain", None)
    return str(plain if plain is not None else value)


def _row_keys(table: DataTable) -> list[str]:
    return [str(rk.value) for rk in table.rows]


def _screen_lines(app: Any) -> list[str]:
    return [strip.text for strip in app.screen._compositor.render_strips()]


def _widget_rendered_text(app: Any, widget: Any) -> str:
    lines = _screen_lines(app)
    r = widget.region
    parts = []
    for y in range(r.y, min(len(lines), r.y + r.height)):
        parts.append(lines[y][r.x : r.x + r.width])
    return " ".join(parts)


def _assert_bottom_actions_geometry(app: Any, view: LaunchView) -> None:
    labels = {
        "#btn-config-check": "Check config",
        "#btn-start-profile": "Start",
        "#btn-apply-config": "Apply",
        "#btn-toggle-preview": "Preview",
    }
    bar = view.query_one("#launch-actions")
    assert bar.region.height == 3
    assert bar.region.y + bar.region.height <= app.size.height
    for sel, expected in labels.items():
        btn = view.query_one(sel, Button)
        r = btn.region
        assert 0 <= r.x and r.x + r.width <= app.size.width
        assert 0 <= r.y and r.y + r.height <= app.size.height
        assert r.width >= 6 and r.height >= 1
        assert str(btn.label).strip()
        assert expected in _widget_rendered_text(app, btn)


def _write_profile_fixtures(
    tmp_path: Path,
    basalt_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[FakeAppContext, ProfileStore, Path, dict[str, Any], bytes]:
    if not (basalt_root / "data" / "flags.toml").is_file():
        pytest.skip("Basalt data/flags.toml is not available for launch view tests")
    real_bytes = (basalt_root / "basalt_config.json").read_bytes() if (basalt_root / "basalt_config.json").is_file() else b""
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
                overrides={"max-context": 16384},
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
    monkeypatch.setattr(
        launch_mod,
        "run_doctor",
        lambda *a, **k: ActionResult.success(data={"ok": True, "checks": []}),
    )
    return ctx, store, tmp_root, orig_cfg, real_bytes


@asynccontextmanager
async def _loaded_pilot(ctx: FakeAppContext, size: tuple[int, int]):
    view = LaunchView()
    app = HostApp(view, context=ctx)
    async with app.run_test(size=size) as pilot:
        await settle(pilot, lambda: view._working_profile is not None and view._working_profile.id == "prof-a")
        await pilot.pause(0.15)
        yield app, view, pilot


def test_wide_geometry_and_rendered_labels_140x38(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, real_bytes = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (app, view, pilot):
            profiles_p = view.query_one("#profiles-pane")
            editor_p = view.query_one("#editor-pane")
            preview_p = view.query_one("#preview-pane")
            assert profiles_p.display and editor_p.display and preview_p.display
            assert profiles_p.region.width == 28
            assert profiles_p.region.right <= editor_p.region.x
            assert editor_p.region.right <= preview_p.region.x
            assert editor_p.region.x < editor_p.region.right <= preview_p.region.x
            for pane in (profiles_p, editor_p, preview_p):
                assert pane.region.height >= 20
                assert pane.region.y + pane.region.height <= app.size.height - 3

            table = view.query_one("#params-table", DataTable)
            assert table.region.height >= 8
            assert table.region.width >= 40
            assert len(_row_keys(table)) >= 40

            plist = view.query_one("#profile-list", OptionList)
            assert plist.region.height >= 4
            buttons = [view.query_one(f"#{bid}", Button) for bid in (
                "btn-prof-new", "btn-prof-save", "btn-prof-dup",
                "btn-prof-import", "btn-prof-export", "btn-prof-del",
            )]
            for b in buttons:
                assert b.region.height >= 1 and b.region.width >= 8
                assert str(b.label).strip()
                assert plist.region.y + plist.region.height <= b.region.y
            for i, a in enumerate(buttons):
                for b in buttons[i + 1:]:
                    ra, rb = a.region, b.region
                    separated = (ra.x + ra.width <= rb.x) or (rb.x + rb.width <= ra.x) or (ra.y + ra.height <= rb.y) or (rb.y + rb.height <= ra.y)
                    assert separated, f"Overlapping profile buttons {a.id} and {b.id}"

            _assert_bottom_actions_geometry(app, view)
            assert "New" in _widget_rendered_text(app, view.query_one("#btn-prof-new", Button))
            assert "Import" in _widget_rendered_text(app, view.query_one("#btn-prof-import", Button))

            assert view.handle_shortcut("/") is True
            await pilot.pause(0.05)
            assert app.focused is view.query_one("#param-filter", Input)
            view.set_layer("models")
            assert view.handle_shortcut("/") is True
            await pilot.pause(0.05)
            assert app.focused is view.query_one("#recipe-filter", Input)
            view.focus_default()
            assert app.focused is not None
            assert 1 <= len(view.key_hints()) <= 7
            assert hashlib.sha256((basalt_root / "basalt_config.json").read_bytes()).hexdigest() == hashlib.sha256(real_bytes).hexdigest()

    asyncio.run(run())


def test_compact_geometry_and_preview_toggle_120x30(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        async with _loaded_pilot(ctx, (120, 30)) as (app, view, pilot):
            assert "compact" in view.classes
            profiles_p = view.query_one("#profiles-pane")
            editor_p = view.query_one("#editor-pane")
            preview_p = view.query_one("#preview-pane")
            assert not profiles_p.display
            assert view.query_one("#compact-bar").display
            csel = view.query_one("#compact-profile-select", Select)
            assert csel.region.width >= 20 and csel.region.height >= 3
            assert csel.region.y + csel.region.height <= view.query_one("#compact-bar").region.y + 3
            for bid in ("#btn-compact-new", "#btn-compact-save", "#btn-compact-del"):
                cb = view.query_one(bid, Button)
                assert cb.region.y + cb.region.height <= 3
                assert cb.region.height >= 3
            assert editor_p.display != preview_p.display
            assert editor_p.region.width >= 118 and editor_p.region.height >= 15
            assert editor_p.region.y + editor_p.region.height <= view.query_one("#launch-actions").region.y
            assert view.query_one("#params-table", DataTable).region.height >= 8
            _assert_bottom_actions_geometry(app, view)

            view.query_one("#btn-toggle-preview", Button).press()
            await pilot.pause(0.15)
            assert preview_p.display and not editor_p.display
            assert preview_p.region.width >= 118 and preview_p.region.height >= 15
            cmd_view = view.query_one("#cmd-preview", Static)
            assert cmd_view.region.height >= 1 and cmd_view.region.width >= 100
            assert "serve" in _text(cmd_view)
            assert preview_p.region.y + preview_p.region.height <= view.query_one("#launch-actions").region.y
            _assert_bottom_actions_geometry(app, view)

            assert view.handle_shortcut("p") is True
            await pilot.pause(0.15)
            assert editor_p.display and not preview_p.display

            view.query_one("#compact-profile-select", Select).value = "prof-b"
            await settle(pilot, lambda: view._active_profile_id == "prof-b")
            assert len(view._working_profile.models) == 1

    asyncio.run(run())


def test_profile_drafts_selection_recipe_and_save(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (app, view, pilot):
            cmd_text = _text(view.query_one("#cmd-preview", Static))
            cfg_text = _text(view.query_one("#config-preview", Static))
            assert "serve" in cmd_text and "--config" in cmd_text
            assert '"models"' in cfg_text and "qwen.basalt" in cfg_text

            sel = view.query_one("#recipe-select", Select)
            assert sel.value == "0" and len(sel._options) == 2
            sel.value = "1"
            await settle(pilot, lambda: view._recipe_index == 1)
            assert view._current_recipe() is not None and view._current_recipe().alias == "muse-alt"

            view._edit_server_key("host")
            await pilot.pause(0.1)
            assert isinstance(app.screen, KeyValueEditModal)
            app.screen.query_one("#kv-input", Input).value = "127.0.0.2"
            app.screen.query_one("#save", Button).press()
            await settle(pilot, lambda: view._working_profile.server.get("host") == "127.0.0.2")
            await pilot.pause(0.05)
            assert "127.0.0.2" in _text(view.query_one("#config-preview", Static))
            assert "*" in _text(view.query_one("#working-title", Static))
            stored = store.get("prof-a")
            assert stored is not None and stored.server["host"] == "127.0.0.1"

            assert view.select_profile("prof-b") is True
            assert view._working_profile is not None and view._working_profile.id == "prof-b"
            assert view.query_one("#compact-profile-select", Select).value == "prof-b"
            assert view.select_profile("prof-a") is True
            assert view._working_profile.server["host"] == "127.0.0.2"
            view.refresh_data()
            await pilot.pause(0.3)
            assert view._working_profile is not None and view._working_profile.server["host"] == "127.0.0.2"

            view._working_profile.api_key = "secret-token-xyz"
            view._after_edit()
            assert "secret-token-xyz" in _text(view.query_one("#cmd-preview", Static))
            assert "secret-token-xyz" not in _text(view.query_one("#config-preview", Static))

            view.save_profile()
            await settle(pilot, lambda: (s := store.get("prof-a")) is not None and s.server.get("host") == "127.0.0.2")
            await pilot.pause(0.1)
            assert "*" not in _text(view.query_one("#working-title", Static))
            saved = store.get("prof-a")
            assert saved is not None and saved.api_key == "secret-token-xyz"

    asyncio.run(run())


def test_parameter_edit_clear_engine_and_shared_values(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (app, view, pilot):
            ptable = view.query_one("#params-table", DataTable)
            ptable.focus()
            host_row = _row_keys(ptable).index("host")
            ptable.move_cursor(row=host_row)
            await pilot.pause(0.05)
            await pilot.press("enter")
            await pilot.pause(0.15)
            assert isinstance(app.screen, KeyValueEditModal)
            app.screen.dismiss("10.0.0.4")
            await pilot.pause(0.1)
            assert view._working_profile.server["host"] == "10.0.0.4"

            view._edit_server_key("host")
            await pilot.pause(0.1)
            app.screen.dismiss("10.0.0.5")
            await pilot.pause(0.1)
            assert view._working_profile.server["host"] == "10.0.0.5"
            assert "10.0.0.5" in _text(view.query_one("#config-preview", Static))

            assert view._apply_param_result("server", "max-loaded-models", "bad-int") is False
            assert view._working_profile.server["max-loaded-models"] == 1

            view.set_layer("engine")
            await pilot.pause(0.05)
            assert view.query_one("#editor-switcher").current == "pane-params"
            assert "Shared defaults" in _text(view.query_one("#layer-note", Static))
            assert len(_row_keys(view.query_one("#params-table", DataTable))) > 150

            view._edit_engine_key("kv")
            await pilot.pause(0.1)
            assert isinstance(app.screen, KeyValueEditModal)
            app.screen.dismiss("int8")
            await pilot.pause(0.1)
            assert view._working_profile.engine["kv"] == "int8"

            view.set_layer("models")
            await pilot.pause(0.05)
            view._edit_recipe_key("kv")
            await pilot.pause(0.1)
            modal = app.screen
            assert isinstance(modal, KeyValueEditModal)
            modal.dismiss("q8")
            await pilot.pause(0.1)
            recipe = view._current_recipe()
            assert recipe is not None and recipe.overrides["kv"] == "q8"
            table = view.query_one("#recipe-params-table", DataTable)
            keys = _row_keys(table)
            assert keys.index("kv") < 2
            row_idx = keys.index("kv")
            assert _cell(table.get_cell_at(Coordinate(row_idx, 1))) == "q8"

            view._edit_recipe_key("kv")
            await pilot.pause(0.1)
            app.screen.query_one("#clear", Button).press()
            await pilot.pause(0.1)
            assert "kv" not in recipe.overrides
            keys = _row_keys(table)
            assert "kv" in keys
            assert _cell(table.get_cell_at(Coordinate(keys.index("kv"), 1))) == "int8 (shared)"

    asyncio.run(run())


def test_model_arch_filter_overrides_first_and_search(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (_app, view, pilot):
            view.set_layer("models")
            keys = _row_keys(view.query_one("#recipe-params-table", DataTable))
            assert keys[:2] == ["gpu", "max-context"]
            assert "kv-disk" in keys

            view.query_one("#recipe-select", Select).value = "1"
            await settle(pilot, lambda: view._recipe_index == 1)
            await pilot.pause(0.05)
            muse_keys = _row_keys(view.query_one("#recipe-params-table", DataTable))
            assert "kv-disk" not in muse_keys
            assert "kv" in muse_keys
            assert muse_keys[0] == "max-context"

            filt = view.query_one("#recipe-filter", Input)
            filt.value = "max-context"
            await pilot.pause(0.05)
            narrowed = _row_keys(view.query_one("#recipe-params-table", DataTable))
            assert "max-context" in narrowed and "kv-disk" not in narrowed
            assert 1 <= len(narrowed) < len(muse_keys)
            filt.value = "no-such-setting-zz"
            await pilot.pause(0.05)
            assert _row_keys(view.query_one("#recipe-params-table", DataTable)) == []
            filt.value = ""
            await pilot.pause(0.05)
            assert len(_row_keys(view.query_one("#recipe-params-table", DataTable))) > 50

    asyncio.run(run())


def test_validation_once_and_invalid_blocks_start(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    inst = ctx.supervisor.get_instance("default")

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (_app, view, pilot):
            box_text = _text(view.query_one("#validation-box", Static))
            err_text = _text(view.query_one("#validation-errors", Static))
            assert box_text.count("Rules check: OK") == 1
            assert (box_text + "\n" + err_text).count("Rules check: OK") == 1
            assert "qwen-main: ctx=32768 kv=fp16 gpu=0" in box_text
            assert "ctx=--" not in box_text

            view._working_profile.port = 70000
            view._after_edit()
            await pilot.pause(0.05)
            bad_box = _text(view.query_one("#validation-box", Static))
            bad_err = _text(view.query_one("#validation-errors", Static))
            assert "Rules check: 1 issue(s)" in bad_box
            assert "port must be between" in bad_err

            before_notes = len(ctx.notifications)
            assert view.start_profile() is False
            assert "Fix validation errors before starting" in ctx.notifications[-1]
            assert len(ctx.notifications) > before_notes
            view.query_one("#btn-start-profile", Button).press()
            await pilot.pause(0.2)
            assert inst.info.status == "stopped"
            assert ctx.instance_switches == []

    asyncio.run(run())


def test_check_config_ok_errors_temp_cleanup_and_extra_cli(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    calls: list[Path] = []

    def ok_check(root: Path | str, config_path: Path | str, timeout: float = 30.0) -> ActionResult:
        calls.append(Path(config_path))
        assert Path(config_path).is_file()
        return ActionResult(ok=True, message="ok", data={"ok": True, "errors": []})

    monkeypatch.setattr(launch_mod, "run_config_check", ok_check)

    async def run() -> None:
        async with _loaded_pilot(ctx, (120, 30)) as (_app, view, pilot):
            view.query_one("#btn-config-check", Button).press()
            await settle(pilot, lambda: view._last_config_check == "config check: OK")
            assert "config check: OK" in _text(view.query_one("#config-check-result", Static))
            assert calls and not calls[0].exists()

            def err_check(root: Path | str, config_path: Path | str, timeout: float = 30.0) -> ActionResult:
                assert Path(config_path).is_file()
                calls.append(Path(config_path))
                return ActionResult(
                    ok=False,
                    message="invalid",
                    data={"ok": False, "errors": [{"path": "server.bogus", "message": "not a server option"}]},
                )

            monkeypatch.setattr(launch_mod, "run_config_check", err_check)
            view.check_config(in_thread=True)
            await settle(pilot, lambda: "server.bogus: not a server option" in view._last_config_check)
            assert "server.bogus" in _text(view.query_one("#config-check-result", Static))
            assert "not a server option" in _text(view.query_one("#config-check-result", Static))
            assert "server.bogus" in _text(view.query_one("#validation-errors", Static))
            assert not calls[-1].exists()

            monkeypatch.setattr(launch_mod, "run_config_check", lambda *a, **k: ActionResult.failure("binary missing", data=None))
            view.check_config(in_thread=False)
            assert "binary missing" in _text(view.query_one("#config-check-result", Static))

            view._working_profile.extra_cli = ["--bogus-flag"]
            monkeypatch.setattr(
                launch_mod,
                "run_config_check",
                lambda *a, **k: ActionResult.success(data={"ok": True, "errors": []}),
            )
            monkeypatch.setattr(
                launch_mod,
                "run_doctor",
                lambda *a, **k: ActionResult.success(data={"ok": False, "checks": [{"id": "arguments", "ok": False, "status": "fail", "message": "unrecognized flag --bogus-flag"}]}),
            )
            view.check_config(in_thread=False)
            assert "extra_cli" in _text(view.query_one("#config-check-result", Static))
            assert "unrecognized flag" in _text(view.query_one("#config-check-result", Static))

    asyncio.run(run())


def test_start_success_reuses_instances_without_leaks(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    inst = ctx.supervisor.get_instance("default")

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (_app, view, _pilot):
            assert view.start_profile(in_thread=False) is True
            assert inst.info.status == "running"
            assert inst.info.profile_id == "prof-a"
            assert ctx.instance_switches[-1] == "default"
            count_after_first = len(ctx.supervisor.list_instances())

            view.start_profile(in_thread=False)
            assert len(ctx.supervisor.list_instances()) == count_after_first

            prof_b = store.get("prof-b")
            assert prof_b is not None
            view.start_profile(profile=prof_b, in_thread=False)
            count_after_second_profile = len(ctx.supervisor.list_instances())
            assert count_after_second_profile == count_after_first + 1
            view.start_profile(profile=prof_b, in_thread=False)
            assert len(ctx.supervisor.list_instances()) == count_after_second_profile
            assert view.query_one("#start-status", Static).region.height == 1

    asyncio.run(run())


def test_failing_start_pushes_startup_error_modal_with_full_log(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    inst = ctx.supervisor.get_instance("default")
    log_path = tmp_path / "server-start.log"
    log_path.write_text("line A\nline B\n", encoding="utf-8")
    inst.info.log_file = str(log_path)

    def fake_start(profile: Any = None, mock: bool = False, detach: bool = False, **kwargs: Any) -> ActionResult:
        return ActionResult.failure("exit code 1\nline A\nline B\nfull traceback detail line C")

    monkeypatch.setattr(inst, "start", fake_start)
    switched_tabs: list[str] = []

    async def run() -> None:
        async with _loaded_pilot(ctx, (120, 30)) as (app, view, pilot):
            monkeypatch.setattr(app, "switch_tab", lambda name: switched_tabs.append(name), raising=False)
            view.query_one("#btn-start-profile", Button).press()
            await settle(
                pilot,
                lambda: isinstance(app.screen, StartupErrorModal)
                and app.screen.query_one("#startup-error-body").region.height >= 3
                and app.screen.query_one("#close", Button).region.height >= 3
                and app.screen.query_one("#close", Button).region.width >= 8
                and app.screen.query_one("#close", Button).region.y >= 0
                and app.screen.query_one("#close", Button).region.y
                + app.screen.query_one("#close", Button).region.height
                <= app.size.height,
            )
            modal = app.screen
            assert isinstance(modal, StartupErrorModal)
            err_area = modal.query_one("#startup-error-body")
            body = err_area.text
            assert "line A" in body and "line B" in body and "full traceback detail line C" in body
            assert str(log_path) in body
            assert len(ctx.notifications[-1]) < 60 and "line A" not in ctx.notifications[-1]

            close_btn = modal.query_one("#close", Button)
            assert str(close_btn.label) == "Close"

            modal.query_one("#open-logs", Button).press()
            await pilot.pause(0.1)
            assert switched_tabs == ["logs"]
            assert not isinstance(app.screen, StartupErrorModal)

    asyncio.run(run())


def test_apply_to_config_confirm_backup_and_real_config_untouched(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, tmp_root, orig_cfg, real_bytes = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)
    real_sha_before = hashlib.sha256(real_bytes).hexdigest() if real_bytes else None

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (app, view, pilot):
            view._apply_param_result("server", "host", "127.0.0.9")
            target = tmp_root / "basalt_config.json"
            view.query_one("#btn-apply-config", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, ConfirmModal)
            msg = _text(app.screen.query_one(".modal-message", Static))
            assert str(target) in msg and ".prev.json" in msg and "Restart" in msg
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: json.loads(target.read_text(encoding="utf-8")).get("server", {}).get("host") == "127.0.0.9")

            data = json.loads(target.read_text(encoding="utf-8"))
            assert len(data["models"]) == 2 and data["server"]["port"] == 8181
            backup = tmp_root / "basalt_config.prev.json"
            assert backup.is_file()
            assert json.loads(backup.read_text(encoding="utf-8")) == orig_cfg

            view._apply_param_result("server", "host", "127.0.0.10")
            view.apply_to_config(confirmed=True)
            await settle(pilot, lambda: json.loads(target.read_text(encoding="utf-8"))["server"]["host"] == "127.0.0.10")

    asyncio.run(run())
    if real_sha_before is not None:
        assert hashlib.sha256((basalt_root / "basalt_config.json").read_bytes()).hexdigest() == real_sha_before


def test_profile_crud_rename_import_export_and_delete_last(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (app, view, pilot):
            opt_list = view.query_one("#profile-list", OptionList)
            assert opt_list.option_count == 2

            view.query_one("#btn-prof-new", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, TextPromptModal)
            app.screen.query_one("#prompt-input", Input).value = "Gamma Env"
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: view._active_profile_id == "gamma-env" and opt_list.option_count == 3)
            assert store.get("gamma-env") is not None

            await pilot.press("f2")
            await pilot.pause(0.1)
            assert isinstance(app.screen, TextPromptModal)
            app.screen.query_one("#prompt-input", Input).value = "Gamma Renamed"
            app.screen.query_one("#confirm", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile.name == "Gamma Renamed"
            view.save_profile()
            await settle(pilot, lambda: (store.get("gamma-env") is not None and store.get("gamma-env").name == "Gamma Renamed"))

            view.query_one("#btn-prof-dup", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, TextPromptModal)
            app.screen.query_one("#prompt-input", Input).value = "Gamma Copy"
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: store.get("gamma-copy") is not None and view._active_profile_id == "gamma-copy")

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
            await settle(pilot, lambda: opt_list.option_count == 5)
            imported_id = view._active_profile_id
            assert imported_id and imported_id not in ("gamma-copy", "prof-a", "prof-b", "gamma-env")

            view.query_one("#btn-prof-del", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, ConfirmModal)
            app.screen.query_one("#confirm", Button).press()
            await settle(pilot, lambda: store.get(imported_id) is None and opt_list.option_count == 4)

            for expected_count in (3, 2, 1, 0):
                view.delete_profile(confirmed=True)
                await settle(pilot, lambda c=expected_count: len(view._profiles) == c)
            assert view._working_profile is None
            assert store.list(seed=False) == []
            assert "(no profile selected)" in _text(view.query_one("#working-title", Static))

    asyncio.run(run())


def test_add_and_remove_model_recipe_and_cli_controls(tmp_path: Path, basalt_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, _store, _tmp_root, _orig, _real = _write_profile_fixtures(tmp_path, basalt_root, monkeypatch)

    async def run() -> None:
        async with _loaded_pilot(ctx, (140, 38)) as (app, view, pilot):
            view.set_layer("models")
            view.query_one("#btn-add-model-recipe", Button).press()
            await settle(pilot, lambda: isinstance(app.screen, FormModal))
            app.screen.query_one("#field-model", Input).value = str(tmp_path / "extra.basalt")
            app.screen.query_one("#field-alias", Input).value = "extra-one"
            app.screen.query_one("#submit", Button).press()
            await pilot.pause(0.15)
            assert view._working_profile is not None and len(view._working_profile.models) == 3
            added = view._working_profile.models[-1]
            assert added.alias == "extra-one" and added.arch and added.family_id

            view.query_one("#btn-remove-recipe", Button).press()
            await pilot.pause(0.1)
            assert isinstance(app.screen, ConfirmModal)
            app.screen.query_one("#confirm", Button).press()
            await pilot.pause(0.15)
            assert len(view._working_profile.models) == 2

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
            assert isinstance(app.screen, TextPromptModal)
            assert view._working_profile.extra_cli == []
            app.screen.dismiss(None)
            await pilot.pause(0.05)

            view.query_one("#cli-extra", Button).press()
            await pilot.pause(0.1)
            app.screen.query_one("#prompt-input", Input).value = '--foo bar "hello world"'
            app.screen.query_one("#confirm", Button).press()
            await pilot.pause(0.1)
            assert view._working_profile.extra_cli == ["--foo", "bar", "hello world"]

            view.query_one("#cli-mock", Button).press()
            await pilot.pause(0.05)
            assert view._working_profile.mock_engine is True

    asyncio.run(run())
