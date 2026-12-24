from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from textual.screen import ModalScreen
from textual.widgets import DataTable, Input, Select, Static

from basalt_launcher.modals import ConfirmModal
from basalt_launcher.screens.requests import RequestDetailModal, RequestsView
from basalt_launcher.testing import FakeAppContext, HostApp
from basalt_launcher.types import ApiError


async def settle(pilot: Any, predicate: Callable[[], bool], timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await pilot.pause(0.05)
        try:
            if predicate():
                return True
        except Exception:
            pass
    await pilot.pause(0.05)
    try:
        return bool(predicate())
    except Exception:
        return False


def test_initial_load_and_detail_with_brackets() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        custom_detail = {
            "id": "req-001",
            "path": "/v1/chat/completions",
            "model": "claude-haiku-5.5",
            "state": "answering",
            "input": "User says: [red]not markup[/red] and [bold]bold[/bold]",
            "output": "Answer with [green]literal[/green] brackets",
            "reasoning": "[yellow]thinking[/yellow] about brackets",
            "usage": {"prompt_tokens": 12, "completion_tokens": 7},
            "timings": {"predicted_per_second": 42.0},
        }
        client.monitor_details["req-001"] = custom_detail
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3)
            summary = str(view.query_one("#req-summary", Static).content)
            assert "in flight" in summary
            assert "3 shown" in summary
            assert table.columns and len(table.columns) == 7

            assert await settle(
                pilot,
                lambda: view.selected_request_id == "req-001"
                and "Answer with [green]literal[/green] brackets" in view.current_detail_text,
            )
            assert "[red]not markup[/red]" in view.current_detail_text
            assert "[yellow]thinking[/yellow] about brackets" in view.current_detail_text
            detail_static = view.query_one("#request-detail-text", Static)
            assert detail_static.content == view.current_detail_text
            assert "[red]not markup[/red]" in str(detail_static.content)
            assert client.called("monitor")

    asyncio.run(run())


def test_filters_status_model_and_text() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            status_sel = view.query_one("#req-status-filter", Select)
            model_sel = view.query_one("#req-model-filter", Select)
            text_inp = view.query_one("#req-filter", Input)

            assert await settle(pilot, lambda: len(table.rows) == 3)
            assert status_sel.value == "all"
            assert model_sel.value == "__all__"

            status_sel.value = "errors"
            assert await settle(pilot, lambda: len(table.rows) == 1)
            assert [r["id"] for r in view._filtered_records()] == ["req-003"]

            status_sel.value = "active"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-001")

            status_sel.value = "all"
            assert await settle(pilot, lambda: len(table.rows) == 3)

            model_sel.value = "claude-haiku-5.5"
            assert await settle(pilot, lambda: len(table.rows) == 2)
            assert {r["id"] for r in view._filtered_records()} == {"req-001", "req-002"}

            # Selected model survives a monitor refresh and option rebuild.
            view.refresh_data()
            assert await settle(pilot, lambda: not view._fetching)
            await pilot.pause(0.05)
            assert model_sel.value == "claude-haiku-5.5"

            model_sel.value = "muse-glimmer"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-003")

            model_sel.value = "__all__"
            assert await settle(pilot, lambda: len(table.rows) == 3)

            text_inp.value = "req-002"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-002")

            text_inp.value = "invalid max_tokens"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-003")

            text_inp.value = ""
            assert await settle(pilot, lambda: len(table.rows) == 3)

    asyncio.run(run())


def test_detail_sections_thinking_tools_timings_raw() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            assert await settle(
                pilot,
                lambda: view.selected_request_id == "req-001" and "Explain KV cache" in view.current_detail_text,
            )
            detail_sel = view.query_one("#detail-view-select", Select)

            detail_sel.value = "thinking"
            assert await settle(pilot, lambda: "The user wants a simple explanation" in view.current_detail_text)

            detail_sel.value = "tools"
            assert await settle(pilot, lambda: "get_docs" in view.current_detail_text and "call_1" in view.current_detail_text)

            detail_sel.value = "timings"
            assert await settle(
                pilot,
                lambda: "50.2" in view.current_detail_text and "Wallclock" in view.current_detail_text,
            )

            detail_sel.value = "raw"
            assert await settle(pilot, lambda: '"timings"' in view.current_detail_text and '"usage"' in view.current_detail_text)
            parsed = json.loads(view.current_detail_text)
            assert parsed["id"] == "req-001"

            detail_sel.value = "read"
            assert await settle(
                pilot,
                lambda: "Explain KV cache" in view.current_detail_text and "KV cache quantization stores" in view.current_detail_text,
            )

    asyncio.run(run())


