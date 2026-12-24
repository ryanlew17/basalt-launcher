from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, RichLog, Select, Static

from basalt_launcher.modals import ConfirmModal
from basalt_launcher.screens.requests import (
    RequestDetailModal,
    RequestsView,
    build_detail,
    flatten_content,
    parse_input_messages,
)
from basalt_launcher.testing import FakeAppContext, HostApp, sample_monitor_detail
from basalt_launcher.types import ApiError


async def settle(pilot: Any, predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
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


def rects_overlap(a: Any, b: Any) -> bool:
    return not (a.x + a.width <= b.x or b.x + b.width <= a.x or a.y + a.height <= b.y or b.y + b.height <= a.y)


def list_monitor_calls(client: Any) -> list[Any]:
    return [c for c in client.called("monitor") if c[0] and c[0][0] is None]


def test_parse_input_and_pure_formatters() -> None:
    body = {
        "model": "claude-haiku-5.5",
        "session_id": "s-9",
        "max_tokens": 256,
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "Hello"}, {"type": "image_url", "image_url": {"url": "x"}}]},
            {"role": "assistant", "content": "Hi", "tool_calls": [{"function": {"name": "f", "arguments": '{"a": 1}'}}]},
        ],
    }
    msgs, parsed_body = parse_input_messages(json.dumps(body))
    assert len(msgs) == 2
    assert parsed_body["session_id"] == "s-9"
    assert flatten_content(msgs[0]["content"]) == "Hello\n[image]"

    fallback_msgs, fallback_body = parse_input_messages("{not json")
    assert fallback_body == {}
    assert fallback_msgs[0]["role"] == "input"
    assert fallback_msgs[0]["content"] == "{not json"

    plain_msgs, plain_body = parse_input_messages("plain prompt")
    assert plain_msgs == [{"role": "input", "content": "plain prompt"}]
    assert plain_body == {}

    detail = sample_monitor_detail("req-002")
    detail["input"] = json.dumps(body)
    lines, text = build_detail(detail, "read")
    assert len(lines) > 5
    assert "Hello" in text and "[image]" in text
    assert '-> f({"a": 1})' in text
    assert "=== Input conversation ===" in text and "=== Answer ===" in text
    assert "max_tokens=256" in text and 'session_id=s-9' in text
    assert '"model":' not in text

    capped_lines, capped = build_detail(detail, "read", max_chars=200)
    assert capped_lines
    assert "truncated in preview" in capped
    assert len(capped) < 400

    t_lines, t_text = build_detail(detail, "thinking")
    assert t_lines and "20 reasoning tokens" in t_text and "Keep the explanation simple" in t_text
    _, tools_text = build_detail(detail, "tools")
    assert "get_docs" in tools_text and "Search docs" in tools_text and "call_1" in tools_text and '"q": "kv"' in tools_text
    _, timings_text = build_detail(detail, "timings")
    assert "TTFT" in timings_text and "prompt" in timings_text.lower() and "draft" in timings_text.lower()
    assert "45/70" in timings_text
    raw_lines, raw_text = build_detail(detail, "raw")
    assert json.loads(raw_text)["id"] == "req-002"
    assert all(line.style == "" for line in raw_lines)


