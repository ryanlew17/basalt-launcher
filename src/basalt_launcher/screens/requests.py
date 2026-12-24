"""Management view: RequestsView (k9s-style request monitor)."""

from __future__ import annotations

import json
import time
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, Select, Static

from basalt_launcher.modals import ConfirmModal, HelpModal
from basalt_launcher.types import ApiError

_STATUS_OPTIONS: list[tuple[str, str]] = [
    ("All", "all"),
    ("Active", "active"),
    ("Errors", "errors"),
]

_DETAIL_SECTIONS: list[tuple[str, str]] = [
    ("Read", "read"),
    ("Thinking", "thinking"),
    ("Tools", "tools"),
    ("Timings", "timings"),
    ("Raw", "raw"),
]

_DETAIL_CACHE_TTL = 3.0


def _as_pretty_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, indent=2, ensure_ascii=True, default=str)
    except Exception:
        return str(value)


def _error_message(record: dict[str, Any]) -> str:
    err = record.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or "")
    return str(err) if err else ""


def _is_error_record(record: dict[str, Any]) -> bool:
    if record.get("error"):
        return True
    status = record.get("http_status")
    if status is not None:
        try:
            return int(status) >= 400
        except (TypeError, ValueError):
            return False
    return False


def _fmt_time(ts: Any) -> str:
    if not isinstance(ts, (int, float)):
        return "-"
    try:
        return time.strftime("%H:%M:%S", time.localtime(ts))
    except (ValueError, OSError, OverflowError):
        return "-"


def _fmt_num(value: Any, digits: int = 2) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.{digits}f}"
    return "-"


def format_detail_section(detail: dict[str, Any], section: str) -> str:
    section = (section or "read").lower()
    rid = str(detail.get("id") or "")
    model = str(detail.get("model") or "-")
    path = str(detail.get("path") or "-")
    state = str(detail.get("state") or "-")
    http_status = detail.get("http_status")
    err_msg = _error_message(detail)
    header = [
        f"Request: {rid}",
        f"Model: {model}    Path: {path}",
        f"State: {state}    HTTP: {http_status if http_status is not None else '-'}",
    ]
    if err_msg:
        header.append(f"Error: {err_msg}")

    if section == "raw":
        return json.dumps(detail, indent=2, ensure_ascii=True, default=str)

    if section == "thinking":
        reasoning = _as_pretty_text(detail.get("reasoning"))
        header.append("")
        header.append("=== Thinking / Reasoning ===")
        header.append(reasoning or "(no reasoning recorded)")
        return "\n".join(header)

    if section == "tools":
        header.append("")
        header.append("=== Tool calls ===")
        tool_calls = detail.get("tool_calls")
        if isinstance(tool_calls, list) and tool_calls:
            for idx, call in enumerate(tool_calls, 1):
                if isinstance(call, dict):
                    name = str(call.get("name") or "(unnamed)")
                    call_id = str(call.get("id") or "")
                    args_text = _as_pretty_text(call.get("arguments"))
                    header.append(f"{idx}. {name}" + (f" (id={call_id})" if call_id else ""))
                    if args_text:
                        header.extend("   " + line for line in args_text.splitlines())
                else:
                    header.append(f"{idx}. {_as_pretty_text(call)}")
        else:
            header.append("(no tool calls)")
        header.append("")
        header.append("=== Tools (definitions) ===")
        tools = detail.get("tools")
        if tools:
            header.append(_as_pretty_text(tools))
        else:
            header.append("(no tool definitions)")
        return "\n".join(header)

    if section == "timings":
        timings = detail.get("timings") if isinstance(detail.get("timings"), dict) else {}
        usage = detail.get("usage") if isinstance(detail.get("usage"), dict) else {}
        header.append("")
        header.append("=== Latency & Throughput ===")
        header.append(f"First token (TTFT, s): {_fmt_num(detail.get('first_token_s'), 3)}")
        header.append(f"Wallclock (s):         {_fmt_num(detail.get('wallclock_s'), 3)}")
        header.append(f"Started at:            {detail.get('started_at')}")
        header.append(f"Finished at:           {detail.get('finished_at')}")
        header.append(f"Decode tok/s:          {_fmt_num(timings.get('predicted_per_second'), 2)}")
        header.append(f"Prompt ms:             {_fmt_num(timings.get('prompt_ms'), 1)}")
        header.append(f"Decode ms:             {_fmt_num(timings.get('decode_ms'), 1)}")
        header.append(f"Generated tokens:      {timings.get('generated', '-')}")
        header.append("")
        header.append("=== Timings & Usage JSON ===")
        header.append(json.dumps({"timings": timings, "usage": usage}, indent=2, ensure_ascii=True, default=str))
        return "\n".join(header)

    # Default "read" section: input conversation, thinking, and answer output.
    header.append("")
    header.append("=== Input ===")
    input_text = _as_pretty_text(detail.get("input"))
    header.append(input_text or "(empty input)")
    if detail.get("input_truncated"):
        header.append("[input truncated by server]")

    reasoning = _as_pretty_text(detail.get("reasoning"))
    if reasoning:
        header.append("")
        header.append("=== Thinking ===")
        header.append(reasoning)

    header.append("")
    header.append("=== Answer (Output) ===")
    output_text = _as_pretty_text(detail.get("output"))
    response_raw = detail.get("response")
    if output_text:
        header.append(output_text)
    elif isinstance(response_raw, str) and response_raw.strip():
        header.append(response_raw)
    else:
        header.append("(no output yet)")
    if detail.get("output_truncated"):
        header.append("[output truncated by server]")

    tool_calls = detail.get("tool_calls")
    if tool_calls:
        header.append("")
        header.append("=== Tool calls ===")
        header.append(_as_pretty_text(tool_calls))

    return "\n".join(header)


