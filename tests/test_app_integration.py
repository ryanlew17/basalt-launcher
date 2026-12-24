from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import ContentSwitcher, Select, Static, Tab, Tabs

from basalt_launcher import app as app_module
from basalt_launcher.app import BasaltLauncherApp
from basalt_launcher.modals import ChoiceModal, HelpModal
from basalt_launcher.profiles import ProfileStore
from basalt_launcher.screens.dashboard import DashboardView
from basalt_launcher.screens.launch import LaunchView
from basalt_launcher.screens.logs import LogsView
from basalt_launcher.screens.models import ModelsView
from basalt_launcher.screens.requests import RequestsView
from basalt_launcher.screens.system import SystemView
from basalt_launcher.testing import FakeSupervisor
from basalt_launcher.widgets import StatusBadge


class AppTestSupervisor(FakeSupervisor):
    def __init__(self, root: Path | str, data_dir: Path | str | None = None, api_key: str | None = None) -> None:
        super().__init__(root, data_dir=data_dir, api_key=api_key)


def make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BasaltLauncherApp:
    root = tmp_path / "basalt-test-root"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    cfg = root / "basalt_config.json"
    cfg.write_text('{"version": 2, "server": {"port": 18099}, "models": [{"model": "C:/m/a.basalt", "alias": "a"}]}', encoding="ascii")
    monkeypatch.setattr(app_module, "InstanceSupervisor", lambda root, data_dir=None, api_key=None: AppTestSupervisor(root, data_dir=data_dir, api_key=api_key))
    app = BasaltLauncherApp(root=root, instance_id=None, api_key=None)
    app.animation_level = "none"
    store = ProfileStore(directory=tmp_path / "test-profiles")
    app.profile_store = store
    app.profile_store.list(seed=False)
    monkeypatch.setattr(app_module.paths, "load_settings", lambda: {})
    monkeypatch.setattr(app_module.paths, "save_settings", lambda d: None)
    return app


async def settle(pilot, predicate, timeout: float = 3.0) -> bool:
    for _ in range(int(timeout / 0.05)):
        await pilot.pause(0.05)
        if predicate():
            return True
    return bool(predicate())


def test_app_boots_and_switches_all_six_tabs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Patch doctor at module level before run so SystemView's mount auto-run is instant and offline.
    from basalt_launcher.types import ActionResult

    monkeypatch.setattr(
        "basalt_launcher.screens.system.run_doctor",
        lambda *a, **k: ActionResult.success(data={"ok": True, "checks": []}, message="ok"),
    )
    monkeypatch.setattr(
        "basalt_launcher.screens.system.run_config_check",
        lambda *a, **k: ActionResult.success(data={"ok": True, "errors": []}, message="ok"),
    )
    monkeypatch.setattr(
        "basalt_launcher.screens.system.check_config_text",
        lambda *a, **k: ActionResult.success(data={"ok": True, "errors": []}, message="ok"),
    )

    async def run_real() -> None:
        app = make_app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 35)) as pilot:
            assert app.query_one("#main-switcher", ContentSwitcher).current == "view-dashboard"
            expected = [
                ("models", "view-models", ModelsView),
                ("launch", "view-launch", LaunchView),
                ("requests", "view-requests", RequestsView),
                ("logs", "view-logs", LogsView),
                ("system", "view-system", SystemView),
                ("dashboard", "view-dashboard", DashboardView),
            ]
            for short, vid, cls in expected:
                app.switch_tab(short)
                await pilot.pause(0.05)
                assert app.query_one("#main-switcher", ContentSwitcher).current == vid
                assert isinstance(app.query_one(f"#{vid}"), cls)
            # Digit key binding non-priority works when not in input
            app.query_one("#view-dashboard").focus()
            await pilot.press("3")
            await pilot.pause(0.05)
            assert app.query_one("#main-switcher", ContentSwitcher).current == "view-launch"

    asyncio.run(run_real())


