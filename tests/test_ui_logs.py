from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable

from textual.widgets import Button, Checkbox, Input, RichLog, Select, Static

from basalt_launcher import paths
from basalt_launcher.screens.logs import LogsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ApiError
from basalt_launcher.widgets import StatusBadge

BUTTON_IDS = ["#btn-follow", "#btn-pause", "#btn-wrap", "#btn-export", "#btn-clear-view"]


async def settle(pilot, predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await pilot.pause(0.05)
    return bool(predicate())


def _entry_lines(view: LogsView) -> list[str]:
    return [line for line in view.visible_lines if not line.startswith("---")]


def test_logs_geometry_compact_and_wide() -> None:
    async def run() -> None:
        for size, min_log_h in (((120, 30), 15), ((140, 38), 20)):
            ctx = FakeAppContext()
            app = HostApp(LogsView(), context=ctx)
            async with app.run_test(size=size) as pilot:
                view = app.query_one(LogsView)
                assert view.has_class("logs-view")
                await settle(pilot, lambda: len(view.visible_lines) >= 4)

                log_w = view.query_one("#log-view", RichLog)
                r = log_w.region
                assert r.height >= min_log_h, f"log height {r.height} too small at {size}"
                assert r.width >= size[0] - 2
                assert r.y + r.height <= app.size.height
                assert r.y + r.height == app.size.height

                for sel_id in ("#log-mode", "#log-level", "#log-source"):
                    sw = view.query_one(sel_id, Select)
                    assert sw.region.width >= 14, f"{sel_id} width {sw.region.width}"
                    assert sw.region.height >= 1

                filt = view.query_one("#log-filter", Input)
                assert filt.region.width >= 20 and filt.region.height == 3

                prev_right = 0
                expected_labels = ["Follow", "Pause", "Wrap", "Export", "Clear"]
                for bid, label in zip(BUTTON_IDS, expected_labels):
                    bw = view.query_one(bid, Button)
                    br = bw.region
                    assert bw.display and bw.visible
                    assert 0 <= br.y and br.y + br.height <= app.size.height
                    assert br.width >= 8, f"{bid} too narrow: {br.width}"
                    assert br.x >= prev_right, f"{bid} overlaps previous control"
                    prev_right = br.x + br.width
                    assert str(bw.label) == label

                note = view.query_one("#log-status-note", Static)
                assert note.region.width >= 10
                badge = view.query_one("#log-state", StatusBadge)
                assert badge.region.width >= 5 and badge.region.height == 1

            assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_native_mode_default_and_clean_format() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(_entry_lines(view)) >= 4), view.visible_lines

            text = "\n".join(view.visible_lines)
            assert "legend" in text and "ready" in text
            assert "[WARN] [srv] GPU 0 VRAM close to reserve" in text
            assert "[ERROR] [srv] queue full refused request" in text
            assert "weights 16041586352" not in text

            for line in _entry_lines(view):
                assert re.match(r"^\d{2}:\d{2}:\d{2} \[(INFO|WARN|ERROR)\] \[(srv|eng)\] .+", line), line

            err_items = [e for e in view._all_entries if e.get("lvl") == "error"]
            assert err_items
            rich_err = view._rich_entry(err_items[0], view._plain_entry(err_items[0]))
            assert "#ff6b6b" in str(rich_err.spans)
            rich_info = view._rich_entry({"lvl": "info", "src": "srv", "t": time.time(), "msg": "hi"}, "x")
            assert not any("#ff6b6b" in str(s.style) for s in rich_info.spans)

            client = ctx.current_client()
            assert client.called("logs") or client.called("iter_log_stream")
            assert not client.closed

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_verbose_mode_dedup_and_back() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)
            assert not any("weights 16041586352" in line for line in view.visible_lines)

            view.query_one("#log-mode", Select).value = "verbose"
            ok = await settle(pilot, lambda: any("weights 16041586352" in line for line in view.visible_lines))
            assert ok
            await pilot.pause(0.2)
            count = sum(1 for line in view.visible_lines if "weights 16041586352" in line)
            assert count == 1, f"Expected 1 deduped weights line, got {count}"

            view.query_one("#log-mode", Select).value = "native"
            ok = await settle(pilot, lambda: not any("weights 16041586352" in line for line in view.visible_lines))
            assert ok

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_level_source_keyword_and_regex_filters() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)

            view.query_one("#log-level", Select).value = "warn"
            await pilot.pause(0.1)
            lines = _entry_lines(view)
            assert lines and all("[WARN]" in line or "[ERROR]" in line for line in lines)

            view.query_one("#log-level", Select).value = "all"
            view.query_one("#log-mode", Select).value = "verbose"
            view.query_one("#log-source", Select).value = "eng"
            await pilot.pause(0.15)
            lines = _entry_lines(view)
            assert lines and all("[eng]" in line for line in lines)
            assert all("[srv]" not in line for line in lines)

            view.query_one("#log-source", Select).value = "all"
            view.query_one("#log-mode", Select).value = "native"
            view.query_one("#log-filter", Input).value = "VRAM"
            await pilot.pause(0.1)
            lines = _entry_lines(view)
            assert lines and all("VRAM" in line for line in lines)

            view._apply_log_frame(
                {
                    "lines": [{"id": 500, "t": time.time(), "src": "srv", "lvl": "info", "msg": "loaded weights in 3.2s"}],
                    "next": 500,
                    "instance_id": "fake",
                    "reset": False,
                    "dropped": False,
                }
            )
            view.query_one("#log-regex", Checkbox).value = True
            view.query_one("#log-filter", Input).value = "loaded.*"
            await pilot.pause(0.15)
            lines = _entry_lines(view)
            assert lines and all(re.search(r"loaded.*", line) for line in lines)

            view.query_one("#log-filter", Input).value = "["
            await pilot.pause(0.15)
            assert view.filter_error
            note = str(view.query_one("#log-status-note", Static).content)
            assert "Invalid regex" in note
            assert app.is_running

            view.query_one("#log-regex", Checkbox).value = False
            view.query_one("#log-filter", Input).value = ""
            await pilot.pause(0.15)
            assert view.filter_error == ""
            assert len(_entry_lines(view)) >= 4

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_pause_follow_scroll_and_reset_banners() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)

            await pilot.click("#btn-pause")
            await pilot.pause(0.05)
            assert view.paused_render is True
            assert view.status_text == "PAUSED"
            assert "PAUSED" in str(view.query_one("#log-state", StatusBadge).content)

            before = list(view.visible_lines)
            view._apply_log_frame(
                {
                    "lines": [{"id": 700, "t": time.time(), "src": "srv", "lvl": "info", "msg": "buffered while paused"}],
                    "next": 700,
                    "instance_id": "fake",
                    "reset": False,
                    "dropped": False,
                }
            )
            await pilot.pause(0.1)
            assert view.visible_lines == before
            assert any(e.get("id") == 700 for e in view._all_entries)

            assert view.handle_shortcut("p") is True
            await pilot.pause(0.1)
            assert view.paused_render is False
            assert view.status_text == "LIVE"
            assert any("buffered while paused" in line for line in view.visible_lines)

            view.follow = True
            view.on_mouse_scroll_up(object())
            await pilot.pause(0.05)
            assert view.follow is False
            assert view.status_text == "FOLLOW OFF"
            assert view.handle_shortcut("f") is True
            assert view.follow is True
            assert view.status_text == "LIVE"

            view._apply_log_frame(
                {
                    "lines": [{"id": 900, "t": time.time(), "src": "srv", "lvl": "info", "msg": "old instance line 900"}],
                    "next": 900,
                    "instance_id": "fake",
                    "reset": False,
                    "dropped": False,
                }
            )
            await pilot.pause(0.05)
            view._apply_log_frame(
                {
                    "lines": [{"id": 1, "t": time.time(), "src": "eng", "lvl": "err", "msg": "fresh instance restarted ok"}],
                    "next": 1,
                    "instance_id": "fake-restarted",
                    "reset": True,
                    "dropped": True,
                }
            )
            await pilot.pause(0.1)
            assert "--- log stream reset / server restarted ---" in view.visible_lines
            assert "--- some log lines were dropped ---" in view.visible_lines
            assert any("fresh instance restarted ok" in line and "[ERROR]" in line for line in view.visible_lines)
            assert not any("old instance line 900" in line for line in view.visible_lines)

            assert view.handle_shortcut("z") is False
            assert ("f", "Follow") in view.key_hints()

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_offline_fallback_recovery_and_clear_view() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        async with app.run_test(size=(120, 30)) as pilot:
            view = app.query_one(LogsView)
            assert await settle(pilot, lambda: len(_entry_lines(view)) >= 4)

            await pilot.click("#btn-clear-view")
            await pilot.pause(0.05)
            assert view.visible_lines == []

            ctx.current_client().fail_with = ApiError("down", status=0)
            view.refresh_data()
            ok = await settle(pilot, lambda: any(line.startswith("[boot]") for line in view.visible_lines))
            assert ok, f"Expected local boot fallback lines, got {view.visible_lines}"

            ctx.current_client().fail_with = None
            view.refresh_data()
            ok = await settle(
                pilot,
                lambda: any("queue full" in line for line in view.visible_lines)
                and not any(line.startswith("[boot]") for line in view.visible_lines),
            )
            assert ok, f"Expected recovered server lines without boot leftovers, got {view.visible_lines}"

        assert view._stream_thread is None or not view._stream_thread.is_alive()

    asyncio.run(run())


