"""Management view: LogsView live log console."""

from __future__ import annotations

import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, RichLog, Select, Static

from basalt_launcher import paths
from basalt_launcher.types import ApiError
from basalt_launcher.widgets import StatusBadge

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_RESET_BANNER = "--- stream reset or server restart (new instance) ---"
_DROPPED_BANNER = "--- some log lines were dropped due to ring buffer overflow ---"
_LEVEL_RANK = {"info": 0, "warn": 1, "error": 2}


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _normalize_level(raw: Any) -> str:
    value = str(raw or "info").strip().lower()
    if "err" in value:
        return "error"
    if "warn" in value:
        return "warn"
    return "info"


def _normalize_src(raw: Any) -> str:
    return "eng" if str(raw or "").strip().lower() == "eng" else "srv"


def _normalize_entry(raw: dict[str, Any]) -> dict[str, Any]:
    t_val = raw.get("t") or 0.0
    try:
        t_float = float(t_val)
    except (TypeError, ValueError):
        t_float = 0.0
    id_val = raw.get("id")
    try:
        entry_id = int(id_val) if id_val is not None else None
    except (TypeError, ValueError):
        entry_id = None
    raw_src = str(raw.get("src") or "srv")
    return {
        "id": entry_id,
        "t": t_float,
        "src": _normalize_src(raw_src),
        "raw_src": raw_src,
        "lvl": _normalize_level(raw.get("lvl")),
        "msg": _strip_ansi(str(raw.get("msg") or "")),
        "local": bool(raw.get("local", False)),
        "is_banner": bool(raw.get("is_banner", False)),
    }


def _format_entry(entry: dict[str, Any]) -> str:
    if entry.get("is_banner"):
        return str(entry.get("msg") or "")
    t_val = entry.get("t") or 0.0
    time_str = datetime.fromtimestamp(t_val).strftime("%H:%M:%S") if t_val else "--:--:--"
    level_tag = str(entry.get("lvl") or "info").upper()
    src_tag = str(entry.get("src") or "srv")
    return f"{time_str} [{level_tag:<5}] [{src_tag}] {entry.get('msg') or ''}"


