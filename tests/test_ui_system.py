"""Pilot tests for SystemView and ConfigEditorModal."""

from __future__ import annotations

import functools
import time
import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Button, DataTable, Input, Static, TabbedContent, TextArea

from basalt_launcher.config_io import prev_config_path
from basalt_launcher.modals import ConfirmModal, FormModal, TextPromptModal
from basalt_launcher.screens import system as system_module
from basalt_launcher.screens.system import ConfigEditorModal, SystemView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ActionResult, ApiError

JSONC_TEXT = (
    "// user comment must survive\n"
    '{"version": 2, "server": {"port": 8080}, "models": [{"model": "m.gguf"}]}\n'
)


def make_doctor_payload(ok: bool = False) -> dict[str, Any]:
    checks = (
        [{"id": "driver", "status": "ok", "message": "driver ok"}]
        if ok
        else [
            {"id": "driver", "status": "ok", "message": "driver ok"},
            {"id": "disk", "status": "warn", "message": "low disk"},
        ]
    )
    return {
        "ok": ok,
        "driver": {"name": "620.01", "cuda": "13.3"},
        "gpus": [{"index": 0, "name": "RTX 5090", "arch": "12.0", "vram_mib": 32607}],
        "ram": {"total_mib": 65536, "available_mib": 32768},
        "disk": {
            "path": "E:/",
            "free_bytes": 100 * 1024**3,
            "total_bytes": 500 * 1024**3,
        },
        "python": {"version": "3.13.14", "executable": "py"},
        "checks": checks,
    }


def static_text(view: Any, selector: str) -> str:
    return str(view.query_one(selector, Static).content)