def test_answer_now_success_and_api_error() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: view.selected_request_id == "req-001" and len(table.rows) == 3)

            table.focus()
            await pilot.pause(0.05)
            await pilot.press("a")
            assert await settle(pilot, lambda: bool(client.called("answer_now")))
            call_args, _call_kwargs = client.called("answer_now")[0]
            assert call_args[0] == "req-001"
            assert await settle(pilot, lambda: any("Answer now sent for req-001" in n for n in ctx.notifications))

            orig_answer_now = client.answer_now
            fail_calls: list[Any] = []

            def failing_answer_now(*args: Any, **kwargs: Any) -> dict[str, Any]:
                fail_calls.append((args, kwargs))
                raise ApiError("not thinking", status=409)

            client.answer_now = failing_answer_now  # type: ignore[method-assign]
            assert orig_answer_now is not None

            await pilot.click("#btn-answer-now")
            assert await settle(pilot, lambda: len(fail_calls) == 1)
            assert await settle(pilot, lambda: any("not thinking" in n for n in ctx.notifications))
            assert not isinstance(app.screen, ModalScreen)
            assert len(table.rows) == 3

    asyncio.run(run())


def test_clear_monitor_confirm_and_cancel() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3)

            await pilot.click("#btn-clear-monitor")
            assert await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.press("escape")
            assert await settle(pilot, lambda: not isinstance(app.screen, ModalScreen))
            await pilot.pause(0.05)
            assert client.called("clear_monitor") == []
            assert len(table.rows) == 3

            await pilot.click("#btn-clear-monitor")
            assert await settle(pilot, lambda: isinstance(app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.press("y")
            assert await settle(pilot, lambda: bool(client.called("clear_monitor")))
            assert await settle(pilot, lambda: len(table.rows) == 1)
            assert [r["id"] for r in view._filtered_records()] == ["req-001"]
            assert "1 in flight" in str(view.query_one("#req-summary", Static).content)

    asyncio.run(run())


def test_row_selected_opens_modal_and_copy_binding() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3 and view.selected_request_id == "req-001")
            assert await settle(pilot, lambda: "Explain KV cache" in view.current_detail_text)

            table.focus()
            table.move_cursor(row=1)
            assert await settle(pilot, lambda: view.selected_request_id == "req-002")
            assert await settle(pilot, lambda: "Explain KV cache" in view.current_detail_text)

            await pilot.press("enter")
            assert await settle(pilot, lambda: isinstance(app.screen, RequestDetailModal))
            await pilot.pause(0.05)
            modal = app.screen
            assert isinstance(modal, RequestDetailModal)
            modal_text = str(modal.query_one("#req-modal-detail-text", Static).content)
            assert "Explain KV cache" in modal_text
            assert "KV cache quantization stores" in modal_text

            await pilot.press("escape")
            assert await settle(pilot, lambda: not isinstance(app.screen, ModalScreen))
            assert view.selected_request_id == "req-002"

            await pilot.press("y")
            assert ctx.copied_texts and ctx.copied_texts[-1] == view.current_detail_text
            assert ctx.copied_texts[-1] != ""

    asyncio.run(run())


def test_stale_detail_manual_refresh_and_set_active() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        orig_monitor = client.monitor

        def wrapped_monitor(request_id: str | None = None) -> dict[str, Any]:
            if request_id == "req-002":
                time.sleep(0.4)
            return orig_monitor(request_id=request_id)

        client.monitor = wrapped_monitor  # type: ignore[method-assign]
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3 and "Explain KV cache" in view.current_detail_text)

            table.focus()
            table.move_cursor(row=1)
            await pilot.pause(0.05)
            assert view.selected_request_id == "req-002"
            table.move_cursor(row=0)
            assert await settle(pilot, lambda: view.selected_request_id == "req-001")

            # Wait past the slow req-002 worker so a stale response would have arrived by now.
            await pilot.pause(0.7)
            assert view.selected_request_id == "req-001"
            assert '"id": "req-002"' not in view.current_detail_text

            # Direct stale token callback is also ignored.
            before_text = view.current_detail_text
            view._apply_detail_result("req-001", view._detail_token - 1, {"id": "req-001", "output": "STALE"}, None)
            assert view.current_detail_text == before_text

            # Manual refresh_data works when active; set_active(False) pauses polling.
            view.set_active(True)
            before_calls = len(client.called("monitor"))
            view.refresh_data()
            assert await settle(pilot, lambda: len(client.called("monitor")) > before_calls)

            view.set_active(False)
            await pilot.pause(0.05)
            paused_calls = len(client.called("monitor"))
            view.refresh_data()
            await pilot.pause(0.2)
            assert len(client.called("monitor")) == paused_calls
            view.set_active(True)
            assert await settle(pilot, lambda: len(client.called("monitor")) > paused_calls)

    asyncio.run(run())


def test_monitor_error_notified_once_per_outage() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        view = RequestsView()
        app = HostApp(view, context=ctx)

        async with app.run_test(size=(120, 35)) as pilot:
            assert await settle(pilot, lambda: len(view.query_one("#requests-table", DataTable).rows) == 3)

            def broken_monitor(request_id: str | None = None) -> dict[str, Any]:
                if request_id is None:
                    raise ApiError("connection refused test", status=0)
                raise ApiError("connection refused test", status=0)

            client.monitor = broken_monitor  # type: ignore[method-assign]
            for _ in range(3):
                view.refresh_data()
                assert await settle(pilot, lambda: not view._fetching)
                await pilot.pause(0.05)

            matching = [n for n in ctx.notifications if "connection refused test" in n]
            assert len(matching) == 1

    asyncio.run(run())
