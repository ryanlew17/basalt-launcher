"""Overview dashboard view for Basalt Launcher."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical
from textual.widget import Widget
from textual.widgets import Button, DataTable, Select, Static

from basalt_launcher.config_io import load_jsonc
from basalt_launcher.modals import ChoiceModal, ConfirmModal, FormField, FormModal
from basalt_launcher.types import ApiError, InstanceInfo, RuntimeSnapshot
from basalt_launcher.widgets import GpuCard, StatCard, StatusBadge, fmt_bytes, fmt_count


class DashboardView(Widget, can_focus=True):
    """Overview of one Basalt instance or all registered instances."""

    SCOPED_CSS = False
    can_focus = True

    BINDINGS = [
        Binding("r", "refresh_dashboard", "Refresh"),
        Binding("s", "stop_or_start_server", "Stop/Start"),
        Binding("b", "open_web", "Web console"),
        Binding("y", "copy_openai_url", "Copy OpenAI URL"),
    ]

    DEFAULT_CSS = """
    .dashboard-view {
        layout: vertical;
        width: 100%;
        height: 100%;
        overflow-y: auto;
        overflow-x: hidden;
    }
    .dashboard-view #inst-bar {
        layout: horizontal;
        height: 3;
        width: 100%;
    }
    .dashboard-view #instance-select {
        width: 32;
        min-width: 20;
        height: 3;
    }
    .dashboard-view #inst-bar Button {
        min-width: 9;
        width: auto;
        margin-left: 1;
        padding: 0 1;
    }
    .dashboard-view #status-line {
        layout: horizontal;
        height: 1;
        width: 100%;
    }
    .dashboard-view #inst-summary {
        width: 1fr;
        height: 1;
        margin-left: 2;
        color: $text-muted;
    }
    .dashboard-view #metrics-grid {
        layout: grid;
        grid-size: 4 1;
        grid-columns: 1fr 1fr 1fr 1fr;
        grid-rows: auto;
        height: auto;
        width: 100%;
    }
    .dashboard-view #metrics-grid StatCard {
        min-height: 7;
        height: auto;
        margin: 0 1 0 0;
        overflow-x: hidden;
    }
    .dashboard-view #card-model .stat-value {
        text-overflow: ellipsis;
    }
    .dashboard-view #card-model .stat-sub {
        text-overflow: ellipsis;
    }
    .dashboard-view #gpu-grid {
        layout: horizontal;
        height: auto;
        width: 100%;
    }
    .dashboard-view #gpu-grid GpuCard {
        width: 1fr;
        min-width: 22;
        margin: 0 1 0 0;
    }
    .dashboard-view #all-instances-panel {
        height: auto;
        width: 100%;
        border: round $primary 35%;
        padding: 0 1;
    }
    .dashboard-view #all-instances-title {
        height: 1;
        text-style: bold;
        color: $primary;
    }
    .dashboard-view #all-inst-table {
        height: auto;
        max-height: 16;
    }
    .dashboard-view #main-split {
        layout: horizontal;
        height: auto;
        min-height: 16;
        width: 100%;
    }
    .dashboard-view #models-pane {
        width: 3fr;
        height: auto;
        border: round $primary 35%;
        padding: 0 1;
        margin-right: 1;
    }
    .dashboard-view #models-title {
        height: 1;
        text-style: bold;
        color: $primary;
    }
    .dashboard-view #models-table {
        height: 14;
        width: 100%;
    }
    .dashboard-view #server-pane {
        width: 2fr;
        height: auto;
        border: round $primary 35%;
        padding: 0 1;
    }
    .dashboard-view #server-panel {
        height: auto;
        width: 100%;
    }
    .dashboard-view #action-grid {
        layout: grid;
        grid-size: 3 1;
        grid-columns: 1fr 1fr 1fr;
        grid-rows: auto;
        height: auto;
        width: 100%;
        margin-top: 1;
    }
    .dashboard-view #action-grid Button {
        min-width: 0;
        width: 1fr;
        height: 3;
        padding: 0 1;
        margin: 0 1 1 0;
    }
    .dashboard-view #recent-activity {
        height: auto;
        max-height: 6;
        width: 100%;
        color: $text-muted;
        padding: 0 1;
    }
    .dashboard-view.compact #metrics-grid {
        grid-size: 2 2;
        grid-columns: 1fr 1fr;
    }
    .dashboard-view.compact #instance-select {
        width: 24;
    }
    .dashboard-view.compact #models-pane {
        width: 1fr;
        margin-right: 0;
    }
    .dashboard-view.compact #main-split {
        layout: vertical;
    }
    .dashboard-view.compact #models-table {
        height: 10;
    }
    .dashboard-view.compact #server-pane {
        width: 1fr;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("dashboard-view")
        self.styles.height = "100%"
        self._refreshing = False
        self._pending_refresh = False
        self._unmounted = False
        self._syncing_select = False
        self._selected_model: str | None = None
        self._snapshot: RuntimeSnapshot | None = None
        self._tok_samples: deque[float] = deque(maxlen=120)
        self._gpu_cards: dict[int, GpuCard] = {}
        self._option_pairs: list[tuple[str, str]] = [("All instances", "__all__")]
        self._timer: Any = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="inst-bar"):
            yield Select([("All instances", "__all__")], value="__all__", allow_blank=False, id="instance-select")
            yield Button("Refresh", id="btn-refresh")
            yield Button("Discover", id="btn-discover")
        with Horizontal(id="status-line"):
            yield StatusBadge("Loading", kind="muted", id="server-badge")
            yield Static("", id="inst-summary")
        with Grid(id="metrics-grid"):
            yield StatCard("Decode speed", "-", "idle", sparkline=True, id="card-toks")
            yield StatCard("KV cache & slots", "KV n/a", "slots -/- | queue 0", id="card-kv")
            yield StatCard("Model & context", "-", "ctx -", id="card-model")
            yield StatCard("Session totals", "0 req", "cache reuse 0% | out 0", id="card-totals")
        yield Horizontal(id="gpu-grid")
        with Vertical(id="all-instances-panel"):
            yield Static("All instances (Enter on a row to open)", id="all-instances-title")
            yield DataTable(id="all-inst-table", cursor_type="row")
        with Horizontal(id="main-split"):
            with Vertical(id="models-pane"):
                yield Static("Models (Enter for actions)", id="models-title")
                yield DataTable(id="models-table", cursor_type="row")
            with Vertical(id="server-pane"):
                yield Static("", id="server-panel")
                with Grid(id="action-grid"):
                    yield Button("Load", id="btn-load", variant="primary")
                    yield Button("Unload", id="btn-unload")
                    yield Button("Pause", id="btn-pause")
                    yield Button("Clear cache", id="btn-clear-cache")
                    yield Button("VRAM", id="btn-vram")
                    yield Button("Open Web", id="btn-open-web")
        yield Static("Recent activity", id="recent-activity")

    def on_mount(self) -> None:
        self._unmounted = False
        self._setup_tables()
        self._sync_compact_class()
        self._update_mode_visibility()
        self._syncing_select = True
        self._sync_select_value(self.app.current_instance_id)
        self.set_timer(0.1, self._release_select_guard)
        try:
            self.query_one("#models-table", DataTable).focus()
        except Exception:
            self.focus()
        self.refresh_data()
        self._timer = self.set_interval(5.0, self.refresh_data)

    def _release_select_guard(self) -> None:
        self._syncing_select = False

    def on_unmount(self) -> None:
        self._unmounted = True
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def on_resize(self, event: Any) -> None:
        self._sync_compact_class()

    def _sync_compact_class(self) -> None:
        w = self.size.width or 120
        h = self.size.height or 35
        self.set_class(w < 110 or h < 28, "compact")

    def _setup_tables(self) -> None:
        models = self.query_one("#models-table", DataTable)
        if not models.columns:
            models.add_columns("Alias/Model", "State", "Ctx", "KV", "Run/Q", "Extra")
        all_inst = self.query_one("#all-inst-table", DataTable)
        if not all_inst.columns:
            all_inst.add_columns("ID", "Name", "Port", "Status", "PID", "URL")

    # Public refresh and snapshot application ---------------------------------

    def refresh_data(self) -> None:
        """Schedule a non-blocking background refresh of the current mode."""
        if self._unmounted:
            return
        target = self.app.current_instance_id
        self._sync_select_value(target)
        self._update_mode_visibility()
        if self._refreshing:
            self._pending_refresh = True
            return
        self._refreshing = True
        self.run_worker(lambda: self._do_refresh(target), thread=True, exclusive=False, group="dashboard-refresh")

    def apply_snapshot(self, snap: RuntimeSnapshot) -> None:
        """Apply a RuntimeSnapshot directly (also useful for external pushes)."""
        if self._unmounted:
            return
        self._apply_single_snapshot(snap.instance_id, snap, [], None, [], [], from_direct=True)

    def _post_ui(self, fn: Any, *args: Any) -> None:
        if self._unmounted:
            return
        try:
            self.app.call_from_thread(fn, *args)
        except Exception:
            pass

    def _do_refresh(self, target_iid: str | None) -> None:
        sup = self.app.supervisor
        try:
            infos: list[InstanceInfo] = list(sup.list_instances())
        except Exception:
            infos = []

        if target_iid is None:
            rows: list[tuple[str, str, Any, str, Any, str]] = []
            for info in infos:
                status = getattr(info, "status", "unknown") or "unknown"
                pid = getattr(info, "pid", None)
                url = getattr(info, "base_url", f"http://{info.host}:{info.port}")
                try:
                    s = sup.snapshot(info.instance_id)
                    status = s.status or status
                    if s.pid is not None:
                        pid = s.pid
                except Exception as exc:
                    status = f"{status} (error: {exc})"
                rows.append((info.instance_id, info.name, info.port, status, pid, url))
            self._post_ui(self._apply_all_instances, infos, rows)
            return

        error_text: str | None = None
        logs: list[Any] = []
        configured: list[dict[str, Any]] = []
        snap: RuntimeSnapshot
        try:
            inst = sup.get_instance(target_iid)
            snap = inst.refresh()
        except Exception as exc:
            if self._snapshot is not None and self._snapshot.instance_id == target_iid:
                snap = self._snapshot
            else:
                snap = RuntimeSnapshot(instance_id=target_iid)
            error_text = str(exc) or exc.__class__.__name__

        client: Any = None
        try:
            client = self.app.client_for(target_iid)
        except Exception:
            try:
                client = self.app.current_client()
            except Exception:
                client = None

        if client is not None:
            if snap.mode != "stopped" and error_text is None:
                try:
                    h = client.health()
                    if isinstance(h, dict):
                        snap.health = dict(h)
                except ApiError as exc:
                    error_text = str(exc) or "API error"
                except Exception as exc:
                    error_text = str(exc) or exc.__class__.__name__
            if snap.mode != "stopped":
                try:
                    raw_logs = client.logs(limit=5)
                    if isinstance(raw_logs, dict):
                        lines = raw_logs.get("lines") or []
                        logs = list(lines) if isinstance(lines, list) else []
                    elif isinstance(raw_logs, list):
                        logs = list(raw_logs)
                except Exception:
                    logs = []

        if not snap.models:
            configured = self._read_config_models(snap)

        self._post_ui(self._apply_single_snapshot, target_iid, snap, infos, error_text, logs, configured)

    @staticmethod
    def _read_config_models(snap: RuntimeSnapshot) -> list[dict[str, Any]]:
        cfg_path = snap.config_path
        if not cfg_path:
            return []
        p = Path(cfg_path)
        if not p.is_file():
            return []
        try:
            data = load_jsonc(p)
        except Exception:
            return []
        entries = data.get("models") or []
        engine = data.get("engine") if isinstance(data.get("engine"), dict) else {}
        out: list[dict[str, Any]] = []
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                model = entry.get("model")
                alias = entry.get("alias")
                mid = str(alias or model or "").strip()
                if not mid:
                    continue
                ctx = (
                    entry.get("context-length")
                    or entry.get("context_length")
                    or entry.get("n_ctx")
                    or engine.get("context-length")
                    or engine.get("context_length")
                )
                kv = entry.get("kv") or entry.get("kv-type") or engine.get("kv") or "-"
                out.append({"id": mid, "model": model, "context_length": ctx, "kv": kv, "configured": True})
        return out

    # UI application (runs on UI thread) ---------------------------------------

    def _update_instance_options(self, infos: list[InstanceInfo]) -> None:
        sel = self.query_one("#instance-select", Select)
        opts: list[tuple[str, str]] = [("All instances", "__all__")]
        known: set[str] = {"__all__"}
        for info in infos:
            if info.instance_id in known:
                continue
            opts.append((f"{info.name} ({info.instance_id}:{info.port})", info.instance_id))
            known.add(info.instance_id)
        cur = self.app.current_instance_id
        if cur is not None and cur not in known:
            opts.append((f"{cur} ({cur})", cur))
        changed = opts != self._option_pairs
        self._option_pairs = opts
        desired = "__all__" if cur is None else cur
        self._syncing_select = True
        try:
            if changed:
                sel.set_options(opts)
            if str(sel.value) != desired and desired in {v for _, v in opts}:
                sel.value = desired
        finally:
            self._syncing_select = False

    def _sync_select_value(self, current_iid: str | None) -> None:
        sel = self.query_one("#instance-select", Select)
        desired: Any = "__all__" if current_iid is None else current_iid
        values = {v for _, v in self._option_pairs}
        if desired not in values and current_iid is not None:
            self._option_pairs = self._option_pairs + [(f"{current_iid} ({current_iid})", current_iid)]
            values.add(current_iid)
            self._syncing_select = True
            try:
                sel.set_options(self._option_pairs)
            finally:
                self._syncing_select = False
        if str(sel.value) != str(desired) and str(desired) in {str(v) for _, v in self._option_pairs}:
            self._syncing_select = True
            try:
                sel.value = desired
            finally:
                self._syncing_select = False

    def _update_mode_visibility(self) -> None:
        all_mode = self.app.current_instance_id is None
        for selector in ("#metrics-grid", "#gpu-grid", "#main-split"):
            self.query_one(selector).display = not all_mode
        self.query_one("#all-instances-panel").display = all_mode

    def _apply_all_instances(self, infos: list[InstanceInfo], rows: list[tuple[str, str, Any, str, Any, str]]) -> None:
        self._refreshing = False
        if self._unmounted:
            return
        self._update_instance_options(infos)
        self._sync_select_value(self.app.current_instance_id)
        self._update_mode_visibility()
        table = self.query_one("#all-inst-table", DataTable)
        table.clear()
        for row in rows:
            table.add_row(row[0], row[1], str(row[2]), row[3], str(row[4] if row[4] is not None else "-"), row[5], key=row[0])
        self.query_one("#server-badge", StatusBadge).update_badge("All instances", "accent")
        self.query_one("#inst-summary", Static).update(f"{len(rows)} instances | Enter a row to open its dashboard")
        self.query_one("#recent-activity", Static).update("Recent activity: switch to an instance to view server logs.")
        self._finish_refresh_cycle()

    def _apply_single_snapshot(
        self,
        target_iid: str,
        snap: RuntimeSnapshot,
        infos: list[InstanceInfo],
        error_text: str | None,
        logs: list[Any],
        configured: list[dict[str, Any]],
        from_direct: bool = False,
    ) -> None:
        self._refreshing = False
        if self._unmounted:
            return
        if not from_direct and self.app.current_instance_id != target_iid:
            self._finish_refresh_cycle()
            return

        self._snapshot = snap
        if infos:
            self._update_instance_options(infos)
        self._sync_select_value(self.app.current_instance_id)
        self._update_mode_visibility()

        badge = self.query_one("#server-badge", StatusBadge)
        if error_text:
            badge.update_badge(f"Offline: {error_text}", "error")
        else:
            status = snap.status or ("Stopped" if snap.mode == "stopped" else snap.phase)
            kind = "ok" if status in ("Running", "Ready (unloaded)") else ("warn" if status in ("Starting", "Loading", "Ready (unloaded)") or snap.paused else "muted")
            if snap.paused and status == "Running":
                status = "Paused"
                kind = "warn"
            badge.update_badge(status, kind)

        mode_word = "owned" if snap.owned else "attached"
        pid_text = str(snap.pid) if snap.pid is not None else "-"
        self.query_one("#inst-summary", Static).update(
            f"PID {pid_text} | {mode_word} | port {snap.port} ({snap.port_state})"
        )

        metrics = snap.metrics if isinstance(snap.metrics, dict) else {}
        live = metrics.get("live") if isinstance(metrics.get("live"), dict) else {}
        slots = live.get("slots") if isinstance(live.get("slots"), dict) else {}
        kv = live.get("kv") if isinstance(live.get("kv"), dict) else {}
        engine = metrics.get("engine") if isinstance(metrics.get("engine"), dict) else {}
        totals = metrics.get("totals") if isinstance(metrics.get("totals"), dict) else {}
        health = snap.health if isinstance(snap.health, dict) else {}

        tok_s = snap.tok_s
        if tok_s is not None:
            self._tok_samples.append(float(tok_s))
        state = str(live.get("state") or ("stopped" if snap.mode == "stopped" else "idle"))
        queued = int(live.get("queued") or snap.queued or 0)
        card_toks = self.query_one("#card-toks", StatCard)
        if tok_s is not None:
            card_toks.set_value(f"{tok_s:.1f} tok/s", f"{state} | queued {queued}", kind="ok" if state == "generating" else None)
        else:
            card_toks.set_value("idle" if snap.mode != "stopped" else "-", f"{state} | queued {queued}")
        card_toks.set_sparkline(list(self._tok_samples))

        used_kv = int(kv.get("used_tokens") or 0)
        cap_kv = kv.get("capacity_tokens")
        card_kv = self.query_one("#card-kv", StatCard)
        if isinstance(cap_kv, (int, float)) and cap_kv:
            kv_val = f"{used_kv:,} / {int(cap_kv):,} tok"
        else:
            kv_val = f"{used_kv:,} tok (KV n/a: capacity unknown)"
        active_slots = slots.get("active", 0)
        total_slots = slots.get("total", 0)
        queue_depth = slots.get("queue_depth", queued)
        card_kv.set_value(kv_val, f"slots {active_slots}/{total_slots} active | queue {queue_depth}")

        model_name = engine.get("model") or health.get("model") or (snap.loaded_models[0] if snap.loaded_models else "-")
        max_ctx = engine.get("max_context") or health.get("max_context") or snap.health.get("max_context")
        try:
            ctx_text = f"ctx {int(max_ctx):,}" if max_ctx is not None else "ctx -"
        except (TypeError, ValueError):
            ctx_text = f"ctx {max_ctx}"
        sub_model = f"{ctx_text} | profile: {snap.profile_name or 'existing'}"
        loading = health.get("loading") or state == "loading"
        if loading:
            pct = health.get("percent")
            load_info = live.get("load") if isinstance(live.get("load"), dict) else None
            if pct is None and load_info:
                pct = load_info.get("percent")
            sub_model += f" | loading {pct:.0f}%" if isinstance(pct, (int, float)) else " | loading"
        model_card = self.query_one("#card-model", StatCard)
        model_card.set_value(str(model_name), sub_model)

        req_count = int(totals.get("requests") or 0)
        written = totals.get("written") or 0
        prompt_t = int(totals.get("prompt") or 0)
        reused = int(totals.get("reused") or 0)
        cost = totals.get("cost") if "cost" in totals else totals.get("cost_usd")
        card_totals = self.query_one("#card-totals", StatCard)
        if isinstance(cost, (int, float)):
            tot_sub = f"cost ${cost:.4f} | out {fmt_count(written)}"
        else:
            pct = min(100.0, max(0.0, (reused / max(1, prompt_t)) * 100.0))
            tot_sub = f"cache reuse {pct:.0f}% | out {fmt_count(written)}"
        card_totals.set_value(f"{req_count:,} req", tot_sub)

        hw = metrics.get("hardware") if isinstance(metrics.get("hardware"), dict) else {}
        gpus = hw.get("gpus") if isinstance(hw.get("gpus"), list) else []
        self._apply_gpus(gpus)
        self._populate_models_table(snap, configured)
        self._update_server_panel(snap, error_text)
        self._update_recent_activity(metrics, logs, error_text)

        pause_btn = self.query_one("#btn-pause", Button)
        pause_btn.label = "Resume" if snap.paused else "Pause"
        self._finish_refresh_cycle()

    def _finish_refresh_cycle(self) -> None:
        if self._pending_refresh:
            self._pending_refresh = False
            self.refresh_data()

    def _apply_gpus(self, gpus: list[dict[str, Any]]) -> None:
        container = self.query_one("#gpu-grid", Horizontal)
        indices: list[int] = []
        for i, g in enumerate(gpus):
            raw_idx = g.get("index", i)
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                idx = i
            indices.append(idx)
        wanted = set(indices)
        for idx in list(self._gpu_cards):
            if idx not in wanted:
                self._gpu_cards.pop(idx).remove()
        for i, g in enumerate(gpus):
            idx = indices[i]
            card = self._gpu_cards.get(idx)
            if card is None:
                card = GpuCard(str(g.get("name") or "GPU"), index=idx)
                self._gpu_cards[idx] = card
                container.mount(card)
            name = str(g.get("name") or "GPU")
            sub_parts: list[str] = []
            temp = g.get("temp")
            power = g.get("power")
            if isinstance(temp, (int, float)):
                sub_parts.append(f"{temp:.0f}C")
            if isinstance(power, (int, float)):
                sub_parts.append(f"{power:.0f}W")
            parts = g.get("vram_parts") if isinstance(g.get("vram_parts"), dict) else {}
            if isinstance(parts.get("kv"), (int, float)):
                sub_parts.append(f"KV {fmt_bytes(parts['kv'])}")
            kwargs = {
                "name": name,
                "used_bytes": g.get("mem_used"),
                "total_bytes": g.get("mem_total"),
                "util_pct": g.get("util") if isinstance(g.get("util"), (int, float)) else None,
                "subtitle": " | ".join(sub_parts),
                "index": idx,
            }
            try:
                card.update_gpu(**kwargs)
            except Exception:
                self.call_after_refresh(card.update_gpu, **kwargs)

    @staticmethod
    def _model_state_text(row: dict[str, Any]) -> str:
        st = row.get("status")
        if isinstance(st, dict):
            state = str(st.get("value") or "unknown")
        elif isinstance(st, str):
            state = st
        else:
            state = "configured" if row.get("configured") else "unknown"
        if row.get("asleep"):
            return f"{state} (asleep)"
        parked = row.get("parked_mib")
        if isinstance(parked, (int, float)) and parked > 0:
            return f"{state} (parked {int(parked)}MiB)"
        return state

    def _populate_models_table(self, snap: RuntimeSnapshot, configured: list[dict[str, Any]]) -> None:
        table = self.query_one("#models-table", DataTable)
        rows = list(snap.models or []) or configured
        table.clear()
        ids: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            mid = str(row.get("id") or row.get("alias") or row.get("model") or "").strip()
            if not mid:
                continue
            ids.append(mid)
            meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
            ctx = row.get("context_length") or meta.get("n_ctx")
            if not ctx:
                ctx = "-"
            kv_info = row.get("kv")
            if isinstance(kv_info, dict):
                kv_text = str(kv_info.get("default") or (kv_info.get("supported") or ["-"])[0])
            else:
                kv_text = str(kv_info or "-")
            run_q = f"{int(row.get('running') or 0)}/{int(row.get('queued') or 0)}"
            extra_parts: list[str] = []
            st_info = row.get("status") if isinstance(row.get("status"), dict) else {}
            if st_info.get("error"):
                extra_parts.append(str(st_info["error"])[:40])
            arch = row.get("architecture") if isinstance(row.get("architecture"), dict) else {}
            mods = arch.get("input_modalities")
            if isinstance(mods, list) and mods:
                extra_parts.append(",".join(str(m) for m in mods[:3]))
            if row.get("configured"):
                extra_parts.append("from config")
            table.add_row(mid, self._model_state_text(row), str(ctx), kv_text, run_q, " | ".join(extra_parts) or "-", key=mid)

        if self._selected_model not in ids:
            self._selected_model = ids[0] if ids else None
        if ids:
            try:
                current_key = table.get_row_at(table.cursor_row)[0] if table.row_count > 0 and table.cursor_row < table.row_count else None
            except Exception:
                current_key = None
            if str(current_key) not in ids:
                try:
                    table.move_cursor(row=0)
                except Exception:
                    pass

    def _update_server_panel(self, snap: RuntimeSnapshot, error_text: str | None) -> None:
        if snap.mode == "stopped":
            conn = "Stopped"
        elif snap.owned:
            conn = "Launched by launcher"
        else:
            conn = "Attached external"
        api = snap.api_url
        web = snap.web_url
        lines = [
            f"Connection: {conn}",
            f"PID: {snap.pid if snap.pid is not None else '-'} | Phase: {snap.phase} | Port: {snap.port} ({snap.port_state})",
            f"OpenAI: {api}/v1",
            f"Anthropic: {api}/v1/messages",
            f"Web: {web}/",
            f"Docs: {web}/docs",
            f"Metrics: {api}/metrics",
        ]
        if error_text:
            lines.append(f"Error: {error_text}")
        self.query_one("#server-panel", Static).update("\n".join(lines))

    def _update_recent_activity(self, metrics: dict[str, Any], logs: list[Any], error_text: str | None) -> None:
        lines: list[str] = []
        reqs = metrics.get("requests")
        if isinstance(reqs, list) and reqs:
            for r in reqs[-5:]:
                if not isinstance(r, dict):
                    continue
                mdl = str(r.get("model") or "-")
                st = str(r.get("state") or r.get("status") or "")
                timings = r.get("timings") if isinstance(r.get("timings"), dict) else {}
                usage = r.get("usage") if isinstance(r.get("usage"), dict) else {}
                rate = timings.get("predicted_per_second")
                if isinstance(rate, (int, float)):
                    detail = f"{rate:.1f} tok/s"
                else:
                    detail = f"out {usage.get('completion_tokens', '-')}"
                lines.append(f"{mdl} | {st} | {detail}" if st else f"{mdl} | {detail}")
        if not lines:
            for entry in logs[-5:]:
                if isinstance(entry, dict):
                    msg = str(entry.get("msg") or "")
                    src = str(entry.get("src") or "srv")
                    lvl = str(entry.get("lvl") or "info")
                    lines.append(f"[{src}/{lvl}] {msg}"[:160])
                else:
                    lines.append(str(entry)[:160])
        if not lines:
            lines.append("Offline or no recent requests." if error_text else "No recent requests yet.")
        body = "\n".join(lines[:5])
        self.query_one("#recent-activity", Static).update(f"Recent activity\n{body}")

    # Selection helpers and events ---------------------------------------------

    def _selected_model_id(self) -> str | None:
        table = self.query_one("#models-table", DataTable)
        try:
            if table.row_count > 0 and 0 <= table.cursor_row < table.row_count:
                val = table.get_row_at(table.cursor_row)[0]
                if val is not None and str(val):
                    return str(val)
        except Exception:
            pass
        return self._selected_model

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "instance-select":
            return
        if self._syncing_select:
            return
        sel = self.query_one("#instance-select", Select)
        event_val = None if event.value is Select.NULL else str(event.value)
        current_sel_val = None if sel.value is Select.NULL else str(sel.value)
        if event_val != current_sel_val:
            return
        raw = "__all__" if event.value is Select.NULL else str(event.value)
        cur = self.app.current_instance_id
        if (cur is None and raw == "__all__") or (cur is not None and raw == cur):
            self._update_mode_visibility()
            return
        target = None if raw == "__all__" else raw
        self.app.switch_instance(target)
        self._update_mode_visibility()
        self.refresh_data()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id == "models-table" and event.row_key is not None:
            self._selected_model = str(event.row_key.value)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "models-table":
            event.stop()
            mid = str(event.row_key.value)
            self._selected_model = mid
            self.open_model_actions(mid)
        elif event.data_table.id == "all-inst-table":
            event.stop()
            iid = str(event.row_key.value)
            self.switch_to_instance(iid)

    def switch_to_instance(self, instance_id: str | None) -> None:
        """Switch context and selector to one instance (or None for all)."""
        if self.app.current_instance_id != instance_id:
            self.app.switch_instance(instance_id)
        self._sync_select_value(instance_id)
        self._update_mode_visibility()
        if instance_id is not None:
            try:
                self.query_one("#models-table", DataTable).focus()
            except Exception:
                pass
        self.refresh_data()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-refresh":
            event.stop()
            self.refresh_data()
        elif bid == "btn-discover":
            event.stop()
            self._start_discover()
        elif bid == "btn-load":
            event.stop()
            self._run_client_action("load", self._selected_model_id())
        elif bid == "btn-unload":
            event.stop()
            self._run_client_action("unload", self._selected_model_id())
        elif bid == "btn-pause":
            event.stop()
            self._run_client_action("pause_toggle", None)
        elif bid == "btn-clear-cache":
            event.stop()
            self._run_client_action("clear_cache", None)
        elif bid == "btn-vram":
            event.stop()
            self._open_vram_modal()
        elif bid == "btn-open-web":
            event.stop()
            self.action_open_web()

    # Model actions ------------------------------------------------------------

    def open_model_actions(self, model_id: str) -> None:
        """Open the model action picker modal for a model id."""
        options = [
            ("load", "Load model"),
            ("unload", "Unload model"),
            ("sleep", "Sleep model"),
            ("wake", "Wake model"),
            ("copy", "Copy model name"),
            ("select_default", "Set as default chat model (info)"),
        ]
        self.app.push_screen(
            ChoiceModal(f"Model actions for {model_id}", options),
            lambda choice: self._on_model_choice(model_id, choice),
        )

    def _on_model_choice(self, model_id: str, choice: Any) -> None:
        if not choice:
            return
        choice_s = str(choice)
        if choice_s == "copy":
            self.app.copy_text(model_id)
            self.app.notify_info(f"Copied model name: {model_id}")
            return
        if choice_s == "select_default":
            self.app.notify_info(f"Chat model: pass model='{model_id}' in client requests or set its alias as default.")
            return
        if choice_s in ("load", "unload", "sleep", "wake"):
            self._run_client_action(choice_s, model_id)

    def _run_client_action(self, kind: str, model_id: str | None, value: Any = None) -> None:
        iid = self.app.current_instance_id
        if iid is None:
            self.app.notify_info("Select a specific instance before running server actions.")
            return
        paused = bool(self._snapshot.paused) if self._snapshot is not None else False

        def job() -> None:
            try:
                client = self.app.client_for(iid)
                if kind == "load":
                    client.load_model(model_id)
                    note = f"Loaded {model_id or 'default model'}"
                elif kind == "unload":
                    client.unload_model(model_id)
                    note = f"Unloaded {model_id or 'default model'}"
                elif kind == "sleep":
                    client.sleep(model_id)
                    note = f"Sleep requested for {model_id}"
                elif kind == "wake":
                    client.wake(model_id)
                    note = f"Wake requested for {model_id}"
                elif kind == "pause_toggle":
                    if paused:
                        client.resume()
                        note = "Resumed server"
                    else:
                        client.pause(unload=False)
                        note = "Paused server"
                elif kind == "clear_cache":
                    client.clear_cache()
                    note = "Prompt cache cleared"
                elif kind == "vram":
                    client.set_vram_reserve(value)
                    note = "VRAM reserve reset to launch default" if value is None else f"VRAM reserve set to {value} MiB"
                else:
                    return
                self._post_ui(self.app.notify_info, note)
            except ApiError as exc:
                msg = str(exc) or "API error"
                if kind == "sleep" and (exc.status == 501 or "not supported" in msg.lower()):
                    msg = f"{msg} (sleep may be unsupported on Windows; try idle-unload instead)"
                self._post_ui(self.app.notify_info, f"{kind} failed: {msg}")
            except Exception as exc:
                self._post_ui(self.app.notify_info, f"{kind} failed: {exc}")
            finally:
                self._post_ui(self.refresh_data)

        self.run_worker(job, thread=True, exclusive=False, group="dashboard-actions")

    # VRAM modal ----------------------------------------------------------------

    def _open_vram_modal(self) -> None:
        field = FormField(
            "reserve_mib",
            "VRAM reserve MiB (blank = restore start default)",
            kind="int",
            help_text="0 or more MiB; blank resets to launch value",
        )
        self.app.push_screen(FormModal("Set VRAM reserve", [field], submit_label="Apply"), self._on_vram_submitted)

    def _on_vram_submitted(self, values: Any) -> None:
        if not values:
            return
        reserve = values.get("reserve_mib")
        if reserve is not None and (not isinstance(reserve, int) or isinstance(reserve, bool) or reserve < 0):
            self.app.notify_info("VRAM reserve must be 0 or a positive whole number of MiB.")
            return
        self._run_client_action("vram", None, reserve)

    # Instance / server lifecycle actions ---------------------------------------

    def _start_discover(self) -> None:
        def job() -> None:
            try:
                found = self.app.supervisor.discover_external()
                count = len(found) if isinstance(found, list) else 0
                self._post_ui(self.app.notify_info, f"Discovery complete: {count} external instance(s) found.")
            except Exception as exc:
                self._post_ui(self.app.notify_info, f"Discovery failed: {exc}")
            finally:
                self._post_ui(self.refresh_data)

        self.run_worker(job, thread=True, exclusive=False, group="dashboard-discover")

    def action_refresh_dashboard(self) -> None:
        self.refresh_data()

    def action_stop_or_start_server(self) -> None:
        iid = self.app.current_instance_id
        if iid is None:
            self.app.notify_info("Select a specific instance before starting or stopping its server.")
            return
        running = self._snapshot is not None and self._snapshot.mode != "stopped"
        if not running:
            self._run_lifecycle("start")
            return
        metrics = self._snapshot.metrics if isinstance(self._snapshot.metrics, dict) else {}
        live = metrics.get("live") if isinstance(metrics.get("live"), dict) else {}
        slots = live.get("slots") if isinstance(live.get("slots"), dict) else {}
        active = slots.get("active", 0)
        queued = live.get("queued", self._snapshot.queued)
        busy = self._snapshot.busy
        msg = (
            f"Stop Basalt server '{iid}'?\n"
            f"Active slots: {active} | queued requests: {queued} | model busy: {busy}."
        )
        self.app.push_screen(
            ConfirmModal("Stop server", msg, confirm_label="Stop", danger=True),
            lambda ok: self._on_stop_confirmed(iid, ok),
        )

    def _on_stop_confirmed(self, iid: str, ok: Any) -> None:
        if ok is True:
            self._run_lifecycle("stop", iid=iid)

    def _run_lifecycle(self, op: str, iid: str | None = None) -> None:
        target = iid or self.app.current_instance_id
        if target is None:
            self.app.notify_info("Select a specific instance first.")
            return

        def job() -> None:
            try:
                inst = self.app.supervisor.get_instance(target)
                res = inst.start() if op == "start" else inst.stop()
                message = getattr(res, "message", "") or f"{op} requested"
                self._post_ui(self.app.notify_info, f"{target}: {message}")
            except Exception as exc:
                self._post_ui(self.app.notify_info, f"{op} failed: {exc}")
            finally:
                self._post_ui(self.refresh_data)

        self.run_worker(job, thread=True, exclusive=False, group="dashboard-lifecycle")

    def action_open_web(self) -> None:
        if self.app.current_instance_id is None:
            self.app.notify_info("Select a specific instance to open its web console.")
            return
        snap = self._snapshot
        if snap is not None and snap.instance_id == self.app.current_instance_id:
            web = snap.web_url
        else:
            infos = self.app.supervisor.list_instances()
            match = next((i for i in infos if i.instance_id == self.app.current_instance_id), None)
            web = match.web_url if match is not None else f"http://127.0.0.1:8080"
        self.app.open_url(f"{web}/")

    def action_copy_openai_url(self) -> None:
        if self.app.current_instance_id is None:
            self.app.notify_info("Select a specific instance to copy its OpenAI base URL.")
            return
        snap = self._snapshot
        api_url = snap.api_url if (snap is not None and snap.instance_id == self.app.current_instance_id) else None
        if api_url is None:
            infos = self.app.supervisor.list_instances()
            match = next((i for i in infos if i.instance_id == self.app.current_instance_id), None)
            api_url = match.base_url if match is not None else "http://127.0.0.1:8080"
        self.app.copy_text(f"{api_url}/v1")
