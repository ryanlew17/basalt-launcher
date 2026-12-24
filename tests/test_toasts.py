from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.widgets._toast import Toast, ToastHolder

import basalt_launcher.app as app_module
from basalt_launcher.app import BasaltLauncherApp
from basalt_launcher.profiles import ProfileStore
from basalt_launcher.testing import FakeSupervisor
from basalt_launcher.toasts import ModernToastRack


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BasaltLauncherApp:
    root = tmp_path / "basalt-root"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    cfg = root / "basalt_config.json"
    cfg.write_text(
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
    return BasaltLauncherApp(root=root, instance_id="default")


def _rack(app: BasaltLauncherApp) -> ModernToastRack:
    return app.screen.query_one(ModernToastRack)


async def _settle(pilot: Any, predicate: Any, timeout: float = 3.0) -> bool:
    for _ in range(int(timeout / 0.05)):
        await pilot.pause(0.05)
        try:
            if predicate():
                return True
        except Exception:
            pass
    return False


def test_toast_top_right_compact_and_markup_safe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = _make_app(tmp_path, monkeypatch)
        app.animation_level = "full"
        async with app.run_test(size=(150, 40), notifications=True) as pilot:
            await pilot.pause(0.2)
            before_regions = {
                wid: app.query_one(f"#{wid}").region
                for wid in ("header-main", "nav-tabs", "metrics-grid", "main-split", "bottom-bar", "keybar")
            }
            app.notify_info("Model [0] copied from [dev]", severity="information", title="Copied")
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 1)
            rack = _rack(app)
            t = app.screen.query_one(Toast)

            # Position: below 3-row header + 2-row nav, right aligned, clear of bottom bars.
            assert rack.region.y == 6
            assert t.region.y == 6
            assert t.region.right == app.size.width - 2
            assert t.region.right >= app.size.width - 6
            assert t.region.width >= 20 and t.region.width <= 58
            keybar_y = app.query_one("#keybar").region.y
            assert t.region.bottom < keybar_y

            # Brackets are literal text, not Rich markup.
            plain = t.render().plain
            assert "Model [0] copied from [dev]" in plain
            assert "Copied" in plain
            assert t.has_class("-information")

            # Non-docked overlay must not shift or shrink any main screen region.
            for wid, reg in before_regions.items():
                assert app.query_one(f"#{wid}").region == reg, f"region shifted for {wid}"
            # Areas outside the toast bubble stay clickable underneath (no full-width cover).
            btn_all = app.query_one("#btn-all-view")
            hit_w, _ = app.screen.get_widget_at(btn_all.region.x + 2, btn_all.region.y + 1)
            assert hit_w is btn_all or hit_w in list(btn_all.children) or btn_all in list(hit_w.ancestors)

            # Enter animation runs and settles at full opacity and zero vertical offset.
            await pilot.pause(0.45)
            assert abs(float(t.styles.opacity) - 1.0) < 1e-3
            assert t.offset.y == 0

    asyncio.run(run())


def test_toast_severities_and_exit_animation_on_expire(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = _make_app(tmp_path, monkeypatch)
        app.animation_level = "full"
        async with app.run_test(size=(150, 40), notifications=True) as pilot:
            await pilot.pause(0.2)
            app.notify("Warn [1] detail", title="Check", severity="warning", timeout=0.6)
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 1)
            toast = app.screen.query_one(Toast)
            assert toast.has_class("-warning")
            assert "Warn [1] detail" in toast.render().plain

            # While timeout > current time it is still mounted.
            await pilot.pause(0.2)
            assert len(app.screen.query(Toast)) == 1

            # Trigger expiry -> exit animation keeps toast briefly while fading, then removes holder.
            toast._expire()
            assert len(app.screen.query(Toast)) == 1
            assert len(app._notifications) == 0
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 0, timeout=2.0)
            await _settle(pilot, lambda: not list(app.screen.query(ToastHolder)), timeout=1.0)
            assert len(list(app.screen.query(ToastHolder))) == 0
            assert len(rack := list(app.screen.query(ModernToastRack))) == 1
            assert rack[0].display is False or len(list(rack[0].query(Toast))) == 0

    asyncio.run(run())


def test_toast_click_dismisses_with_animation_and_multiple_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = _make_app(tmp_path, monkeypatch)
        app.animation_level = "full"
        async with app.run_test(size=(150, 40), notifications=True) as pilot:
            await pilot.pause(0.2)
            main_before = app.query_one("#main-switcher").region
            for i in range(4):
                app.notify_info(f"Stack toast {i} [tag]")
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 4)
            await pilot.pause(0.4)
            toasts = list(app.screen.query(Toast))
            # Stacked vertically without overlap and main layout untouched.
            toasts.sort(key=lambda w: w.region.y)
            for a, b in zip(toasts, toasts[1:]):
                assert a.region.bottom <= b.region.y
            assert app.query_one("#main-switcher").region == main_before

            clicked_text = toasts[0].render().plain
            await pilot.click(Toast)
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 3, timeout=2.0)
            remaining_texts = [w.render().plain for w in app.screen.query(Toast)]
            assert all(clicked_text != rt for rt in remaining_texts)

    asyncio.run(run())


def test_toast_without_animations_still_appears_and_expires(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        app = _make_app(tmp_path, monkeypatch)
        app.animation_level = "none"
        async with app.run_test(size=(140, 36), notifications=True) as pilot:
            await pilot.pause(0.2)
            app.notify("Fast mode", severity="error", timeout=0.3, markup=False)
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 1)
            await pilot.pause(0.1)
            toast = app.screen.query_one(Toast)
            assert float(toast.styles.opacity) == 1.0
            assert toast.has_class("-error")
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 0, timeout=2.0)
            assert len(list(app.screen.query(Toast))) == 0

    asyncio.run(run())


def test_toast_over_modal_is_positioned_and_animated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from basalt_launcher.modals import ConfirmModal
    from textual.widgets._toast import ToastRack

    async def run() -> None:
        app = _make_app(tmp_path, monkeypatch)
        app.animation_level = "full"
        async with app.run_test(size=(150, 40), notifications=True) as pilot:
            await pilot.pause(0.2)
            app.push_screen(ConfirmModal("Confirm action?", "Proceed with this?"))
            await _settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
            app.notify_info("Modal toast [keep]", title="Heads up", timeout=5.0)
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 1)
            rack = app.screen.query_one(ToastRack)
            t = app.screen.query_one(Toast)
            assert rack.region.width < app.size.width // 2
            assert t.region.right == app.size.width - 2
            assert t.region.y == 6
            assert "[keep]" in t.render().plain
            await pilot.pause(0.35)
            assert abs(float(t.styles.opacity) - 1.0) < 1e-3
            t._expire()
            assert await _settle(pilot, lambda: len(app.screen.query(Toast)) == 0, timeout=2.0)

    asyncio.run(run())