def test_geometry_wide_and_compact() -> None:
    async def run() -> None:
        for size in ((140, 38), (120, 30)):
            ctx = FakeAppContext()
            view = RequestsView()
            async with HostApp(view, context=ctx).run_test(size=size) as pilot:
                table = view.query_one("#requests-table", DataTable)
                assert await settle(pilot, lambda: len(table.rows) == 3)
                await pilot.pause(0.05)

                status_sel = view.query_one("#req-status-filter", Select)
                model_sel = view.query_one("#req-model-filter", Select)
                inp = view.query_one("#req-filter", Input)
                refresh_btn = view.query_one("#btn-req-refresh", Button)
                for w in (status_sel, model_sel, inp, refresh_btn):
                    assert w.display and w.region.height == 3
                    assert w.region.y == 0
                assert status_sel.region.width >= 14
                assert model_sel.region.width >= 22
                assert inp.region.width >= 10
                assert not rects_overlap(status_sel.region, model_sel.region)
                assert not rects_overlap(model_sel.region, inp.region)
                assert not rects_overlap(inp.region, refresh_btn.region)

                body = view.query_one("#requests-body")
                assert body.region.height > 6
                assert table.region.height >= 6
                assert table.region.y - body.region.y <= 6
                assert len(table.columns) == 6

                detail_sel = view.query_one("#detail-view-select", Select)
                assert detail_sel.region.width >= 14 and detail_sel.region.height == 3
                assert not rects_overlap(detail_sel.region, table.region)
                assert not rects_overlap(view.query_one("#req-detail-bar").region, table.region)

                detail_pane = view.query_one("#request-detail")
                detail_log = view.query_one("#request-detail-log", RichLog)
                assert detail_pane.region.height >= 8
                assert detail_log.region.height >= 8
                assert detail_pane.region.y + detail_pane.region.height <= pilot.app.size.height - 1
                assert detail_log.region.y + detail_log.region.height <= pilot.app.size.height - 1

                btn_ids = [
                    "#btn-answer-now",
                    "#btn-copy-detail",
                    "#btn-copy-curl",
                    "#btn-clear-monitor",
                    "#btn-open-web-monitor",
                ]
                prev_right = -1
                for bid in btn_ids:
                    b = view.query_one(bid, Button)
                    r = b.region
                    assert b.display and r.width > 5 and r.height == 3
                    assert r.y >= 0 and r.y + r.height <= pilot.app.size.height
                    assert r.x >= prev_right
                    prev_right = r.x + r.width
                    assert not rects_overlap(r, detail_pane.region)

                summary = view.query_one("#req-summary", Static)
                assert summary.region.height == 1
                assert not rects_overlap(summary.region, table.region)
            ctx.close()

    asyncio.run(run())


def test_initial_load_summary_and_read_rendering() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = RequestsView()
        async with HostApp(view, context=ctx).run_test(size=(140, 38)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3)
            summary = str(view.query_one("#req-summary", Static).content)
            assert "3 shown" in summary and "1 in flight" in summary

            model_sel = view.query_one("#req-model-filter", Select)
            assert model_sel.value == "__all__"
            labels = [str(opt[0]) if isinstance(opt, tuple) else str(opt) for opt in model_sel._options]
            assert "claude-haiku-5.5" in labels and "muse-glimmer" in labels

            assert await settle(
                pilot,
                lambda: view.selected_request_id == "req-001"
                and "Explain KV cache quantization" in view.current_detail_text
                and "KV cache quantization stores past keys" in view.current_detail_text,
            )
            assert "=== Input conversation ===" in view.current_detail_text
            assert "=== Answer ===" in view.current_detail_text
            assert '"model":' not in view.current_detail_text
            log = view.query_one("#request-detail-log", RichLog)
            assert log.lines
            assert view.key_hints()
            assert len(view.key_hints()) <= 7
            assert view.handle_shortcut("z") is False
        ctx.close()

    asyncio.run(run())


