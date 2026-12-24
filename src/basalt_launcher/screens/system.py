"""System view: diagnostics, config viewer/editor, and instances/root management."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, DataTable, Static, TabbedContent, TabPane, TextArea

from basalt_launcher import paths
from basalt_launcher.config_io import (
    atomic_write_text,
    backup_file,
    prev_config_path,
    restore_prev_config,
    strip_json_comments,
)
from basalt_launcher.doctor import check_config_text, run_config_check, run_doctor
from basalt_launcher.modals import ConfirmModal, FormField, FormModal, TextPromptModal
from basalt_launcher.types import ApiError, clean_error_message


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first_present(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _hardware_summary_text(data: dict[str, Any]) -> str:
    lines: list[str] = []
    driver_info = data.get("driver")
    cuda_info = data.get("cuda")
    cuda_dict = _as_dict(cuda_info)
    driver_name: str | None = None
    cuda_ver: str | None = None
    if isinstance(driver_info, dict):
        val = _first_present(driver_info, ("name", "version", "driver"))
        driver_name = str(val) if val is not None else None
        cv = _first_present(driver_info, ("cuda", "cuda_version"))
        cuda_ver = str(cv) if cv is not None else None
    elif driver_info is not None and str(driver_info).strip():
        driver_name = str(driver_info).strip()
    if cuda_ver is None:
        cv = _first_present(cuda_dict, ("version", "cuda", "release"))
        if cv is not None:
            cuda_ver = str(cv)
    elif not cuda_dict:
        pass
    if driver_name and cuda_ver:
        lines.append(f"Driver/CUDA: {driver_name} / {cuda_ver}")
    elif driver_name:
        lines.append(f"Driver: {driver_name}")
    elif cuda_ver:
        lines.append(f"CUDA: {cuda_ver}")

    cublas = cuda_dict.get("cublas")
    if isinstance(cublas, dict):
        cb_ver = cublas.get("version")
        cb_found = cublas.get("found")
        if cb_ver:
            lines.append(f"cuBLAS: {cb_ver}")
        elif cb_found is True:
            lines.append("cuBLAS: found")
        elif cb_found is False and "found" in cublas:
            lines.append("cuBLAS: not found")

    gpus = data.get("gpus")
    if isinstance(gpus, list):
        for idx, gpu in enumerate(gpus):
            if not isinstance(gpu, dict):
                continue
            name = str(gpu.get("name") or "").strip()
            if not name:
                continue
            gi = gpu.get("index", idx)
            arch = _first_present(gpu, ("arch", "compute_capability", "cc"))
            vram = _first_present(gpu, ("vram_mib", "vram_total_mib", "memory_total_mib", "vram"))
            short_name = name.replace("NVIDIA GeForce ", "").replace("NVIDIA ", "")
            label = f"GPU {gi}: {short_name}"
            if arch is not None:
                label += f" ({arch})"
            if vram is not None:
                try:
                    label += f" {float(vram):.0f} MiB"
                except (TypeError, ValueError):
                    pass
            lines.append(label)

    ram = _as_dict(data.get("ram"))
    total_mib = _first_present(ram, ("total_mib",))
    avail_mib = _first_present(ram, ("available_mib", "free_mib"))
    if total_mib is None and ram.get("total_bytes"):
        total_mib = float(ram["total_bytes"]) / (1024 ** 2)
    if avail_mib is None and ram.get("available_bytes"):
        avail_mib = float(ram["available_bytes"]) / (1024 ** 2)
    if total_mib is not None or avail_mib is not None:
        if total_mib is not None and avail_mib is not None:
            lines.append(f"RAM free/total: {float(avail_mib) / 1024:.1f} GiB / {float(total_mib) / 1024:.1f} GiB")
        elif total_mib is not None:
            lines.append(f"RAM total: {float(total_mib) / 1024:.1f} GiB")
        else:
            lines.append(f"RAM free: {float(avail_mib) / 1024:.1f} GiB")

    disk = _as_dict(data.get("disk"))
    free_bytes = disk.get("free_bytes")
    free_gib = disk.get("free_gib")
    if free_gib is None and free_bytes is not None:
        try:
            free_gib = float(free_bytes) / (1024 ** 3)
        except (TypeError, ValueError):
            free_gib = None
    if free_gib is not None:
        path_str = str(disk.get("path") or data.get("root") or "").strip()
        lines.append(f"Disk free: {float(free_gib):.1f} GiB at {path_str}" if path_str else f"Disk free: {float(free_gib):.1f} GiB")

    py = data.get("python")
    if isinstance(py, dict):
        py_ver = py.get("version")
        py_exe = py.get("executable")
        if py_ver or py_exe:
            label = f"Python: {py_ver}" if py_ver else "Python"
            if py_exe:
                label += f" ({py_exe})" if py_ver else f": {py_exe}"
            lines.append(label)
    elif isinstance(py, str) and py.strip():
        lines.append(f"Python: {py.strip()}")

    return "\n".join(lines) if lines else "Hardware details unavailable in doctor output."


def _check_status_renderable(status_raw: Any) -> Text:
    s = str(status_raw or "").strip().lower()
    if s in ("ok", "pass", "passed", "success"):
        return Text("[OK]", style="bold #3fb950")
    if s in ("warn", "warning"):
        return Text("[WARN]", style="bold #e3b341")
    return Text("[FAIL]", style="bold #ff6b6b")


def _check_status_group(status_raw: Any) -> str:
    s = str(status_raw or "").strip().lower()
    if s in ("ok", "pass", "passed", "success"):
        return "ok"
    if s in ("warn", "warning"):
        return "warn"
    return "fail"


class SystemView(Widget):
    """System diagnostics, config file viewer, and instance/root controls."""

    DEFAULT_CSS = """
    #system-tabs {
        height: 1fr;
        width: 1fr;
    }
    .system-pane {
        height: 1fr;
        width: 1fr;
        layout: vertical;
        padding: 0 1;
    }
    .action-bar {
        height: 3;
        width: 1fr;
        layout: horizontal;
        align-vertical: middle;
    }
    .action-bar Button {
        height: 3;
        width: auto;
        min-width: 11;
        margin: 0 1 0 0;
    }
    #btn-run-doctor {
        min-width: 13;
    }
    #btn-run-cfg-check {
        min-width: 15;
    }
    #btn-edit-config {
        min-width: 14;
    }
    #doctor-status {
        width: 1fr;
        height: 1;
        margin-left: 1;
        color: $text-muted;
    }
    #diag-body {
        height: 1fr;
        width: 1fr;
        layout: horizontal;
    }
    #diag-left {
        width: 2fr;
        height: 1fr;
        layout: vertical;
        padding-right: 1;
    }
    #diag-right {
        width: 3fr;
        height: 1fr;
        layout: vertical;
    }
    .section-caption {
        height: 1;
        width: 1fr;
        text-style: bold;
        color: $primary;
    }
    #hardware-box {
        height: auto;
        max-height: 10;
        width: 1fr;
        border: solid #26334a;
        background: $surface;
        padding: 0 1;
    }
    #config-check-scroll {
        height: 1fr;
        width: 1fr;
        border: solid #26334a;
        background: $surface;
        padding: 0 1;
    }
    #config-check-box {
        height: auto;
        width: 1fr;
    }
    #doctor-checks-table {
        height: 1fr;
        width: 1fr;
    }
    #config-path-label {
        height: 1;
        width: 1fr;
        color: $primary;
        text-style: bold;
    }
    #config-backup-label {
        height: 1;
        width: 1fr;
        color: $text-muted;
    }
    #config-text-view {
        height: 1fr;
        width: 1fr;
        margin-top: 1;
    }
    #instances-table {
        height: 1fr;
        width: 1fr;
        margin-bottom: 1;
    }
    #inst-action-status {
        width: 1fr;
        height: 1;
        color: $text-muted;
    }
    #sys-root-label {
        width: 1fr;
        height: 1;
        color: $text-muted;
    }
    #btn-root-change {
        width: 16;
        min-width: 16;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("system-view")
        self.styles.height = "1fr"
        self.styles.width = "1fr"
        self.styles.layout = "vertical"
        self._active = True
        self._mounted = False
        self._unmounted = False
        self._auto_ran = False
        self._doctor_running = False
        self._cfg_check_running = False
        self._instances_in_flight = False
        self._inst_action_busy = False
        self.last_doctor_data: dict[str, Any] | None = None
        self.last_config_check_result: dict[str, Any] | None = None
        self._view_config_path: Path | None = None
        self._instances_cache: list[Any] = []
        self._restore_row_key: str | None = None

    def compose(self) -> ComposeResult:
        with TabbedContent(id="system-tabs"):
            with TabPane("Diagnostics", id="tab-diagnostics", classes="system-pane"):
                with Horizontal(id="diag-actions", classes="action-bar"):
                    yield Button("Run doctor", id="btn-run-doctor", variant="primary")
                    yield Button("Config check", id="btn-run-cfg-check")
                    yield Button("Edit config", id="btn-edit-config")
                    yield Static("", id="doctor-status", markup=False)
                with Horizontal(id="diag-body"):
                    with Vertical(id="diag-left"):
                        yield Static("Hardware", classes="section-caption", markup=False)
                        yield Static("Run doctor to inspect hardware.", id="hardware-box", markup=False)
                        yield Static("Config check", classes="section-caption", markup=False)
                        with VerticalScroll(id="config-check-scroll"):
                            yield Static("Config check has not run yet.", id="config-check-box", markup=False)
                    with Vertical(id="diag-right"):
                        yield Static("Doctor checks", classes="section-caption", markup=False)
                        yield DataTable(id="doctor-checks-table", cursor_type="row")

            with TabPane("Config file", id="tab-config", classes="system-pane"):
                yield Static("", id="config-path-label", markup=False)
                yield Static("", id="config-backup-label", markup=False)
                yield TextArea("", id="config-text-view", read_only=True, show_line_numbers=True, soft_wrap=False)
                with Horizontal(id="config-actions", classes="action-bar"):
                    yield Button("Reload", id="btn-reload-cfg-view")
                    yield Button("Edit local file", id="btn-open-cfg-editor", variant="primary")
                    yield Button("Restore .prev.json", id="btn-restore-prev")
                    yield Button("Edit server config", id="btn-edit-server-cfg", disabled=True)

            with TabPane("Instances & root", id="tab-instances", classes="system-pane"):
                yield DataTable(id="instances-table", cursor_type="row")
                with Horizontal(id="inst-actions", classes="action-bar"):
                    yield Button("New instance", id="btn-inst-new", variant="primary")
                    yield Button("Start", id="btn-inst-start")
                    yield Button("Stop", id="btn-inst-stop")
                    yield Button("Use", id="btn-inst-use")
                    yield Button("Remove", id="btn-inst-remove")
                    yield Static("", id="inst-action-status", markup=False)
                with Horizontal(id="root-actions", classes="action-bar"):
                    yield Static("", id="sys-root-label", markup=False)
                    yield Button("Change root", id="btn-root-change")

    def on_mount(self) -> None:
        self._mounted = True
        checks = self.query_one("#doctor-checks-table", DataTable)
        checks.add_column("Status", width=10)
        checks.add_column("Check", width=26)
        checks.add_column("Message", width=56)

        inst_table = self.query_one("#instances-table", DataTable)
        inst_table.add_column("ID", width=18)
        inst_table.add_column("Name", width=20)
        inst_table.add_column("Port", width=8)
        inst_table.add_column("PID", width=10)
        inst_table.add_column("Owned", width=8)
        inst_table.add_column("Status", width=14)

        self.reload_config_view()
        self._update_root_label()
        self._refresh_instances()
        self.query_one("#doctor-status", Static).update("Open this tab or press Run doctor to run checks.")
        if self._active and not self._auto_ran:
            self.call_after_refresh(self._auto_check_once)

    def on_unmount(self) -> None:
        self._unmounted = True
        self._mounted = False

    def _auto_check_once(self) -> None:
        if not self._active or self._auto_ran or self._unmounted or not self._mounted:
            return
        self._auto_ran = True
        self.run_doctor_check()
        self.run_config_check_now()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if not self._active:
            return
        self.refresh_data()
        if self._mounted and not self._auto_ran:
            self._auto_check_once()

    def refresh_data(self) -> None:
        if not self._mounted or self._unmounted:
            return
        self.reload_config_view()
        self._update_root_label()
        self._refresh_instances()

    def focus_default(self) -> None:
        try:
            active = self.query_one("#system-tabs", TabbedContent).active
            target = {
                "tab-config": "#config-text-view",
                "tab-instances": "#instances-table",
            }.get(active, "#doctor-checks-table")
            self.query_one(target).focus()
        except Exception:
            self.focus()

    def handle_shortcut(self, key: str) -> bool:
        if key == "d":
            self.run_doctor_check()
            return True
        if key == "r":
            self.refresh_data()
            return True
        return False

    def key_hints(self) -> list[tuple[str, str]]:
        return [("d", "Run doctor"), ("r", "Refresh"), ("Tab", "Switch tabs")]

    def _ui_call(self, callback: Any, *args: Any) -> None:
        if self._unmounted:
            return
        try:
            self.app.call_from_thread(callback, *args)
        except RuntimeError:
            pass

    def _notify(self, message: str) -> None:
        clean = clean_error_message(message, max_len=150)
        notify_info = getattr(self.app, "notify_info", None)
        if callable(notify_info):
            notify_info(clean)
        else:
            self.notify(clean, markup=False)

    def _config_path(self) -> Path:
        current_iid = getattr(self.app, "current_instance_id", None)
        sup = getattr(self.app, "supervisor", None)
        if sup is not None:
            try:
                info = sup.get_instance(current_iid).info
                if getattr(info, "config_path", None):
                    return Path(str(info.config_path)).resolve()
            except Exception:
                pass
        return (Path(self.app.root) / "basalt_config.json").resolve()

    def reload_config_view(self) -> None:
        try:
            area = self.query_one("#config-text-view", TextArea)
        except Exception:
            return
        p = self._config_path()
        self._view_config_path = p
        is_instance_cfg = False
        try:
            sup = self.app.supervisor
            info = sup.get_instance(getattr(self.app, "current_instance_id", None)).info
            if getattr(info, "config_path", None) and Path(str(info.config_path)).resolve() == p:
                is_instance_cfg = True
        except Exception:
            pass
        role = "Instance config" if is_instance_cfg else "Server active config"
        self.query_one("#config-path-label", Static).update(f"{role}: {p}")
        try:
            raw = p.read_text(encoding="utf-8-sig")
            area.text = raw
        except OSError as exc:
            area.text = ""
            self.query_one("#config-backup-label", Static).update(
                clean_error_message(f"Cannot read config: {exc}", max_len=110)
            )
            return
        prev = prev_config_path(p)
        try:
            if prev.is_file():
                mtime = datetime.fromtimestamp(prev.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                self.query_one("#config-backup-label", Static).update(f"Backup: {prev} (modified {mtime})")
            else:
                self.query_one("#config-backup-label", Static).update(f"Backup: none ({prev.name} not found)")
        except OSError:
            self.query_one("#config-backup-label", Static).update("Backup status unavailable")

    def _update_root_label(self) -> None:
        try:
            root = Path(self.app.root)
            exe = paths.basalt_executable(root)
            marker = "binary present" if exe.is_file() else "binary MISSING"
            self.query_one("#sys-root-label", Static).update(f"Root: {root}  [{marker}]")
        except Exception:
            pass

    def run_doctor_check(self) -> None:
        if self._doctor_running:
            return
        self._doctor_running = True
        btn = None
        try:
            btn = self.query_one("#btn-run-doctor", Button)
            btn.disabled = True
            self.query_one("#doctor-status", Static).update("Running doctor...")
        except Exception:
            pass
        root = Path(self.app.root)
        cfg = self._config_path()

        def _worker() -> None:
            try:
                res = run_doctor(root, config_path=cfg if cfg.is_file() else None, timeout=60.0)
                self._ui_call(self._apply_doctor_result, res)
            except Exception as exc:
                self._ui_call(self._apply_doctor_error, exc)

        self.run_worker(_worker, thread=True)

    def _apply_doctor_result(self, res: Any) -> None:
        self._doctor_running = False
        try:
            self.query_one("#btn-run-doctor", Button).disabled = False
        except Exception:
            return
        data = res.data if isinstance(getattr(res, "data", None), dict) else None
        if data is not None and (res.ok or "checks" in data):
            self.last_doctor_data = data
            self._render_doctor_data(data, res)
        else:
            self.query_one("#doctor-status", Static).update(
                f"Doctor failed: {clean_error_message(getattr(res, 'message', '') or 'no output', max_len=90)}"
            )

    def _apply_doctor_error(self, exc: Exception) -> None:
        self._doctor_running = False
        try:
            self.query_one("#btn-run-doctor", Button).disabled = False
            self.query_one("#doctor-status", Static).update(
                f"Doctor failed: {clean_error_message(exc)}"
            )
        except Exception:
            pass

    def _render_doctor_data(self, data: dict[str, Any], res: Any) -> None:
        self.query_one("#hardware-box", Static).update(_hardware_summary_text(data))
        checks = data.get("checks")
        checks_list = checks if isinstance(checks, list) else []
        table = self.query_one("#doctor-checks-table", DataTable)
        table.clear(columns=False)
        counts = {"ok": 0, "warn": 0, "fail": 0}
        for idx, item in enumerate(checks_list):
            row = item if isinstance(item, dict) else {"message": str(item)}
            group = _check_status_group(row.get("status"))
            counts[group] += 1
            label = str(row.get("name") or row.get("id") or row.get("check") or row.get("title") or f"check-{idx}")
            msg = str(row.get("message") or row.get("detail") or "")
            table.add_row(_check_status_renderable(row.get("status")), label, msg, key=f"chk-{idx}")

        issues = counts["warn"] + counts["fail"]
        if issues == 0 and (data.get("ok", True) or res.ok):
            self.query_one("#doctor-status", Static).update(
                f"Doctor: OK - no problems found ({counts['ok']} checks passed)"
            )
        else:
            self.query_one("#doctor-status", Static).update(
                f"Doctor: {issues} issue(s) - {counts['fail']} failed, {counts['warn']} warnings"
            )

    def run_config_check_now(self) -> None:
        if self._cfg_check_running:
            return
        cfg = self._config_path()
        if not cfg.is_file():
            self.last_config_check_result = None
            try:
                self.query_one("#config-check-box", Static).update(f"Config check: file not found\n{cfg}")
            except Exception:
                pass
            return
        self._cfg_check_running = True
        try:
            self.query_one("#btn-run-cfg-check", Button).disabled = True
        except Exception:
            pass
        root = Path(self.app.root)

        def _worker() -> None:
            try:
                res = run_config_check(root, cfg)
                self._ui_call(self._apply_config_check, res)
            except Exception as exc:
                self._ui_call(self._apply_config_check_error, exc)

        self.run_worker(_worker, thread=True)

    def _apply_config_check(self, res: Any) -> None:
        self._cfg_check_running = False
        try:
            self.query_one("#btn-run-cfg-check", Button).disabled = False
        except Exception:
            return
        self.last_config_check_result = {
            "ok": bool(getattr(res, "ok", False)),
            "data": res.data,
            "message": getattr(res, "message", ""),
        }
        data = _as_dict(getattr(res, "data", None))
        errors = data.get("errors") if isinstance(data.get("errors"), list) else []
        if res.ok or data.get("ok") is True and not errors:
            text = "Config check: OK"
        elif errors:
            lines = ["Config check: issues found"]
            for err in errors:
                if isinstance(err, dict):
                    pth = str(err.get("path") or err.get("field") or "")
                    msg = str(err.get("message") or err.get("msg") or "")
                    lines.append(f"{pth}: {msg}" if pth else msg)
                else:
                    lines.append(str(err))
            text = "\n".join(lines)
        else:
            text = f"Config check: failed\n{getattr(res, 'message', '') or 'Unknown error'}"
        self.query_one("#config-check-box", Static).update(text)

    def _apply_config_check_error(self, exc: Exception) -> None:
        self._cfg_check_running = False
        try:
            self.query_one("#btn-run-cfg-check", Button).disabled = False
            self.query_one("#config-check-box", Static).update(
                f"Config check failed: {clean_error_message(exc)}"
            )
        except Exception:
            pass

    def _refresh_instances(self) -> None:
        if self._instances_in_flight:
            return
        self._instances_in_flight = True
        sup = self.app.supervisor

        def _worker() -> None:
            infos: list[Any] = []
            list_error: Exception | None = None
            try:
                infos = list(sup.list_instances())
            except Exception as exc:
                list_error = exc
            reachable = False
            client = None
            try:
                client = self.app.new_client(timeout=3.0)
                client.health(timeout=3.0)
                reachable = True
            except Exception:
                reachable = False
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
            self._ui_call(self._apply_instances, infos, list_error, reachable)

        self.run_worker(_worker, thread=True)

    def _apply_instances(self, infos: list[Any], error: Exception | None, reachable: bool) -> None:
        self._instances_in_flight = False
        try:
            self.query_one("#btn-edit-server-cfg", Button).disabled = not reachable
        except Exception:
            pass
        table = self.query_one("#instances-table", DataTable)
        previous_key: str | None = None
        if self._restore_row_key is not None:
            previous_key = self._restore_row_key
            self._restore_row_key = None
        elif table.row_count > 0 and table.cursor_row is not None and 0 <= table.cursor_row < table.row_count:
            try:
                rk = list(table.rows.keys())[table.cursor_row]
                previous_key = str(rk.value)
            except Exception:
                previous_key = None
        self._instances_cache = infos
        table.clear(columns=False)
        for info in infos:
            iid = str(getattr(info, "instance_id", ""))
            status_style = "#3fb950" if str(info.status).lower() in ("running", "ready") else None
            status_cell = Text(str(info.status), style=status_style) if status_style else str(info.status)
            table.add_row(
                iid,
                str(getattr(info, "name", "")),
                str(getattr(info, "port", "")),
                str(getattr(info, "pid") or "-"),
                "yes" if getattr(info, "owned", False) else "no",
                status_cell,
                key=iid,
            )
        if table.row_count:
            target_row = 0
            if previous_key is not None:
                for idx, rk in enumerate(table.rows.keys()):
                    if rk.value == previous_key:
                        target_row = idx
                        break
            table.move_cursor(row=target_row)

    def _selected_instance_id(self) -> str | None:
        try:
            table = self.query_one("#instances-table", DataTable)
            if table.row_count == 0:
                return None
            row_idx = table.cursor_row if table.cursor_row is not None else 0
            row_idx = max(0, min(row_idx, table.row_count - 1))
            return str(list(table.rows.keys())[row_idx].value)
        except Exception:
            return self._instances_cache[0].instance_id if self._instances_cache else None

    def _set_inst_status(self, text: str) -> None:
        try:
            self.query_one("#inst-action-status", Static).update(clean_error_message(text, max_len=70))
        except Exception:
            pass

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        pane_id = getattr(getattr(event, "pane", None), "id", "")
        if pane_id == "tab-config":
            self.reload_config_view()
        elif pane_id == "tab-instances":
            self._refresh_instances()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        known = {
            "btn-run-doctor", "btn-run-cfg-check", "btn-edit-config",
            "btn-reload-cfg-view", "btn-open-cfg-editor", "btn-restore-prev", "btn-edit-server-cfg",
            "btn-inst-new", "btn-inst-start", "btn-inst-stop", "btn-inst-use", "btn-inst-remove",
            "btn-root-change",
        }
        if bid not in known:
            return
        event.stop()
        if bid == "btn-run-doctor":
            self.run_doctor_check()
        elif bid == "btn-run-cfg-check":
            self.run_config_check_now()
        elif bid == "btn-edit-config":
            self._open_local_editor(self._config_path())
        elif bid == "btn-reload-cfg-view":
            self.reload_config_view()
            self._notify("Config viewer reloaded.")
        elif bid == "btn-open-cfg-editor":
            path = self._view_config_path or self._config_path()
            self._open_local_editor(path)
        elif bid == "btn-restore-prev":
            self._confirm_restore_prev()
        elif bid == "btn-edit-server-cfg":
            self._open_server_editor()
        elif bid == "btn-inst-new":
            self.open_new_instance_modal()
        elif bid == "btn-inst-start":
            self._start_selected_instance()
        elif bid == "btn-inst-stop":
            self._confirm_stop_selected()
        elif bid == "btn-inst-use":
            iid = self._selected_instance_id()
            if iid:
                self.app.switch_instance(iid)
                self._notify(f"Using instance {iid}.")
        elif bid == "btn-inst-remove":
            self._confirm_remove_selected()
        elif bid == "btn-root-change":
            self._open_root_prompt()

    def _editor_closed(self, result: dict[str, Any] | None) -> None:
        if isinstance(result, dict) and result.get("ok"):
            self.reload_config_view()
            if result.get("via") == "file" and not result.get("unchanged"):
                self.run_config_check_now()
                self._notify("Configuration saved.")

    def _open_local_editor(self, path: Path) -> None:
        modal = ConfigEditorModal(
            root=self.app.root,
            config_path=path,
            client=None,
            local_only=True,
        )
        self.app.push_screen(modal, self._editor_closed)

    def _open_server_editor(self) -> None:
        modal = ConfigEditorModal(
            root=self.app.root,
            config_path=self._config_path(),
            client=self.app.current_client(),
            local_only=False,
        )
        self.app.push_screen(modal, self._editor_closed)

    def _confirm_restore_prev(self) -> None:
        p = self._view_config_path or self._config_path()
        prev = prev_config_path(p)

        def _after(ok: bool | None) -> None:
            if not ok:
                return

            def _worker() -> None:
                try:
                    res = restore_prev_config(p)
                    self._ui_call(self._after_restore, res)
                except Exception as exc:
                    self._ui_call(self._after_restore_error, exc)

            self.run_worker(_worker, thread=True)

        self.app.push_screen(
            ConfirmModal("Restore .prev.json?", f"Restore {prev}\nover {p}?", confirm_label="Restore", danger=True),
            _after,
        )

    def _after_restore(self, res: Any) -> None:
        self.reload_config_view()
        self._notify(getattr(res, "message", "") or ("Config restored." if res.ok else "Restore failed."))
        if getattr(res, "ok", False):
            self.run_config_check_now()

    def _after_restore_error(self, exc: Exception) -> None:
        self._notify(f"Restore failed: {clean_error_message(exc)}")

    def _suggest_port(self) -> int:
        ports = []
        for info in self._instances_cache:
            try:
                ports.append(int(info.port))
            except Exception:
                pass
        return max(ports + [8080]) + 1

    def open_new_instance_modal(self) -> None:
        try:
            profiles = self.app.profile_store.list(seed=False)
        except Exception:
            try:
                profiles = self.app.profile_store.list()
            except Exception:
                profiles = []
        options: list[tuple[str, Any]] = [("(from current config)", "")] + [(p.name, p.id) for p in profiles]
        fields = [
            FormField(key="name", label="Instance name", kind="text", value="", placeholder="e.g. Secondary"),
            FormField(key="profile", label="Profile", kind="select", options=options, value=""),
            FormField(key="port", label="Port", kind="int", value=self._suggest_port()),
            FormField(key="instance_id", label="Instance ID (optional)", kind="text", value="", placeholder="auto from name"),
        ]

        def _validate(vals: dict[str, Any]) -> str | None:
            if not str(vals.get("name") or "").strip():
                return "Name is required."
            port = vals.get("port")
            if port is not None and (not isinstance(port, int) or not (1 <= port <= 65535)):
                return "Port must be between 1 and 65535."
            return None

        def _submitted(vals: dict[str, Any] | None) -> None:
            if vals:
                self.create_instance_from_values(vals)

        self.app.push_screen(
            FormModal("New instance", fields, submit_label="Create", validate=_validate),
            _submitted,
        )

    def create_instance_from_values(self, values: dict[str, Any]) -> None:
        name = str(values.get("name") or "").strip()
        if not name:
            self._notify("Instance name is required.")
            return
        profile_id = values.get("profile")
        profile = None
        if profile_id:
            try:
                profile = self.app.profile_store.get(str(profile_id))
            except Exception:
                profile = None
        port = values.get("port")
        try:
            port_val = int(port) if port not in (None, "") else None
        except (TypeError, ValueError):
            port_val = None
        raw_iid = str(values.get("instance_id") or "").strip()
        iid = raw_iid or None
        self._set_inst_status(f"Creating {name}...")

        def _worker() -> None:
            try:
                inst = self.app.supervisor.create_instance(
                    name=name,
                    profile=profile,
                    port=port_val,
                    instance_id=iid,
                )
                self._ui_call(self._after_create_instance, inst, None)
            except Exception as exc:
                self._ui_call(self._after_create_instance, None, exc)

        self.run_worker(_worker, thread=True)

    def _after_create_instance(self, inst: Any, error: Exception | None) -> None:
        if error is not None or inst is None:
            self._set_inst_status("Create failed.")
            self._notify(f"Create failed: {clean_error_message(error or 'unknown error')}")
            return
        info = getattr(inst, "info", inst)
        new_id = str(getattr(info, "instance_id", ""))
        new_port = getattr(info, "port", None)
        self._restore_row_key = new_id
        self._set_inst_status(f"Created {new_id}")
        self._notify(f"Created instance {new_id} on port {new_port} (not started).")
        self._refresh_instances()

    def _run_instance_action(self, label: str, fn: Any) -> None:
        if self._inst_action_busy:
            self._notify("Another instance action is already running.")
            return
        self._inst_action_busy = True
        self._set_inst_status(f"{label}...")

        def _worker() -> None:
            try:
                res = fn()
                self._ui_call(self._after_instance_action, label, res, None)
            except Exception as exc:
                self._ui_call(self._after_instance_action, label, None, exc)

        self.run_worker(_worker, thread=True)

    def _after_instance_action(self, label: str, res: Any, error: Exception | None) -> None:
        self._inst_action_busy = False
        if error is not None:
            msg = f"{label} failed: {clean_error_message(error)}"
            self._set_inst_status(msg)
            self._notify(msg)
        else:
            ok = getattr(res, "ok", True)
            detail = getattr(res, "message", "") or (f"{label} complete." if ok else f"{label} failed.")
            self._set_inst_status(detail)
            self._notify(detail)
        self._refresh_instances()

    def _start_selected_instance(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            self._notify("Select an instance first.")
            return
        sup = self.app.supervisor
        self._run_instance_action(f"Start {iid}", lambda: sup.start_instance(instance_id=iid))

    def _confirm_stop_selected(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            self._notify("Select an instance first.")
            return
        sup = self.app.supervisor

        def _after(ok: bool | None) -> None:
            if ok:
                self._run_instance_action(f"Stop {iid}", lambda: sup.stop_instance(instance_id=iid))

        self.app.push_screen(
            ConfirmModal("Stop instance?", f"Stop instance {iid}?", confirm_label="Stop", danger=True),
            _after,
        )

    def _confirm_remove_selected(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            self._notify("Select an instance first.")
            return
        sup = self.app.supervisor

        def _after(ok: bool | None) -> None:
            if ok:
                self._run_instance_action(f"Remove {iid}", lambda: sup.remove_instance(iid))

        self.app.push_screen(
            ConfirmModal("Remove instance?", f"Remove instance {iid} from the registry? Config files stay unless supervisor deletes them.", confirm_label="Remove", danger=True),
            _after,
        )

    def _open_root_prompt(self) -> None:
        def _validate(value: str) -> str | None:
            cleaned = value.strip().strip('"')
            if not cleaned:
                return "Enter a directory path."
            try:
                if Path(cleaned).is_dir():
                    return None
            except OSError:
                pass
            return "Directory does not exist."

        def _after(value: str | None) -> None:
            if not value:
                return
            cleaned = Path(value.strip().strip('"'))
            try:
                self.app.switch_root(cleaned)
                self.app.supervisor.set_root(cleaned)
            except Exception as exc:
                self._notify(f"Root change failed: {clean_error_message(exc)}")
                return
            self._update_root_label()
            self.reload_config_view()
            self._refresh_instances()
            self._notify(f"Basalt root set to {cleaned}.")

        self.app.push_screen(
            TextPromptModal(
                "Change Basalt root",
                label="Basalt install directory (containing bin/):",
                initial=str(self.app.root),
                validate=_validate,
                confirm_label="Apply",
            ),
            _after,
        )


class ConfigEditorModal(ModalScreen[dict[str, Any] | None]):
    """JSONC config editor for either a local file or a running server via API."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    #editor-dialog {
        width: 94%;
        height: 90%;
        max-width: 96%;
        max-height: 92%;
        background: $surface;
        border: solid $primary;
        padding: 1 2;
        layout: vertical;
    }
    #editor-title {
        height: auto;
        max-height: 2;
        width: 1fr;
        color: $primary;
        text-style: bold;
        margin-bottom: 1;
    }
    #editor-text {
        height: 1fr;
        width: 1fr;
    }
    #editor-problems {
        height: auto;
        max-height: 4;
        width: 1fr;
        margin-top: 1;
        color: $text;
    }
    #editor-dialog .modal-buttons {
        height: 3;
        margin-top: 1;
    }
    #editor-dialog .modal-buttons Button {
        height: 3;
    }
    """

    def __init__(
        self,
        root: Path | str,
        config_path: Path | str,
        client: Any = None,
        local_only: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.root = Path(root)
        self.config_path = Path(config_path)
        self.client = client
        self.local_only = bool(local_only)
        self._use_local = bool(local_only or client is None)
        self._display_file = str(self.config_path.resolve() if self._use_local else self.config_path)
        self._revision: str | None = None
        self.current_problems: list[dict[str, Any]] = []
        self._validated_text: str | None = None
        self._initial_text = ""
        self._loaded = False
        self._saved = False
        self._saving = False
        self._unmounted = False
        self._validation_seq = 0
        self._validate_timer: Any = None
        self.styles.align = ("center", "middle")

    def compose(self) -> ComposeResult:
        with Vertical(id="editor-dialog"):
            yield Static(f"Edit config: {self._display_file}", id="editor-title", markup=False)
            yield TextArea("", id="editor-text", show_line_numbers=True, soft_wrap=False)
            yield Static("Loading config...", id="editor-problems", markup=False)
            with Horizontal(classes="modal-buttons"):
                yield Button("Validate", id="btn-editor-validate")
                yield Button("Save", id="btn-editor-save", variant="primary", disabled=True)
                yield Button("Cancel", id="btn-editor-cancel")

    def on_mount(self) -> None:
        self.run_worker(self._load_worker, thread=True)

    def on_unmount(self) -> None:
        self._unmounted = True
        if self._validate_timer is not None:
            try:
                self._validate_timer.stop()
            except Exception:
                pass
            self._validate_timer = None

    def _ui_call(self, callback: Any, *args: Any) -> None:
        if self._unmounted:
            return
        try:
            self.app.call_from_thread(callback, *args)
        except RuntimeError:
            pass

    def _load_worker(self) -> None:
        try:
            if self._use_local:
                text = Path(self.config_path).read_text(encoding="utf-8-sig")
                self._ui_call(self._apply_loaded, text, None, str(Path(self.config_path).resolve()), None)
            else:
                res = self.client.config_read()
                text = str(res.get("text") or "")
                display = str(res.get("file") or self.config_path)
                self._ui_call(self._apply_loaded, text, res.get("revision"), display, None)
        except Exception as exc:
            self._ui_call(self._apply_loaded, "", None, self._display_file, exc)

    def _apply_loaded(self, text: str, revision: Any, display_file: str, error: Exception | None) -> None:
        self._revision = revision
        self._display_file = display_file
        self.query_one("#editor-title", Static).update(f"Edit config: {self._display_file}")
        area = self.query_one("#editor-text", TextArea)
        if error is not None:
            self._loaded = True
            self._initial_text = ""
            self.current_problems = [{"line": 0, "message": f"Load failed: {clean_error_message(error)}"}]
            self.query_one("#editor-problems", Static).update(self.current_problems[0]["message"])
            self._set_save_disabled(True)
            return
        self._initial_text = text
        self._loaded = True
        area.text = text
        self._validate_now()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if not self._loaded:
            return
        event.stop()
        if self._validate_timer is not None:
            try:
                self._validate_timer.stop()
            except Exception:
                pass
        self._validate_timer = self.set_timer(0.6, self._validate_now)

    def _set_save_disabled(self, disabled: bool) -> None:
        try:
            self.query_one("#btn-editor-save", Button).disabled = disabled
        except Exception:
            pass

    def _validate_now(self) -> None:
        if self._unmounted or not self._loaded:
            return
        if self._validate_timer is not None:
            try:
                self._validate_timer.stop()
            except Exception:
                pass
            self._validate_timer = None
        area = self.query_one("#editor-text", TextArea)
        text = area.text
        self._validation_seq += 1
        seq = self._validation_seq
        self.query_one("#editor-problems", Static).update("Validating...")

        def _worker() -> None:
            problems = self._run_validation(text)
            self._ui_call(self._apply_validation, seq, text, problems)

        self.run_worker(_worker, thread=True)

    def _run_validation(self, text: str) -> list[dict[str, Any]]:
        syntax_problem: dict[str, Any] | None = None
        try:
            json.loads(strip_json_comments(text))
        except json.JSONDecodeError as exc:
            syntax_problem = {"line": exc.lineno, "message": f"{exc.msg} (column {exc.colno})"}
        except ValueError as exc:
            syntax_problem = {"line": 0, "message": clean_error_message(exc, max_len=120)}
        except Exception as exc:
            syntax_problem = {"line": 0, "message": clean_error_message(exc, max_len=120)}

        problems: list[dict[str, Any]] = []
        try:
            if self._use_local:
                res = check_config_text(self.root, text)
                problems = self._problems_from_action_result(res)
            else:
                try:
                    res = self.client.config_check(text)
                    raw = res.get("problems") or []
                    problems = [self._normalize_problem(p) for p in raw]
                except ApiError:
                    res = check_config_text(self.root, text)
                    problems = self._problems_from_action_result(res)
        except Exception as exc:
            problems.append({"line": 0, "message": f"Validation error: {clean_error_message(exc)}"})

        if syntax_problem is not None:
            problems.insert(0, syntax_problem)
        return problems

    @staticmethod
    def _normalize_problem(item: Any) -> dict[str, Any]:
        if isinstance(item, dict):
            line = item.get("line") or 0
            try:
                line_val = int(line)
            except (TypeError, ValueError):
                line_val = 0
            msg = str(item.get("message") or item.get("msg") or item.get("error") or "")
            if not msg and item.get("path"):
                msg = str(item.get("path"))
            return {"line": line_val, "message": msg}
        return {"line": 0, "message": str(item)}

    @classmethod
    def _problems_from_action_result(cls, res: Any) -> list[dict[str, Any]]:
        data = _as_dict(getattr(res, "data", None))
        raw_errors = data.get("errors") if isinstance(data.get("errors"), list) else []
        out: list[dict[str, Any]] = []
        for err in raw_errors:
            if isinstance(err, dict):
                pth = str(err.get("path") or "")
                msg = str(err.get("message") or err.get("msg") or "")
                combined = f"{pth}: {msg}" if pth else msg
                out.append({"line": int(err.get("line") or 0), "message": combined})
            else:
                out.append({"line": 0, "message": str(err)})
        if not out and not getattr(res, "ok", False):
            out.append({"line": 0, "message": str(getattr(res, "message", "") or "Config check failed")})
        return out

    def _format_problems(self, problems: list[dict[str, Any]]) -> str:
        if not problems:
            return "No problems found."
        lines: list[str] = []
        for p in problems[:3]:
            line_no = int(p.get("line") or 0)
            msg = str(p.get("message") or "")
            lines.append(f"Line {line_no}: {msg}" if line_no > 0 else msg)
        if len(problems) > 3:
            lines.append(f"... and {len(problems) - 3} more")
        return "\n".join(lines)

    def _apply_validation(self, seq: int, text: str, problems: list[dict[str, Any]]) -> None:
        if seq != self._validation_seq or self._unmounted or not self._loaded:
            return
        area = self.query_one("#editor-text", TextArea)
        if area.text != text:
            return
        self.current_problems = list(problems)
        self._validated_text = text
        self.query_one("#editor-problems", Static).update(self._format_problems(self.current_problems))
        self._set_save_disabled(bool(self.current_problems) or self._saving)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid not in ("btn-editor-validate", "btn-editor-save", "btn-editor-cancel"):
            return
        event.stop()
        if bid == "btn-editor-validate":
            self._validate_now()
        elif bid == "btn-editor-save":
            self.save_config()
        else:
            self.action_cancel()

    def _is_dirty(self) -> bool:
        try:
            text = self.query_one("#editor-text", TextArea).text
        except Exception:
            return False
        return self._loaded and text != self._initial_text and not self._saved

    def action_cancel(self) -> None:
        if self._is_dirty():
            def _after(ok: bool | None) -> None:
                if ok:
                    self.dismiss(None)

            self.app.push_screen(
                ConfirmModal("Discard unsaved changes?", "Discard unsaved edits to this configuration?", confirm_label="Discard", danger=True),
                _after,
            )
        else:
            self.dismiss(None)

    def save_config(self) -> None:
        if not self._loaded or self._saving:
            return
        area = self.query_one("#editor-text", TextArea)
        text = area.text
        if self.current_problems:
            self.query_one("#editor-problems", Static).update(
                "Fix problems before saving.\n" + self._format_problems(self.current_problems)
            )
            self._set_save_disabled(True)
            return
        try:
            json.loads(strip_json_comments(text))
        except (ValueError, json.JSONDecodeError) as exc:
            self.current_problems = [{"line": 0, "message": f"Invalid JSON syntax: {clean_error_message(exc)}"}]
            self.query_one("#editor-problems", Static).update(self._format_problems(self.current_problems))
            self._set_save_disabled(True)
            return

        if text == self._initial_text:
            self.dismiss({"ok": True, "unchanged": True})
            return

        self._saving = True
        self._set_save_disabled(True)
        self.query_one("#editor-problems", Static).update("Validating and saving config...")
        revision = self._revision
        needs_precheck = text != self._validated_text

        def _worker() -> None:
            try:
                if needs_precheck:
                    problems = self._run_validation(text)
                    if problems:
                        self._ui_call(self._abort_save_with_problems, problems, text)
                        return
                if self._use_local:
                    target = Path(self.config_path)
                    backup = backup_file(target)
                    atomic_write_text(target, text)
                    self._ui_call(self._finish_local_save, text, backup)
                else:
                    res = self.client.config_save(text, revision)
                    self._ui_call(self._finish_api_save, text, res)
            except ApiError as exc:
                if not self._use_local and exc.status == 409:
                    self._ui_call(self._handle_conflict)
                else:
                    self._ui_call(self._apply_save_error, exc)
            except OSError as exc:
                self._ui_call(self._apply_save_error, exc)
            except Exception as exc:
                self._ui_call(self._apply_save_error, exc)

        self.run_worker(_worker, thread=True)

    def _finish_local_save(self, text: str, backup: Path | None) -> None:
        self._saved = True
        self._initial_text = text
        self.dismiss({"ok": True, "via": "file", "backup": str(backup) if backup else None})

    def _finish_api_save(self, text: str, res: Any) -> None:
        self._saved = True
        self._initial_text = text
        self.dismiss({"ok": True, "via": "api", "result": res})

    def _abort_save_with_problems(self, problems: list[dict[str, Any]], text: str) -> None:
        self._saving = False
        self.current_problems = list(problems)
        self._validated_text = text
        self.query_one("#editor-problems", Static).update(
            "Fix problems before saving.\n" + self._format_problems(self.current_problems)
        )
        self._set_save_disabled(True)

    def _apply_save_error(self, exc: Exception) -> None:
        self._saving = False
        self.query_one("#editor-problems", Static).update(clean_error_message(exc, max_len=300))
        self._set_save_disabled(bool(self.current_problems))

    def _handle_conflict(self) -> None:
        self._saving = False
        self._set_save_disabled(bool(self.current_problems))
        self.query_one("#editor-problems", Static).update(
            "File changed externally - conflict detected; resolve or reload before saving."
        )

        def _after(reload_latest: bool | None) -> None:
            if reload_latest:
                self._reload_from_server_worker()
            else:
                self.query_one("#editor-problems", Static).update(
                    "File changed externally - conflict unresolved; keeping your local edits."
                )

        self.app.push_screen(
            ConfirmModal(
                "Config changed on server disk",
                "The config file changed since you opened it. Reload latest from server? Choose No to keep your local edits.",
                confirm_label="Reload latest",
                cancel_label="Keep edits",
            ),
            _after,
        )

    def _reload_from_server_worker(self) -> None:
        def _worker() -> None:
            try:
                res = self.client.config_read()
                self._ui_call(self._apply_server_reload, res, None)
            except Exception as exc:
                self._ui_call(self._apply_server_reload, None, exc)

        self.run_worker(_worker, thread=True)

    def _apply_server_reload(self, res: Any, error: Exception | None) -> None:
        if error is not None:
            self.query_one("#editor-problems", Static).update(f"Reload failed: {clean_error_message(error)}")
            return
        text = str(res.get("text") or "")
        self._revision = res.get("revision")
        self._display_file = str(res.get("file") or self._display_file)
        self.query_one("#editor-title", Static).update(f"Edit config: {self._display_file}")
        self._initial_text = text
        self.query_one("#editor-text", TextArea).text = text
        notify = getattr(self.app, "notify_info", None)
        if callable(notify):
            notify("Reloaded latest server config.")
        self._validate_now()