def async_test(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return wrapper


async def wait_until(pilot: Any, predicate: Any, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        try:
            if predicate():
                return True
        except Exception:
            pass
    return bool(predicate())


@pytest.fixture
def patched_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    root = tmp_path / "basalt_root"
    (root / "bin").mkdir(parents=True)
    cfg = root / "basalt_config.json"
    cfg.write_text(JSONC_TEXT, encoding="utf-8")

    ctx = FakeAppContext(root=root)
    ctx.supervisor.set_root(root)
    ctx.supervisor.get_instance().info.config_path = str(cfg)

    state: dict[str, Any] = {
        "root": root,
        "cfg": cfg,
        "doctor_payload": make_doctor_payload(ok=False),
        "cfg_check_ok": False,
        "check_calls": [],
        "text_problems": [],
    }

    def fake_doctor(
        r: Any,
        config_path: Any = None,
        extra_args: Any = None,
        timeout: float = 60.0,
    ) -> ActionResult:
        return ActionResult(ok=True, data=state["doctor_payload"], message="")

    def fake_cfg_check(r: Any, config_path: Any, timeout: float = 30.0) -> ActionResult:
        if state["cfg_check_ok"]:
            return ActionResult(ok=True, data={"ok": True, "errors": []}, message="Config is valid.")
        return ActionResult(
            ok=False,
            data={
                "ok": False,
                "errors": [{"path": "server.bogus", "message": "unknown option"}],
            },
            message="1 configuration error(s) found.",
        )

    def fake_check_text(r: Any, text: str, timeout: float = 30.0) -> ActionResult:
        state["check_calls"].append(text)
        if state["text_problems"]:
            return ActionResult(
                ok=False,
                data={"ok": False, "errors": list(state["text_problems"])},
                message="errors",
            )
        return ActionResult(ok=True, data={"ok": True, "errors": []}, message="Config is valid.")

    monkeypatch.setattr(system_module, "run_doctor", fake_doctor)
    monkeypatch.setattr(system_module, "run_config_check", fake_cfg_check)
    monkeypatch.setattr(system_module, "check_config_text", fake_check_text)
    state["ctx"] = ctx
    return state



@async_test
async def test_diagnostics_mount_and_manual_rerun(patched_env: dict[str, Any]) -> None:
    ctx = patched_env["ctx"]
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
        assert await wait_until(pilot, lambda: view.last_doctor_data is not None)
        assert await wait_until(pilot, lambda: view._doctor_running is False)
        hw = static_text(view, "#hardware-box")
        assert "RTX 5090" in hw
        assert "620.01" in hw
        assert "32.0 GiB" in hw
        table = view.query_one("#doctor-checks-table", DataTable)
        assert table.row_count == 2
        status = static_text(view, "#doctor-status")
        assert "1" in status and "issue" in status

        patched_env["doctor_payload"] = make_doctor_payload(ok=True)
        view.query_one("#btn-run-doctor", Button).press()
        assert await wait_until(pilot, lambda: view.last_doctor_data.get("ok") is True)
        assert await wait_until(
            pilot, lambda: "OK" in static_text(view, "#doctor-status")
        )
        assert "no problems" in static_text(view, "#doctor-status")
        assert table.row_count == 1



@async_test
async def test_config_check_box_updates(patched_env: dict[str, Any]) -> None:
    ctx = patched_env["ctx"]
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
        assert await wait_until(
            pilot, lambda: "server.bogus" in static_text(view, "#config-check-box")
        )
        patched_env["cfg_check_ok"] = True
        view.query_one("#btn-run-cfg-check", Button).press()
        assert await wait_until(
            pilot, lambda: static_text(view, "#config-check-box") == "Config check: OK"
        )



@async_test
async def test_config_file_tab_preserves_comments_and_restores_prev(
    patched_env: dict[str, Any],
) -> None:
    ctx = patched_env["ctx"]
    cfg: Path = patched_env["cfg"]
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
        tc = view.query_one("#system-tabs", TabbedContent)
        tc.active = "tab-config"
        await pilot.pause(0.1)
        assert tc.active == "tab-config"
        area = view.query_one("#config-text-view", TextArea)
        assert area.read_only is True
        assert "// user comment must survive" in area.text
        assert str(cfg) in static_text(view, "#config-path-label")

        prev = prev_config_path(cfg)
        backup_content = "// restored backup comment\n" + '{"version": 2, "models": []}\n'
        prev.write_text(backup_content, encoding="utf-8")
        view.reload_config_view()
        await pilot.pause(0.1)
        assert "no backup yet" not in static_text(view, "#config-backup-label")

        view.query_one("#btn-restore-prev", Button).press()
        assert await wait_until(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
        await pilot.press("y")
        assert await wait_until(
            pilot, lambda: cfg.read_text(encoding="utf-8") == backup_content
        )
        assert await wait_until(
            pilot, lambda: "// restored backup comment" in area.text
        )



@async_test
async def test_config_editor_local_save_and_invalid_block(
    tmp_path: Path, patched_env: dict[str, Any]
) -> None:
    cfg = tmp_path / "standalone_config.json"
    cfg.write_text(JSONC_TEXT, encoding="utf-8")
    ctx: FakeAppContext = patched_env["ctx"]

    async with HostApp(SystemView(), context=ctx).run_test(size=(120, 35)) as pilot:
        app = pilot.app
        modal = ConfigEditorModal(root=patched_env["root"], config_path=cfg, client=None)
        app.push_screen(modal)
        assert await wait_until(pilot, lambda: not modal.current_problems and "Loading" not in static_text(modal, "#editor-problems"))
        new_text = JSONC_TEXT + "\n// appended line\n"
        modal.query_one("#editor-text", TextArea).text = new_text
        assert await wait_until(
            pilot, lambda: new_text in patched_env["check_calls"] and modal.current_problems == []
        )
        await pilot.pause(0.1)
        save_btn = modal.query_one("#btn-editor-save", Button)
        assert save_btn.disabled is False
        save_btn.press()
        assert await wait_until(pilot, lambda: not isinstance(app.screen, ConfigEditorModal))
        assert cfg.read_text(encoding="utf-8") == new_text
        prev = prev_config_path(cfg)
        assert prev.exists()
        assert prev.read_text(encoding="utf-8") == JSONC_TEXT

        # Invalid edit must block saving and leave bytes unchanged.
        patched_env["text_problems"] = [{"path": "models", "message": "bad model entry"}]
        before_bytes = cfg.read_bytes()
        modal2 = ConfigEditorModal(root=patched_env["root"], config_path=cfg, client=None)
        app.push_screen(modal2)
        assert await wait_until(pilot, lambda: modal2._validation_seq >= 1)
        await pilot.pause(0.1)
        modal2.query_one("#editor-text", TextArea).text = JSONC_TEXT + "\n{broken"
        assert await wait_until(pilot, lambda: modal2.current_problems != [])
        assert await wait_until(
            pilot, lambda: modal2.query_one("#btn-editor-save", Button).disabled
        )
        prob_text = static_text(modal2, "#editor-problems")
        assert "models: bad model entry" in prob_text
        modal2.save_config()
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, ConfigEditorModal)
        assert cfg.read_bytes() == before_bytes



@async_test
async def test_config_editor_api_save_and_conflict(
    patched_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx: FakeAppContext = patched_env["ctx"]
    fake = ctx.current_client()
    fake.config_text = JSONC_TEXT
    fake.config_revision = "rev-1"

    async with HostApp(SystemView(), context=ctx).run_test(size=(120, 35)) as pilot:
        app = pilot.app
        modal = ConfigEditorModal(
            root=patched_env["root"],
            config_path=patched_env["cfg"],
            client=fake,
        )
        app.push_screen(modal)
        assert await wait_until(
            pilot,
            lambda: modal.query_one("#editor-text", TextArea).text == JSONC_TEXT
            and "Loading" not in static_text(modal, "#editor-problems"),
        )
        updated = JSONC_TEXT + "\n// via api\n"
        modal.query_one("#editor-text", TextArea).text = updated
        await pilot.pause(0.2)
        modal.query_one("#btn-editor-save", Button).press()
        assert await wait_until(pilot, lambda: not isinstance(app.screen, ConfigEditorModal))
        assert fake.called("config_save")
        assert fake.config_text == updated

        # 409 conflict: first save raises 409, confirm modal appears, keep local edits.
        modal2 = ConfigEditorModal(
            root=patched_env["root"],
            config_path=patched_env["cfg"],
            client=fake,
        )
        app.push_screen(modal2)
        assert await wait_until(
            pilot,
            lambda: modal2.query_one("#editor-text", TextArea).text == updated
            and "Loading" not in static_text(modal2, "#editor-problems"),
        )
        orig_save = fake.config_save
        attempts = {"n": 0}

        def flaky_save(text: str, revision: Any = None) -> Any:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ApiError("config changed on disk", status=409)
            return orig_save(text, revision)

        monkeypatch.setattr(fake, "config_save", flaky_save)
        conflict_text = updated + "// local conflict edit\n"
        modal2.query_one("#editor-text", TextArea).text = conflict_text
        await pilot.pause(0.2)
        modal2.save_config()
        assert await wait_until(pilot, lambda: isinstance(app.screen, ConfirmModal))
        # Editor modal underneath was not dismissed and kept the local text.
        assert modal2 in app.screen_stack
        assert modal2.query_one("#editor-text", TextArea).text == conflict_text
        await pilot.press("n")
        assert await wait_until(pilot, lambda: app.screen is modal2)
        assert modal2.query_one("#editor-text", TextArea).text == conflict_text
        assert "conflict" in static_text(modal2, "#editor-problems").lower()

        modal2.save_config()
        assert await wait_until(pilot, lambda: not isinstance(app.screen, ConfigEditorModal))
        assert attempts["n"] == 2



@async_test
async def test_instances_and_root_tab_actions(patched_env: dict[str, Any]) -> None:
    ctx: FakeAppContext = patched_env["ctx"]
    ctx.supervisor.create_instance("Secondary", port=8085, instance_id="second")
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
        app = pilot.app
        tc = view.query_one("#system-tabs", TabbedContent)
        tc.active = "tab-instances"
        await pilot.pause(0.1)

        table = view.query_one("#instances-table", DataTable)
        assert table.row_count == 2
        table.move_cursor(row=1)
        await pilot.pause(0.05)
        view.query_one("#btn-inst-use", Button).press()
        assert await wait_until(pilot, lambda: "second" in ctx.instance_switches)
        assert ctx.current_instance_id == "second"

        view.query_one("#btn-inst-new", Button).press()
        assert await wait_until(pilot, lambda: isinstance(app.screen, FormModal))
        app.screen.query_one("#field-name", Input).value = "Third Instance"
        app.screen.query_one("#field-port", Input).value = "8099"
        app.screen.query_one("#submit", Button).press()
        assert await wait_until(pilot, lambda: not isinstance(app.screen, FormModal))
        ids = [i.instance_id for i in ctx.supervisor.list_instances()]
        assert "third-instance" in ids

        new_root = patched_env["root"].parent / "new_root"
        (new_root / "bin").mkdir(parents=True)
        (new_root / "bin" / "basalt.exe").write_text("fake", encoding="ascii")
        view.query_one("#btn-root-change", Button).press()
        assert await wait_until(pilot, lambda: isinstance(app.screen, TextPromptModal))
        app.screen.query_one("#prompt-input", Input).value = str(new_root)
        app.screen.query_one("#confirm", Button).press()
        assert await wait_until(pilot, lambda: ctx.root == new_root)
        assert new_root in ctx.root_switches
        assert ctx.supervisor.root == new_root


@pytest.mark.parametrize("size", [(80, 24), (120, 35)])

@async_test
async def test_responsive_mount_and_tabs(patched_env: dict[str, Any], size: tuple[int, int]) -> None:
    ctx: FakeAppContext = patched_env["ctx"]
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=size) as pilot:
        assert await wait_until(pilot, lambda: view.last_doctor_data is not None)
        tc = view.query_one("#system-tabs", TabbedContent)
        for pane in ("tab-diagnostics", "tab-config", "tab-instances"):
            tc.active = pane
            await pilot.pause(0.05)
            assert tc.active == pane
        tc.active = "tab-diagnostics"
        await pilot.pause(0.05)
        assert "system-view" in view.classes


def assert_on_screen(widget: Any, screen_height: int, min_width: int = 8) -> None:
    r = widget.region
    assert r.width >= min_width, f"{widget.id} width {r.width} < {min_width}"
    assert r.height >= 1
    assert r.y >= 0
    assert r.y + r.height <= screen_height


@pytest.mark.parametrize("size", [(140, 38), (120, 30)])
@async_test
async def test_diagnostics_geometry_and_sparse_hardware(
    patched_env: dict[str, Any], size: tuple[int, int]
) -> None:
    payload = make_doctor_payload(ok=False)
    payload.pop("python", None)
    payload.pop("cuda", None)
    base_checks = payload["checks"]
    payload["checks"] = [
        {"id": f"check_{i}", "status": base_checks[i % 2]["status"], "message": f"message {i}"}
        for i in range(14)
    ]
    patched_env["doctor_payload"] = payload
    ctx = patched_env["ctx"]
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=size) as pilot:
        assert await wait_until(pilot, lambda: view.last_doctor_data is not None)
        assert await wait_until(pilot, lambda: not view._doctor_running)
        hw = static_text(view, "#hardware-box")
        assert "RTX 5090" in hw
        assert "620.01" in hw
        assert "unknown at unknown" not in hw
        assert "cuBLAS: unknown" not in hw
        assert "Python:" not in hw

        table = view.query_one("#doctor-checks-table", DataTable)
        assert table.row_count == 14
        assert table.region.height >= 8
        assert table.region.y + table.region.height <= pilot.app.size.height
        for bid in ("#btn-run-doctor", "#btn-run-cfg-check", "#btn-edit-config"):
            assert_on_screen(view.query_one(bid, Button), pilot.app.size.height)

        tc = view.query_one("#system-tabs", TabbedContent)
        tc.active = "tab-instances"
        await pilot.pause(0.15)
        inst_table = view.query_one("#instances-table", DataTable)
        assert inst_table.region.height >= 6
        assert inst_table.row_count >= 1
        for bid in ("#btn-inst-new", "#btn-inst-start", "#btn-inst-stop", "#btn-inst-use", "#btn-inst-remove", "#btn-root-change"):
            assert_on_screen(view.query_one(bid, Button), pilot.app.size.height)
        root_label = view.query_one("#sys-root-label", Static)
        assert_on_screen(root_label, pilot.app.size.height)
        inst_table.move_cursor(row=0)
        await pilot.pause(0.05)
        view.query_one("#btn-inst-use", Button).press()
        assert await wait_until(pilot, lambda: len(ctx.instance_switches) >= 1)
        first_iid = ctx.instance_switches[-1]
        assert first_iid in [i.instance_id for i in ctx.supervisor.list_instances()]


@async_test
async def test_shortcuts_focus_and_inactive_activation(
    patched_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = patched_env["ctx"]
    view = SystemView()
    view.set_active(False)
    async with HostApp(view, context=ctx).run_test(size=(140, 38)) as pilot:
        await pilot.pause(0.25)
        assert view.last_doctor_data is None

        calls = {"doctor": 0}
        orig_doctor = view.run_doctor_check

        def counted_doctor() -> None:
            calls["doctor"] += 1
            orig_doctor()

        monkeypatch.setattr(view, "run_doctor_check", counted_doctor)
        assert view.handle_shortcut("d") is True
        assert calls["doctor"] == 1
        assert view.handle_shortcut("r") is True
        assert view.handle_shortcut("z") is False
        hints = dict(view.key_hints())
        assert "d" in hints and "r" in hints

        view.set_active(True)
        assert await wait_until(pilot, lambda: view.last_doctor_data is not None)

        tc = view.query_one("#system-tabs", TabbedContent)
        view.focus_default()
        await pilot.pause(0.05)
        assert pilot.app.focused is view.query_one("#doctor-checks-table", DataTable)
        tc.active = "tab-config"
        await pilot.pause(0.05)
        view.focus_default()
        await pilot.pause(0.05)
        assert pilot.app.focused is view.query_one("#config-text-view", TextArea)
        tc.active = "tab-instances"
        await pilot.pause(0.05)
        view.focus_default()
        await pilot.pause(0.05)
        assert pilot.app.focused is view.query_one("#instances-table", DataTable)


@pytest.mark.parametrize("size", [(140, 38), (120, 30)])
@async_test
async def test_config_editor_button_geometry_and_non_overlap(
    patched_env: dict[str, Any], size: tuple[int, int]
) -> None:
    ctx = patched_env["ctx"]
    cfg: Path = patched_env["cfg"]
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=size) as pilot:
        app = pilot.app
        modal = ConfigEditorModal(root=patched_env["root"], config_path=cfg, client=None, local_only=True)
        app.push_screen(modal)
        assert await wait_until(pilot, lambda: "// user comment" in modal.query_one("#editor-text", TextArea).text)
        assert await wait_until(pilot, lambda: modal._validated_text == modal.query_one("#editor-text", TextArea).text)
        assert str(cfg.resolve()) in static_text(modal, "#editor-title")

        area = modal.query_one("#editor-text", TextArea)
        problems = modal.query_one("#editor-problems", Static)
        assert area.region.height >= 4
        assert problems.region.y >= area.region.y + area.region.height
        buttons = [
            modal.query_one("#btn-editor-validate", Button),
            modal.query_one("#btn-editor-save", Button),
            modal.query_one("#btn-editor-cancel", Button),
        ]
        for btn in buttons:
            assert_on_screen(btn, app.size.height)
            assert btn.region.y >= problems.region.y
            assert btn.region.y >= area.region.y + area.region.height
        assert problems.region.y + problems.region.height <= min(b.region.y for b in buttons)


@async_test
async def test_config_editor_opened_from_view_buttons(patched_env: dict[str, Any]) -> None:
    ctx = patched_env["ctx"]
    cfg: Path = patched_env["cfg"]
    view = SystemView()
    async with HostApp(view, context=ctx).run_test(size=(140, 38)) as pilot:
        app = pilot.app
        tc = view.query_one("#system-tabs", TabbedContent)
        tc.active = "tab-config"
        await pilot.pause(0.1)
        view.query_one("#btn-open-cfg-editor", Button).press()
        assert await wait_until(pilot, lambda: isinstance(app.screen, ConfigEditorModal))
        local_modal = app.screen
        assert isinstance(local_modal, ConfigEditorModal)
        assert local_modal._use_local is True
        assert local_modal._display_file == str(cfg.resolve())
        local_modal.action_cancel()
        assert await wait_until(pilot, lambda: not isinstance(app.screen, ConfigEditorModal))

        assert await wait_until(pilot, lambda: not view.query_one("#btn-edit-server-cfg", Button).disabled)
        view.query_one("#btn-edit-server-cfg", Button).press()
        assert await wait_until(pilot, lambda: isinstance(app.screen, ConfigEditorModal))
        api_modal = app.screen
        assert isinstance(api_modal, ConfigEditorModal)
        assert api_modal._use_local is False
        expected_file = str(ctx.current_client().config_read()["file"])
        assert await wait_until(pilot, lambda: expected_file in static_text(api_modal, "#editor-title"))
        api_modal.action_cancel()
        assert await wait_until(pilot, lambda: not isinstance(app.screen, ConfigEditorModal))