def test_filters_status_model_text_and_preservation() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        view = RequestsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 30)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            status_sel = view.query_one("#req-status-filter", Select)
            model_sel = view.query_one("#req-model-filter", Select)
            text_inp = view.query_one("#req-filter", Input)
            assert await settle(pilot, lambda: len(table.rows) == 3 and "claude-haiku-5.5" in [
                v for _, v in (model_sel._options or [])
            ])

            status_sel.value = "errors"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-003")
            status_sel.value = "active"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-001")
            status_sel.value = "all"
            assert await settle(pilot, lambda: len(table.rows) == 3)

            model_sel.value = "claude-haiku-5.5"
            assert await settle(pilot, lambda: len(table.rows) == 2)
            view.refresh_data()
            assert await settle(pilot, lambda: not view._fetching and len(table.rows) == 2)
            await pilot.pause(0.1)
            assert model_sel.value == "claude-haiku-5.5"

            model_sel.value = "muse-glimmer"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-003")
            model_sel.value = "__all__"
            assert await settle(pilot, lambda: len(table.rows) == 3)

            assert view.handle_shortcut("/") is True
            await pilot.pause(0.05)
            assert pilot.app.focused is text_inp
            text_inp.value = "req-002"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-002")
            text_inp.value = "invalid max_tokens"
            assert await settle(pilot, lambda: len(table.rows) == 1 and view._filtered_records()[0]["id"] == "req-003")
            text_inp.value = ""
            assert await settle(pilot, lambda: len(table.rows) == 3)
        ctx.close()

    asyncio.run(run())


def test_detail_tabs_stale_guard_and_literal_brackets() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        client.monitor_details["req-003"] = {
            "id": "req-003",
            "path": "/v1/chat/completions",
            "model": "muse-glimmer",
            "state": "completed",
            "http_status": 200,
            "input": "User says: [red]not markup[/red] and [bold]bold[/bold]",
            "output": "Answer with [green]literal[/green] brackets",
            "reasoning": "[yellow]thinking[/yellow] about brackets",
            "usage": {"prompt_tokens": 12, "completion_tokens": 7},
            "timings": {"predicted_per_second": 42.0},
            "error": {"message": "Example error [not markup]"},
        }
        view = RequestsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 30)) as pilot:
            assert await settle(pilot, lambda: view.selected_request_id == "req-001" and "Explain KV cache" in view.current_detail_text)
            detail_sel = view.query_one("#detail-view-select", Select)

            detail_sel.value = "thinking"
            assert await settle(pilot, lambda: "Keep the explanation simple and concrete." in view.current_detail_text)
            assert "20 reasoning tokens" in view.current_detail_text

            detail_sel.value = "tools"
            assert await settle(pilot, lambda: "get_docs" in view.current_detail_text and "call_1" in view.current_detail_text)
            assert '"q": "kv"' in view.current_detail_text

            detail_sel.value = "timings"
            assert await settle(pilot, lambda: "45/70" in view.current_detail_text and "Prompt tokens" in view.current_detail_text)

            detail_sel.value = "raw"
            assert await settle(pilot, lambda: '"timings"' in view.current_detail_text and json.loads(view.current_detail_text)["id"] == "req-001")

            detail_sel.value = "read"
            assert await settle(pilot, lambda: "=== Answer ===" in view.current_detail_text)

            table = view.query_one("#requests-table", DataTable)
            table.focus()
            table.move_cursor(row=2)
            assert await settle(
                pilot,
                lambda: view.selected_request_id == "req-003"
                and "Answer with [green]literal[/green] brackets" in view.current_detail_text,
            )
            assert "User says: [red]not markup[/red]" in view.current_detail_text
            assert "Example error [not markup]" in view.current_detail_text

            before = view.current_detail_text
            view._apply_detail_result("req-001", view._detail_token - 1, {"id": "req-001", "output": "STALE"}, None)
            assert view.current_detail_text == before
        ctx.close()

    asyncio.run(run())


