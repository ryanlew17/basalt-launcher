"""Overview dashboard view: dense live metrics, model states, GPU and endpoint panels."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Key
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Button, DataTable, Label, ProgressBar, Sparkline, Static

from basalt_launcher.config_io import load_jsonc
from basalt_launcher.modals import ChoiceModal, ConfirmModal, FormField, FormModal
from basalt_launcher.types import ApiError, RuntimeSnapshot, clean_error_message
from basalt_launcher.widgets import GpuCard, MeterBar, StatCard, StatusBadge, fmt_bytes


class _KvStatCard(StatCard):
    def compose(self) -> ComposeResult:
        yield Label(self._initial_title, classes="stat-title")
        yield Static(self._initial_value, classes="stat-value")
        yield ProgressBar(total=100.0, show_percentage=False, show_eta=False, classes="kv-meter")
        yield Static(self._initial_subtitle, classes="stat-sub")


class _ModelStatCard(StatCard):
    def compose(self) -> ComposeResult:
        yield Label(self._initial_title, classes="stat-title")
        yield Static(self._initial_value, classes="stat-value")
        yield ProgressBar(total=100.0, show_percentage=False, show_eta=False, classes="load-meter")
        yield Static(self._initial_subtitle, classes="stat-sub")


class DashboardView(Widget):
    """Single-instance overview with an All-instances mode when current_instance_id is None."""

    DEFAULT_CSS = """
    #single-dash {
        width: 1fr;
        height: 1fr;
        layout: vertical;
    }
    #all-dash {
        width: 1fr;
        height: 1fr;
        layout: vertical;
    }
    #dash-header {
        width: 1fr;
        height: 4;
        layout: vertical;
        background: $surface;
        padding: 0 1;
    }
    #dash-header-top {
        width: 1fr;
        height: 1;
        layout: horizontal;
        align-vertical: middle;
        background: $surface;
    }
    #inst-summary {
        width: 1fr;
        height: 1;
        background: $surface;
        text-overflow: ellipsis;
    }
    #server-badge {
        margin-left: 1;
        height: 1;
    }
    #lifecycle-bar {
        width: 1fr;
        height: 3;
        layout: horizontal;
        align-vertical: middle;
        background: $surface;
    }
    #lifecycle-bar Button {
        min-width: 0;
        height: 3;
        margin: 0 1 0 0;
    }
    #lifecycle-bar #btn-refresh {
        margin-left: 1;
    }
    #metrics-grid {
        width: 1fr;
        height: 7;
        layout: horizontal;
        margin-top: 1;
    }
    #metrics-grid StatCard {
        width: 1fr;
        height: 7;
        min-height: 7;
        margin: 0 1 0 0;
    }
    #metrics-grid StatCard:last-child {
        margin-right: 0;
    }
    #metrics-grid StatCard .stat-sub {
        height: auto;
        max-height: 3;
    }
    #card-toks Sparkline {
        height: 2;
    }
    #card-kv ProgressBar.kv-meter, #card-model ProgressBar.load-meter {
        height: 1;
        width: 1fr;
        margin: 0;
        border: none;
    }
    #card-model ProgressBar.load-meter {
        display: none;
    }
    #gpu-section {
        width: 1fr;
        height: auto;
        max-height: 5;
        layout: vertical;
        margin-top: 1;
    }
    #gpu-row {
        width: 1fr;
        height: auto;
        max-height: 5;
        layout: horizontal;
    }
    #gpu-row GpuCard {
        width: 1fr;
        height: 5;
        min-height: 5;
        margin: 0 1 0 0;
        padding: 0 1;
    }
    #gpu-row GpuCard:last-child {
        margin-right: 0;
    }
    #gpu-row GpuCard .gpu-name {
        height: 1;
        text-overflow: ellipsis;
    }
    #gpu-row GpuCard MeterBar {
        height: 1;
        layout: horizontal;
    }
    #gpu-row GpuCard MeterBar .meter-head {
        height: 1;
        width: auto;
    }
    #gpu-row GpuCard MeterBar .meter-title {
        display: none;
    }
    #gpu-row GpuCard MeterBar .meter-text {
        width: auto;
        text-align: left;
        margin-right: 1;
    }
    #gpu-row GpuCard MeterBar ProgressBar {
        width: 1fr;
        height: 1;
    }
    #gpu-row GpuCard .gpu-sub {
        height: 1;
        text-overflow: ellipsis;
    }
    #gpu-strip {
        width: 1fr;
        height: 1;
        color: $text-muted;
        text-overflow: ellipsis;
        background: $surface;
        padding: 0 1;
        display: none;
    }
    #main-split {
        width: 1fr;
        height: 1fr;
        layout: horizontal;
        margin-top: 1;
    }
    #models-panel {
        width: 3fr;
        height: 1fr;
        border: solid #26334a;
        background: $surface;
        padding: 0 1;
        border-title-color: $primary;
        border-title-style: bold;
    }
    #models-table {
        width: 1fr;
        height: 1fr;
    }
    #endpoints-panel {
        width: 2fr;
        height: 1fr;
        border: solid #26334a;
        background: $surface;
        padding: 0 1;
        margin-left: 1;
        border-title-color: $secondary;
        border-title-style: bold;
    }
    #server-panel {
        width: 1fr;
        height: auto;
        background: $surface;
    }
    #recent-activity {
        width: 1fr;
        height: auto;
        max-height: 6;
        margin-top: 1;
        color: $foreground;
        background: $surface;
        border-top: solid #26334a;
        padding-top: 0;
    }
    #bottom-bar {
        width: 1fr;
        height: 4;
        layout: horizontal;
        align-vertical: middle;
        background: $surface;
        padding: 0 1 1 1;
        margin-top: 0;
    }
    #bottom-bar Button {
        min-width: 0;
        height: 3;
        margin: 0 1 0 0;
    }
    #bottom-bar #btn-clear-cache {
        margin-left: 2;
    }
    #all-inst-table {
        width: 1fr;
        height: 1fr;
        border: solid #26334a;
        border-title-color: $primary;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.styles.width = "1fr"
        self.styles.height = "1fr"
        self.styles.layout = "vertical"
        self._active = True
        self._mounted = False
        self._unmounted = False
        self._timer: Timer | None = None
        self._in_flight = False
        self._queued_refresh = False
        self._stop_event = threading.Event()
        self._tok_history: deque[float] = deque(maxlen=120)
        self._snapshot: RuntimeSnapshot | None = None
        self._iid_shown: str | None = None
        self._running = False
        self._paused = False
        self._api_url = "http://127.0.0.1:8080"
        self._web_url = "http://127.0.0.1:8080"
        self._cfg_data: dict[str, Any] = {}
        self._engine_cfg: dict[str, Any] = {}
        self._cfg_models: list[dict[str, Any]] = []
        self._last_live_metrics: dict[str, Any] = {}
        self._last_error = ""
        self._last_hw_static: dict[str, Any] = {}
        self._tight_gpu = False
        self._gpu_widgets: dict[int, GpuCard] = {}
        self._gpu_kwargs: dict[int, dict[str, Any]] = {}
        self._last_model_rows: list[tuple[Any, ...]] = []
        self._last_all_rows: list[tuple[Any, ...]] = []
        self._all_table_built = False

    # ------------------------------------------------------------------
    # Layout composition and lifecycle
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="single-dash"):
            with Vertical(id="dash-header"):
                with Horizontal(id="dash-header-top"):
                    yield Static("Loading instance...", id="inst-summary", markup=False)
                    yield StatusBadge("...", "muted", id="server-badge")
                with Horizontal(id="lifecycle-bar"):
                    yield Button("Start", id="btn-start", variant="primary")
                    yield Button("Start Lazy", id="btn-start-lazy")
                    yield Button("Discover", id="btn-discover")
                    yield Button("Stop", id="btn-stop", variant="error")
                    yield Button("Restart", id="btn-restart")
                    yield Button("Pause", id="btn-dash-pause", variant="warning")
                    yield Button("Load", id="btn-dash-load")
                    yield Button("Unload", id="btn-dash-unload")
                    yield Button("All", id="btn-all-view")
                    yield Button("Refresh", id="btn-refresh")
            with Horizontal(id="metrics-grid"):
                yield StatCard("Decode Speed", "idle", "Waiting for server", sparkline=True, id="card-toks")
                yield _KvStatCard("KV Cache & Slots", "-", "slots -/- active", id="card-kv")
                yield _ModelStatCard("Model & Context", "-", "", id="card-model")
                yield StatCard("Expert & Session", "-", "", id="card-totals")
            with Vertical(id="gpu-section"):
                with Horizontal(id="gpu-row"):
                    pass
                yield Static("", id="gpu-strip", markup=False)
            with Horizontal(id="main-split"):
                with Vertical(id="models-panel") as models_panel:
                    models_panel.border_title = "Models"
                    table = DataTable(id="models-table", cursor_type="row")
                    yield table
                with VerticalScroll(id="endpoints-panel") as ep_panel:
                    ep_panel.border_title = "Server & Endpoints"
                    yield Static("", id="server-panel", markup=False)
                    yield Static("", id="recent-activity", markup=False)
            with Horizontal(id="bottom-bar"):
                yield Button("Prompt Lab", id="btn-prompt-lab")
                yield Button("Benchmark", id="btn-bench")
                yield Button("Clear cache", id="btn-clear-cache")
                yield Button("VRAM", id="btn-vram")
                yield Button("Copy OpenAI URL", id="btn-copy-api")
                yield Button("Open Web", id="btn-open-web")
        with Vertical(id="all-dash") as all_dash:
            yield DataTable(id="all-inst-table", cursor_type="row")

    def on_mount(self) -> None:
        self._mounted = True
        self._unmounted = False
        self._stop_event.clear()
        table = self.query_one("#models-table", DataTable)
        table.add_column("Model", key="model")
        table.add_column("State", key="state")
        table.add_column("Ctx", key="ctx")
        table.add_column("KV", key="kv")
        table.add_column("Run/Q", key="runq")
        all_table = self.query_one("#all-inst-table", DataTable)
        all_table.add_columns("ID", "Name", "Port", "Status", "PID", "URL", "tok/s")
        self._all_table_built = True
        self.query_one("#server-panel", Static).can_focus = True
        self._sync_mode_panels()
        self._apply_responsive()
        self._style_cards_fixed()
        self._start_timer()
        self.refresh_data()

    def on_unmount(self) -> None:
        self._unmounted = True
        self._mounted = False
        self._active = False
        self._stop_event.set()
        self._stop_timer()

    def on_resize(self) -> None:
        self._apply_responsive()

    def _apply_responsive(self) -> None:
        try:
            tight = self.size.height < 26 and self.size.height > 0
            changed = tight != self._tight_gpu
            self._tight_gpu = tight
            if changed and self._mounted:
                self._render_gpus(self._snapshot.metrics if self._snapshot else {}, self._running)
        except Exception:
            pass

    def _start_timer(self) -> None:
        if self._timer is None and self._active and not self._unmounted and self._mounted:
            self._timer = self.set_interval(1.6, self._on_poll_tick)

    def _stop_timer(self) -> None:
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def _on_poll_tick(self) -> None:
        if self._active and not self._unmounted:
            self.refresh_data()

    # ------------------------------------------------------------------
    # Public View interface
    # ------------------------------------------------------------------

    def refresh_data(self) -> None:
        if self._unmounted or not self._mounted:
            return
        self._sync_mode_panels()
        if not self._active:
            return
        if self._in_flight:
            self._queued_refresh = True
            return
        self._in_flight = True
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        self.run_worker(lambda: self._refresh_worker(iid), thread=True, name="dash-refresh", exclusive=False)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if self._active:
            self._stop_event.clear()
            if self._mounted and not self._unmounted:
                self._start_timer()
                self.refresh_data()
        else:
            self._stop_timer()

    def focus_default(self) -> None:
        try:
            if self.app.current_instance_id is None:  # type: ignore[attr-defined]
                self.query_one("#all-inst-table", DataTable).focus()
            else:
                self.query_one("#models-table", DataTable).focus()
        except Exception:
            pass

    def handle_shortcut(self, key: str) -> bool:
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        if key == "r":
            self.refresh_data()
            return True
        if key == "y":
            self.app.copy_text(f"{self._api_url}/v1")  # type: ignore[attr-defined]
            return True
        if key == "b":
            self.app.open_url(f"{self._web_url}/")  # type: ignore[attr-defined]
            return True
        if key == "/":
            try:
                target = "#all-inst-table" if iid is None else "#models-table"
                self.query_one(target, DataTable).focus()
                return True
            except Exception:
                return False
        if iid is None:
            return False
        if key == "s":
            if self._running:
                self._confirm_stop()
            else:
                self._start_server(lazy=False)
            return True
        if key == "l" and not self._running:
            self._start_server(lazy=True)
            return True
        if key == "p" and self._running:
            self._toggle_pause()
            return True
        if key == "u" and self._running:
            model_id = self._selected_model_id()
            if model_id:
                self._model_action(model_id, "unload")
                return True
        return False

    def key_hints(self) -> list[tuple[str, str]]:
        if self.app.current_instance_id is None:  # type: ignore[attr-defined]
            return [("Enter", "Open instance"), ("r", "Refresh")]
        if self._running:
            return [
                ("s", "Stop"),
                ("p", "Resume" if self._paused else "Pause"),
                ("u", "Unload"),
                ("r", "Refresh"),
                ("y", "Copy API"),
                ("b", "Web"),
            ]
        return [("s", "Start"), ("l", "Start Lazy"), ("r", "Refresh"), ("y", "Copy API"), ("b", "Web")]

    # ------------------------------------------------------------------
    # Mode panels and background refresh workers
    # ------------------------------------------------------------------

    def _sync_mode_panels(self) -> None:
        try:
            all_mode = self.app.current_instance_id is None  # type: ignore[attr-defined]
            single = self.query_one("#single-dash", Vertical)
            all_box = self.query_one("#all-dash", Vertical)
            if single.display == all_mode:
                single.display = not all_mode
            if all_box.display != all_mode:
                all_box.display = all_mode
        except Exception:
            pass

    def _refresh_worker(self, iid: str | None) -> None:
        rerun = False
        try:
            if iid is None:
                self._all_worker()
            else:
                self._single_worker(iid)
        except Exception as exc:
            msg = clean_error_message(exc)
            self._safe_call(self._apply_error, iid, msg)
        finally:
            self._in_flight = False
            rerun = self._queued_refresh
            self._queued_refresh = False
        if rerun and self._active and not self._unmounted:
            self._safe_call(self.refresh_data)

    def _all_worker(self) -> None:
        rows: list[tuple[Any, ...]] = []
        try:
            infos = list(self.app.supervisor.list_instances())  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self._apply_error, None, clean_error_message(exc))
            return
        for info in infos:
            iid = str(info.instance_id)
            status = str(info.status or "-")
            pid: Any = info.pid or "-"
            url = info.base_url
            toks = "-"
            try:
                snap = self.app.supervisor.snapshot(iid)  # type: ignore[attr-defined]
                status = str(snap.status or status)
                pid = snap.pid or pid
                url = snap.api_url or url
                if isinstance(snap.tok_s, (int, float)):
                    toks = f"{snap.tok_s:.1f}"
            except Exception:
                pass
            rows.append((iid, info.name, int(info.port), status, pid, url, toks))
        self._safe_call(self._apply_all_rows, rows)

    def _single_worker(self, iid: str) -> None:
        sup = self.app.supervisor  # type: ignore[attr-defined]
        inst = sup.get_instance(iid)
        info = inst.info
        cfg: dict[str, Any] = {}
        cfg_path = str(info.config_path or "")
        if cfg_path and Path(cfg_path).is_file():
            try:
                loaded = load_jsonc(cfg_path)
                if isinstance(loaded, dict):
                    cfg = loaded
            except Exception:
                cfg = {}

        snap: RuntimeSnapshot | None = None
        try:
            snap = sup.snapshot(iid)
        except Exception:
            snap = None
        if snap is None:
            snap = RuntimeSnapshot(
                instance_id=iid,
                mode="runtime" if info.status not in ("stopped", "exited") else "stopped",
                status=str(info.status or "Stopped"),
                host=info.connect_host,
                port=int(info.port),
                web_port=int(info.web_port or info.port),
                pid=info.pid,
                owned=bool(info.owned),
            )
        snap = replace(snap)
        running = snap.mode == "runtime" or str(info.status).lower() not in ("stopped", "exited")
        if snap.mode == "stopped" and str(info.status).lower() not in ("stopped", "exited"):
            running = True

        health: dict[str, Any] = {}
        models: list[dict[str, Any]] = []
        metrics: dict[str, Any] = {}
        error_msg = ""
        client = None
        if running:
            try:
                client = self.app.new_client(instance_id=iid, timeout=2.0)  # type: ignore[attr-defined]
                try:
                    h = client.health(timeout=1.8)
                    if isinstance(h, dict):
                        health = h
                except Exception as exc:
                    error_msg = clean_error_message(exc)
                    health = snap.health if isinstance(snap.health, dict) else {}
                try:
                    m = client.models(timeout=1.8)
                    if isinstance(m, dict):
                        m = m.get("data") or m.get("models") or []
                    models = [x for x in m if isinstance(x, dict)] if isinstance(m, list) else []
                except Exception:
                    models = [x for x in (snap.models or []) if isinstance(x, dict)]
                try:
                    met = client.metrics(timeout=1.8)
                    if isinstance(met, dict):
                        metrics = met
                except Exception:
                    metrics = snap.metrics if isinstance(snap.metrics, dict) else {}
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
        else:
            health = {}
            metrics = {}
            models = []

        if not health and snap.health and running:
            health = snap.health
        paused = bool(health.get("paused")) if health else bool(getattr(snap, "paused", False))
        if running:
            loading = bool(health.get("loading")) or bool(health.get("swap"))
            phase = "paused" if paused else ("loading" if loading else "running")
            status_label = "Paused" if paused else ("Loading" if loading else (snap.status if snap.mode == "runtime" and snap.status not in ("Stopped",) else "Running"))
            port_state = "Basalt"
        else:
            phase = "stopped"
            status_label = "Stopped"
            port_state = snap.port_state or "Free"
            paused = False

        conn_host = getattr(info, "connect_host", None) or snap.host or "127.0.0.1"
        port = int(info.port or snap.port or 8080)
        web_port = int(info.web_port or snap.web_port or port)
        merged = replace(
            snap,
            instance_id=iid,
            mode="runtime" if running else "stopped",
            status=status_label,
            phase=phase,
            port_state=port_state,
            pid=info.pid if info.pid is not None else snap.pid,
            owned=bool(info.owned) if running else False,
            host=conn_host,
            port=port,
            web_port=web_port,
            health=health,
            models=models,
            metrics=metrics,
            paused=paused,
            config_path=cfg_path or snap.config_path,
            started_at=getattr(info, "started_at", None) or snap.started_at,
        )
        payload = {
            "snapshot": merged,
            "running": running,
            "paused": paused,
            "cfg": cfg,
            "profile_id": str(getattr(info, "profile_id", "") or ""),
            "instance_name": str(getattr(info, "name", "") or iid),
            "error": error_msg,
            "started_at": getattr(info, "started_at", None) or snap.started_at,
        }
        self._safe_call(self._apply_payload, iid, payload)

    def _safe_call(self, fn: Any, *args: Any) -> None:
        if self._unmounted:
            return
        try:
            self.app.call_from_thread(fn, *args)  # type: ignore[attr-defined]
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Applying snapshots on the UI thread
    # ------------------------------------------------------------------

    def _apply_error(self, iid: str | None, message: str) -> None:
        if self._unmounted:
            return
        if iid is not None and self.app.current_instance_id != iid:  # type: ignore[attr-defined]
            return
        self._last_error = message
        badge = self.query_one("#server-badge", StatusBadge)
        if iid is None:
            badge.update_badge("Unavailable", "error")
        else:
            badge.update_badge(f"Err: {message[:22]}", "error")

    def _apply_all_rows(self, rows: list[tuple[Any, ...]]) -> None:
        if self._unmounted or self.app.current_instance_id is not None:  # type: ignore[attr-defined]
            return
        if rows == self._last_all_rows:
            return
        self._last_all_rows = rows
        table = self.query_one("#all-inst-table", DataTable)
        cur = table.cursor_row
        table.clear()
        for r in rows:
            table.add_row(*[str(x) for x in r], key=str(r[0]))
        if rows:
            table.move_cursor(row=min(max(cur, 0), len(rows) - 1))

    def _apply_payload(self, iid: str, p: dict[str, Any]) -> None:
        if self._unmounted:
            return
        if self.app.current_instance_id != iid:  # type: ignore[attr-defined]
            return
        if self._iid_shown != iid:
            self._iid_shown = iid
            self._tok_history.clear()
            self._last_model_rows = []
        snap: RuntimeSnapshot = p["snapshot"]
        running: bool = p["running"]
        self._snapshot = snap
        self._running = running
        self._paused = p["paused"]
        self._api_url = f"http://{snap.host}:{snap.port}"
        self._web_url = f"http://{snap.host}:{snap.web_port or snap.port}"
        cfg = p["cfg"] if isinstance(p["cfg"], dict) else {}
        self._cfg_data = cfg
        eng = cfg.get("engine")
        self._engine_cfg = eng if isinstance(eng, dict) else {}
        cfg_models = cfg.get("models")
        self._cfg_models = [m for m in cfg_models if isinstance(m, dict)] if isinstance(cfg_models, list) else []
        self._last_error = p["error"]

        metrics = snap.metrics if isinstance(snap.metrics, dict) else {}
        if metrics.get("hardware_static"):
            hw_static = metrics.get("hardware_static")
            if isinstance(hw_static, dict) and hw_static.get("gpus"):
                self._last_hw_static = hw_static

        self._render_header(p)
        self._render_cards(snap, metrics)
        self._render_gpus(metrics, running)
        self._render_models(snap, running)
        self._render_endpoints(snap, p["instance_name"], metrics, p["started_at"])
        self._refresh_keybar()

    def _render_header(self, p: dict[str, Any]) -> None:
        snap: RuntimeSnapshot = p["snapshot"]
        health = snap.health or {}
        if self._running:
            loading = bool(health.get("loading")) or bool(health.get("swap")) or snap.phase == "loading"
            if self._paused:
                btext, bkind = "Paused", "accent"
            elif loading:
                btext, bkind = "Loading", "warn"
            elif snap.status and snap.status not in ("Running", "Stopped") and snap.phase not in ("running", "idle"):
                btext, bkind = str(snap.status)[:18], "warn"
            else:
                btext, bkind = "Running", "ok"
        else:
            btext, bkind = "Stopped", "muted"
        if self._last_error and self._running:
            btext, bkind = f"Err: {self._last_error[:18]}", "error"
        self.query_one("#server-badge", StatusBadge).update_badge(btext, bkind)

        summary = self.query_one("#inst-summary", Static)
        t = Text()
        t.append(str(p["instance_name"]), style="bold #f8fafc")
        t.append("   |   ", style="#334155")
        t.append("PID ", style="#8b9bb4")
        t.append(str(snap.pid if snap.pid else "-"), style="bold #e6edf7")
        t.append("   |   ", style="#334155")
        t.append("Port ", style="#8b9bb4")
        pstate = str(snap.port_state or "-")
        port_col = "#4ade80" if pstate in ("Basalt", "Free") else ("#fcd34d" if pstate == "Starting" else "#fb7185")
        t.append(f"{snap.port} ", style=f"bold {port_col}")
        t.append(pstate, style=port_col)
        t.append("   |   ", style="#334155")
        prof = snap.profile_name or p["profile_id"] or "-"
        t.append("Profile ", style="#8b9bb4")
        t.append(str(prof), style="#7dd3fc")
        if self._last_error and self._running:
            t.append("   ", style="")
            t.append(f"Error: {self._last_error}", style="#fb7185")
        summary.update(t)

        vis = {
            "#btn-start": not self._running,
            "#btn-start-lazy": not self._running,
            "#btn-discover": not self._running,
            "#btn-stop": self._running,
            "#btn-restart": self._running,
            "#btn-dash-pause": self._running,
            "#btn-dash-load": self._running,
            "#btn-dash-unload": self._running,
        }
        for bid, show in vis.items():
            self.query_one(bid, Button).display = show
        pause_btn = self.query_one("#btn-dash-pause", Button)
        pause_btn.label = "Resume" if self._paused else "Pause"
        pause_btn.variant = "primary" if self._paused else "warning"

        clear_btn = self.query_one("#btn-clear-cache", Button)
        clear_btn.disabled = not self._running
        clear_btn.tooltip = "Clear KV/prompt cache" if self._running else "Start server to clear cache"

    def _render_cards(self, snap: RuntimeSnapshot, metrics: dict[str, Any]) -> None:
        health = snap.health or {}
        live = metrics.get("live") if isinstance(metrics.get("live"), dict) else {}
        state = live.get("state")
        tok_s = live.get("tok_s")
        if not isinstance(tok_s, (int, float)):
            tok_s = snap.tok_s
        best = metrics.get("best") if isinstance(metrics.get("best"), dict) else {}
        best_dec = best.get("decode") if isinstance(best.get("decode"), dict) else {}
        best_toks = best_dec.get("tok_s")
        best_txt = f"best {float(best_toks):.1f} t/s" if isinstance(best_toks, (int, float)) else "no best yet"

        card_toks = self.query_one("#card-toks", StatCard)
        self._style_cards_fixed()
        if self._running:
            if isinstance(tok_s, (int, float)) and (state in ("generating", "reading") or state is None or tok_s > 0):
                card_toks.set_value(f"{float(tok_s):.1f} tok/s", subtitle=best_txt, kind="ok")
                self._tok_history.append(float(tok_s))
            elif state == "idle" or tok_s is None:
                card_toks.set_value("idle", subtitle=best_txt, kind=None)
            else:
                card_toks.set_value(f"{float(tok_s):.1f} tok/s", subtitle=best_txt, kind="accent")
        else:
            card_toks.set_value("stopped", subtitle="Server offline", kind=None)
        card_toks.set_sparkline(list(self._tok_history))

        kv_card = self.query_one("#card-kv", _KvStatCard)
        kv = live.get("kv") if isinstance(live.get("kv"), dict) else {}
        slots = live.get("slots") if isinstance(live.get("slots"), dict) else {}
        used = kv.get("used_tokens") if isinstance(kv.get("used_tokens"), (int, float)) else 0
        cap = kv.get("capacity_tokens")
        active_s = slots.get("active") if isinstance(slots.get("active"), (int, float)) else 0
        total_s = slots.get("total") if isinstance(slots.get("total"), (int, float)) else 0
        qd = slots.get("queue_depth") if isinstance(slots.get("queue_depth"), (int, float)) else (live.get("queued") or 0)
        preempted = live.get("preempted") or 0
        meter = kv_card.query_one(".kv-meter", ProgressBar)
        meter.styles.height = 1
        if self._running:
            if isinstance(cap, (int, float)) and cap > 0:
                kv_card.set_value(f"{int(used):,} / {int(cap):,}", kind="accent")
                ratio = max(0.0, min(100.0, float(used) / float(cap) * 100.0))
            else:
                kv_card.set_value(f"{int(used):,} tokens (elastic)", kind="accent")
                ratio = 0.0
            sub = f"slots {int(active_s)}/{int(total_s)} active, {int(qd)} waiting"
            if preempted:
                sub += f" | preempt {preempted}"
        else:
            kv_card.set_value("-", subtitle="slots -", kind=None)
            sub = "slots -/-  |  start server"
            ratio = 0.0
        meter.total = 100.0
        meter.progress = ratio
        kv_card.query_one(".stat-sub", Static).update(sub)

        card_model = self.query_one("#card-model", _ModelStatCard)
        model_name = str(health.get("model") or (metrics.get("engine") or {}).get("model") or self._primary_loaded_model(snap.models) or "-")
        max_ctx = health.get("max_context") or (metrics.get("engine") or {}).get("max_context")
        if not (isinstance(max_ctx, (int, float)) and max_ctx > 0):
            max_ctx = self._effective_model_context(snap.models)
        ctx_txt = f"{int(max_ctx):,}" if isinstance(max_ctx, (int, float)) and max_ctx > 0 else "-"
        kv_fmt = self._effective_engine_kv(snap.models)
        effort = self._default_effort(snap.models)
        load_bar = card_model.query_one(".load-meter", ProgressBar)
        load_bar.styles.height = 1
        load_bar.display = False
        sub_lines = [f"ctx {ctx_txt}", f"KV {kv_fmt}" + (f" | eff {effort}" if effort else "")]
        if self._running:
            swap = health.get("swap")
            pct = health.get("percent")
            if not isinstance(pct, (int, float)) and isinstance(live.get("load"), dict):
                lp = live["load"].get("percent")
                if isinstance(lp, (int, float)):
                    pct = lp
            if isinstance(swap, dict):
                to_name = str(swap.get("to") or model_name)[:22]
                sphase = str(swap.get("phase") or "loading")
                elapsed = swap.get("elapsed_s")
                el_txt = f"{float(elapsed):.1f}s" if isinstance(elapsed, (int, float)) else "-"
                if isinstance(pct, (int, float)):
                    sub_lines.append(f"Loading {to_name} ({pct:.0f}%)")
                    load_bar.display = True
                    load_bar.total = 100.0
                    load_bar.progress = max(0.0, min(100.0, float(pct)))
                else:
                    sub_lines.append(f"Loading {to_name} ({sphase}, {el_txt})")
            elif health.get("loading") or pct is not None or state == "loading":
                if isinstance(pct, (int, float)):
                    sub_lines.append(f"Loading {model_name[:16]} ({pct:.0f}%)")
                    load_bar.display = True
                    load_bar.total = 100.0
                    load_bar.progress = max(0.0, min(100.0, float(pct)))
                else:
                    sub_lines.append(f"Loading {model_name[:20]}")
            card_model.set_value(model_name[:26], kind="ok" if health.get("loaded") else "accent")
        else:
            card_model.set_value(model_name[:26] if model_name != "-" else "-", kind=None)
            sub_lines.append("Model unloaded / stopped")
        card_model.query_one(".stat-sub", Static).update("\n".join(sub_lines))

        totals = metrics.get("totals") if isinstance(metrics.get("totals"), dict) else {}
        reqs = totals.get("requests") if isinstance(totals.get("requests"), (int, float)) else 0
        prompt_n = totals.get("prompt") if isinstance(totals.get("prompt"), (int, float)) else 0
        reused = totals.get("reused") if isinstance(totals.get("reused"), (int, float)) else 0
        written = totals.get("written") if isinstance(totals.get("written"), (int, float)) else 0
        price_in = totals.get("cost_input_per_million") or 0
        price_out = totals.get("cost_output_per_million") or 0
        card_totals = self.query_one("#card-totals", StatCard)
        if prompt_n > 0:
            reuse_pct = max(0.0, min(100.0, float(reused) / float(prompt_n) * 100.0))
            card_totals.set_value(f"{reuse_pct:.1f}% reuse", kind="accent")
        else:
            card_totals.set_value(f"{int(reqs):,} req", kind=None)
        sub2 = f"{int(reqs):,} req | {int(written):,} out"
        if (isinstance(price_in, (int, float)) and price_in > 0) or (isinstance(price_out, (int, float)) and price_out > 0):
            cost_usd = totals.get("cost_usd")
            cost_val = float(cost_usd) if isinstance(cost_usd, (int, float)) else 0.0
            sub2 += f"\n${cost_val:.4f} est. cost"
        elif isinstance(best_toks, (int, float)):
            sub2 += f"\nbest {float(best_toks):.1f} tok/s"
        card_totals.query_one(".stat-sub", Static).update(sub2)

    def _style_cards_fixed(self) -> None:
        try:
            grid = self.query_one("#metrics-grid", Horizontal)
            grid.styles.height = 7
            for cid in ("#card-toks", "#card-kv", "#card-model", "#card-totals"):
                card = self.query_one(cid, StatCard)
                card.styles.height = 7
                card.styles.min_height = 7
            sp = self.query_one("#card-toks Sparkline", Sparkline)
            sp.styles.height = 2
        except Exception:
            pass

    def _render_gpus(self, metrics: dict[str, Any], running: bool) -> None:
        row = self.query_one("#gpu-row", Horizontal)
        strip = self.query_one("#gpu-strip", Static)
        section = self.query_one("#gpu-section", Vertical)
        hw = metrics.get("hardware") if isinstance(metrics.get("hardware"), dict) else {}
        live_gpus = [g for g in (hw.get("gpus") or []) if isinstance(g, dict)] if running else []
        static_src = metrics.get("hardware_static") or self._last_hw_static or {}
        static_map: dict[Any, dict[str, Any]] = {}
        for g in static_src.get("gpus") or []:
            if isinstance(g, dict):
                static_map[g.get("index")] = g

        tight = self._tight_gpu
        if not live_gpus or tight:
            for c in self._gpu_widgets.values():
                c.display = False
            self._gpu_kwargs = {}
            if not live_gpus:
                names = [str(g.get("name") or f"GPU {i}") for i, g in sorted(static_map.items(), key=lambda kv: str(kv[0]))]
                txt = "Start server to see live VRAM" + (f" ({'; '.join(names[:2])})" if names else "")
            else:
                parts = []
                for g in live_gpus:
                    idx = g.get("index", 0)
                    nm = str(static_map.get(idx, {}).get("name") or f"GPU {idx}").replace("NVIDIA GeForce ", "")
                    mu, mt = g.get("mem_used"), g.get("mem_total")
                    parts.append(f"GPU {idx} {nm} {fmt_bytes(mu)}/{fmt_bytes(mt)} {g.get('util', 0):.0f}%")
                txt = "  |  ".join(parts)
            strip.update(txt)
            strip.display = True
            row.display = False
            section.styles.height = 1
            return

        strip.display = False
        row.display = True
        row.styles.height = 5
        section.styles.height = 5

        seen: set[int] = set()
        for pos, g in enumerate(live_gpus):
            try:
                idx = int(g.get("index", pos))
            except (TypeError, ValueError):
                idx = pos
            seen.add(idx)
            card = self._gpu_widgets.get(idx)
            if card is None:
                card = GpuCard(name="GPU", index=idx, id=f"gpu-card-{idx}")
                self._gpu_widgets[idx] = card
                row.mount(card)
            card.display = True
            raw_name = str(static_map.get(idx, {}).get("name") or g.get("name") or "Adapter")
            temp = g.get("temp")
            power = g.get("power")
            t_txt = f"{float(temp):.0f}C" if isinstance(temp, (int, float)) else "-"
            p_txt = f"{float(power):.0f}W" if isinstance(power, (int, float)) else "-"
            parts = g.get("vram_parts") if isinstance(g.get("vram_parts"), dict) else {}
            sub = f"{t_txt} | {p_txt}"
            if parts:
                sub += (
                    f" | exp {fmt_bytes(parts.get('experts'))}"
                    f" | kv {fmt_bytes(parts.get('kv'))}"
                    f" | oth {fmt_bytes(parts.get('other'))}"
                )
            self._gpu_kwargs[idx] = {
                "name": raw_name,
                "used_bytes": g.get("mem_used"),
                "total_bytes": g.get("mem_total"),
                "util_pct": g.get("util"),
                "subtitle": sub,
            }
        for idx, card in self._gpu_widgets.items():
            if idx not in seen:
                card.display = False
        self.call_after_refresh(self._flush_gpu_cards)

    def _flush_gpu_cards(self) -> None:
        if self._unmounted:
            return
        for idx, kwargs in self._gpu_kwargs.items():
            card = self._gpu_widgets.get(idx)
            if card is None or not card.is_mounted:
                continue
            try:
                meter = card.query_one(MeterBar)
                meter.styles.height = 1
                meter.styles.layout = "horizontal"
                head = meter.query_one(".meter-head", Horizontal)
                head.styles.height = 1
                head.styles.width = "auto"
                meter.query_one(".meter-title", Static).display = False
                mtext = meter.query_one(".meter-text", Static)
                mtext.styles.width = "auto"
                mtext.styles.margin = (0, 1, 0, 0)
                pbar = meter.query_one(ProgressBar)
                pbar.styles.height = 1
                pbar.styles.width = "1fr"
                card.query_one(".gpu-sub", Static).styles.height = 1
                card.styles.height = 5
                card.styles.min_height = 5
                card.update_gpu(**kwargs)
            except Exception:
                pass

    def _render_models(self, snap: RuntimeSnapshot, running: bool) -> None:
        rows = self._merged_model_rows(snap, running)
        table = self.query_one("#models-table", DataTable)
        sig = [(str(r[0]), str(r[1]), str(r[3]), str(r[4]), str(r[5]), str(r[6])) for r in rows]
        if sig == self._last_model_rows:
            return
        prev_key = None
        try:
            if table.cursor_row is not None and 0 <= table.cursor_row < len(table.rows):
                rk = list(table.rows.keys())[table.cursor_row]
                prev_key = str(rk.value)
        except Exception:
            prev_key = None
        self._last_model_rows = sig
        table.clear()
        keys: list[str] = []
        for r in rows:
            label, state_txt, style, ctx_txt, kv_txt, rq_txt, key = r
            color_cell = Text(state_txt, style=style)
            table.add_row(Text(label), color_cell, Text(ctx_txt), Text(kv_txt), Text(rq_txt), key=key)
            keys.append(str(key))
        if keys:
            target = keys.index(prev_key) if prev_key in keys else min(max(table.cursor_row or 0, 0), len(keys) - 1)
            table.move_cursor(row=target)

    def _merged_model_rows(self, snap: RuntimeSnapshot, running: bool) -> list[tuple[str, str, str, str, str, str, str]]:
        metrics_for_kv = self._snapshot.metrics if (self._snapshot and isinstance(self._snapshot.metrics, dict)) else {}
        live_by_key: dict[str, dict[str, Any]] = {}
        for m in snap.models or []:
            if isinstance(m, dict) and m.get("id"):
                live_by_key[str(m["id"])] = m
        engine_cfg = self._engine_cfg or {}
        out: list[tuple[str, str, str, str, str, str, str]] = []
        used_keys: set[str] = set()

        def kv_for(entry: dict[str, Any], m: dict[str, Any]) -> str:
            active_kv = entry.get("kv") or engine_cfg.get("kv")
            if active_kv:
                return str(active_kv)
            eng_metrics = (metrics_for_kv.get("engine") or {}) if metrics_for_kv else {}
            if eng_metrics.get("kv_format"):
                return str(eng_metrics["kv_format"])
            pack_def = (m.get("kv") or {}).get("default") if isinstance(m.get("kv"), dict) else None
            if pack_def:
                return f"{pack_def} (def)"
            return "-"

        def ctx_for(entry: dict[str, Any], m: dict[str, Any], state: str) -> str:
            cl = m.get("context_length")
            if state == "loaded" and isinstance(cl, (int, float)) and cl > 0:
                return f"{int(cl):,}"
            cfg_ctx = entry.get("max-context") or entry.get("max_context")
            if isinstance(cfg_ctx, (int, float)) and cfg_ctx > 0:
                return f"{int(cfg_ctx):,}"
            meta_ctx = (m.get("meta") or {}).get("n_ctx") if state == "loaded" else None
            if isinstance(meta_ctx, (int, float)) and meta_ctx > 0:
                return f"{int(meta_ctx):,}"
            return "-"

        styles = {
            "loaded": "#4ade80",
            "loading": "#fbbf24",
            "starting": "#fbbf24",
            "unloaded": "grey62",
            "configured": "grey62",
            "failed": "bold #ff6b6b",
            "error": "bold #ff6b6b",
            "asleep": "#22d3ee",
        }

        by_alias_cfg = {
            str(e.get("alias")): e
            for e in (self._cfg_models or [])
            if isinstance(e, dict) and e.get("alias") and "base" not in e
        }
        for entry in self._cfg_models:
            is_adapter_entry = "base" in entry
            mpath = "" if is_adapter_entry else str(entry.get("model") or "")
            alias = str(entry.get("alias") or (Path(mpath).stem if mpath else ""))
            if not alias:
                continue
            m = live_by_key.get(alias)
            if m is None and mpath:
                for mid, cand in live_by_key.items():
                    if cand.get("parent"):
                        continue
                    if Path(str(cand.get("id") or "")).stem == Path(mpath).stem or str(cand.get("id")) == mpath:
                        m = cand
                        alias = mid
                        break
            eff_entry = entry
            if is_adapter_entry:
                b_cfg = by_alias_cfg.get(str(entry.get("base") or "")) or {}
                eff_entry = {**b_cfg, **entry}
            used_keys.add(alias)
            if m and m.get("id"):
                used_keys.add(str(m["id"]))
            if running and m is not None:
                st_obj = m.get("status")
                st = str(st_obj.get("value") if isinstance(st_obj, dict) else (st_obj or "unknown")).lower()
                if m.get("asleep"):
                    st = "asleep"
                rq = f"{m.get('running') or 0}/{m.get('queued') or 0}"
            else:
                st = "configured" if not running else "unloaded"
                rq = "-"
            style = styles.get(st, "default")
            out.append((alias[:32], st, style, ctx_for(eff_entry, m or {}, st), kv_for(eff_entry, m or {}), rq, alias))

        if running:
            for mid, m in live_by_key.items():
                if mid in used_keys:
                    continue
                st_obj = m.get("status")
                st = str(st_obj.get("value") if isinstance(st_obj, dict) else (st_obj or "unknown")).lower()
                if m.get("asleep"):
                    st = "asleep"
                out.append((mid[:32], st, styles.get(st, "default"), ctx_for({}, m, st), kv_for({}, m), f"{m.get('running') or 0}/{m.get('queued') or 0}", mid))
        return out

    def _render_endpoints(self, snap: RuntimeSnapshot, name: str, metrics: dict[str, Any], started_at: Any) -> None:
        mode_txt = ("Launched here" if snap.owned else "Attached external") if self._running else "Stopped"
        up_s: float | None = None
        ts = started_at or metrics.get("started")
        if isinstance(ts, (int, float)) and ts > 0:
            up_s = max(0.0, time.time() - float(ts))
        up_txt = self._fmt_uptime(up_s) if up_s is not None else "-"
        panel_t = Text()
        info_rows: list[tuple[str, str, str]] = [
            ("Mode", mode_txt, "#4ade80" if self._running else "#cbd5e1"),
            ("PID", str(snap.pid or "-") + "  Up " + up_txt, "#e6edf7"),
        ]
        if self._last_error and self._running:
            info_rows.append(("Error", self._last_error, "#fb7185"))
        api = self._api_url
        web = self._web_url
        for label, url in (
            ("OpenAI", f"{api}/v1"),
            ("Anthropic", f"{api}/v1/messages"),
            ("Web UI", f"{web}/"),
            ("Monitor", f"{web}/api-monitor"),
            ("Docs", f"{web}/docs"),
            ("Metrics", f"{api}/metrics"),
        ):
            info_rows.append((label, url, "#7dd3fc"))
        for i, (label, val, col) in enumerate(info_rows):
            if i:
                panel_t.append("\n")
            panel_t.append(f"{label:<11}", style="#8b9bb4")
            panel_t.append(val, style=col)
        self.query_one("#server-panel", Static).update(panel_t)

        reqs = metrics.get("requests") if isinstance(metrics.get("requests"), list) else []
        act_t = Text()
        act_t.append("Recent activity", style="bold #2dd4bf")
        for r in reversed(reqs[-3:]):
            if not isinstance(r, dict):
                continue
            model = str(r.get("model") or "-")[:14]
            tok = r.get("decode_tok_s")
            tok_txt = f"{float(tok):.0f}t/s" if isinstance(tok, (int, float)) else "-"
            hit = r.get("hit_rate")
            hit_txt = f"hit {float(hit) * 100:.0f}%" if isinstance(hit, (int, float)) else "hit -"
            ttft = r.get("ttft_s")
            ttft_txt = f"ttft {float(ttft):.2f}s" if isinstance(ttft, (int, float)) else "ttft -"
            act_t.append("\n")
            act_t.append(f"{model:<15}", style="#cbd5e1")
            act_t.append(f"{tok_txt}  ", style="#4ade80")
            act_t.append(f"{hit_txt}  {ttft_txt}", style="#8b9bb4")
        self.query_one("#recent-activity", Static).update(act_t)

    # ------------------------------------------------------------------
    # Small model/effort/URL helpers
    # ------------------------------------------------------------------

    def _primary_loaded_model(self, models: list[dict[str, Any]]) -> str:
        for m in models or []:
            st = m.get("status")
            val = st.get("value") if isinstance(st, dict) else st
            if val == "loaded" and m.get("id"):
                return str(m["id"])
        return ""

    def _effective_model_context(self, models: list[dict[str, Any]]) -> int | None:
        for m in models or []:
            cl = m.get("context_length")
            if isinstance(cl, (int, float)) and cl > 0:
                return int(cl)
        return None

    def _effective_engine_kv(self, models: list[dict[str, Any]]) -> str:
        model_id = self._snapshot.health.get("model") if (self._snapshot and isinstance(self._snapshot.health, dict)) else None
        for entry in self._cfg_models:
            alias = entry.get("alias") or Path(str(entry.get("model") or "")).stem
            if not model_id or alias == model_id:
                if entry.get("kv"):
                    return str(entry["kv"])
        if self._engine_cfg.get("kv"):
            return str(self._engine_cfg["kv"])
        for m in models or []:
            basalt_blk = m.get("basalt") if isinstance(m, dict) and isinstance(m.get("basalt"), dict) else {}
            if basalt_blk.get("kv"):
                return str(basalt_blk["kv"])
        if self._snapshot and isinstance(self._snapshot.metrics, dict):
            ekv = (self._snapshot.metrics.get("engine") or {}).get("kv_format")
            if ekv:
                return str(ekv)
        for m in models or []:
            if isinstance(m.get("kv"), dict) and m["kv"].get("default"):
                return f"{m['kv']['default']} (def)"
        return "-"

    def _default_effort(self, models: list[dict[str, Any]]) -> str:
        for m in models or []:
            r = m.get("reasoning")
            if isinstance(r, dict) and r.get("default_effort"):
                return str(r["default_effort"])
        return ""

    @staticmethod
    def _fmt_uptime(seconds: float) -> str:
        s = int(max(0, seconds))
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        if h > 0:
            return f"{h}h {m:02d}m"
        if m > 0:
            return f"{m}m {sec:02d}s"
        return f"{sec}s"

    def _refresh_keybar(self) -> None:
        try:
            fn = getattr(self.app, "_update_keybar", None)
            if callable(fn):
                fn()
        except Exception:
            pass

    def _selected_model_id(self) -> str | None:
        try:
            table = self.query_one("#models-table", DataTable)
            if table.row_count == 0:
                return None
            rk = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
            return str(rk.value) if rk and rk.value is not None else None
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Server and model control actions (all network/process work in workers)
    # ------------------------------------------------------------------

    def _running_counts(self) -> tuple[int, int]:
        snap = self._snapshot
        metrics = snap.metrics if (snap and isinstance(snap.metrics, dict)) else {}
        live = metrics.get("live") if isinstance(metrics.get("live"), dict) else {}
        slots = live.get("slots") if isinstance(live.get("slots"), dict) else {}
        running_n = int(slots.get("active") or 0)
        queued_n = int(slots.get("queue_depth") or live.get("queued") or 0)
        if not slots:
            running_n = 0
            queued_n = 0
            for m in (snap.models if snap else []) or []:
                if isinstance(m, dict):
                    running_n += int(m.get("running") or 0)
                    queued_n += int(m.get("queued") or 0)
        return running_n, queued_n

    def _confirm_stop(self) -> None:
        if not self._running:
            return
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        if iid is None:
            return
        running_n, queued_n = self._running_counts()
        name = "instance"
        try:
            name = self.app.supervisor.get_instance(iid).info.name  # type: ignore[attr-defined]
        except Exception:
            pass
        msg = f"Stop {name} on {self._api_url}?\nRunning requests: {running_n} | Queued requests: {queued_n}\nIn-flight work on this server will be interrupted."
        self.app.push_screen(  # type: ignore[attr-defined]
            ConfirmModal("Stop Basalt server?", msg, confirm_label="Stop", danger=True),
            lambda ok: self._on_stop_confirmed(iid, bool(ok)),
        )

    def _on_stop_confirmed(self, iid: str, ok: bool) -> None:
        if not ok:
            return
        self.run_worker(lambda: self._stop_worker(iid), thread=True, name="dash-stop", exclusive=False)

    def _stop_worker(self, iid: str) -> None:
        try:
            res = self.app.supervisor.stop_instance(iid)  # type: ignore[attr-defined]
            if getattr(res, "ok", True):
                self._safe_call(self.app.notify_info, f"Stopped {iid}")  # type: ignore[attr-defined]
            else:
                self._safe_call(self.app.notify_info, clean_error_message(getattr(res, "message", "Stop error")))  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"Stop error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        self._safe_call(self.refresh_data)

    def _start_server(self, lazy: bool = False) -> None:
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        if iid is None or self._running:
            return
        self.run_worker(lambda: self._start_worker(iid, lazy), thread=True, name="dash-start", exclusive=False)

    def _start_worker(self, iid: str, lazy: bool) -> None:
        try:
            sup = self.app.supervisor  # type: ignore[attr-defined]
            profile = None
            if lazy:
                profile = self._lazy_profile_for(iid)
            res = sup.start_instance(iid, profile=profile) if profile is not None else sup.start_instance(iid)
            if getattr(res, "ok", True):
                self._safe_call(self.app.notify_info, f"Started {iid}" + (" (lazy, unloaded)" if lazy else ""))  # type: ignore[attr-defined]
            else:
                self._safe_call(self.app.notify_info, clean_error_message(getattr(res, "message", "Start error")))  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"Start error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        self._safe_call(self.refresh_data)

    def _lazy_profile_for(self, iid: str) -> Any:
        from basalt_launcher.types import EnvironmentProfile

        info = self.app.supervisor.get_instance(iid).info  # type: ignore[attr-defined]
        store = self.app.profile_store  # type: ignore[attr-defined]
        prof = None
        try:
            if info.profile_id:
                prof = store.get(info.profile_id)
        except Exception:
            prof = None
        if prof is None and info.config_path and Path(info.config_path).is_file():
            try:
                prof = store.profile_from_config(f"Lazy {info.name}", info.config_path, profile_id=info.profile_id or None)
            except Exception:
                prof = None
        if prof is None:
            prof = EnvironmentProfile(id=info.profile_id or f"lazy-{iid}", name=f"Lazy {info.name}", port=int(info.port), basalt_root=str(info.root))
        data = prof.to_dict()
        data["lazy"] = True
        data["port"] = int(info.port)
        if not data.get("basalt_root"):
            data["basalt_root"] = str(info.root)
        return EnvironmentProfile.from_dict(data)

    def _restart_server(self) -> None:
        if not self._running:
            return
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        if iid is None:
            return
        self.app.push_screen(  # type: ignore[attr-defined]
            ConfirmModal("Restart Basalt server?", f"Stop and start {self._api_url}? Active requests will be dropped.", confirm_label="Restart", danger=True),
            lambda ok: self._on_restart_confirmed(iid, bool(ok)),
        )

    def _on_restart_confirmed(self, iid: str, ok: bool) -> None:
        if ok:
            self.run_worker(lambda: self._restart_worker(iid), thread=True, name="dash-restart", exclusive=False)

    def _restart_worker(self, iid: str) -> None:
        try:
            sup = self.app.supervisor  # type: ignore[attr-defined]
            sup.stop_instance(iid)
            res = sup.start_instance(iid)
            if getattr(res, "ok", True):
                self._safe_call(self.app.notify_info, f"Restarted {iid}")  # type: ignore[attr-defined]
            else:
                self._safe_call(self.app.notify_info, clean_error_message(getattr(res, "message", "Restart error")))  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"Restart error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        self._safe_call(self.refresh_data)

    def _toggle_pause(self) -> None:
        if not self._running:
            return
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        was_paused = self._paused
        self.run_worker(lambda: self._pause_worker(iid, was_paused), thread=True, name="dash-pause", exclusive=False)

    def _pause_worker(self, iid: str, was_paused: bool) -> None:
        c = None
        try:
            c = self.app.new_client(instance_id=iid, timeout=15.0)  # type: ignore[attr-defined]
            if was_paused:
                c.resume()
                self._safe_call(self.app.notify_info, "Server resumed")  # type: ignore[attr-defined]
            else:
                c.pause()
                self._safe_call(self.app.notify_info, "Server paused")  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"Pause error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        finally:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        self._safe_call(self.refresh_data)

    def _discover(self) -> None:
        self.run_worker(self._discover_worker, thread=True, name="dash-discover", exclusive=False)

    def _discover_worker(self) -> None:
        try:
            found = self.app.supervisor.discover_external() or []  # type: ignore[attr-defined]
            self._safe_call(self.app.notify_info, f"Discovered {len(found)} external server(s)")  # type: ignore[attr-defined]
            opt_fn = getattr(self.app, "_refresh_instance_select_options", None)
            if callable(opt_fn):
                self._safe_call(opt_fn)
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"Discover error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        self._safe_call(self.refresh_data)

    def _clear_cache(self) -> None:
        if not self._running:
            self.app.notify_info("Start server to clear cache")  # type: ignore[attr-defined]
            return
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        self.run_worker(lambda: self._clear_cache_worker(iid), thread=True, name="dash-clear-cache", exclusive=False)

    def _clear_cache_worker(self, iid: str) -> None:
        c = None
        try:
            c = self.app.new_client(instance_id=iid, timeout=15.0)  # type: ignore[attr-defined]
            c.clear_cache(timeout=15.0)
            self._safe_call(self.app.notify_info, "KV/prompt cache cleared")  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"Clear cache error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        finally:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        self._safe_call(self.refresh_data)

    def _open_vram_modal(self) -> None:
        elastic = self._engine_cfg.get("vram-elastic")
        enabled = elastic is True or (isinstance(elastic, str) and elastic.lower() == "true")
        if not enabled:
            self.app.notify_info("Requires engine.vram-elastic=true")  # type: ignore[attr-defined]
            return
        self.app.push_screen(  # type: ignore[attr-defined]
            FormModal(
                "Elastic VRAM reserve",
                [FormField("reserve_mib", "Reserve (MiB)", value=None, kind="int", help_text="blank resets to start value", placeholder="e.g. 2048")],
                submit_label="Apply",
            ),
            self._on_vram_result,
        )

    def _on_vram_result(self, values: dict[str, Any] | None) -> None:
        if values is None:
            return
        reserve = values.get("reserve_mib")
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        if iid is None:
            return
        self.run_worker(lambda: self._vram_worker(iid, reserve), thread=True, name="dash-vram", exclusive=False)

    def _vram_worker(self, iid: str, reserve: int | None) -> None:
        c = None
        try:
            c = self.app.new_client(instance_id=iid, timeout=30.0)  # type: ignore[attr-defined]
            c.set_vram_reserve(reserve)
            msg = f"VRAM reserve set to {reserve} MiB" if reserve is not None else "VRAM reserve reset to start value"
            self._safe_call(self.app.notify_info, msg)  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"VRAM error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        finally:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        self._safe_call(self.refresh_data)

    def _model_action(self, model_id: str, action: str) -> None:
        iid = self.app.current_instance_id  # type: ignore[attr-defined]
        if not model_id or iid is None:
            return
        self.run_worker(lambda: self._model_action_worker(iid, model_id, action), thread=True, name="dash-model-action", exclusive=False)

    def _model_action_worker(self, iid: str, model_id: str, action: str) -> None:
        target = {"load": "loaded", "unload": "unloaded"}.get(action)
        c = None
        try:
            timeout_s = 180.0 if action == "load" else 30.0
            c = self.app.new_client(instance_id=iid, timeout=timeout_s)  # type: ignore[attr-defined]
            ok_msg = ""
            try:
                if action == "load":
                    c.load_model(model_id, timeout=timeout_s)
                    ok_msg = f"Loaded model {model_id}"
                elif action == "unload":
                    c.unload_model(model_id, timeout=timeout_s)
                    ok_msg = f"Unloaded model {model_id}"
                elif action == "sleep":
                    c.sleep(model_id)
                    ok_msg = f"Put model to sleep {model_id}"
                elif action == "wake":
                    c.wake(model_id)
                    ok_msg = f"Woke model {model_id}"
            except ApiError as exc:
                if target is not None and exc.status == 0:
                    time.sleep(1.0)
                    if self._check_model_state(iid, model_id, target):
                        ok_msg = f"Loaded model {model_id}" if action == "load" else f"Unloaded model {model_id}"
                    else:
                        raise exc
                elif target is not None and self._is_timeout_exc(exc) and self._check_model_state(iid, model_id, target):
                    ok_msg = f"Loaded model {model_id}" if action == "load" else f"Unloaded model {model_id}"
                else:
                    raise exc
            except Exception as exc:
                if target is not None and self._is_timeout_exc(exc):
                    time.sleep(1.0)
                    if self._check_model_state(iid, model_id, target):
                        ok_msg = f"Loaded model {model_id}" if action == "load" else f"Unloaded model {model_id}"
                    else:
                        raise exc
                else:
                    raise exc
            if ok_msg:
                self._safe_call(self.app.notify_info, ok_msg)  # type: ignore[attr-defined]
        except Exception as exc:
            self._safe_call(self.app.notify_info, f"{action} error: {clean_error_message(exc)}")  # type: ignore[attr-defined]
        finally:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        self._safe_call(self.refresh_data)

    def _check_model_state(self, iid: str, model_id: str, expected: str) -> bool:
        c2 = None
        try:
            c2 = self.app.new_client(instance_id=iid, timeout=5.0)  # type: ignore[attr-defined]
            models = c2.models(timeout=4.0)
            for m in models or []:
                if isinstance(m, dict) and str(m.get("id")) == model_id:
                    st = m.get("status")
                    val = st.get("value") if isinstance(st, dict) else st
                    return str(val) == expected
        except Exception:
            return False
        finally:
            if c2 is not None:
                try:
                    c2.close()
                except Exception:
                    pass
        return False

    @staticmethod
    def _is_timeout_exc(exc: Exception) -> bool:
        return isinstance(exc, TimeoutError) or "timeout" in str(exc).lower() or "timed out" in str(exc).lower()

    def _on_model_choice(self, model_id: str, choice: str) -> None:
        if choice in ("load", "unload", "sleep", "wake"):
            self._model_action(model_id, choice)

    # ------------------------------------------------------------------
    # UI event handlers
    # ------------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        actions = {
            "btn-start": lambda: self._start_server(False),
            "btn-start-lazy": lambda: self._start_server(True),
            "btn-discover": self._discover,
            "btn-stop": self._confirm_stop,
            "btn-restart": self._restart_server,
            "btn-dash-pause": self._toggle_pause,
            "btn-dash-load": lambda: self._selected_model_id() and self._model_action(self._selected_model_id(), "load"),  # type: ignore[misc]
            "btn-dash-unload": lambda: self._selected_model_id() and self._model_action(self._selected_model_id(), "unload"),  # type: ignore[misc]
            "btn-all-view": lambda: self._switch_all_mode(),
            "btn-refresh": self.refresh_data,
            "btn-prompt-lab": lambda: self.app.open_prompt_lab(),  # type: ignore[attr-defined]
            "btn-bench": lambda: self.app.open_benchmark(),  # type: ignore[attr-defined]
            "btn-clear-cache": self._clear_cache,
            "btn-vram": self._open_vram_modal,
            "btn-copy-api": lambda: self.app.copy_text(f"{self._api_url}/v1"),  # type: ignore[attr-defined]
            "btn-open-web": lambda: self.app.open_url(f"{self._web_url}/"),  # type: ignore[attr-defined]
        }
        fn = actions.get(bid)
        if fn is not None:
            event.stop()
            fn()

    def _switch_all_mode(self) -> None:
        self.app.switch_instance(None)  # type: ignore[attr-defined]
        self.refresh_data()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        table_id = event.data_table.id
        row_key = str(event.row_key.value) if event.row_key and event.row_key.value is not None else ""
        event.stop()
        if table_id == "all-inst-table" and row_key:
            self.app.switch_instance(row_key)  # type: ignore[attr-defined]
            self.refresh_data()
            return
        if table_id == "models-table" and row_key:
            if not self._running:
                self.app.notify_info("Start server to load or unload models")  # type: ignore[attr-defined]
                return
            self.app.push_screen(  # type: ignore[attr-defined]
                ChoiceModal(
                    f"Model: {row_key}",
                    [
                        ("load", "Load model"),
                        ("unload", "Unload model"),
                        ("sleep", "Sleep model (idle RAM offload)"),
                        ("wake", "Wake sleeping model"),
                    ],
                ),
                lambda choice: self._on_model_choice(row_key, str(choice)) if choice else None,
            )

    def on_key(self, event: Key) -> None:
        if event.key != "enter":
            return
        focused = self.app.focused
        if focused is None:
            return
        if focused.id == "server-panel" or (focused.parent and focused.parent.id == "endpoints-panel"):
            self.app.copy_text(f"{self._api_url}/v1")  # type: ignore[attr-defined]
            self.app.notify_info("Copied OpenAI base URL")  # type: ignore[attr-defined]
            event.stop()
