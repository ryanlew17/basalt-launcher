"""LogsView: native console parity log viewer with deduplication and SSE streaming."""

from __future__ import annotations

import collections
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.events import MouseScrollUp
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, RichLog, Select, Static

from basalt_launcher import paths
from basalt_launcher.console_logs import (
    clean_message,
    filter_native_console,
    format_progress_line,
    normalize_level,
    normalize_src,
    parse_load_progress,
)
from basalt_launcher.types import ApiError, clean_error_message
from basalt_launcher.widgets import StatusBadge

_RESET_BANNER = "--- log stream reset / server restarted ---"
_DROPPED_BANNER = "--- some log lines were dropped ---"
_LEVEL_TAGS = {"info": "INFO", "warn": "WARN", "error": "ERROR"}
_LEVEL_RANK = {"info": 0, "warn": 1, "error": 2}


class LogsView(Widget):
    """Full-height log console with native engine filtering and live SSE follow."""

    DEFAULT_CSS = """
    #log-toolbar-1 {
        height: 3;
        width: 100%;
        layout: horizontal;
        align: left middle;
    }
    #log-mode {
        width: 24;
    }
    #log-level {
        width: 16;
        margin-left: 1;
    }
    #log-source {
        width: 15;
        margin-left: 1;
    }
    #log-filter {
        width: 1fr;
        height: 3;
        margin-left: 1;
    }
    #log-toolbar-2 {
        height: 3;
        width: 100%;
        layout: horizontal;
        align: left middle;
    }
    #log-regex {
        width: auto;
        height: 3;
        margin-right: 1;
    }
    #log-state {
        width: auto;
        height: 1;
        margin-right: 1;
    }
    #log-status-note {
        width: 1fr;
        height: 1;
        color: $text-muted;
        margin-right: 1;
    }
    #btn-follow, #btn-pause, #btn-wrap, #btn-export, #btn-clear-view {
        height: 3;
        width: 11;
        min-width: 11;
        margin-left: 1;
    }
    #log-progress {
        height: 1;
        width: 100%;
        color: $warning;
        padding: 0 1;
    }
    #log-view {
        height: 1fr;
        width: 100%;
        background: $surface;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.styles.height = "1fr"
        self.styles.width = "1fr"
        self.styles.layout = "vertical"
        self.add_class("logs-view")

        self.visible_lines: list[str] = []
        self.filter_error = ""
        self.match_count = 0
        self.follow = True
        self.paused_render = False
        self.last_export_path: Path | None = None
        self.status_text = "LIVE"

        self._mode = "native"
        self._level = "all"
        self._source = "all"
        self._active = True
        self._ready = False
        self._mounted_flag = False
        self._unmounted = False
        self._offline = False

        self._max_buffer = 5000
        self._render_cap = 1500
        self._all_entries: list[dict[str, Any]] = []
        self._boot_lines: list[str] = []
        self._seen_ids: set[Any] = set()
        self._seen_order: collections.deque[Any] = collections.deque()
        self._recent_msgs: dict[str, float] = {}

        self._cursor: int | None = None
        self._instance_id: str | None = None
        self._last_progress: tuple[int, int, float] | None = None
        self._progress_text = ""
        self._last_note = ""

        self._stop_event = threading.Event()
        self._conn_stop = threading.Event()
        self._stream_thread: threading.Thread | None = None
        self._progress_timer: Any = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="log-toolbar-1"):
            yield Select(
                [("Console (native)", "native"), ("Engine verbose (all)", "verbose")],
                id="log-mode",
                value="native",
                allow_blank=False,
                compact=True,
            )
            yield Select(
                [("All levels", "all"), ("Warn+", "warn"), ("Errors", "error")],
                id="log-level",
                value="all",
                allow_blank=False,
                compact=True,
            )
            yield Select(
                [("All src", "all"), ("Server", "srv"), ("Engine", "eng")],
                id="log-source",
                value="all",
                allow_blank=False,
                compact=True,
            )
            yield Input(placeholder="Filter logs (/)", id="log-filter")
        with Horizontal(id="log-toolbar-2"):
            yield Checkbox("Regex", value=False, id="log-regex")
            yield StatusBadge("LIVE", "ok", id="log-state", markup=False)
            yield Static("0 lines", id="log-status-note", markup=False)
            yield Button("Follow", compact=True, id="btn-follow", tooltip="Toggle auto-follow (f)")
            yield Button("Pause", compact=True, id="btn-pause", tooltip="Pause display updates (p)")
            yield Button("Wrap", compact=True, id="btn-wrap", tooltip="Toggle line wrapping")
            yield Button("Export", compact=True, id="btn-export", tooltip="Export visible lines (E)")
            yield Button(
                "Clear",
                compact=True,
                id="btn-clear-view",
                tooltip="Clears local display only",
            )
        progress = Static("", id="log-progress", markup=False)
        progress.display = False
        yield progress
        log_widget = RichLog(
            id="log-view",
            max_lines=5000,
            wrap=False,
            highlight=False,
            markup=False,
            auto_scroll=False,
        )
        log_widget.can_focus = True
        yield log_widget

    def on_mount(self) -> None:
        self._ready = True
        self._mounted_flag = True
        self._progress_timer = self.set_interval(1.0, self._update_progress_strip)
        self._update_status_badge()
        if self._active:
            self._ensure_stream_thread()

    def on_unmount(self) -> None:
        self._unmounted = True
        self._ready = False
        self._mounted_flag = False
        self._stop_event.set()
        self._conn_stop.set()
        if self._progress_timer is not None:
            try:
                self._progress_timer.stop()
            except Exception:
                pass
            self._progress_timer = None
        t = self._stream_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    # ------------------------------------------------------------------
    # Required View interface
    # ------------------------------------------------------------------

    def refresh_data(self) -> None:
        self._cursor = None
        self._conn_stop.set()
        self._ensure_stream_thread()

    def set_active(self, active: bool) -> None:
        active = bool(active)
        changed = active != self._active
        self._active = active
        if not active:
            self._conn_stop.set()
        elif changed or self._stream_thread is None:
            self.refresh_data()

    def focus_default(self) -> None:
        try:
            log_widget = self.query_one("#log-view", RichLog)
            log_widget.can_focus = True
            log_widget.focus()
        except Exception:
            pass

    def handle_shortcut(self, key: str) -> bool:
        if key == "f":
            self.toggle_follow()
            return True
        if key == "p":
            self.toggle_pause()
            return True
        if key == "E":
            self.export_logs()
            return True
        if key == "/":
            try:
                self.query_one("#log-filter", Input).focus()
            except Exception:
                pass
            return True
        if key == "r":
            self.refresh_data()
            return True
        return False

    def key_hints(self) -> list[tuple[str, str]]:
        return [("f", "Follow"), ("p", "Pause"), ("E", "Export"), ("/", "Filter")]

    # ------------------------------------------------------------------
    # Actions and controls
    # ------------------------------------------------------------------

    def toggle_follow(self) -> None:
        self.follow = not self.follow
        self._update_status_badge()
        if self.follow and self._ready:
            try:
                self.query_one("#log-view", RichLog).scroll_end(animate=False)
            except Exception:
                pass

    def toggle_pause(self) -> None:
        self.paused_render = not self.paused_render
        self._update_status_badge()
        if not self.paused_render:
            self._render_logs(force=True)

    def clear_view(self) -> None:
        self._all_entries.clear()
        self._boot_lines = []
        self._seen_ids.clear()
        self._recent_msgs.clear()
        self.visible_lines = []
        self.match_count = 0
        if self._ready:
            try:
                self.query_one("#log-view", RichLog).clear()
            except Exception:
                pass
            self._render_logs(force=True)

    def export_logs(self) -> Path | None:
        try:
            out_dir = paths.data_dir() / "logs"
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"logs-export-{datetime.now():%Y%m%d-%H%M%S}.log"
            body = "\n".join(self.visible_lines) + ("\n" if self.visible_lines else "")
            path.write_text(body, encoding="utf-8")
        except OSError as exc:
            try:
                self.app.notify_info(f"Export failed: {clean_error_message(exc, 60)}")
            except Exception:
                pass
            return None
        self.last_export_path = path
        try:
            self.app.notify_info(f"Exported {len(self.visible_lines)} lines")
        except Exception:
            pass
        return path

    def on_mouse_scroll_up(self, event: MouseScrollUp) -> None:
        if self.follow:
            self.follow = False
            self._update_status_badge()

    def on_key(self, event: Any) -> None:
        if getattr(event, "key", "") in ("pageup", "home") and self.follow:
            self.follow = False
            self._update_status_badge()

    @on(Select.Changed, "#log-mode")
    def _on_mode_changed(self, event: Select.Changed) -> None:
        self._mode = str(event.value or "native")
        if self._ready and not self.paused_render:
            self._render_logs(force=True)

    @on(Select.Changed, "#log-level")
    def _on_level_changed(self, event: Select.Changed) -> None:
        self._level = str(event.value or "all")
        if self._ready and not self.paused_render:
            self._render_logs(force=True)

    @on(Select.Changed, "#log-source")
    def _on_source_changed(self, event: Select.Changed) -> None:
        self._source = str(event.value or "all")
        if self._ready and not self.paused_render:
            self._render_logs(force=True)

    @on(Input.Changed, "#log-filter")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        if self._ready and not self.paused_render:
            self._render_logs(force=True)

    @on(Checkbox.Changed, "#log-regex")
    def _on_regex_changed(self, event: Checkbox.Changed) -> None:
        if self._ready and not self.paused_render:
            self._render_logs(force=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        actions = {
            "btn-follow": self.toggle_follow,
            "btn-pause": self.toggle_pause,
            "btn-clear-view": self.clear_view,
            "btn-export": self.export_logs,
        }
        if bid == "btn-wrap":
            event.stop()
            try:
                log_widget = self.query_one("#log-view", RichLog)
                log_widget.wrap = not log_widget.wrap
            except Exception:
                pass
            self._render_logs(force=True)
            return
        action = actions.get(bid)
        if action is not None:
            event.stop()
            action()

    # ------------------------------------------------------------------
    # Ingest, state and rendering
    # ------------------------------------------------------------------

    def _update_status_badge(self) -> None:
        if self.paused_render:
            text, kind = "PAUSED", "warn"
        elif self.follow:
            text, kind = "LIVE", "ok"
        else:
            text, kind = "FOLLOW OFF", "muted"
        self.status_text = text
        if self._ready:
            try:
                self.query_one("#log-state", StatusBadge).update_badge(text, kind)
            except Exception:
                pass

    def _apply_log_lines(self, data: dict[str, Any], is_backfill: bool = False) -> None:
        if self._unmounted or not isinstance(data, dict):
            return
        self._offline = False
        self._boot_lines = []
        iid = data.get("instance_id")
        if isinstance(iid, str) and iid:
            if self._instance_id is not None and iid != self._instance_id:
                self._reset_log_state(keep_cursor=False)
            self._instance_id = iid
        if data.get("reset") and not is_backfill:
            self._reset_log_state(keep_cursor=False)
        self._ingest_entries(data.get("lines") or [])
        nxt = data.get("next") or data.get("last")
        if isinstance(nxt, int) and (self._cursor is None or nxt >= self._cursor):
            self._cursor = nxt
        if data.get("dropped"):
            self._all_entries.append({"is_banner": True, "msg": _DROPPED_BANNER})
        self._after_ingest()

    def _apply_log_frame(self, frame: dict[str, Any]) -> None:
        if self._unmounted or not isinstance(frame, dict):
            return
        self._offline = False
        self._boot_lines = []
        iid = frame.get("instance_id")
        iid_changed = bool(iid) and self._instance_id is not None and iid != self._instance_id
        if iid_changed or frame.get("reset"):
            self._reset_log_state(keep_cursor=False)
            self._all_entries.append({"is_banner": True, "msg": _RESET_BANNER})
        if isinstance(iid, str) and iid:
            self._instance_id = iid

        self._ingest_entries(frame.get("lines") or [])
        nxt = frame.get("next") or frame.get("last")
        if isinstance(nxt, int):
            self._cursor = nxt
        if frame.get("dropped"):
            self._all_entries.append({"is_banner": True, "msg": _DROPPED_BANNER})
        self._after_ingest()

    def _reset_log_state(self, keep_cursor: bool = True) -> None:
        self._all_entries.clear()
        self._seen_ids.clear()
        self._recent_msgs.clear()
        self._instance_id = None
        if not keep_cursor:
            self._cursor = None

    def _apply_boot_lines(self, lines: list[str]) -> None:
        if self._unmounted:
            return
        cleaned: list[str] = []
        for raw in lines or []:
            c = clean_message(raw)
            if c:
                cleaned.append(c)
        self._boot_lines = cleaned[-200:]
        self._offline = True
        self._after_ingest()

    def _ingest_entries(self, raw_lines: list[Any]) -> None:
        added = 0
        for raw in raw_lines:
            if not isinstance(raw, dict):
                continue
            progress = parse_load_progress(raw.get("msg", ""))
            if progress is not None:
                self._last_progress = (progress[0], progress[1], time.monotonic())
            elif "weights  loaded" in str(raw.get("msg") or "") or ("swap:" in str(raw.get("msg") or "") and "ready" in str(raw.get("msg") or "")):
                self._last_progress = None

            msg = clean_message(raw.get("msg", ""))
            if not msg:
                continue
            eid = raw.get("id")
            if eid is not None:
                if eid in self._seen_ids:
                    continue
                self._seen_ids.add(eid)
                self._seen_order.append(eid)
                if len(self._seen_order) > 20000:
                    self._seen_ids.discard(self._seen_order.popleft())

            raw_t = raw.get("t") or 0
            try:
                t = float(raw_t)
            except (TypeError, ValueError):
                t = 0.0
            if t:
                last_t = self._recent_msgs.get(msg)
                if last_t is not None and abs(t - last_t) <= 3.0:
                    continue
                self._recent_msgs[msg] = t

            self._all_entries.append(
                {
                    "id": eid,
                    "t": raw.get("t") or 0,
                    "src": normalize_src(raw.get("src")),
                    "lvl": normalize_level(raw.get("lvl")),
                    "msg": msg,
                }
            )
            added += 1
        if len(self._all_entries) > self._max_buffer:
            del self._all_entries[: len(self._all_entries) - self._max_buffer]
        if len(self._recent_msgs) > 4000 and added:
            self._recent_msgs = dict(list(self._recent_msgs.items())[-2000:])

    def _after_ingest(self) -> None:
        self._update_progress_strip()
        if self._unmounted or self.paused_render or not self._ready:
            return
        self._render_logs()

    def _update_progress_strip(self) -> None:
        if not self._ready:
            return
        text = ""
        p = self._last_progress
        if p is not None and p[0] < p[1] and (time.monotonic() - p[2]) <= 4.0:
            text = format_progress_line(p[0], p[1])
        try:
            widget = self.query_one("#log-progress", Static)
        except Exception:
            return
        if text != self._progress_text:
            self._progress_text = text
            widget.update(text)
        widget.display = bool(text)

    def _mode_filtered_items(self) -> list[dict[str, Any]]:
        include_eng = self._mode == "verbose"
        out: list[dict[str, Any]] = []
        chunk: list[dict[str, Any]] = []
        for item in self._all_entries:
            if item.get("is_banner"):
                if chunk:
                    out.extend(filter_native_console(chunk, include_engine_info=include_eng))
                    chunk = []
                out.append(item)
            else:
                chunk.append(item)
        if chunk:
            out.extend(filter_native_console(chunk, include_engine_info=include_eng))
        return out

    def _plain_entry(self, item: dict[str, Any]) -> str:
        if item.get("is_banner"):
            return str(item.get("msg") or "")
        msg = str(item.get("msg") or "")
        t = item.get("t")
        if not t:
            return f"[boot] {msg}"
        try:
            time_str = datetime.fromtimestamp(float(t)).strftime("%H:%M:%S")
        except (ValueError, OSError, OverflowError, TypeError):
            return f"[boot] {msg}"
        lvl = normalize_level(item.get("lvl"))
        lvl_tag = _LEVEL_TAGS.get(lvl, "INFO")
        src = normalize_src(item.get("src"))
        return f"{time_str} [{lvl_tag}] [{src}] {msg}"

    def _rich_entry(self, item: dict[str, Any], plain: str) -> Text:
        if item.get("is_banner"):
            return Text(plain, style="bold #38bdf8")
        msg = str(item.get("msg") or "")
        lvl = normalize_level(item.get("lvl"))
        body_style = "bold #ff6b6b" if lvl == "error" else ("#fbbf24" if lvl == "warn" else "")
        t = item.get("t")
        time_str = ""
        if t:
            try:
                time_str = datetime.fromtimestamp(float(t)).strftime("%H:%M:%S")
            except (ValueError, OSError, OverflowError, TypeError):
                time_str = ""
        text_obj = Text()
        if time_str:
            text_obj.append(f"{time_str} ", style="dim")
            lvl_tag = _LEVEL_TAGS.get(lvl, "INFO")
            text_obj.append(f"[{lvl_tag}] [{normalize_src(item.get('src'))}] {msg}", style=body_style)
        else:
            text_obj.append("[boot] ", style="dim")
            text_obj.append(msg, style=body_style)
        return text_obj

    def _render_logs(self, force: bool = False) -> None:
        if self._unmounted or not self._ready:
            return
        try:
            self._mode = str(self.query_one("#log-mode", Select).value)
            self._level = str(self.query_one("#log-level", Select).value)
            self._source = str(self.query_one("#log-source", Select).value)
            query = self.query_one("#log-filter", Input).value or ""
            use_regex = bool(self.query_one("#log-regex", Checkbox).value)
        except Exception:
            return

        note_widget = self.query_one("#log-status-note", Static)
        self.filter_error = ""
        pattern: re.Pattern[str] | None = None
        if use_regex and query:
            try:
                pattern = re.compile(query)
            except re.error as exc:
                self.filter_error = clean_error_message(exc, 80)
                note = f"Invalid regex: {self.filter_error}"
                self.match_count = 0
                self.visible_lines = []
                log_widget = self.query_one("#log-view", RichLog)
                log_widget.clear()
                if note != self._last_note:
                    self._last_note = note
                    note_widget.update(note)
                return

        min_rank = {"all": 0, "warn": 1, "error": 2}.get(self._level, 0)
        needle = query.lower()

        base: list[tuple[str, dict[str, Any]]] = []
        if self._boot_lines and (self._offline or not any(not e.get("is_banner") for e in self._all_entries)):
            for bmsg in self._boot_lines:
                pseudo = {"is_banner": False, "boot": True, "msg": bmsg, "t": 0, "lvl": "info", "src": "srv"}
                base.append((f"[boot] {bmsg}", pseudo))

        for item in self._mode_filtered_items():
            if item.get("is_banner"):
                if self._level != "all" or self._source != "all":
                    continue
            else:
                lvl_rank = _LEVEL_RANK.get(normalize_level(item.get("lvl")), 0)
                if lvl_rank < min_rank:
                    continue
                if self._source != "all" and normalize_src(item.get("src")) != self._source:
                    continue
            base.append((self._plain_entry(item), item))

        kept: list[tuple[str, dict[str, Any]]] = []
        for plain, item in base:
            if pattern is not None:
                if pattern.search(plain):
                    kept.append((plain, item))
            elif not needle or needle in plain.lower():
                kept.append((plain, item))

        shown = kept[-self._render_cap :] if len(kept) > self._render_cap else kept
        plain_lines = [p for p, _ in shown]
        if self._offline and self._boot_lines:
            note = f"{len(plain_lines)} boot lines (server offline)"
        elif len(kept) > len(shown):
            note = f"{len(shown)}/{len(kept)} shown"
        else:
            note = f"{len(plain_lines)} lines"

        self.match_count = len(kept)
        changed = plain_lines != self.visible_lines
        self.visible_lines = plain_lines
        log_widget = self.query_one("#log-view", RichLog)
        if force or changed:
            log_widget.clear()
            for plain, item in shown:
                log_widget.write(self._rich_entry(item, plain), scroll_end=False)
            if self.follow:
                log_widget.scroll_end(animate=False)
        if note != self._last_note:
            self._last_note = note
            note_widget.update(note)

    # ------------------------------------------------------------------
    # Background streaming
    # ------------------------------------------------------------------

    def _ensure_stream_thread(self) -> None:
        if not self._mounted_flag or self._unmounted or self._stop_event.is_set():
            return
        t = self._stream_thread
        if t is not None and t.is_alive():
            return
        self._stream_thread = threading.Thread(target=self._stream_loop, name="logs-sse-stream", daemon=True)
        self._stream_thread.start()

    def _post_ui(self, fn: Any, *args: Any) -> bool:
        if self._unmounted or self._stop_event.is_set():
            return False
        try:
            self.app.call_from_thread(fn, *args)
            return True
        except RuntimeError:
            return False
        except Exception:
            return False

    def _resolve_instance_id(self) -> str | None:
        iid = getattr(self.app, "current_instance_id", None)
        if iid:
            return str(iid)
        try:
            return str(self.app.supervisor.get_instance(None).info.instance_id)
        except Exception:
            return None

    def _stream_loop(self) -> None:
        while not self._stop_event.is_set():
            if not self._active:
                self._stop_event.wait(0.2)
                continue

            conn_stop = threading.Event()
            self._conn_stop = conn_stop
            inst_id = self._resolve_instance_id()
            c: Any = None
            try:
                c = self.app.new_client(instance_id=inst_id, timeout=3.0)
                try:
                    data = c.logs(after=self._cursor, limit=400, timeout=3.0)
                    if not self._post_ui(self._apply_log_lines, data, True):
                        return
                    nxt = data.get("next") or data.get("last") if isinstance(data, dict) else None
                    if isinstance(nxt, int):
                        self._cursor = nxt
                except ApiError:
                    tail: list[str] = []
                    try:
                        inst = self.app.supervisor.get_instance(inst_id)
                        tail = list(inst.read_startup_log_tail(200) or [])
                    except Exception:
                        tail = []
                    if not self._post_ui(self._apply_boot_lines, tail):
                        return
                    conn_stop.wait(2.0)
                    continue
                except Exception:
                    conn_stop.wait(2.0)
                    continue

                if self._stop_event.is_set() or not self._active or conn_stop.is_set():
                    continue
                try:
                    frames = c.iter_log_stream(
                        after=self._cursor,
                        limit=500,
                        stop_event=conn_stop,
                        read_timeout=15.0,
                    )
                    for frame in frames:
                        if self._stop_event.is_set() or not self._active or conn_stop.is_set():
                            break
                        if not isinstance(frame, dict):
                            continue
                        if not self._post_ui(self._apply_log_frame, frame):
                            return
                        nxt = frame.get("next") or frame.get("last")
                        if isinstance(nxt, int):
                            self._cursor = nxt
                except Exception:
                    pass
            except Exception:
                pass
            finally:
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass

            if not self._stop_event.is_set() and self._active and not conn_stop.is_set():
                conn_stop.wait(1.5)