def test_answer_now_honest_without_session_and_success_with_session() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        view = RequestsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 30)) as pilot:
            assert await settle(pilot, lambda: view.selected_request_id == "req-001" and len(view.query_one("#requests-table", DataTable).rows) == 3)

            table = view.query_one("#requests-table", DataTable)
            table.focus()
            assert view.handle_shortcut("a") is True
            assert await settle(pilot, lambda: any("session_id" in n for n in ctx.notifications))
            await pilot.pause(0.2)
            assert client.called("answer_now") == []

            before_notifs = len(ctx.notifications)
            await pilot.click("#btn-answer-now")
            assert await settle(pilot, lambda: len(ctx.notifications) > before_notifs)
            assert client.called("answer_now") == []

            detail = sample_monitor_detail("req-001")
            body = json.loads(detail["input"])
            body["session_id"] = "s-123"
            detail["input"] = json.dumps(body)
            client.monitor_details["req-001"] = detail
            view._detail_cache.pop("req-001", None)

            assert view.handle_shortcut("a") is True
            assert await settle(pilot, lambda: bool(client.called("answer_now")))
            args_list, _ = client.called("answer_now")[0]
            # FakeClient.answer_now(request_id=None, session_id=None) records positional (request_id, session_id).
            assert args_list[1] == "s-123" and args_list[0] is None
            assert await settle(pilot, lambda: any("Answer now sent" in n and "s-123" in n for n in ctx.notifications))

            # client_id fallback is also honored when explicitly present on detail.
            body.pop("session_id")
            detail["input"] = json.dumps(body)
            detail["client_id"] = "hdr-client-7"
            client.monitor_details["req-001"] = detail
            view._detail_cache.pop("req-001", None)
            await pilot.click("#btn-answer-now")
            assert await settle(pilot, lambda: len(client.called("answer_now")) >= 2)
            assert client.called("answer_now")[1][0][0] == "hdr-client-7"
        ctx.close()

    asyncio.run(run())


def test_clear_monitor_confirm_escape_and_confirm() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        view = RequestsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 30)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3)

            await pilot.click("#btn-clear-monitor")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.press("escape")
            assert await settle(pilot, lambda: not isinstance(pilot.app.screen, ModalScreen))
            await pilot.pause(0.05)
            assert client.called("clear_monitor") == []
            assert len(table.rows) == 3

            assert view.handle_shortcut("C") is True
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, ConfirmModal))
            await pilot.pause(0.05)
            await pilot.press("y")
            assert await settle(pilot, lambda: bool(client.called("clear_monitor")))
            assert await settle(pilot, lambda: len(table.rows) == 1)
            assert [r["id"] for r in view._filtered_records()] == ["req-001"]
            assert "1 in flight" in str(view.query_one("#req-summary", Static).content)
            assert any("Cleared finished requests" in n for n in ctx.notifications)
        ctx.close()

    asyncio.run(run())


def test_row_enter_modal_views_close_and_copy() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        detail2 = sample_monitor_detail("req-002")
        detail2["output"] = "Second request answer about KV cache"
        ctx.current_client().monitor_details["req-002"] = detail2
        view = RequestsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 30)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3 and view.selected_request_id == "req-001")

            table.focus()
            table.move_cursor(row=1)
            assert await settle(
                pilot,
                lambda: view.selected_request_id == "req-002" and "Second request answer about KV cache" in view.current_detail_text,
            )

            await pilot.press("enter")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, RequestDetailModal))
            await pilot.pause(0.1)
            modal = pilot.app.screen
            assert isinstance(modal, RequestDetailModal)
            dialog = modal.query_one("#req-modal-dialog")
            close_btn = modal.query_one("#req-modal-close", Button)
            modal_body = modal.query_one("#req-modal-detail-text", Static)
            assert dialog.region.width >= 100 and dialog.region.height >= 25
            assert close_btn.region.width >= 10 and close_btn.region.y + close_btn.region.height <= pilot.app.size.height
            assert "Explain KV cache" in str(modal_body.content)
            assert "Second request answer about KV cache" in str(modal_body.content)

            modal_sel = modal.query_one("#req-modal-view", Select)
            modal_sel.value = "raw"
            assert await settle(pilot, lambda: '"timings"' in str(modal.query_one("#req-modal-detail-text", Static).content))

            await pilot.press("escape")
            assert await settle(pilot, lambda: not isinstance(pilot.app.screen, ModalScreen))
            assert view.selected_request_id == "req-002"

            await pilot.press("enter")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, RequestDetailModal))
            modal = pilot.app.screen
            assert isinstance(modal, RequestDetailModal)
            await pilot.press("q")
            assert await settle(pilot, lambda: not isinstance(pilot.app.screen, ModalScreen))

            await pilot.press("enter")
            assert await settle(pilot, lambda: isinstance(pilot.app.screen, RequestDetailModal))
            await pilot.click("#req-modal-close")
            assert await settle(pilot, lambda: not isinstance(pilot.app.screen, ModalScreen))

            assert view.handle_shortcut("y") is True
            assert ctx.copied_texts and ctx.copied_texts[-1] == view.current_detail_text
            assert ctx.copied_texts[-1] != ""
            assert any("Detail copied" in n for n in ctx.notifications)

            view.query_one("#btn-copy-curl", Button).press()
            await pilot.pause(0.1)
            assert ctx.copied_texts[-1].startswith("curl -sS -X POST")
            view.query_one("#btn-open-web-monitor", Button).press()
            await pilot.pause(0.1)
            assert ctx.opened_urls and ctx.opened_urls[-1].endswith("/api-monitor")
        ctx.close()

    asyncio.run(run())


