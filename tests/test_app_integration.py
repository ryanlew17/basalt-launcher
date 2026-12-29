from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Button, ContentSwitcher, DataTable, Input, Select, Static, Tabs

from basalt_launcher import app as app_module
from basalt_launcher.app import BasaltLauncherApp
from basalt_launcher.modals import ChoiceModal, HelpModal
from basalt_launcher.profiles import ProfileStore
from basalt_launcher.types import ActionResult
from basalt_launcher.widgets import StatusBadge


def make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BasaltLauncherApp:
    root = tmp_path / "basalt-test-root"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    cfg = root / "basalt_config.json"
    cfg.write_text('{"version": 2, "server": {"port": 18099}, "models": [{"model": "C:/m/a.basalt", "alias": "a"}]}', encoding="ascii")
    monkeypatch.setattr(app_module, "InstanceSupervisor", lambda root, data_dir=None, api_key=None: _fake_sup(root))
    app = BasaltLauncherApp(root=root, instance_id=None, api_key=None)
    app.animation_level = "none"
    app.profile_store = ProfileStore(directory=tmp_path / "test-profiles")
    monkeypatch.setattr(app_module.paths, "load_settings", lambda: {})
    monkeypatch.setattr(app_module.paths, "save_settings", lambda d: None)
    return app


def _fake_sup(root):
    from basalt_launcher.testing import FakeSupervisor

    return FakeSupervisor(root)


async def settle(pilot, predicate, timeout: float = 3.0) -> bool:
    for _ in range(int(timeout / 0.05)):
        await pilot.pause(0.05)
        if predicate():
            return True
    return bool(predicate())


@pytest.fixture(autouse=True)
def offline_doctor(monkeypatch: pytest.MonkeyPatch) -> None:
    ok = lambda *a, **k: ActionResult.success(data={"ok": True, "checks": [], "errors": []}, message="ok")
    monkeypatch.setattr("basalt_launcher.screens.system.run_doctor", ok, raising=False)
    monkeypatch.setattr("basalt_launcher.screens.system.run_config_check", ok, raising=False)
    monkeypatch.setattr("basalt_launcher.screens.system.check_config_text", ok, raising=False)


def test_app_header_layout_and_six_tabs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = make_app(tmp_path, monkeypatch)
        async with app.run_test(size=(140, 38)) as pilot:
            await pilot.pause(0.2)
            header = app.query_one("#header-main")
            nav = app.query_one("#nav-tabs", Tabs)
            switcher = app.query_one("#main-switcher", ContentSwitcher)
            keybar = app.query_one("#keybar", Static)
            # Header row above tabs row, switcher below tabs, keybar last; no overlap
            assert header.region.y == 0
            assert nav.region.y == header.region.bottom
            assert nav.region.height == 2
            assert switcher.region.y >= nav.region.bottom
            assert keybar.region.bottom == app.size.height
            assert switcher.region.bottom <= keybar.region.y
            # Default instance selected (not bounced to All instances by async Select.Changed)
            assert app.current_instance_id == "default"
            assert app.query_one("#global-instance-select", Select).value == "default"
            assert app.focused is not None and (app.focused.id != "requests-table" or app.active_view_id == "view-requests")

            for short, vid in [("models", "view-models"), ("launch", "view-launch"), ("requests", "view-requests"), ("logs", "view-logs"), ("system", "view-system"), ("dashboard", "view-dashboard")]:
                app.switch_tab(short)
                assert await settle(pilot, lambda vid=vid: switcher.current == vid and app.focused is not None and (app.query_one(f"#{vid}") is app.focused or app.query_one(f"#{vid}") in app.focused.ancestors_with_self))
                # Never focused on hidden requests-table while on another tab
                if short != "requests":
                    assert not (app.focused and app.focused.id == "requests-table")

    asyncio.run(run())


def test_view_key_routing_and_modal_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from basalt_launcher.screens.models import ModelsView

    calls: list[tuple[str, str]] = []

    async def run() -> None:
        app = make_app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause(0.15)
            # Stub handle_shortcut on live view instances
            mview = app.query_one("#view-models", ModelsView)
            def m_handle(key: str) -> bool:
                calls.append(("models", key))
                return True
            def m_hints():
                return [("l", "Load"), ("u", "Unload")]
            mview.handle_shortcut = m_handle  # type: ignore[method-assign]
            mview.key_hints = m_hints  # type: ignore[method-assign]

            app.switch_tab("models")
            await pilot.pause(0.15)
            mview.focus_default()
            await pilot.pause(0.05)
            app._update_keybar()
            assert "l Load" in str(app.query_one("#keybar").content)
            await pilot.press("l")
            assert ("models", "l") in calls

            # When modal open, letters do not reach underlying view
            calls.clear()
            app.action_show_help()
            assert await settle(pilot, lambda: isinstance(app.screen, HelpModal))
            close_btn = app.screen.query_one("#close", Button)
            assert close_btn.region.y + close_btn.region.height <= app.size.height
            await pilot.press("l")
            assert calls == []
            await pilot.press("escape")
            assert await settle(pilot, lambda: len(app.screen_stack) == 1)
            await pilot.pause(0.1)
            assert app.is_running

            # Input focus does not trigger letter shortcuts
            mview.handle_shortcut = lambda k: (calls.append(("input-test", k)) or False)  # type: ignore[method-assign]
            filt = mview.query_one("#model-filter", Input) if mview.query("#model-filter") else None
            if filt is not None:
                await pilot.pause(0.2)
                filt.focus()
                await pilot.pause(0.1)
                assert isinstance(app.focused, Input)
                calls.clear()
                await pilot.press("l")
                assert ("input-test", "l") not in calls

    asyncio.run(run())


def test_quit_choice_and_prompt_lab_palette_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = make_app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause(0.15)
            labels = [c[0] for c in app.get_system_commands(app.screen)]
            assert "Open Prompt Lab (test chat)" in labels
            assert "Run Benchmark (basalt-bench)" in labels

            app.supervisor.get_instance("default").info.status = "running"
            app.action_request_quit()
            assert await settle(pilot, lambda: isinstance(app.screen, ChoiceModal))
            await pilot.press("escape")
            assert await settle(pilot, lambda: len(app.screen_stack) == 1)
            assert app.is_running

    asyncio.run(run())