def test_logs_export_wrap_focus_active_and_thread_cleanup() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        app = HostApp(LogsView(), context=ctx)
        view_ref: list[LogsView] = []
        async with app.run_test(size=(140, 38)) as pilot:
            view = app.query_one(LogsView)
            view_ref.append(view)
            assert await settle(pilot, lambda: len(view.visible_lines) >= 4)

            view.focus_default()
            await pilot.pause(0.05)
            assert app.focused is view.query_one("#log-view", RichLog)

            assert view.handle_shortcut("/") is True
            await pilot.pause(0.05)
            assert app.focused is view.query_one("#log-filter", Input)

            view.query_one("#log-filter", Input).value = ""
            await pilot.click("#btn-wrap")
            await pilot.pause(0.35)
            log_w = view.query_one("#log-view", RichLog)
            assert log_w.wrap is True
            await pilot.click("#btn-wrap")
            await pilot.pause(0.05)
            assert log_w.wrap is False

            view.set_active(False)
            await pilot.pause(0.3)
            logs_calls = len(ctx.current_client().called("logs"))
            sse_calls = len(ctx.current_client().called("iter_log_stream"))
            await pilot.pause(0.3)
            assert len(ctx.current_client().called("logs")) == logs_calls
            assert len(ctx.current_client().called("iter_log_stream")) == sse_calls

            view.set_active(True)
            await pilot.pause(0.1)

            expected = list(view.visible_lines)
            assert view.handle_shortcut("E") is True
            path = view.last_export_path
            assert path is not None and path.is_file()
            assert path.parent == paths.data_dir() / "logs"
            exported = path.read_text(encoding="utf-8").splitlines()
            assert exported == expected
            assert any("Exported" in msg for msg in ctx.notifications)

        assert view_ref[0]._stream_thread is None or not view_ref[0]._stream_thread.is_alive()

    asyncio.run(run())
