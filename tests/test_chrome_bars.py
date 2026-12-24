from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Button, Select, Static

import basalt_launcher.app as app_module
from basalt_launcher.app import BasaltLauncherApp
from basalt_launcher.testing import FakeSupervisor


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BasaltLauncherApp:
    root = tmp_path / "basalt-root"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    (root / "basalt_config.json").write_text(
        '{"version": 2, "server": {"port": 18099}, "models": [{"model": "C:/m/a.basalt", "alias": "a"}]}',
        encoding="ascii",
    )
    monkeypatch.setattr(
        app_module,
        "InstanceSupervisor",
        lambda root, data_dir=None, api_key=None: FakeSupervisor(root),
    )
    monkeypatch.setattr(app_module.paths, "load_settings", lambda: {})
    monkeypatch.setattr(app_module.paths, "save_settings", lambda d: None)
    app = BasaltLauncherApp(root=root, instance_id="default")
    app.animation_level = "none"
    return app


def test_header_items_share_baseline_row_and_group_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        for size in ((150, 40), (120, 30)):
            app = _make_app(tmp_path, monkeypatch)
            async with app.run_test(size=size) as pilot:
                await pilot.pause(0.3)
                app._schedule_header_tick()
                for _ in range(40):
                    await pilot.pause(0.05)
                    badge_txt = str(app.query_one("#global-status-badge").content)
                    if "Running" in badge_txt or "Stopped" in badge_txt:
                        break
                await pilot.pause(0.1)

                title = app.query_one("#app-title")
                ver = app.query_one("#header-version")
                root = app.query_one("#root-label")
                toks = app.query_one("#global-toks")
                badge = app.query_one("#global-status-badge")
                sel = app.query_one("#global-instance-select", Select)
                sel_label = sel.query_one("#label", Static)

                # Every single-line header element sits on row 1 (middle line of 3-row bar).
                for w in (title, ver, root, toks, badge):
                    assert w.region.height == 1, f"{w.id} height {w.region.height} at {size}"
                    assert w.region.y == 1, f"{w.id} y={w.region.y} not aligned on row 1 at {size}"
                # Instance Select spans all 3 rows, with its label text on row 1.
                assert sel.region.y == 0 and sel.region.height == 3
                assert sel_label.region.y == 1

                # Spatial grouping left-to-right: title + version | root | toks + status + select.
                assert title.region.right <= ver.region.x
                assert ver.region.right < root.region.x
                assert root.region.right <= sel.region.x
                assert badge.region.right < sel.region.x
                assert sel.region.right == app.size.width - 1
                if toks.region.width > 0:
                    assert root.region.right <= toks.region.x
                    assert toks.region.right <= badge.region.x

                # Status badge does not duplicate the port shown inside Select.
                badge_plain = str(badge.content)
                assert ":8080" not in badge_plain

    asyncio.run(run())


def test_bottom_toolbar_and_keybar_are_clearly_separated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        for size in ((150, 40), (120, 30)):
            app = _make_app(tmp_path, monkeypatch)
            async with app.run_test(size=size) as pilot:
                await pilot.pause(0.4)
                app.switch_tab("dashboard")
                await pilot.pause(0.3)
                bar = app.query_one("#bottom-bar")
                kb = app.query_one("#keybar", Static)
                assert bar.region.height == 4
                assert kb.region.height == 2
                assert kb.region.bottom == app.size.height

                # Keybar starts with a real solid divider line and has exactly 1 content row.
                assert kb.styles.border_top[0] == "solid"
                assert kb.size.height == 1

                btns = [b for b in bar.query(Button) if b.display]
                assert btns
                max_btn_bottom = max(b.region.bottom for b in btns)
                # At least one full spacer row between last button bottom border and divider row.
                assert kb.region.y - max_btn_bottom >= 1
                # Key chips row (kb.region.y + 1) is strictly below button rows by >= 2 rows.
                for b in btns:
                    assert b.region.bottom <= kb.region.y

                # App-level switcher sits directly above keybar without overlap.
                switcher = app.query_one("#main-switcher")
                assert switcher.region.bottom == kb.region.y
                assert bar.region.bottom <= kb.region.y

    asyncio.run(run())
