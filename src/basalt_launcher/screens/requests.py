"""Requests monitor view: master-detail request inspector with conversation rendering."""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, RichLog, Select, Static

from basalt_launcher.modals import ConfirmModal
from basalt_launcher.types import clean_error_message

DETAIL_VIEWS = [
    ("Read", "read"),
    ("Thinking", "thinking"),
    ("Tools", "tools"),
    ("Timings", "timings"),
    ("Raw", "raw"),
]

ROLE_STYLES = {
    "system": "#94a3b8",
    "user": "#38bdf8",
    "assistant": "#2dd4bf",
    "tool": "#fbbf24",
    "input": "#38bdf8",
}

MUTED = "#94a3b8"
BODY = "#e5e7eb"
ACCENT = "#2dd4bf"
ERROR_RED = "#ff6b6b"
AMBER = "#fbbf24"
GREEN = "#4ade80"


def parse_input_messages(raw_input: Any) -> tuple[list[dict], dict]:
    """Parse monitor input (JSON string of request body or plain text) into messages and body."""
    body: dict[str, Any] | None = raw_input if isinstance(raw_input, dict) else None
    if body is None and isinstance(raw_input, str) and raw_input.lstrip().startswith("{"):
        try:
            parsed = json.loads(raw_input)
            if isinstance(parsed, dict):
                body = parsed
        except (ValueError, TypeError):
            body = None
    if body is not None:
        raw_msgs = body.get("messages")
        msgs = [m for m in raw_msgs if isinstance(m, dict)] if isinstance(raw_msgs, list) else []
        return msgs, body
    text = "" if raw_input is None else str(raw_input)
    return [{"role": "input", "content": text}], {}