class RequestDetailModal(ModalScreen[None]):
    """Full-screen scrollable reader for a single request detail."""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

    DEFAULT_CSS = """
    RequestDetailModal {
        align: center middle;
        background: $background 75%;
    }
    RequestDetailModal #req-modal-box {
        width: 96%;
        height: 92%;
        background: $surface;
        border: round $primary;
        padding: 1 2;
    }
    RequestDetailModal #req-modal-title {
        height: 1;
        text-style: bold;
        color: $primary;
        margin-bottom: 1;
    }
    RequestDetailModal #req-modal-scroll {
        height: 1fr;
        border: round $boost;
        padding: 0 1;
    }
    RequestDetailModal #req-modal-detail-text {
        width: 1fr;
        height: auto;
    }
    RequestDetailModal #req-modal-footer {
        height: 1;
        color: $text-muted;
        margin-top: 1;
    }
    """

    def __init__(self, text: str = "", title: str = "Request detail", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._text = text
        self._modal_title = title

    def compose(self) -> ComposeResult:
        with Vertical(id="req-modal-box"):
            yield Static(self._modal_title, id="req-modal-title")
            with VerticalScroll(id="req-modal-scroll"):
                yield Static(self._text, id="req-modal-detail-text", markup=False)
            yield Static("Esc or q to close", id="req-modal-footer")

    def set_text(self, text: str) -> None:
        self._text = text
        if self.is_mounted:
            try:
                self.query_one("#req-modal-detail-text", Static).update(text)
            except Exception:
                pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class RequestsView(Widget):
    """k9s-style request monitor view with filter bar and master-detail split.

    Exposes refresh_data(), set_active(active), selected_request_id, and
    current_detail_text for host app integration.
    """

    DEFAULT_CSS = """
    .requests-view {
        height: 1fr;
        width: 1fr;
        layout: vertical;
    }
    .requests-view #req-filter-bar {
        height: auto;
        width: 1fr;
    }
    .requests-view #req-filter-row-1,
    .requests-view #req-filter-row-2 {
        height: 3;
        width: 1fr;
    }
    .requests-view #req-status-filter {
        width: 16;
        min-width: 12;
        height: 3;
    }
    .requests-view #req-model-filter {
        width: 24;
        min-width: 14;
        height: 3;
        margin-left: 1;
    }
    .requests-view #req-filter {
        width: 1fr;
        height: 3;
        margin-left: 1;
    }
    .requests-view #req-filter-row-2 Button {
        height: 3;
        min-width: 0;
        width: auto;
        margin-left: 1;
    }
    .requests-view #req-summary {
        width: 1fr;
        height: 3;
        content-align: right middle;
        padding: 0 1;
        color: $text-muted;
    }
    .requests-view #req-split {
        height: 1fr;
        width: 1fr;
    }
    .requests-view #requests-table {
        width: 3fr;
        height: 1fr;
        border: round $primary 40%;
    }
    .requests-view #req-detail-panel {
        width: 2fr;
        height: 1fr;
        border: round $primary 40%;
        padding: 0 1;
        margin-left: 1;
    }
    .requests-view #detail-view-select {
        width: 1fr;
        height: 3;
    }
    .requests-view #detail-scroll {
        height: 1fr;
        width: 1fr;
    }
    .requests-view #request-detail-text {
        width: 1fr;
        height: auto;
    }
    """

    BINDINGS = [
        Binding("r", "refresh", "Refresh", priority=False),
        Binding("a", "answer_now", "Answer now", priority=False),
        Binding("C", "clear_monitor", "Clear finished", priority=False),
        Binding("y", "copy_detail", "Copy detail", priority=False),
        Binding("/", "focus_filter", "Filter", priority=False),
        Binding("question_mark", "help", "Shortcuts", priority=False),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("requests-view")
        self.requests: list[dict[str, Any]] = []
        self.selected_request_id: str | None = None
        self.current_detail_text: str = ""
        self._in_flight = 0
        self._capacity: int | None = None
        self._current_detail: dict[str, Any] | None = None
        self._detail_for_id: str | None = None
        self._detail_section = "read"
        self._detail_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._detail_token = 0
        self._fetching = False
        self._answering = False
        self._clearing = False
        self._populating = False
        self._updating_model_filter = False
        self._conn_error_active = False
        self._closed = False
        self._active = True
        self._timer: Any = None
        self._detail_modal: RequestDetailModal | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="req-filter-bar"):
            with Horizontal(id="req-filter-row-1"):
                yield Select(_STATUS_OPTIONS, value="all", allow_blank=False, id="req-status-filter")
                yield Select([("All models", "__all__")], value="__all__", allow_blank=False, id="req-model-filter")
                yield Input(placeholder="Filter id, path, model (/)", id="req-filter")
            with Horizontal(id="req-filter-row-2"):
                yield Button("Clear finished", id="btn-clear-monitor", tooltip="Clear finished (C)")
                yield Button("Answer now", id="btn-answer-now", tooltip="Answer now (a)")
                yield Button("Copy detail", id="btn-copy-detail", tooltip="Copy detail (y)")
                yield Button("Refresh", id="btn-req-refresh", tooltip="Refresh (r)")
                yield Static("0 shown | 0 in flight", id="req-summary")

        with Horizontal(id="req-split"):
            table = DataTable(id="requests-table", cursor_type="row")
            yield table
            with Vertical(id="req-detail-panel"):
                yield Select(_DETAIL_SECTIONS, value="read", allow_blank=False, id="detail-view-select")
                with VerticalScroll(id="detail-scroll"):
                    yield Static("", id="request-detail-text", markup=False)

    def on_mount(self) -> None:
        table = self.query_one("#requests-table", DataTable)
        table.add_columns("Time", "Model", "State", "TTFT", "tok/s", "Tokens", "Wall(s)")
        self._timer = self.set_interval(1.5, self.refresh_data)
        self.refresh_data()
        table.focus()

    def on_unmount(self) -> None:
        self._closed = True
        self._detail_token += 1
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def set_active(self, active: bool) -> None:
        """Enable or disable background polling (host app tab switch hook)."""
        active = bool(active)
        self._active = active
        if self._closed or not self.is_mounted:
            return
        if active:
            if self._timer is None:
                self._timer = self.set_interval(1.5, self.refresh_data)
            self.refresh_data()
        elif self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def refresh_data(self) -> None:
        """Trigger a non-blocking monitor list refresh in a worker thread."""
        if self._closed or not self.is_mounted or not self._active:
            return
        if getattr(self.styles.display, "value", self.styles.display) == "none":
            return
        if self._fetching:
            return
        self._fetching = True
        self.run_worker(self._monitor_worker, thread=True, group="req-monitor", exit_on_error=False)

    def _monitor_worker(self) -> None:
        data: dict[str, Any] | None = None
        error_msg: str | None = None
        try:
            client = self.app.current_client(timeout=1.5)
            data = client.monitor()
            if not isinstance(data, dict):
                data = {"requests": []}
        except Exception as exc:
            error_msg = str(exc) or type(exc).__name__
        try:
            self.app.call_from_thread(self._apply_monitor, data, error_msg)
        except Exception:
            pass

    def _apply_monitor(self, data: dict[str, Any] | None, error_msg: str | None) -> None:
        self._fetching = False
        if self._closed or not self.is_mounted:
            return
        if error_msg is not None or data is None:
            if not self._conn_error_active:
                self._conn_error_active = True
                self.app.notify_info(f"Request monitor error: {error_msg or 'no data'}")
            try:
                self.query_one("#req-summary", Static).update(f"monitor error | {self._in_flight} in flight")
            except Exception:
                pass
            return

        self._conn_error_active = False
        raw_reqs = data.get("requests") or []
        records = [r for r in raw_reqs if isinstance(r, dict)]
        self.requests = records
        in_flight = data.get("in_flight")
        if not isinstance(in_flight, int):
            in_flight = sum(1 for r in records if r.get("finished_at") is None)
        self._in_flight = in_flight
        cap = data.get("capacity")
        self._capacity = int(cap) if isinstance(cap, int) else None

        models = sorted({str(r.get("model")) for r in records if r.get("model") is not None and str(r.get("model"))})
        model_sel = self.query_one("#req-model-filter", Select)
        prev_model = model_sel.value
        legal_values = ["__all__"] + models
        self._updating_model_filter = True
        try:
            model_sel.set_options([("All models", "__all__")] + [(m, m) for m in models])
            if prev_model in legal_values:
                model_sel.value = prev_model
        finally:
            self._updating_model_filter = False

        self._render_table()

        if self.selected_request_id and (
            self._detail_for_id != self.selected_request_id or self._current_detail is None
        ):
            self._select_request(self.selected_request_id, force=True)

    def _filtered_records(self) -> list[dict[str, Any]]:
        status_val = self.query_one("#req-status-filter", Select).value
        model_val = self.query_one("#req-model-filter", Select).value
        query = self.query_one("#req-filter", Input).value.strip().lower()

        out: list[dict[str, Any]] = []
        for r in self.requests:
            if status_val == "active" and r.get("finished_at") is not None:
                continue
            if status_val == "errors" and not _is_error_record(r):
                continue
            if model_val is not None and model_val != Select.NULL and model_val != "__all__":
                if str(r.get("model") or "") != str(model_val):
                    continue
            if query:
                hay = " ".join(
                    [
                        str(r.get("id") or ""),
                        str(r.get("path") or ""),
                        str(r.get("model") or ""),
                        _error_message(r),
                    ]
                ).lower()
                if query not in hay:
                    continue
            out.append(r)
        return out

    def _row_cells(self, r: dict[str, Any]) -> tuple[Any, ...]:
        is_err = _is_error_record(r)
        state_str = str(r.get("state") or ("active" if r.get("finished_at") is None else "-"))
        if is_err:
            state_text = Text(state_str, style="bold red")
        elif r.get("finished_at") is None:
            state_text = Text(state_str, style="bold cyan")
        else:
            state_text = Text(state_str, style="green")

        timings = r.get("timings") if isinstance(r.get("timings"), dict) else {}
        usage = r.get("usage") if isinstance(r.get("usage"), dict) else {}
        tps = timings.get("predicted_per_second")
        p_tok = usage.get("prompt_tokens")
        c_tok = usage.get("completion_tokens")
        tokens_str = f"{p_tok}/{c_tok}" if p_tok is not None or c_tok is not None else "-"

        return (
            _fmt_time(r.get("started_at")),
            str(r.get("model") or "-"),
            state_text,
            _fmt_num(r.get("first_token_s"), 2),
            _fmt_num(tps, 1) if tps is not None else "-",
            tokens_str,
            _fmt_num(r.get("wallclock_s"), 1) if r.get("wallclock_s") is not None else "-",
        )

    def _render_table(self) -> None:
        table = self.query_one("#requests-table", DataTable)
        records = self._filtered_records()
        ids = [str(r.get("id")) for r in records]

        self._populating = True
        try:
            table.clear()
            for r in records:
                table.add_row(*self._row_cells(r), key=str(r.get("id")))

            prev_id = self.selected_request_id
            if ids:
                if prev_id in ids:
                    target_idx = ids.index(prev_id)
                    new_selection = prev_id
                else:
                    target_idx = 0
                    new_selection = ids[0]
                table.move_cursor(row=target_idx, animate=False)
            else:
                target_idx = -1
                new_selection = None
        finally:
            self._populating = False

        summary = f"{len(records)} shown | {self._in_flight} in flight"
        self.query_one("#req-summary", Static).update(summary)

        if new_selection != self.selected_request_id:
            self._select_request(new_selection)
        elif new_selection is None:
            self._detail_token += 1
            self._current_detail = None
            self._detail_for_id = None
            self._set_detail_text("")

    def _select_request(self, rid: str | None, force: bool = False) -> None:
        self.selected_request_id = rid
        self._detail_token += 1
        token = self._detail_token
        if rid is None:
            self._current_detail = None
            self._detail_for_id = None
            self._set_detail_text("No request selected.")
            return

        if not force:
            cached = self._detail_cache.get(rid)
            if cached is not None and (time.monotonic() - cached[0]) < _DETAIL_CACHE_TTL:
                self._apply_detail_data(rid, cached[1])
                return

        self._set_detail_text("Loading request details...")
        self.run_worker(
            lambda: self._detail_worker(rid, token),
            thread=True,
            group="req-detail",
            exclusive=True,
            exit_on_error=False,
        )

    def _detail_worker(self, rid: str, token: int) -> None:
        try:
            time.sleep(0.05)
        except Exception:
            pass
        detail: dict[str, Any] | None = None
        err: str | None = None
        try:
            client = self.app.current_client(timeout=3.0)
            result = client.monitor(request_id=rid)
            if isinstance(result, dict):
                detail = result
            else:
                err = "Unexpected detail response"
        except ApiError as exc:
            err = str(exc) or f"HTTP {exc.status}"
        except Exception as exc:
            err = str(exc) or type(exc).__name__
        try:
            self.app.call_from_thread(self._apply_detail_result, rid, token, detail, err)
        except Exception:
            pass

    def _apply_detail_result(
        self, rid: str, token: int, detail: dict[str, Any] | None, err: str | None
    ) -> None:
        if self._closed or not self.is_mounted:
            return
        if token != self._detail_token or rid != self.selected_request_id:
            return
        if err is not None or detail is None:
            self._current_detail = None
            self._detail_for_id = rid
            self._set_detail_text(f"Failed to load detail for {rid}: {err or 'unknown error'}")
            return
        self._detail_cache[rid] = (time.monotonic(), detail)
        if len(self._detail_cache) > 100:
            oldest_key = min(self._detail_cache, key=lambda k: self._detail_cache[k][0])
            self._detail_cache.pop(oldest_key, None)
        self._apply_detail_data(rid, detail)
        if self._detail_modal is not None and self._detail_modal.is_mounted:
            self._detail_modal.set_text(self.current_detail_text)

    def _apply_detail_data(self, rid: str, detail: dict[str, Any]) -> None:
        if rid != self.selected_request_id:
            return
        self._current_detail = detail
        self._detail_for_id = rid
        self._set_detail_text(format_detail_section(detail, self._detail_section))

    def _set_detail_text(self, text: str) -> None:
        self.current_detail_text = text
        if self.is_mounted:
            try:
                self.query_one("#request-detail-text", Static).update(text)
            except Exception:
                pass

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "requests-table":
            return
        if self._populating or event.row_key is None or event.row_key.value is None:
            return
        if event.cursor_row != event.data_table.cursor_row:
            return
        rid = str(event.row_key.value)
        if rid and rid != self.selected_request_id:
            self._select_request(rid)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "requests-table":
            return
        event.stop()
        rid = str(event.row_key.value) if event.row_key and event.row_key.value is not None else self.selected_request_id
        if rid and rid != self.selected_request_id:
            self._select_request(rid)
        self._open_detail_modal(rid)

    def _open_detail_modal(self, rid: str | None) -> None:
        if rid is None:
            return
        if self._detail_modal is not None and self._detail_modal.is_mounted:
            return
        text = self.current_detail_text
        cached = self._detail_cache.get(rid)
        if cached is not None:
            text = format_detail_section(cached[1], self._detail_section)
        modal = RequestDetailModal(text, title=f"Request {rid}")
        self._detail_modal = modal
        self.app.push_screen(modal, self._on_detail_modal_closed)
        if self._detail_for_id != rid or self._current_detail is None:
            self._select_request(rid, force=True)

    def _on_detail_modal_closed(self, _result: None) -> None:
        self._detail_modal = None

    def on_select_changed(self, event: Select.Changed) -> None:
        sid = event.select.id
        if sid == "#detail-view-select" or sid == "detail-view-select":
            event.stop()
            if event.value is Select.NULL:
                return
            self._detail_section = str(event.value)
            if self._current_detail is not None and self._detail_for_id == self.selected_request_id:
                self._set_detail_text(format_detail_section(self._current_detail, self._detail_section))
            elif self.selected_request_id is not None and self._detail_for_id != self.selected_request_id:
                self._select_request(self.selected_request_id)
            return
        if sid in ("req-status-filter", "req-model-filter"):
            event.stop()
            if sid == "req-model-filter" and self._updating_model_filter:
                return
            self._render_table()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "req-filter":
            self._render_table()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-clear-monitor":
            event.stop()
            self.action_clear_monitor()
        elif bid == "btn-answer-now":
            event.stop()
            self.action_answer_now()
        elif bid == "btn-copy-detail":
            event.stop()
            self.action_copy_detail()
        elif bid == "btn-req-refresh":
            event.stop()
            self.action_refresh()

    def action_refresh(self) -> None:
        self.refresh_data()
        if self.selected_request_id:
            self._select_request(self.selected_request_id, force=True)

    def action_focus_filter(self) -> None:
        self.query_one("#req-filter", Input).focus()

    def action_answer_now(self) -> None:
        rid = self.selected_request_id
        if not rid:
            self.app.notify_info("Select a request to answer now")
            return
        if self._answering:
            return
        self._answering = True
        self.run_worker(
            lambda: self._answer_now_worker(rid),
            thread=True,
            group="req-answer-now",
            exit_on_error=False,
        )

    def _answer_now_worker(self, rid: str) -> None:
        msg: str | None = None
        ok = False
        try:
            client = self.app.current_client(timeout=10.0)
            client.answer_now(request_id=rid)
            ok = True
        except ApiError as exc:
            msg = str(exc) or f"HTTP {exc.status}"
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
        try:
            self.app.call_from_thread(self._answer_now_done, rid, ok, msg)
        except Exception:
            pass

    def _answer_now_done(self, rid: str, ok: bool, msg: str | None) -> None:
        self._answering = False
        if self._closed:
            return
        if ok:
            self.app.notify_info(f"Answer now sent for {rid}")
            self.refresh_data()
            if self.selected_request_id == rid:
                self._select_request(rid, force=True)
        else:
            self.app.notify_info(msg or "Answer now failed")

    def action_clear_monitor(self) -> None:
        if self._clearing or isinstance(self.app.screen, ModalScreen):
            return
        self.app.push_screen(
            ConfirmModal(
                "Clear request monitor?",
                "Remove finished request records from server memory? In-flight requests are kept.",
                confirm_label="Clear",
                cancel_label="Cancel",
                danger=True,
            ),
            self._on_clear_monitor_confirmed,
        )

    def _on_clear_monitor_confirmed(self, confirmed: bool | None) -> None:
        if not confirmed or self._closed or self._clearing:
            return
        self._clearing = True
        self.run_worker(self._clear_monitor_worker, thread=True, group="req-clear", exit_on_error=False)

    def _clear_monitor_worker(self) -> None:
        ok = False
        msg: str | None = None
        remaining: int | None = None
        try:
            client = self.app.current_client(timeout=10.0)
            res = client.clear_monitor()
            ok = True
            if isinstance(res, dict) and isinstance(res.get("remaining"), int):
                remaining = res["remaining"]
        except ApiError as exc:
            msg = str(exc) or f"HTTP {exc.status}"
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
        try:
            self.app.call_from_thread(self._clear_monitor_done, ok, msg, remaining)
        except Exception:
            pass

    def _clear_monitor_done(self, ok: bool, msg: str | None, remaining: int | None) -> None:
        self._clearing = False
        if self._closed:
            return
        if ok:
            self._detail_cache.clear()
            suffix = f" ({remaining} remaining)" if remaining is not None else ""
            self.app.notify_info(f"Cleared finished requests{suffix}")
            self._fetching = False
            self.refresh_data()
        else:
            self.app.notify_info(msg or "Failed to clear monitor")

    def action_copy_detail(self) -> None:
        self.app.copy_text(self.current_detail_text or "")
        self.app.notify_info("Detail copied to clipboard")

    def action_help(self) -> None:
        if isinstance(self.app.screen, ModalScreen):
            return
        self.app.push_screen(
            HelpModal(
                [
                    ("/", "Focus text filter"),
                    ("Up/Down", "Preview request in side panel"),
                    ("Enter", "Open full request detail modal"),
                    ("a", "Answer now for selected request"),
                    ("C", "Clear finished requests"),
                    ("y", "Copy detail text to clipboard"),
                    ("r", "Refresh monitor and detail"),
                    ("Esc", "Close modal"),
                ],
                title="Requests monitor shortcuts",
            )
        )