class LogsView(Widget):
    """Live log console view placed inside ContentSwitcher or a test HostApp."""

    DEFAULT_CSS = """
    .logs-view {
        width: 1fr;
        height: 1fr;
        layout: vertical;
    }
    .logs-view .log-toolbar {
        width: 1fr;
        height: 3;
        align: left middle;
    }
    .logs-view #log-level {
        width: 22;
        margin: 0 1 0 0;
    }
    .logs-view #log-source {
        width: 20;
        margin: 0 1 0 0;
    }
    .logs-view #log-regex {
        width: 12;
        height: 3;
        margin: 0 1 0 0;
    }
    .logs-view #log-filter {
        width: 1fr;
        margin: 0;
    }
    .logs-view #log-state {
        margin: 0 1 0 0;
        min-width: 10;
        text-align: center;
    }
    .logs-view .log-btn {
        width: auto;
        min-width: 10;
        height: 3;
        padding: 0 1;
        margin: 0 1 0 0;
    }
    .logs-view #log-status-note {
        height: 1;
        padding: 0 1;
        color: $text-muted;
    }
    .logs-view #log-view {
        width: 1fr;
        height: 1fr;
        border: round $primary 35%;
        background: $surface;
    }
    """

    BINDINGS = [
        Binding("f", "toggle_follow", "Follow", show=False),
        Binding("p", "toggle_pause", "Pause", show=False),
        Binding("E", "export_logs", "Export", show=False),
        Binding("slash", "focus_filter", "Filter", show=False),
        Binding("pageup", "unfollow", "Page up", show=False),
        Binding("end", "follow_end", "End", show=False),
        Binding("G", "follow_end", "Bottom", show=False),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("logs-view")
        self.follow: bool = True
        self.paused_render: bool = False
        self.visible_lines: list[str] = []
        self.last_export_path: Path | None = None
        self.filter_error: str = ""
        self.status_text: str = "LIVE"
        self.match_count: int = 0
        self._all_entries: list[dict[str, Any]] = []
        self._seen_ids: set[int] = set()
        self._max_buffer: int = 5000
        self._stop_event = threading.Event()
        self._restart_event = threading.Event()
        self._stream_thread: threading.Thread | None = None
        self._active: bool = True
        self._mounted: bool = False
        self._cursor: int | None = None
        self._instance_id: str | None = None
        self._served_instance_id: str | None = None
        self._last_instance_id: str | None = None
        self._last_seen_id: int = 0
        self._last_status_msg: str = ""
        self._lifecycle_lock = threading.Lock()

    def compose(self) -> ComposeResult:
        with Horizontal(classes="log-toolbar"):
            yield Select(
                [("All levels", "all"), ("Warn and above", "warn"), ("Errors only", "error")],
                value="all",
                allow_blank=False,
                id="log-level",
            )
            yield Select(
                [("All sources", "all"), ("Server (srv)", "srv"), ("Engine (eng)", "eng")],
                value="all",
                allow_blank=False,
                id="log-source",
            )
            yield Checkbox("Regex", value=False, id="log-regex")
            yield Input(placeholder="Filter logs (/)", id="log-filter")
        with Horizontal(classes="log-toolbar"):
            yield StatusBadge("LIVE", kind="ok", id="log-state")
            yield Button("Follow: on", id="btn-follow", classes="log-btn")
            yield Button("Pause", id="btn-pause", classes="log-btn")
            clear_btn = Button("Clear view", id="btn-clear-view", classes="log-btn")
            clear_btn.tooltip = "Clear view (local display only)"
            yield clear_btn
            yield Button("Export", id="btn-export", classes="log-btn")
            yield Button("Wrap: off", id="btn-wrap", classes="log-btn")
        yield Static("", id="log-status-note")
        yield RichLog(
            id="log-view",
            markup=False,
            highlight=False,
            wrap=False,
            auto_scroll=False,
            max_lines=self._max_buffer,
        )

    def on_mount(self) -> None:
        self._mounted = True
        self._stop_event.clear()
        self._update_controls()
        self._render_all()
        if self._active:
            self._ensure_stream_thread()

    def on_unmount(self) -> None:
        self._mounted = False
        self._active = False
        self._stop_event.set()
        self._restart_event.set()
        with self._lifecycle_lock:
            thread = self._stream_thread
            self._stream_thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def set_active(self, active: bool) -> None:
        """Enable or disable live streaming (inactive tabs hold no SSE connection)."""
        self._active = bool(active)
        if self._active:
            if self._mounted and not self._stop_event.is_set():
                if self._stream_thread is None or not self._stream_thread.is_alive():
                    self._ensure_stream_thread()
                self._restart_event.set()
        else:
            self._restart_event.set()

    def refresh_data(self) -> None:
        """Trigger a non-blocking re-anchor refresh of logs."""
        self._restart_event.set()
        if self._mounted and self._active and (
            self._stream_thread is None or not self._stream_thread.is_alive()
        ):
            self._ensure_stream_thread()
        if not self._mounted or self._stop_event.is_set():
            return
        try:
            self.run_worker(self._refresh_once, thread=True)
        except Exception:
            t = threading.Thread(target=self._refresh_once, name="ui-logs-refresh", daemon=True)
            t.start()

    def _refresh_once(self) -> None:
        try:
            client = self.app.current_client()
            data = client.logs(after=None, limit=200)
        except ApiError:
            self._post_local_tail()
            return
        except Exception:
            self._post_local_tail()
            return
        if not isinstance(data, dict):
            return
        lines = data.get("lines") or []
        if not lines and not self._all_entries:
            self._post_local_tail()
            return
        meta = {
            "instance_id": None,
            "reset": False,
            "dropped": False,
            "last": data.get("last"),
        }
        self._post_ui(self._ingest_lines, lines, meta)
        last = data.get("last")
        if last is not None:
            try:
                self._cursor = int(last)
            except (TypeError, ValueError):
                pass

    def _post_local_tail(self) -> None:
        try:
            inst = self.app.supervisor.get_instance(self.app.current_instance_id)
            tail = inst.read_startup_log_tail(200)
        except Exception:
            return
        self._post_ui(self._show_local_tail_if_empty, list(tail or []))

    def _get_client(self) -> Any:
        return self.app.current_client()

    def _get_launcher_instance_id(self) -> str:
        iid = self.app.current_instance_id
        if iid is not None:
            return str(iid)
        try:
            inst = self.app.supervisor.get_instance(None)
            info_id = getattr(getattr(inst, "info", None), "instance_id", None)
            if info_id:
                return str(info_id)
        except Exception:
            pass
        return "default"

    def _ensure_stream_thread(self) -> None:
        with self._lifecycle_lock:
            if not self._mounted or not self._active or self._stop_event.is_set():
                return
            if self._stream_thread is not None and self._stream_thread.is_alive():
                return
            t = threading.Thread(target=self._stream_loop, name="ui-logs-sse", daemon=True)
            self._stream_thread = t
            t.start()

    def _sleep_interruptible(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self._stop_event.is_set() and not self._restart_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._stop_event.wait(min(0.2, remaining))

    def _post_ui(self, fn: Any, *args: Any) -> bool:
        if self._stop_event.is_set() or not self._mounted:
            return False
        try:
            self.app.call_from_thread(fn, *args)
            return True
        except RuntimeError:
            return False
        except Exception:
            return False

    def _stream_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                if not self._active:
                    self._stop_event.wait(0.2)
                    continue
                try:
                    inst_id = self._get_launcher_instance_id()
                except Exception:
                    inst_id = "default"
                if self._served_instance_id is not None and self._served_instance_id != inst_id:
                    self._cursor = None
                    self._post_ui(self._reset_instance_cursor)
                self._served_instance_id = inst_id
                self._restart_event.clear()
                tail_posted = False

                while not self._stop_event.is_set() and self._active and not self._restart_event.is_set():
                    if self._get_launcher_instance_id_safe() not in (None, inst_id):
                        self._restart_event.set()
                        break
                    try:
                        client = self._get_client()
                        data = client.logs(after=self._cursor, limit=300)
                    except ApiError as exc:
                        if not tail_posted:
                            tail_posted = True
                            self._post_local_tail()
                        self._last_status_msg = f"Waiting for Basalt HTTP ({exc})"
                        self._post_ui(self._update_status_note)
                        self._sleep_interruptible(2.0)
                        continue
                    except Exception:
                        self._sleep_interruptible(2.0)
                        continue

                    if not isinstance(data, dict):
                        self._sleep_interruptible(2.0)
                        continue
                    lines = data.get("lines") or []
                    last = data.get("last")
                    if last is not None:
                        try:
                            self._cursor = int(last)
                        except (TypeError, ValueError):
                            pass
                    meta = {"instance_id": None, "reset": False, "dropped": False, "last": last}
                    if not self._post_ui(self._ingest_lines, lines, meta):
                        return
                    if not lines and not self._all_entries:
                        self._post_local_tail()
                    tail_posted = False
                    self._last_status_msg = ""
                    self._post_ui(self._update_status_note)
                    break

                if self._stop_event.is_set() or not self._active or self._restart_event.is_set():
                    if self._restart_event.is_set() and not self._stop_event.is_set():
                        continue
                    self._stop_event.wait(0.2)
                    continue

                try:
                    client = self._get_client()
                    stream = client.iter_log_stream(
                        after=self._cursor,
                        limit=500,
                        stop_event=self._stop_event,
                        read_timeout=15.0,
                    )
                    for frame in stream:
                        if self._stop_event.is_set() or self._restart_event.is_set() or not self._active:
                            break
                        if not isinstance(frame, dict):
                            continue
                        if not self._post_ui(self._apply_log_frame, frame):
                            return
                        nxt = frame.get("next") or frame.get("last")
                        if nxt is not None:
                            try:
                                self._cursor = int(nxt)
                            except (TypeError, ValueError):
                                pass
                except ApiError:
                    pass
                except RuntimeError:
                    if self._stop_event.is_set() or not self._mounted:
                        return
                except Exception:
                    pass

                self._sleep_interruptible(1.0)
        except Exception:
            return

    def _get_launcher_instance_id_safe(self) -> str | None:
        try:
            iid = self.app.current_instance_id
            return str(iid) if iid is not None else None
        except Exception:
            return None

    def _reset_instance_cursor(self) -> None:
        self._seen_ids.clear()
        self._last_seen_id = 0

    def _ingest_lines(self, lines: list[Any], meta: dict[str, Any] | None = None) -> None:
        meta = meta or {}
        added: list[dict[str, Any]] = []
        dropped_local = False
        for raw in lines:
            if isinstance(raw, dict):
                entry = _normalize_entry(raw)
                if not entry.get("local") and any(e.get("local") for e in self._all_entries):
                    self._all_entries = [e for e in self._all_entries if not e.get("local")]
                    dropped_local = True
            else:
                entry = self._make_local_entry(str(raw))
            entry_id = entry.get("id")
            if entry_id is not None:
                if entry_id in self._seen_ids:
                    continue
                self._seen_ids.add(entry_id)
                if entry_id > self._last_seen_id:
                    self._last_seen_id = entry_id
            self._all_entries.append(entry)
            added.append(entry)

        last = meta.get("last")
        if last is not None:
            try:
                self._cursor = int(last)
            except (TypeError, ValueError):
                pass

        if not added and not dropped_local:
            return
        if len(self._all_entries) > self._max_buffer:
            del self._all_entries[: len(self._all_entries) - self._max_buffer]
        if len(self._seen_ids) > self._max_buffer * 3:
            self._seen_ids = {
                int(e["id"]) for e in self._all_entries if e.get("id") is not None
            }
        if not self.paused_render:
            self._render_all()

    def _apply_log_frame(self, frame: dict[str, Any]) -> None:
        inst_id = frame.get("instance_id")
        inst_str = str(inst_id) if inst_id is not None else None
        instance_changed = (
            inst_str is not None
            and self._last_instance_id is not None
            and inst_str != self._last_instance_id
        )
        is_reset = bool(frame.get("reset"))

        if is_reset or instance_changed:
            self._seen_ids.clear()
            self._last_seen_id = 0
            if self._all_entries:
                self._append_banner(_RESET_BANNER)
        if inst_str is not None:
            self._instance_id = inst_str
            self._last_instance_id = inst_str
        if frame.get("dropped"):
            self._append_banner(_DROPPED_BANNER)

        meta = {
            "instance_id": inst_str,
            "reset": False,
            "dropped": False,
            "last": frame.get("next") or frame.get("last"),
        }
        self._ingest_lines(frame.get("lines") or [], meta)

    def _append_banner(self, text: str) -> None:
        if self._all_entries and self._all_entries[-1].get("is_banner") and self._all_entries[-1].get("msg") == text:
            return
        self._all_entries.append(
            {
                "id": None,
                "t": 0.0,
                "src": "srv",
                "raw_src": "srv",
                "lvl": "info",
                "msg": text,
                "local": False,
                "is_banner": True,
            }
        )
        if len(self._all_entries) > self._max_buffer:
            del self._all_entries[: len(self._all_entries) - self._max_buffer]
        if not self.paused_render:
            self._render_all()

    @staticmethod
    def _make_local_entry(line: str) -> dict[str, Any]:
        clean = _strip_ansi(line).rstrip("\r\n")
        low = clean.lower()
        lvl = "error" if "error" in low else ("warn" if "warn" in low else "info")
        return {
            "id": None,
            "t": 0.0,
            "src": "srv",
            "raw_src": "local",
            "lvl": lvl,
            "msg": clean,
            "local": True,
            "is_banner": False,
        }

    def _show_local_tail_if_empty(self, lines: list[str]) -> None:
        has_server_entries = any(
            not e.get("is_banner") and not e.get("local") for e in self._all_entries
        )
        if has_server_entries:
            return
        cleaned = [_strip_ansi(str(line)).rstrip("\r\n") for line in (lines or [])]
        cleaned = [c for c in cleaned if c.strip()]
        new_entries = [self._make_local_entry(line) for line in cleaned]
        if self._all_entries == new_entries:
            return
        self._all_entries = new_entries[-self._max_buffer :]
        if not self.paused_render:
            self._render_all()

    def _filter_controls(self) -> tuple[str, str, bool, str]:
        try:
            level = str(self.query_one("#log-level", Select).value)
            source = str(self.query_one("#log-source", Select).value)
            use_regex = bool(self.query_one("#log-regex", Checkbox).value)
            query = self.query_one("#log-filter", Input).value or ""
        except Exception:
            return "all", "all", False, ""
        return level, source, use_regex, query

    def _filtered_entries(self) -> tuple[list[dict[str, Any]], str, bool]:
        level_filter, source_filter, use_regex, query = self._filter_controls()
        min_rank = 0
        if level_filter == "warn":
            min_rank = 1
        elif level_filter == "error":
            min_rank = 2

        regex_obj = None
        regex_err = ""
        if query and use_regex:
            try:
                regex_obj = re.compile(query, re.IGNORECASE)
            except re.error as exc:
                regex_err = f"Invalid regex: {exc}"
        query_lower = query.lower()

        out: list[dict[str, Any]] = []
        for entry in self._all_entries:
            if entry.get("is_banner"):
                if not query:
                    out.append(entry)
                continue
            if _LEVEL_RANK.get(str(entry.get("lvl")), 0) < min_rank:
                continue
            if source_filter in ("srv", "eng") and entry.get("src") != source_filter:
                continue
            if query:
                if use_regex:
                    if regex_obj is None or regex_obj.search(str(entry.get("msg") or "")) is None:
                        continue
                elif query_lower not in _format_entry(entry).lower():
                    continue
            out.append(entry)
        return out, regex_err, bool(query)

    def _entry_renderable(self, entry: dict[str, Any]) -> Text:
        plain = _format_entry(entry)
        if entry.get("is_banner"):
            return Text(plain, style="bold cyan")
        lvl = entry.get("lvl")
        if lvl == "error":
            return Text(plain, style="bold red")
        if lvl == "warn":
            return Text(plain, style="yellow")
        if entry.get("local"):
            return Text(plain, style="dim")
        return Text(plain)

    def _render_all(self) -> None:
        filtered, regex_err, has_query = self._filtered_entries()
        self.filter_error = regex_err
        lines = [_format_entry(e) for e in filtered]
        self.visible_lines = lines
        self.match_count = len(lines)
        try:
            log_widget = self.query_one("#log-view", RichLog)
        except Exception:
            return
        log_widget.clear()
        for entry in filtered:
            log_widget.write(self._entry_renderable(entry), scroll_end=False)
        self._update_status_note(regex_err=regex_err, has_query=has_query)
        if self.follow and not self.paused_render:
            log_widget.scroll_end(animate=False)

    def _update_status_note(self, regex_err: str | None = None, has_query: bool | None = None) -> None:
        if regex_err is None:
            _, regex_err, _ = self._filtered_entries()
        if has_query is None:
            _, _, _, query = self._filter_controls()
            has_query = bool(query)
        note = ""
        if self.filter_error or regex_err:
            note = f"{self.filter_error or regex_err} (0 matches)"
        elif has_query:
            note = f"{len(self.visible_lines)} matches ({len(self._all_entries)} buffered)"
        else:
            note = f"{len(self.visible_lines)} lines ({len(self._all_entries)} buffered)"
        if self._last_status_msg and not (self.filter_error or regex_err):
            note = f"{note} | {self._last_status_msg}" if len(self._last_status_msg) < 60 else note
        try:
            self.query_one("#log-status-note", Static).update(note)
        except Exception:
            pass

    def _update_controls(self) -> None:
        follow_btn = self.query_one("#btn-follow", Button)
        follow_btn.label = f"Follow: {'on' if self.follow else 'off'}"
        pause_btn = self.query_one("#btn-pause", Button)
        pause_btn.label = "Resume" if self.paused_render else "Pause"
        wrap_btn = self.query_one("#btn-wrap", Button)
        wrap_on = bool(self.query_one("#log-view", RichLog).wrap)
        wrap_btn.label = f"Wrap: {'on' if wrap_on else 'off'}"
        self._update_state_badge()

    def _update_state_badge(self) -> None:
        if self.paused_render:
            text, kind = "PAUSED (buffering)", "warn"
        elif not self.follow:
            text, kind = "FOLLOW OFF", "muted"
        else:
            text, kind = "LIVE", "ok"
        self.status_text = text
        try:
            self.query_one("#log-state", StatusBadge).update_badge(text, kind)
        except Exception:
            pass

    def _set_follow(self, value: bool) -> None:
        self.follow = bool(value)
        self._update_controls()
        if self.follow and not self.paused_render:
            try:
                self.query_one("#log-view", RichLog).scroll_end(animate=False)
            except Exception:
                pass

    def toggle_follow(self) -> None:
        self._set_follow(not self.follow)

    def toggle_pause(self) -> None:
        self.paused_render = not self.paused_render
        self._update_controls()
        if not self.paused_render:
            self._render_all()

    def clear_view(self) -> None:
        """Clear local display buffer only (never touches server ring buffer)."""
        self._all_entries.clear()
        self._seen_ids.clear()
        self._last_seen_id = 0
        self.visible_lines.clear()
        self._render_all()

    def toggle_wrap(self) -> None:
        log_widget = self.query_one("#log-view", RichLog)
        log_widget.wrap = not log_widget.wrap
        self._render_all()

    def export_logs(self) -> Path | None:
        try:
            export_dir = paths.data_dir() / "logs"
            export_dir.mkdir(parents=True, exist_ok=True)
            path = export_dir / f"logs-export-{datetime.now():%Y%m%d-%H%M%S}.log"
            lines = list(self.visible_lines)
            body = "".join(f"{line}\n" for line in lines)
            path.write_text(body, encoding="utf-8")
            self.last_export_path = path
            self.app.notify_info(f"Exported {len(lines)} log lines to {path}")
            return path
        except Exception as exc:
            self._last_status_msg = f"Export failed: {exc}"
            self.app.notify_info(self._last_status_msg)
            return None

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id in ("log-level", "log-source"):
            event.stop()
            self._render_all()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "log-filter":
            event.stop()
            self._render_all()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "log-regex":
            event.stop()
            self._render_all()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "btn-follow":
            event.stop()
            self.toggle_follow()
        elif bid == "btn-pause":
            event.stop()
            self.toggle_pause()
        elif bid == "btn-clear-view":
            event.stop()
            self.clear_view()
        elif bid == "btn-export":
            event.stop()
            self.export_logs()
        elif bid == "btn-wrap":
            event.stop()
            self.toggle_wrap()

    def on_mouse_scroll_up(self, event: Any) -> None:
        self._set_follow(False)

    def action_toggle_follow(self) -> None:
        self.toggle_follow()

    def action_toggle_pause(self) -> None:
        self.toggle_pause()

    def action_export_logs(self) -> None:
        self.export_logs()

    def action_focus_filter(self) -> None:
        try:
            self.query_one("#log-filter", Input).focus()
        except Exception:
            pass

    def action_unfollow(self) -> None:
        self._set_follow(False)

    def action_follow_end(self) -> None:
        self._set_follow(True)