def test_stale_slow_detail_set_active_and_manual_shortcut() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        import basalt_launcher.testing as testing_mod

        orig_monitor = testing_mod.FakeClient.monitor

        def wrapped_monitor(self_client: Any, request_id: str | None = None, timeout: float | None = None) -> dict[str, Any]:
            if request_id == "req-002":
                time.sleep(0.35)
            return orig_monitor(self_client, request_id=request_id, timeout=timeout)

        testing_mod.FakeClient.monitor = wrapped_monitor  # type: ignore[method-assign]
        try:
            view = RequestsView()
            async with HostApp(view, context=ctx).run_test(size=(120, 30)) as pilot:
                table = view.query_one("#requests-table", DataTable)
                assert await settle(pilot, lambda: len(table.rows) == 3 and "Explain KV cache" in view.current_detail_text)

                table.focus()
                table.move_cursor(row=1)
                assert await settle(pilot, lambda: view.selected_request_id == "req-002")
                table.move_cursor(row=0)
                assert await settle(pilot, lambda: view.selected_request_id == "req-001")

                await pilot.pause(0.7)
                assert view.selected_request_id == "req-001"
                assert view._current_detail is not None and view._current_detail["id"] == "req-001"

                assert view.handle_shortcut("r") is True
                assert await settle(pilot, lambda: not view._fetching)

                before_list = len(list_monitor_calls(client))
                view.set_active(False)
                assert view._timer is None
                view.refresh_data()
                await pilot.pause(0.35)
                assert len(list_monitor_calls(client)) == before_list

                view.set_active(True)
                assert view._timer is not None
                assert await settle(pilot, lambda: len(list_monitor_calls(client)) > before_list)
        finally:
            testing_mod.FakeClient.monitor = orig_monitor  # type: ignore[method-assign]
        ctx.close()

    asyncio.run(run())


def test_monitor_error_notified_once_and_keeps_rows() -> None:
    async def run() -> None:
        ctx = FakeAppContext()
        client = ctx.current_client()
        view = RequestsView()
        async with HostApp(view, context=ctx).run_test(size=(120, 30)) as pilot:
            table = view.query_one("#requests-table", DataTable)
            assert await settle(pilot, lambda: len(table.rows) == 3)

            client.fail_with = ApiError("connection refused test", status=0)
            for _ in range(3):
                view.refresh_data()
                assert await settle(pilot, lambda: not view._fetching and bool(view._offline_msg))
                await pilot.pause(0.05)

            assert len(table.rows) == 3
            summary = str(view.query_one("#req-summary", Static).content)
            assert "Server unreachable" in summary and "last known" in summary
            matching = [n for n in ctx.notifications if "connection refused test" in n]
            assert len(matching) == 1

            client.fail_with = None
            view.refresh_data()
            assert await settle(pilot, lambda: view._offline_msg is None and "in flight" in str(view.query_one("#req-summary", Static).content))
        ctx.close()

    asyncio.run(run())
