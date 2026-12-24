from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable

from textual.widgets import Checkbox, Input, RichLog, Select, Static

from basalt_launcher import paths
from basalt_launcher.screens.logs import LogsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ApiError
from basalt_launcher.widgets import StatusBadge


async def settle(pilot, predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await pilot.pause(0.05)
    return bool(predicate())


def _entry_lines(view: LogsView) -> list[str]:
    return [line for line in view.visible_lines if not line.startswith("---")]


def test_logs_initial_ingestion() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            view = app.query_one(LogsView)
            assert view.has_class("logs-view")
            ok = await settle(pilot, lambda: len(view.visible_lines) >= 4)
            assert ok, f"Expected >=4 log lines, got {view.visible_lines}"
            assert any("[ERROR]" in line and "queue full" in line for line in view.visible_lines)
            assert any("[WARN ]" in line and "VRAM" in line for line in view.visible_lines)
            assert any("[eng]" in line for line in view.visible_lines)
            for line in _entry_lines(view):
                assert re.match(r"^\d{2}:\d{2}:\d{2} \[(INFO |WARN |ERROR)\] \[(srv|eng)\] .+", line), line
            client = ctx.current_client()
            assert client.called("logs") or client.called("iter_log_stream")

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_level_and_source_filters() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)

            view.query_one("#log-level", Select).value = "warn"
            await pilot.pause(0.1)
            lines = _entry_lines(view)
            assert len(lines) >= 2
            assert all("[WARN ]" in line or "[ERROR]" in line for line in lines)
            assert not any("[INFO ]" in line for line in lines)

            view.query_one("#log-source", Select).value = "eng"
            view.query_one("#log-level", Select).value = "all"
            await pilot.pause(0.1)
            lines = _entry_lines(view)
            assert lines and all("[eng]" in line for line in lines)
            assert not any("[srv]" in line for line in lines)

            view.query_one("#log-source", Select).value = "all"
            await pilot.pause(0.1)
            assert len(_entry_lines(view)) >= 4

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_keyword_and_regex_filters() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)

            view.query_one("#log-filter", Input).value = "VRAM"
            await pilot.pause(0.1)
            lines = _entry_lines(view)
            assert lines and all("VRAM" in line for line in lines)

            view.query_one("#log-regex", Checkbox).value = True
            view.query_one("#log-filter", Input).value = "loaded.*1800"
            await pilot.pause(0.1)
            lines = _entry_lines(view)
            assert lines and all(re.search("loaded.*1800", line) for line in lines)

            view.query_one("#log-filter", Input).value = "["
            await pilot.pause(0.1)
            assert view.filter_error
            note = str(view.query_one("#log-status-note", Static).content)
            assert "Invalid regex" in note
            assert app.is_running

            view.query_one("#log-regex", Checkbox).value = False
            view.query_one("#log-filter", Input).value = ""
            await pilot.pause(0.1)
            assert len(_entry_lines(view)) >= 4
            assert view.filter_error == ""

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_pause_buffering_and_reset_banner() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)
            before = list(view.visible_lines)

            await pilot.click("#btn-pause")
            await pilot.pause(0.05)
            assert view.paused_render is True
            assert "PAUSED" in view.status_text
            assert "PAUSED" in str(view.query_one("#log-state", StatusBadge).content)

            view._apply_log_frame(
                {
                    "lines": [{"id": 99, "t": time.time(), "src": "srv", "lvl": "info", "msg": "new during pause"}],
                    "next": 99,
                    "instance_id": "fake",
                    "reset": False,
                    "dropped": False,
                }
            )
            await pilot.pause(0.1)
            assert view.visible_lines == before
            assert any(e.get("id") == 99 and e.get("msg") == "new during pause" for e in view._all_entries)

            await pilot.click("#btn-pause")
            await pilot.pause(0.1)
            assert view.paused_render is False
            assert view.status_text == "LIVE"
            assert any("new during pause" in line for line in view.visible_lines)

            view._apply_log_frame(
                {
                    "lines": [{"id": 1, "t": time.time(), "src": "eng", "lvl": "err", "msg": "fresh instance restarted ok"}],
                    "next": 1,
                    "instance_id": "fake-instance-2",
                    "reset": True,
                    "dropped": False,
                }
            )
            await pilot.pause(0.1)
            assert "--- stream reset or server restart (new instance) ---" in view.visible_lines
            assert any("fresh instance restarted ok" in line and "[ERROR]" in line for line in view.visible_lines)

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_refresh_offline_fallback_and_recovery() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 35)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)
            client = ctx.current_client()

            await pilot.click("#btn-clear-view")
            await pilot.pause(0.05)
            assert view.visible_lines == []

            client.fail_with = ApiError("down", status=0)
            view.refresh_data()
            ok = await settle(pilot, lambda: any("fake launcher log" in line for line in view.visible_lines))
            assert ok, f"Expected local startup tail lines, got {view.visible_lines}"

            client.fail_with = None
            view.refresh_data()
            ok = await settle(
                pilot,
                lambda: any("listening on http" in line or "queue full" in line for line in view.visible_lines),
            )
            assert ok, f"Expected recovered server log lines, got {view.visible_lines}"

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_export_wrap_follow_and_clean_unmount() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        view_ref: list[LogsView] = []
        async with app.run_test(size=(120, 35)) as pilot:
            view = app.query_one(LogsView)
            view_ref.append(view)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)

            await pilot.click("#btn-wrap")
            await pilot.pause(0.05)
            log_widget = view.query_one("#log-view", RichLog)
            assert log_widget.wrap is True

            await pilot.click("#btn-follow")
            await pilot.pause(0.05)
            assert view.follow is False
            assert view.status_text == "FOLLOW OFF"
            view.toggle_follow()
            assert view.follow is True

            view.set_active(False)
            await pilot.pause(0.1)
            view.set_active(True)
            await pilot.pause(0.05)

            expected = list(view.visible_lines)
            await pilot.click("#btn-export")
            await pilot.pause(0.05)
            path = view.last_export_path
            assert path is not None and path.exists()
            assert path.parent == paths.data_dir() / "logs"
            exported = path.read_text(encoding="utf-8").splitlines()
            assert exported == expected
            assert any(str(path) in msg and "Exported" in msg for msg in ctx.notifications)

        thread = view_ref[0]._stream_thread
        assert thread is None or not thread.is_alive()

    asyncio.run(run())