def flatten_content(content: Any) -> str:
    """Render message content (string or multimodal parts list) into readable plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                if part:
                    parts.append(part)
                continue
            if not isinstance(part, dict):
                parts.append(str(part))
                continue
            ptype = str(part.get("type") or "")
            if ptype == "text" or (not ptype and "text" in part):
                txt = str(part.get("text") or "")
                if txt:
                    parts.append(txt)
            elif ptype.startswith("image") or "image_url" in part:
                parts.append("[image]")
            else:
                parts.append("[media]")
        return "\n".join(parts)
    return str(content)


def _compact_args(args: Any) -> str:
    if isinstance(args, str):
        try:
            return json.dumps(json.loads(args), ensure_ascii=True)
        except (ValueError, TypeError):
            return args
    try:
        return json.dumps(args, ensure_ascii=True, default=str)
    except (TypeError, ValueError):
        return str(args)


def _pretty_args(args: Any) -> str:
    if isinstance(args, str):
        try:
            return json.dumps(json.loads(args), ensure_ascii=True, indent=2)
        except (ValueError, TypeError):
            return args
    try:
        return json.dumps(args, ensure_ascii=True, indent=2, default=str)
    except (TypeError, ValueError):
        return str(args)


def _tool_call_fields(call: Any) -> tuple[str, Any, str]:
    if not isinstance(call, dict):
        return str(call), {}, ""
    fn = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = str(call.get("name") or fn.get("name") or "tool")
    args = call.get("arguments", fn.get("arguments", {}))
    cid = str(call.get("id") or "")
    return name, args, cid


def _fmt_clock(ts: Any) -> str:
    if isinstance(ts, (int, float)) and ts > 0:
        try:
            return datetime.fromtimestamp(ts).strftime("%H:%M:%S")
        except (ValueError, OSError, OverflowError):
            return "-"
    return "-"


def _is_error_record(r: dict[str, Any]) -> bool:
    status = r.get("http_status")
    try:
        status_num = int(status) if status is not None else 0
    except (ValueError, TypeError):
        status_num = 0
    return bool(r.get("error")) or status_num >= 400 or r.get("state") == "error"


def build_detail(detail: dict[str, Any], view_mode: str = "read", max_chars: int = 20000) -> tuple[list[Text], str]:
    """Build styled RichLog lines and matching plain text for a request detail."""
    detail = detail if isinstance(detail, dict) else {}
    lines: list[Text] = []
    total = 0
    truncated = False
    use_cap = view_mode == "read"

    def add_line(line: Text) -> None:
        nonlocal total, truncated
        if use_cap and total + len(line.plain) + 1 > max_chars:
            truncated = True
            return
        if not truncated:
            lines.append(line)
            total += len(line.plain) + 1

    def add_block(text: str, style: str = BODY) -> None:
        for ln in text.split("\n"):
            add_line(Text(ln, style=style))

    if view_mode == "raw":
        raw = json.dumps(detail, indent=2, ensure_ascii=True, default=str)
        return [Text(ln) for ln in raw.split("\n")], raw

    usage = detail.get("usage") if isinstance(detail.get("usage"), dict) else {}
    timings = detail.get("timings") if isinstance(detail.get("timings"), dict) else {}
    _, body = parse_input_messages(detail.get("input"))

    if view_mode == "thinking":
        reasoning = detail.get("reasoning")
        if isinstance(reasoning, list):
            reasoning_text = flatten_content(reasoning)
        else:
            reasoning_text = "" if reasoning is None else str(reasoning)
        details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
        rt = details.get("reasoning_tokens")
        hdr = "Thinking"
        if isinstance(rt, int):
            hdr += f" | {rt} reasoning tokens"
        hdr += f" | {len(reasoning_text)} chars"
        lines.append(Text(hdr, style=f"{ACCENT} bold"))
        lines.append(Text(""))
        if reasoning_text:
            lines.extend(Text(ln, style=BODY) for ln in reasoning_text.split("\n"))
        else:
            lines.append(Text("(no thinking content)", style=MUTED))
        if detail.get("reasoning_truncated"):
            lines.append(Text("... [reasoning truncated by server]", style=AMBER))
        plain = "\n".join(t.plain for t in lines)
        return lines, plain

    if view_mode == "tools":
        body_tools = body.get("tools") if isinstance(body.get("tools"), list) else []
        tools = detail.get("tools") if isinstance(detail.get("tools"), list) else body_tools
        lines.append(Text(f"=== Offered tools ({len(tools)}) ===", style=f"{ACCENT} bold"))
        if not tools:
            add_block("(no tools offered)", MUTED)
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
            name = str(fn.get("name") or tool.get("name") or "unnamed")
            add_line(Text(name, style="#38bdf8 bold"))
            desc = " ".join(str(fn.get("description") or "").split())
            if desc:
                add_line(Text(f"  {desc[:400]}", style=BODY))
            params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
            props = params.get("properties") if isinstance(params.get("properties"), dict) else {}
            if props:
                add_line(Text(f"  params: {', '.join(str(k) for k in props)}", style=MUTED))
        calls = detail.get("tool_calls") if isinstance(detail.get("tool_calls"), list) else []
        lines.append(Text(""))
        lines.append(Text(f"=== Tool calls ({len(calls)}) ===", style=f"{ACCENT} bold"))
        if not calls:
            add_block("(no tool calls made)", MUTED)
        for call in calls:
            name, args, cid = _tool_call_fields(call)
            title = name + (f" (id: {cid})" if cid else "")
            add_line(Text(title, style="#fbbf24 bold"))
            pretty = _pretty_args(args)
            if pretty and pretty != "{}":
                for ln in pretty.split("\n"):
                    add_line(Text(f"  {ln}", style=BODY))
        plain = "\n".join(t.plain for t in lines)
        return lines, plain

    if view_mode == "timings":
        details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
        pt_details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}

        def num(v: Any) -> float | None:
            return float(v) if isinstance(v, (int, float)) else None

        ttft = num(detail.get("first_token_s"))
        prompt_ms = num(timings.get("prompt_ms"))
        p_speed = num(timings.get("prompt_per_second"))
        decode_ms = num(timings.get("decode_ms"))
        d_speed = num(timings.get("predicted_per_second"))
        prompt_tokens = usage.get("prompt_tokens", timings.get("prompt_n"))
        cached_tokens = pt_details.get("cached_tokens", timings.get("cache_n"))
        out_tokens = usage.get("completion_tokens", timings.get("predicted_n", timings.get("generated")))
        rtokens = details.get("reasoning_tokens")
        draft_n = timings.get("draft_n")
        draft_acc = timings.get("draft_n_accepted")
        wall = num(detail.get("wallclock_s"))

        draft_text = "-"
        if isinstance(draft_n, (int, float)) and draft_n > 0:
            acc = draft_acc if isinstance(draft_acc, (int, float)) else 0
            draft_text = f"{int(acc)}/{int(draft_n)} ({100.0 * acc / draft_n:.1f}%)"

        rows = [
            ("TTFT", f"{ttft:.2f} s" if ttft is not None else "-"),
            ("Prompt time (prompt_ms)", f"{prompt_ms:.1f} ms" if prompt_ms is not None else "-"),
            ("Prompt speed", f"{p_speed:.1f} tok/s" if p_speed is not None else "-"),
            ("Decode time (decode_ms)", f"{decode_ms:.1f} ms" if decode_ms is not None else "-"),
            ("Decode speed", f"{d_speed:.1f} tok/s" if d_speed is not None else "-"),
            ("Prompt tokens", str(prompt_tokens) if prompt_tokens is not None else "-"),
            ("Cached tokens", str(cached_tokens) if cached_tokens is not None else "-"),
            ("Output tokens", str(out_tokens) if out_tokens is not None else "-"),
            ("Reasoning tokens", str(rtokens) if rtokens is not None else "-"),
            ("Draft accepted", draft_text),
            ("Wallclock", f"{wall:.2f} s" if wall is not None else "-"),
            ("HTTP status", str(detail.get("http_status")) if detail.get("http_status") is not None else "-"),
            ("State", str(detail.get("state") or "-")),
        ]
        lines.append(Text("Request timings and token usage", style=f"{ACCENT} bold"))
        lines.append(Text(""))
        for label, value in rows:
            ln = Text(label.ljust(28), style=f"{MUTED} bold")
            ln.append(value, style=BODY)
            lines.append(ln)
        plain = "\n".join(t.plain for t in lines)
        return lines, plain

    rid = str(detail.get("id") or "-")
    model = str(detail.get("model") or body.get("model") or "-")
    method = str(detail.get("method") or body.get("method") or "POST")
    path = str(detail.get("path") or "-")
    state = str(detail.get("state") or "-")
    status = detail.get("http_status")
    status_s = str(status) if status is not None else "-"
    add_line(Text(f"Request {rid} | {model} | {method} {path} | {state} | HTTP {status_s}", style=f"{ACCENT} bold"))

    meta_items = []
    for key in ("max_tokens", "reasoning_effort", "stream", "session_id"):
        if body.get(key) is not None:
            meta_items.append(f"{key}={body[key]}")
    if meta_items:
        add_line(Text("Meta: " + " | ".join(meta_items), style=MUTED))
    if detail.get("input_truncated"):
        add_line(Text("Note: request input was truncated by monitor capture", style=AMBER))

    err = detail.get("error")
    if err:
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        add_line(Text(f"Error: {msg}", style=f"{ERROR_RED} bold"))

    add_line(Text(""))
    add_line(Text("=== Input conversation ===", style=f"{ACCENT} bold"))
    messages, body = parse_input_messages(detail.get("input"))
    if messages:
        for m in messages:
            role = str(m.get("role") or "unknown")
            rstyle = ROLE_STYLES.get(role, ACCENT)
            add_line(Text(f"[{role}]", style=f"{rstyle} bold"))
            content = flatten_content(m.get("content"))
            if content:
                add_block(content, BODY)
            tool_calls = m.get("tool_calls") if isinstance(m.get("tool_calls"), list) else []
            for call in tool_calls:
                name, args, _ = _tool_call_fields(call)
                add_line(Text(f"-> {name}({_compact_args(args)})", style=AMBER))
    elif body:
        prompt = body.get("prompt")
        if prompt is not None:
            add_block(flatten_content(prompt), BODY)
        else:
            add_line(Text("(request body has no messages list; open Raw for full body)", style=MUTED))
    else:
        add_line(Text("(no input recorded)", style=MUTED))

    add_line(Text(""))
    add_line(Text("=== Answer ===", style=f"{ACCENT} bold"))
    output = detail.get("output")
    out_text = output if isinstance(output, str) else (flatten_content(output) if output is not None else "")
    if out_text:
        add_block(out_text, BODY)
    else:
        add_line(Text("(no answer yet)", style=MUTED))

    if truncated:
        lines.append(Text("... [truncated in preview; open full view or Raw for complete payload]", style=AMBER))
    plain = "\n".join(t.plain for t in lines)
    return lines, plain


class RequestDetailModal(ModalScreen[None]):
    """Full-screen reader for a request detail with switchable detail views."""

    BINDINGS = [
        Binding("escape", "close_detail", "Close"),
        Binding("q", "close_detail", "Close"),
    ]

    DEFAULT_CSS = """
    #req-modal-dialog {
        width: 94%;
        height: 90%;
        background: $surface;
        border: round $primary;
        padding: 0 1;
        layout: vertical;
    }
    #req-modal-title {
        height: 1;
        color: $primary;
        text-style: bold;
    }
    #req-modal-scroll {
        height: 1fr;
        width: 100%;
    }
    #req-modal-detail-text {
        height: auto;
        width: 100%;
    }
    #req-modal-bar {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    #req-modal-view {
        width: 18;
        height: 3;
    }
    #req-modal-fill {
        width: 1fr;
        height: 1;
    }
    #req-modal-close {
        width: 11;
        min-width: 11;
        height: 3;
    }
    """

    def __init__(
        self,
        detail: dict[str, Any] | None = None,
        text: str = "",
        view_mode: str = "read",
        request_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._detail = detail
        self._view_mode = view_mode if view_mode in {v for _, v in DETAIL_VIEWS} else "read"
        self.request_id = request_id or (str(detail.get("id")) if isinstance(detail, dict) and detail.get("id") else None)
        self._plain = text
        if detail is not None:
            _, self._plain = build_detail(detail, self._view_mode)
        self.styles.align_horizontal = "center"
        self.styles.align_vertical = "middle"

    def compose(self) -> ComposeResult:
        title = f"Request {self.request_id} detail" if self.request_id else "Request detail"
        with Vertical(id="req-modal-dialog"):
            yield Static(title, id="req-modal-title", markup=False)
            with VerticalScroll(id="req-modal-scroll"):
                yield Static(self._plain, id="req-modal-detail-text", markup=False)
            with Horizontal(id="req-modal-bar"):
                yield Select(DETAIL_VIEWS, value=self._view_mode, allow_blank=False, compact=True, id="req-modal-view")
                yield Static("", id="req-modal-fill", markup=False)
                yield Button("Close", id="req-modal-close", variant="primary")

    def update_detail(self, detail: dict[str, Any]) -> None:
        if not isinstance(detail, dict):
            return
        self._detail = detail
        self._plain = build_detail(detail, self._view_mode)[1]
        self.query_one("#req-modal-detail-text", Static).update(self._plain)

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "req-modal-view":
            return
        self._view_mode = str(event.value)
        if self._detail is not None:
            self.update_detail(self._detail)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "req-modal-close":
            event.stop()
            self.dismiss(None)

    def action_close_detail(self) -> None:
        self.dismiss(None)


class RequestsView(Widget):
    """k9s-style master-detail request inspector with honest session Answer Now."""

    DEFAULT_CSS = """
    #req-toolbar {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    #req-status-filter {
        width: 14;
        height: 3;
    }
    #req-model-filter {
        width: 22;
        height: 3;
        margin-left: 1;
    }
    #req-filter {
        width: 1fr;
        height: 3;
        margin-left: 1;
    }
    #btn-req-refresh {
        width: 11;
        min-width: 11;
        height: 3;
        margin-left: 1;
    }
    #requests-body {
        height: 1fr;
        width: 100%;
        layout: horizontal;
    }
    #req-left {
        width: 3fr;
        height: 1fr;
        border: round $primary 35%;
        background: $surface;
        layout: vertical;
    }
    #req-summary {
        height: 1;
        width: 100%;
        color: $text-muted;
        padding: 0 1;
    }
    #requests-table {
        height: 1fr;
        width: 100%;
    }
    #req-right {
        width: 2fr;
        height: 1fr;
        border: round $primary 35%;
        background: $surface;
        layout: vertical;
        margin-left: 1;
    }
    #req-detail-bar {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    #req-detail-title {
        width: 1fr;
        height: 3;
        content-align: left middle;
        text-style: bold;
        color: $primary;
        padding-left: 1;
    }
    #detail-view-select {
        width: 18;
        height: 3;
    }
    #request-detail {
        height: 1fr;
        width: 100%;
    }
    #request-detail-log {
        height: 1fr;
        width: 100%;
        background: $surface;
        padding: 0 1;
        scrollbar-size: 1 1;
    }
    #req-actions {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    #req-actions Button {
        height: 3;
        margin-right: 1;
    }
    #btn-answer-now {
        width: 15;
        min-width: 15;
    }
    #btn-copy-detail {
        width: 15;
        min-width: 15;
    }
    #btn-copy-curl {
        width: 13;
        min-width: 13;
    }
    #btn-clear-monitor {
        width: 18;
        min-width: 18;
    }
    #btn-open-web-monitor {
        width: 14;
        min-width: 14;
    }
    """

    COLUMNS = [
        ("Time", 8),
        ("Model", 14),
        ("State", 10),
        ("TTFT", 6),
        ("tok/s", 7),
        ("Tokens", 10),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.styles.width = "1fr"
        self.styles.height = "1fr"
        self.styles.layout = "vertical"
        self._active = True
        self._closed = False
        self._unmounted = False
        self._fetching = False
        self._queued_refresh = False
        self._populating = False
        self._clearing = False
        self._timer: Any = None
        self._detail_timer: Any = None
        self._detail_token = 0
        self._records: list[dict[str, Any]] = []
        self._in_flight_count = 0
        self._model_values: list[str] = []
        self._offline_msg: str | None = None
        self._detail_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._current_detail: dict[str, Any] | None = None
        self._detail_for_id: str | None = None
        self.detail_view = "read"
        self.selected_request_id: str | None = None
        self.current_detail_text: str = ""

    def compose(self) -> ComposeResult:
        with Horizontal(id="req-toolbar"):
            yield Select(
                [("All", "all"), ("Active", "active"), ("Errors", "errors")],
                value="all",
                allow_blank=False,
                compact=True,
                id="req-status-filter",
            )
            yield Select(
                [("All models", "__all__")],
                value="__all__",
                allow_blank=False,
                compact=True,
                id="req-model-filter",
            )
            yield Input(placeholder="Filter id, path, model (/)", id="req-filter")
            yield Button("Refresh", id="btn-req-refresh")

        with Horizontal(id="requests-body"):
            with Vertical(id="req-left"):
                yield Static("0 shown | 0 in flight", id="req-summary", markup=False)
                yield DataTable(id="requests-table", cursor_type="row")
            with Vertical(id="req-right"):
                with Horizontal(id="req-detail-bar"):
                    yield Static("Detail", id="req-detail-title", markup=False)
                    yield Select(DETAIL_VIEWS, value="read", allow_blank=False, compact=True, id="detail-view-select")
                with Container(id="request-detail"):
                    yield RichLog(id="request-detail-log", wrap=True, markup=False, auto_scroll=False)

        with Horizontal(id="req-actions"):
            yield Button("Answer now", id="btn-answer-now", variant="primary")
            yield Button("Copy detail", id="btn-copy-detail")
            yield Button("Copy curl", id="btn-copy-curl")
            yield Button("Clear finished", id="btn-clear-monitor")
            yield Button("Open web", id="btn-open-web-monitor")

    def on_mount(self) -> None:
        self._unmounted = False
        self._closed = False
        table = self.query_one("#requests-table", DataTable)
        if not table.columns:
            for label, width in self.COLUMNS:
                table.add_column(label, width=width)
        log = self.query_one("#request-detail-log", RichLog)
        log.write(Text("Select a request to inspect details.", style=MUTED))
        if self._active:
            self._start_timer()
            self.refresh_data()

    def on_unmount(self) -> None:
        self._unmounted = True
        self._closed = True
        self._active = False
        self._stop_timer()
        self._cancel_detail_timer()

    def _start_timer(self) -> None:
        self._stop_timer()
        self._timer = self.set_interval(1.5, self._on_poll_tick)

    def _stop_timer(self) -> None:
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def _cancel_detail_timer(self) -> None:
        if self._detail_timer is not None:
            try:
                self._detail_timer.stop()
            except Exception:
                pass
            self._detail_timer = None

    def _on_poll_tick(self) -> None:
        self.refresh_data()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if not self._active:
            self._stop_timer()
            self._cancel_detail_timer()
            return
        if not self._unmounted and not self._closed:
            self._start_timer()
            self.refresh_data()

    def refresh_data(self) -> None:
        if self._closed or self._unmounted or not self._active:
            return
        try:
            if self.styles.display == "none":
                return
        except Exception:
            pass
        if self._fetching:
            self._queued_refresh = True
            return
        self._fetching = True
        try:
            self.run_worker(self._fetch_monitor_worker, thread=True, exclusive=False)
        except Exception:
            self._fetching = False

    def _fetch_monitor_worker(self) -> None:
        c = self.app.new_client(timeout=3.0)
        try:
            data = c.monitor(timeout=3.0)
            if self._closed or self._unmounted:
                return
            self.app.call_from_thread(self._apply_monitor, data)
        except Exception as exc:
            msg = clean_error_message(exc)
            if self._closed or self._unmounted:
                return
            try:
                self.app.call_from_thread(self._apply_monitor_error, msg)
            except RuntimeError:
                self._fetching = False
        finally:
            c.close()

    def _apply_monitor(self, data: Any) -> None:
        self._fetching = False
        if self._closed or self._unmounted:
            return
        data = data if isinstance(data, dict) else {}
        records = [r for r in (data.get("requests") or []) if isinstance(r, dict)]
        self._records = records
        in_flight = data.get("in_flight")
        self._in_flight_count = int(in_flight) if isinstance(in_flight, int) else sum(1 for r in records if r.get("finished_at") is None)
        self._offline_msg = None
        self._sync_model_options(records)
        self._apply_filters()

        if self._queued_refresh and self._active:
            self._queued_refresh = False
            self.refresh_data()

    def _apply_monitor_error(self, msg: str) -> None:
        self._fetching = False
        if self._closed or self._unmounted:
            return
        first_outage = self._offline_msg is None
        self._offline_msg = msg or "server unreachable"
        self._update_summary()
        if first_outage:
            self.app.notify_info(f"Monitor unreachable: {self._offline_msg}"[:160])

    def _sync_model_options(self, records: list[dict[str, Any]]) -> None:
        models = sorted({str(r.get("model")) for r in records if r.get("model")})
        sel = self.query_one("#req-model-filter", Select)
        current = sel.value if sel.value is not Select.NULL else "__all__"
        if models == self._model_values:
            return
        self._model_values = models
        opts = [("All models", "__all__")] + [(m, m) for m in models]
        sel.set_options(opts)
        desired = str(current) if str(current) in {v for _, v in opts} else "__all__"
        if sel.value != desired:
            sel.value = desired

    def _filtered_records(self) -> list[dict[str, Any]]:
        try:
            status_val = str(self.query_one("#req-status-filter", Select).value)
        except Exception:
            status_val = "all"
        try:
            model_val = str(self.query_one("#req-model-filter", Select).value)
        except Exception:
            model_val = "__all__"
        try:
            query = self.query_one("#req-filter", Input).value.strip().lower()
        except Exception:
            query = ""

        out: list[dict[str, Any]] = []
        for r in self._records:
            if status_val == "active" and r.get("finished_at") is not None:
                continue
            if status_val == "errors" and not _is_error_record(r):
                continue
            if model_val and model_val != "__all__" and str(r.get("model") or "") != model_val:
                continue
            if query:
                err = r.get("error")
                err_msg = str(err.get("message") or "") if isinstance(err, dict) else str(err or "")
                hay = " ".join([
                    str(r.get("id") or ""),
                    str(r.get("path") or ""),
                    str(r.get("model") or ""),
                    str(r.get("state") or ""),
                    err_msg,
                ]).lower()
                if query not in hay:
                    continue
            out.append(r)
        return out

    def _state_cell(self, r: dict[str, Any]) -> Text:
        state = str(r.get("state") or "-")
        color = BODY
        if state in ("generating", "answering", "streaming", "reading"):
            color = ACCENT
        elif state in ("completed", "done"):
            color = GREEN
        elif _is_error_record(r) or state == "error":
            color = ERROR_RED
        elif state in ("queued", "pending", "paused"):
            color = AMBER
        return Text(state, style=color)

    def _row_values(self, r: dict[str, Any]) -> list[Any]:
        usage = r.get("usage") if isinstance(r.get("usage"), dict) else {}
        timings = r.get("timings") if isinstance(r.get("timings"), dict) else {}
        ttft = r.get("first_token_s")
        tps = timings.get("predicted_per_second")
        pt = usage.get("prompt_tokens", timings.get("prompt_n"))
        ct = usage.get("completion_tokens", timings.get("predicted_n", timings.get("generated")))
        tokens = f"{pt}/{ct}" if pt is not None or ct is not None else "-"
        return [
            _fmt_clock(r.get("started_at")),
            str(r.get("model") or "-"),
            self._state_cell(r),
            f"{ttft:.2f}s" if isinstance(ttft, (int, float)) else "-",
            f"{tps:.1f}" if isinstance(tps, (int, float)) else "-",
            tokens,
        ]

    def _apply_filters(self) -> None:
        if self._closed or self._unmounted:
            return
        filtered = self._filtered_records()
        table = self.query_one("#requests-table", DataTable)
        prev_selected = self.selected_request_id
        self._populating = True
        try:
            table.clear(columns=False)
            for r in filtered:
                rid = str(r.get("id"))
                table.add_row(*self._row_values(r), key=rid)
            ids = [str(r.get("id")) for r in filtered]
            target: str | None = None
            if ids:
                target = prev_selected if prev_selected in ids else ids[0]
                idx = ids.index(target)
                try:
                    table.move_cursor(row=idx, column=0, scroll=False)
                except Exception:
                    pass
        finally:
            self._populating = False

        self._update_summary()
        self.selected_request_id = target
        if target is None:
            return
        if target != prev_selected or self._detail_for_id != target:
            self._select_request(target)

    def _update_summary(self) -> None:
        try:
            summary = self.query_one("#req-summary", Static)
        except Exception:
            return
        shown = len(self._filtered_records())
        if self._offline_msg:
            text = f"Server unreachable - showing last known ({shown} shown)"
        else:
            text = f"{shown} shown | {self._in_flight_count} in flight"
        summary.update(text)

    def _select_request(self, rid: str) -> None:
        self.selected_request_id = rid
        self._detail_token += 1
        token = self._detail_token
        self._cancel_detail_timer()
        cached = self._detail_cache.get(rid)
        now = time.monotonic()
        if cached and now - cached[0] < 2.0:
            self._render_detail(rid, cached[1])
            return
        if self._current_detail is None and self.current_detail_text == "":
            self._write_log_lines([Text("Loading details...", style=MUTED)], "Loading details...")
        self._detail_timer = self.set_timer(0.06, lambda: self._start_detail_fetch(rid, token))

    def _start_detail_fetch(self, rid: str, token: int) -> None:
        self._detail_timer = None
        if self._closed or self._unmounted or token != self._detail_token or self.selected_request_id != rid:
            return
        try:
            self.run_worker(lambda: self._fetch_detail_worker(rid, token), thread=True, exclusive=False)
        except Exception:
            pass

    def _fetch_detail_worker(self, rid: str, token: int) -> None:
        c = self.app.new_client(timeout=3.0)
        try:
            detail = c.monitor(request_id=rid, timeout=3.0)
            self._detail_cache[rid] = (time.monotonic(), detail)
            if self._closed or self._unmounted:
                return
            self.app.call_from_thread(self._apply_detail_result, rid, token, detail, None)
        except Exception as exc:
            msg = clean_error_message(exc)
            if self._closed or self._unmounted:
                return
            try:
                self.app.call_from_thread(self._apply_detail_result, rid, token, None, msg)
            except RuntimeError:
                pass
        finally:
            c.close()

    def _apply_detail_result(
        self,
        rid: str,
        token: int,
        detail: dict[str, Any] | None,
        error: str | None,
    ) -> None:
        if self._closed or self._unmounted or token != self._detail_token or rid != self.selected_request_id:
            return
        if detail is not None:
            self._detail_cache[rid] = (time.monotonic(), detail)
            self._render_detail(rid, detail)
            return
        if error and self._current_detail is None:
            self._write_log_lines([Text(f"Detail unavailable: {error}", style=ERROR_RED)], f"Detail unavailable: {error}")

    def _render_detail(self, rid: str, detail: dict[str, Any]) -> None:
        self._current_detail = detail
        self._detail_for_id = rid
        mode_sel = self.query_one("#detail-view-select", Select)
        mode = str(mode_sel.value) if mode_sel.value is not Select.NULL else self.detail_view
        self.detail_view = mode
        lines, plain = build_detail(detail, mode)
        self._write_log_lines(lines, plain)
        if isinstance(self.app.screen, RequestDetailModal):
            modal = self.app.screen
            if modal.request_id is None or modal.request_id == rid:
                modal.update_detail(detail)

    def _write_log_lines(self, lines: list[Text], plain: str) -> None:
        self.current_detail_text = plain
        self._last_detail_lines = list(lines)
        self._flush_wrapped_lines(reset_scroll=True)

    def _flush_wrapped_lines(self, reset_scroll: bool = False) -> None:
        import io as _io
        from rich.console import Console as _Console
        try:
            log = self.query_one("#request-detail-log", RichLog)
        except Exception:
            return
        lines = getattr(self, "_last_detail_lines", None) or []
        w = int(getattr(log.size, "width", 0) or 0)
        if w <= 10:
            parent = self.query_one("#request-detail") if self.query("#request-detail") else None
            w = int(getattr(parent.size, "width", 0) or 0) if parent is not None else 0
        w = max(24, (w or 72) - 3)
        con = _Console(width=w, file=_io.StringIO(), color_system=None, legacy_windows=False)
        log.clear()
        for ln in lines:
            for part in ln.wrap(con, width=w, overflow="fold", no_wrap=False):
                log.write(part)
        if reset_scroll:
            log.scroll_home(animate=False)

    def on_resize(self, event: Any) -> None:
        if not getattr(self, "_last_detail_lines", None):
            return
        def _rerender() -> None:
            try:
                if self._closed or self._unmounted:
                    return
                self._flush_wrapped_lines(reset_scroll=False)
            except Exception:
                pass
        self.call_after_refresh(_rerender)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "requests-table" or self._populating:
            return
        if event.row_key is None or event.row_key.value is None:
            return
        rid = str(event.row_key.value)
        if rid and rid != self.selected_request_id:
            self._select_request(rid)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "requests-table" or event.row_key is None:
            return
        rid = str(event.row_key.value)
        if rid and rid != self.selected_request_id:
            self._select_request(rid)
        detail = self._current_detail if self._detail_for_id == rid else None
        modal = RequestDetailModal(
            detail=detail,
            text=self.current_detail_text,
            view_mode=self.detail_view,
            request_id=rid or self.selected_request_id,
        )
        self.app.push_screen(modal)

    def on_select_changed(self, event: Select.Changed) -> None:
        sid = event.select.id
        if sid in ("req-status-filter", "req-model-filter"):
            self._apply_filters()
        elif sid == "detail-view-select":
            self.detail_view = str(event.value)
            if self._current_detail is not None and self._detail_for_id == self.selected_request_id:
                lines, plain = build_detail(self._current_detail, self.detail_view)
                self._write_log_lines(lines, plain)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "req-filter":
            self._apply_filters()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-req-refresh":
            self.refresh_data()
        elif bid == "btn-answer-now":
            self._answer_now_action()
        elif bid == "btn-copy-detail":
            self._copy_detail_action()
        elif bid == "btn-copy-curl":
            self._copy_curl_action()
        elif bid == "btn-clear-monitor":
            self._clear_finished_action()
        elif bid == "btn-open-web-monitor":
            self._open_web_monitor_action()

    def _base_api_url(self) -> str:
        try:
            info = self.app.supervisor.get_instance(getattr(self.app, "current_instance_id", None)).info
            return str(info.base_url).rstrip("/")
        except Exception:
            pass
        try:
            return str(self.app.current_client().base_url).rstrip("/")
        except Exception:
            return "http://127.0.0.1:8080"

    def _answer_now_action(self) -> bool:
        rid = self.selected_request_id
        if not rid:
            self.app.notify_info("Select a request first to use Answer now")
            return False
        summary = next((dict(r) for r in self._records if str(r.get("id")) == rid), {})
        try:
            self.run_worker(lambda: self._answer_worker(rid, summary), thread=True, exclusive=False)
        except Exception as exc:
            self.app.notify_info(f"Answer now failed: {clean_error_message(exc)}")
        return True

    def _answer_worker(self, rid: str, summary: dict[str, Any]) -> None:
        c = self.app.new_client(timeout=5.0)
        try:
            cached = self._detail_cache.get(rid)
            detail = cached[1] if cached and (time.monotonic() - cached[0] < 5.0) else None
            if detail is None:
                try:
                    fetched = c.monitor(request_id=rid, timeout=3.0)
                    if isinstance(fetched, dict):
                        detail = fetched
                        self._detail_cache[rid] = (time.monotonic(), fetched)
                except Exception:
                    detail = cached[1] if cached else None
            if detail is None:
                raise RuntimeError("request detail unavailable")
            _, body = parse_input_messages(detail.get("input"))
            sid = body.get("session_id") or detail.get("session_id")
            cid = detail.get("client_id") or summary.get("client_id")
            if isinstance(sid, str) and sid.strip():
                sid = sid.strip()
                c.answer_now(session_id=sid)
                msg = f"Answer now sent (session {sid})"
            elif isinstance(cid, str) and cid.strip():
                cid = cid.strip()
                c.answer_now(request_id=cid)
                msg = f"Answer now sent (client {cid})"
            else:
                msg = "Answer now needs session_id in request body (monitor id is not accepted by Basalt)"
            if not self._closed:
                self.app.call_from_thread(self.app.notify_info, msg)
        except Exception as exc:
            msg = f"Answer now failed: {clean_error_message(exc)}"
            if not self._closed:
                try:
                    self.app.call_from_thread(self.app.notify_info, msg)
                except RuntimeError:
                    pass
        finally:
            c.close()

    def _copy_detail_action(self) -> None:
        self.app.copy_text(self.current_detail_text or "")
        self.app.notify_info("Detail copied")

    def _copy_curl_action(self) -> None:
        rid = self.selected_request_id
        summary = next((r for r in self._records if str(r.get("id")) == rid), {})
        detail = self._current_detail if self._detail_for_id == rid else {}
        path = str((detail or {}).get("path") or summary.get("path") or "/v1/chat/completions")
        raw_input = (detail or {}).get("input")
        if raw_input is None and summary.get("messages"):
            raw_input = json.dumps({"model": summary.get("model"), "messages": summary.get("messages")}, ensure_ascii=True)
        _, body = parse_input_messages(raw_input) if raw_input is not None else ({}, {})
        if body:
            payload = json.dumps(body, ensure_ascii=True)
        elif raw_input is not None:
            payload = str(raw_input)
        else:
            payload = json.dumps({"model": summary.get("model") or "model", "messages": []}, ensure_ascii=True)
        cmd = f"curl -sS -X POST \"{self._base_api_url()}{path}\" -H \"Content-Type: application/json\" -d '{payload}'"
        self.app.copy_text(cmd)
        self.app.notify_info("curl command copied")

    def _clear_finished_action(self) -> None:
        if self._clearing:
            return
        modal = ConfirmModal(
            "Clear finished requests",
            "Remove completed and failed requests from the monitor? Active requests stay.",
            confirm_label="Clear",
            danger=True,
        )
        self.app.push_screen(modal, self._on_clear_confirmed)

    def _on_clear_confirmed(self, confirmed: bool | None) -> None:
        if not confirmed:
            return
        self._clearing = True
        try:
            self.run_worker(self._clear_worker, thread=True, exclusive=False)
        except Exception as exc:
            self._clearing = False
            self.app.notify_info(f"Clear failed: {clean_error_message(exc)}")

    def _clear_worker(self) -> None:
        c = self.app.new_client(timeout=5.0)
        try:
            c.clear_monitor()
            if not self._closed:
                self.app.call_from_thread(self._after_clear, True, "")
        except Exception as exc:
            if not self._closed:
                self.app.call_from_thread(self._after_clear, False, clean_error_message(exc))
        finally:
            c.close()

    def _after_clear(self, ok: bool, err: str) -> None:
        self._clearing = False
        if ok:
            self.app.notify_info("Cleared finished requests")
            self.refresh_data()
        else:
            self.app.notify_info(f"Clear failed: {err}")

    def _open_web_monitor_action(self) -> None:
        web_url = ""
        try:
            info = self.app.supervisor.get_instance(getattr(self.app, "current_instance_id", None)).info
            web_url = str(info.web_url)
        except Exception:
            pass
        if not web_url:
            web_url = self._base_api_url()
        self.app.open_url(f"{web_url.rstrip('/')}/api-monitor")

    def focus_default(self) -> None:
        try:
            self.query_one("#requests-table", DataTable).focus()
        except Exception:
            self.focus()

    def handle_shortcut(self, key: str) -> bool:
        if key == "a":
            self._answer_now_action()
            return True
        if key == "C":
            self._clear_finished_action()
            return True
        if key == "y":
            self._copy_detail_action()
            return True
        if key == "r":
            self.refresh_data()
            return True
        if key == "/":
            self.query_one("#req-filter", Input).focus()
            return True
        return False

    def key_hints(self) -> list[tuple[str, str]]:
        return [("a", "Answer now"), ("y", "Copy detail"), ("C", "Clear done"), ("/", "Filter"), ("r", "Refresh")]