def test_app_context_services_and_instance_switching(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("basalt_launcher.screens.system.run_doctor", lambda *a, **k: ActionResult_ok())
    monkeypatch.setattr("basalt_launcher.screens.system.run_config_check", lambda *a, **k: ActionResult_ok())
    monkeypatch.setattr("basalt_launcher.screens.system.check_config_text", lambda *a, **k: ActionResult_ok())

    async def run() -> None:
        app = make_app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 35)) as pilot:
            assert isinstance(app.supervisor, FakeSupervisor)
            assert app.current_instance_id == "default"
            client = app.current_client()
            assert client.base_url.startswith("http://")
            real_basalt = Path("E:/Text_Generation/basalt-v0.11.0-windows-x64")
            assert app.family_catalog_for(real_basalt).get_family("Qwen4-35B-A3B") is not None
            assert app.flag_catalog_for(real_basalt).get("max-context") is not None
            app.switch_instance(None)
            await pilot.pause(0.05)
            assert app.current_instance_id is None
            assert app.query_one("#global-instance-select", Select).value == "__all__"
            app.switch_instance("default")
            await pilot.pause(0.05)
            assert app.current_instance_id == "default"

            # Command palette command source includes launcher commands
            cmds = app.get_system_commands(app.screen)
            labels = [c[0] for c in cmds]
            assert "Go to Models" in labels
            assert "Run Basalt doctor" in labels

            # Theme cycling works among registered themes
            before = app.theme
            app.action_cycle_theme()
            assert app.theme in app.available_themes
            app.theme = before

            # Copy works without raising
            app.copy_text("hello-from-basalt")
            await pilot.pause(0.05)

    asyncio.run(run())


def test_help_palette_and_quit_confirmation_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("basalt_launcher.screens.system.run_doctor", lambda *a, **k: ActionResult_ok())
    monkeypatch.setattr("basalt_launcher.screens.system.run_config_check", lambda *a, **k: ActionResult_ok())
    monkeypatch.setattr("basalt_launcher.screens.system.check_config_text", lambda *a, **k: ActionResult_ok())

    async def run() -> None:
        app = make_app(tmp_path, monkeypatch)
        async with app.run_test(size=(120, 35)) as pilot:
            app.action_show_help()
            assert await settle(pilot, lambda: isinstance(app.screen, HelpModal))
            await pilot.press("escape")
            assert await settle(pilot, lambda: len(app.screen_stack) == 1)
            await pilot.pause(0.15)

            # Fake instance is running -> q opens 3-choice modal
            app.supervisor.get_instance("default").info.status = "running"
            app.query_one("#view-dashboard").focus()
            await pilot.press("q")
            assert await settle(pilot, lambda: isinstance(app.screen, ChoiceModal))
            assert isinstance(app.screen, ChoiceModal)
            # Choose Cancel via Escape
            await pilot.press("escape")
            await pilot.pause(0.15)
            assert app.is_running

            # Palette open via Ctrl+K and close via Escape
            await pilot.press("ctrl+k")
            assert await settle(pilot, lambda: app.screen.__class__.__name__ == "CommandPalette")
            await pilot.press("escape")
            await pilot.pause(0.05)
            assert app.screen.__class__.__name__ != "CommandPalette"

    asyncio.run(run())


def test_compact_terminal_size_80x24(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("basalt_launcher.screens.system.run_doctor", lambda *a, **k: ActionResult_ok())
    monkeypatch.setattr("basalt_launcher.screens.system.run_config_check", lambda *a, **k: ActionResult_ok())
    monkeypatch.setattr("basalt_launcher.screens.system.check_config_text", lambda *a, **k: ActionResult_ok())

    async def run() -> None:
        app = make_app(tmp_path, monkeypatch)
        async with app.run_test(size=(80, 24)) as pilot:
            for short in ("dashboard", "models", "launch", "requests", "logs", "system"):
                app.switch_tab(short)
                await pilot.pause(0.05)
            assert app.query_one("#main-switcher", ContentSwitcher).current == "view-system"
            assert app.query_one("#global-status-badge", StatusBadge) is not None

    asyncio.run(run())


def ActionResult_ok():
    from basalt_launcher.types import ActionResult

    return ActionResult.success(data={"ok": True, "checks": [], "errors": []}, message="ok")
