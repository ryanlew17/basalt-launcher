"""System view: diagnostics, config file manager, instances and Basalt root."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Button, DataTable, Static, TabbedContent, TabPane, TextArea
from textual.widget import Widget

from basalt_launcher.config_io import (
    atomic_write_text,
    backup_file,
    prev_config_path,
    restore_prev_config,
    save_json_with_backup,
)
from basalt_launcher.doctor import check_config_text, run_config_check, run_doctor
from basalt_launcher.modals import ConfirmModal, FormField, FormModal, TextPromptModal
from basalt_launcher.types import ActionResult, ApiError
from basalt_launcher.widgets import fmt_bytes


class ConfigEditorModal(ModalScreen[dict[str, Any] | None]):
    """Modal text editor for Basalt JSONC config files with validation and backups."""

    BINDINGS = [Binding("escape", "cancel_editor", "Cancel")]

    DEFAULT_CSS = """
    ConfigEditorModal {
        align: center middle;
        background: $background 60%;
    }
    ConfigEditorModal #editor-dialog {
        width: 90%;
        height: 90%;
        background: $surface;
        border: round $primary;
        padding: 1 2;
    }
    ConfigEditorModal #editor-title {
        text-style: bold;
        color: $primary;
        height: auto;
    }
    ConfigEditorModal #editor-path-label {
        color: $text-muted;
        height: auto;
    }
    ConfigEditorModal #editor-text {
        height: 1fr;
        min-height: 4;
        border: round $boost;
        margin-top: 1;
    }
    ConfigEditorModal #editor-problems {
        height: auto;
        min-height: 1;
        max-height: 5;
        color: $warning;
        margin-top: 1;
    }
    ConfigEditorModal #editor-buttons {
        height: 3;
        align-horizontal: right;
        margin-top: 1;
    }
    ConfigEditorModal #editor-buttons Button {
        margin-left: 2;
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
        self.root_path = Path(root)
        self.config_path = Path(config_path)
        self.client = client
        self.local_only = local_only
        self._revision: Any = None
        self.current_problems: list[dict[str, Any]] = []
        self._validate_timer: Timer | None = None
        self._validation_seq: int = 0
        self._save_running: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(id="editor-dialog"):
            yield Static("Edit Basalt config", id="editor-title")
            yield Static(str(self.config_path), id="editor-path-label", markup=False)
            yield TextArea("", id="editor-text", show_line_numbers=True)
            yield Static("Loading config...", id="editor-problems", markup=False)
            with Horizontal(id="editor-buttons"):
                yield Button("Validate", id="btn-editor-validate")
                yield Button("Save", id="btn-editor-save", variant="primary")
                yield Button("Cancel", id="btn-editor-cancel")

    def on_mount(self) -> None:
        self.query_one("#editor-text", TextArea).focus()
        self.run_worker(self._load_initial_worker, thread=True)

    def on_unmount(self) -> None:
        if self._validate_timer is not None:
            self._validate_timer.stop()
            self._validate_timer = None

    def _post(self, callback: Callable[..., None], *args: Any) -> None:
        try:
            self.app.call_from_thread(callback, *args)
        except Exception:
            pass

    def _load_initial_worker(self) -> None:
        text = ""
        revision: Any = None
        note = ""
        loaded_from_api = False
        if self.client is not None and not self.local_only:
            try:
                data = self.client.config_read(revision=None)
                if isinstance(data, dict) and data.get("text") is not None:
                    text = str(data.get("text") or "")
                    revision = data.get("revision")
                    loaded_from_api = True
            except Exception as exc:
                note = f"API read failed ({exc}); using local file."
        if not loaded_from_api:
            try:
                text = self.config_path.read_text(encoding="utf-8-sig")
            except OSError as exc:
                text = ""
                note = f"Cannot read config file: {exc}"
        self._post(self._apply_initial_text, text, revision, note)

    def _apply_initial_text(self, text: str, revision: Any, note: str) -> None:
        area = self.query_one("#editor-text", TextArea)
        area.text = text
        self._revision = revision
        if note:
            self.query_one("#editor-problems", Static).update(note)
        self._validate_now()

    @on(TextArea.Changed, "#editor-text")
    def _on_editor_text_changed(self, event: TextArea.Changed) -> None:
        event.stop()
        if self._validate_timer is not None:
            self._validate_timer.stop()
        self._validate_timer = self.set_timer(0.6, self._schedule_validate)

    def _schedule_validate(self) -> None:
        self._validate_timer = None
        self._validate_now()

    def _validate_now(self) -> None:
        if self._validate_timer is not None:
            self._validate_timer.stop()
            self._validate_timer = None
        text = self.query_one("#editor-text", TextArea).text
        self._validation_seq += 1
        seq = self._validation_seq
        self.run_worker(lambda: self._validate_worker(text, seq), thread=True)

    def _validate_worker(self, text: str, seq: int) -> None:
        problems: list[dict[str, Any]] = []
        used_client = False
        if self.client is not None:
            try:
                res = self.client.config_check(text)
                raw_problems = res.get("problems") if isinstance(res, dict) else []
                for item in raw_problems or []:
                    if isinstance(item, dict):
                        problems.append(
                            {
                                "line": item.get("line", 0),
                                "message": str(item.get("message", "")),
                            }
                        )
                    else:
                        problems.append({"line": 0, "message": str(item)})
                used_client = True
            except ApiError:
                used_client = False
            except Exception:
                used_client = False
        if not used_client:
            try:
                res = check_config_text(self.root_path, text)
                data = res.data if isinstance(res.data, dict) else {}
                errors = data.get("errors") or []
                for err in errors:
                    if isinstance(err, dict):
                        msg = f"{err.get('path')}: {err.get('message')}"
                    else:
                        msg = str(err)
                    problems.append({"line": 0, "message": msg})
                if not problems and not res.ok and res.message:
                    problems.append({"line": 0, "message": str(res.message)})
            except Exception as exc:
                problems.append({"line": 0, "message": f"Validation failed: {exc}"})
        self._post(self._apply_validation, seq, problems)

    def _apply_validation(self, seq: int, problems: list[dict[str, Any]]) -> None:
        if seq != self._validation_seq:
            return
        self.current_problems = list(problems)
        save_btn = self.query_one("#btn-editor-save", Button)
        save_btn.disabled = bool(problems) or self._save_running
        if not problems:
            self.query_one("#editor-problems", Static).update("No problems found.")
        else:
            lines = []
            for p in problems:
                line_no = p.get("line") or 0
                msg = str(p.get("message") or "")
                lines.append(f"Line {line_no}: {msg}" if line_no else msg)
            self.query_one("#editor-problems", Static).update("\n".join(lines))

    @on(Button.Pressed, "#btn-editor-validate")
    def _on_validate_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self._validate_now()

    @on(Button.Pressed, "#btn-editor-cancel")
    def _on_cancel_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)

    def action_cancel_editor(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-editor-save")
    def _on_save_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.save_config()

    def save_config(self) -> None:
        if self._save_running:
            return
        if self.current_problems:
            self.query_one("#editor-problems", Static).update("Fix problems before saving")
            self.query_one("#btn-editor-save", Button).disabled = True
            return
        text = self.query_one("#editor-text", TextArea).text
        self._save_running = True
        self.query_one("#btn-editor-save", Button).disabled = True
        self.run_worker(lambda: self._save_worker(text), thread=True)

    def _save_worker(self, text: str) -> None:
        try:
            if self.client is not None and not self.local_only:
                try:
                    res = self.client.config_save(text, self._revision)
                    self._post(self._save_succeeded_api, res)
                except ApiError as exc:
                    if getattr(exc, "status", 0) == 409:
                        self._post(self._handle_conflict, str(exc))
                    else:
                        self._post(self._save_failed, str(exc))
            else:
                backup_file(self.config_path)
                atomic_write_text(self.config_path, text)
                self._post(self._save_succeeded_local)
        except Exception as exc:
            self._post(self._save_failed, str(exc))

    def _save_succeeded_api(self, res: Any) -> None:
        self._save_running = False
        restart = bool(res.get("restart")) if isinstance(res, dict) else True
        msg = "Config saved via server."
        if restart:
            msg += " Restart server to apply changes."
        try:
            self.app.notify_info(msg)
        except Exception:
            pass
        self.dismiss({"ok": True, "via": "api", "result": res})

    def _save_succeeded_local(self) -> None:
        self._save_running = False
        try:
            self.app.notify_info("Config saved to file. Restart the server to apply changes.")
        except Exception:
            pass
        self.dismiss({"ok": True, "via": "file"})

    def _save_failed(self, message: str) -> None:
        self._save_running = False
        self.query_one("#btn-editor-save", Button).disabled = bool(self.current_problems)
        self.query_one("#editor-problems", Static).update(f"Save failed: {message}")

    def _handle_conflict(self, message: str) -> None:
        self._save_running = False
        self.query_one("#btn-editor-save", Button).disabled = bool(self.current_problems)

        def on_choice(confirmed: bool | None) -> None:
            if confirmed:
                self.query_one("#editor-problems", Static).update("Reloading latest config...")
                self.run_worker(self._reload_after_conflict_worker, thread=True)
            else:
                self.query_one("#editor-problems", Static).update(
                    f"Save conflict: {message} - keeping your local edits."
                )

        self.app.push_screen(
            ConfirmModal(
                "Config changed on disk",
                "The file changed since you opened it. Reload latest version? "
                "(Choose No to keep editing locally.)",
            ),
            on_choice,
        )

    def _reload_after_conflict_worker(self) -> None:
        try:
            data = self.client.config_read(revision=None) if self.client is not None else {}
            text = str(data.get("text") or "")
            revision = data.get("revision")
            self._post(self._apply_reloaded_text, text, revision, None)
        except Exception as exc:
            self._post(self._apply_reloaded_text, None, None, str(exc))

    def _apply_reloaded_text(self, text: str | None, revision: Any, error: str | None) -> None:
        if error is not None or text is None:
            self.query_one("#editor-problems", Static).update(f"Reload failed: {error}")
            return
        self.query_one("#editor-text", TextArea).text = text
        self._revision = revision
        self._validate_now()


class SystemView(Widget):
    """System diagnostics, config file management, instances and root settings."""

    BINDINGS = [Binding("d", "run_doctor", "Run doctor", priority=False)]

    DEFAULT_CSS = """
    .system-view {
        width: 1fr;
        height: 1fr;
    }
    .system-view TabbedContent#system-tabs {
        width: 1fr;
        height: 1fr;
    }
    .system-view TabPane {
        padding: 0 1;
    }
    .system-view .sys-btn-row {
        height: 1;
        margin-top: 1;
        margin-bottom: 1;
    }
    .system-view .sys-btn-row Button {
        margin-right: 1;
        min-width: 8;
    }
    .system-view #doctor-status {
        height: 1;
        text-style: bold;
        color: $primary;
    }
    .system-view #hardware-box {
        height: auto;
        min-height: 4;
        border: round $primary 35%;
        background: $surface;
        padding: 0 1;
        margin-top: 1;
    }
    .system-view #doctor-checks-table {
        height: 10;
        min-height: 5;
        margin-top: 1;
    }
    .system-view #config-check-box {
        height: auto;
        min-height: 2;
        max-height: 8;
        border: round $secondary 35%;
        background: $surface;
        padding: 0 1;
        margin-top: 1;
        margin-bottom: 1;
    }
    .system-view #config-path-label {
        height: auto;
        text-style: bold;
    }
    .system-view #config-backup-label {
        height: 1;
        color: $text-muted;
    }
    .system-view #config-text-view {
        height: 1fr;
        min-height: 5;
        border: round $boost;
    }
    .system-view #instances-table {
        height: 1fr;
        min-height: 6;
        margin-top: 1;
    }
    .system-view #root-label {
        height: auto;
        min-height: 1;
        margin-top: 1;
        color: $foreground;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("system-view")
        self.last_doctor_data: dict[str, Any] | None = None
        self.last_config_check_result: dict[str, Any] | None = None
        self._doctor_running: bool = False
        self._cfg_check_running: bool = False
        self._doctor_auto_ran: bool = False
        self._inst_row_ids: list[str] = []

    def compose(self) -> ComposeResult:
        with TabbedContent(id="system-tabs"):
            with TabPane("Diagnostics", id="tab-diagnostics"):
                with Horizontal(classes="sys-btn-row"):
                    yield Button("Run doctor", id="btn-run-doctor", variant="primary", compact=True)
                    yield Button("Config check", id="btn-run-cfg-check", compact=True)
                    yield Button("Edit config text", id="btn-edit-config", compact=True)
                yield Static("Doctor: not run yet", id="doctor-status", markup=False)
                with VerticalScroll():
                    yield Static("Hardware summary: not available yet.", id="hardware-box", markup=False)
                    yield DataTable(id="doctor-checks-table")
                    yield Static("Config check: not run yet", id="config-check-box", markup=False)
            with TabPane("Config file", id="tab-config"):
                yield Static("", id="config-path-label", markup=False)
                yield Static("", id="config-backup-label", markup=False)
                with Horizontal(classes="sys-btn-row"):
                    yield Button("Reload view", id="btn-reload-cfg-view", compact=True)
                    yield Button("Edit file", id="btn-open-cfg-editor", variant="primary", compact=True)
                    yield Button("Restore .prev.json", id="btn-restore-prev", compact=True)
                yield TextArea("", id="config-text-view", read_only=True, show_line_numbers=True)
            with TabPane("Instances & root", id="tab-instances"):
                yield DataTable(id="instances-table")
                with Horizontal(classes="sys-btn-row"):
                    yield Button("Refresh", id="btn-inst-refresh", compact=True)
                    yield Button("New instance", id="btn-inst-new", compact=True)
                    yield Button("Start selected", id="btn-inst-start", compact=True)
                with Horizontal(classes="sys-btn-row"):
                    yield Button("Stop selected", id="btn-inst-stop", compact=True)
                    yield Button("Use in manager", id="btn-inst-use", variant="primary", compact=True)
                    yield Button("Remove selected", id="btn-inst-remove", compact=True)
                yield Static("", id="root-label", markup=False)
                with Horizontal(classes="sys-btn-row"):
                    yield Button("Change root", id="btn-root-change", compact=True)

    def on_mount(self) -> None:
        self.query_one("#doctor-checks-table", DataTable).add_columns("Status", "Check", "Message")
        self.query_one("#instances-table", DataTable).add_columns(
            "ID", "Name", "Port", "PID", "Owned", "Status"
        )
        self.refresh_data()
        self.call_after_refresh(self._run_initial_checks)

    def _run_initial_checks(self) -> None:
        if not self._doctor_auto_ran:
            self._doctor_auto_ran = True
            self.run_doctor_check()
        self.run_config_check_now()

    def refresh_data(self) -> None:
        self._update_config_labels()
        try:
            text = self._config_path().read_text(encoding="utf-8-sig")
        except OSError as exc:
            text = f"Cannot read config file: {exc}"
        self.query_one("#config-text-view", TextArea).text = text
        self._refresh_instances_table()
        self._refresh_root_label()

    def _config_path(self) -> Path:
        cfg = ""
        try:
            mgr = self.app.supervisor.get_instance(self.app.current_instance_id)
            cfg = str(getattr(mgr.info, "config_path", "") or "")
        except Exception:
            cfg = ""
        if cfg:
            return Path(cfg)
        return Path(self.app.root) / "basalt_config.json"

    def _update_config_labels(self) -> None:
        cfg = self._config_path()
        prev = prev_config_path(cfg)
        self.query_one("#config-path-label", Static).update(f"Config file: {cfg}")
        if prev.exists():
            try:
                mtime = datetime.fromtimestamp(prev.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            except OSError:
                mtime = "unknown time"
            self.query_one("#config-backup-label", Static).update(
                f"Backup: {prev.name} (last modified {mtime})"
            )
        else:
            self.query_one("#config-backup-label", Static).update("Backup: no backup yet")

    def _post(self, callback: Callable[..., None], *args: Any) -> None:
        try:
            self.app.call_from_thread(callback, *args)
        except Exception:
            pass

    def action_run_doctor(self) -> None:
        self.run_doctor_check()

    def run_doctor_check(self) -> None:
        if self._doctor_running:
            return
        self._doctor_running = True
        btn = self.query_one("#btn-run-doctor", Button)
        btn.disabled = True
        self.query_one("#doctor-status", Static).update("Running doctor...")
        root = self.app.root
        cfg_path = self._config_path()
        self.run_worker(lambda: self._doctor_worker(root, cfg_path), thread=True)

    def _doctor_worker(self, root: Path | str, cfg_path: Path | None) -> None:
        try:
            res = run_doctor(root, config_path=cfg_path, timeout=60.0)
        except Exception as exc:
            res = ActionResult.failure(f"Doctor failed: {exc}")
        self._post(self._apply_doctor_result, res)

    def _apply_doctor_result(self, res: ActionResult) -> None:
        self._doctor_running = False
        self.query_one("#btn-run-doctor", Button).disabled = False
        status = self.query_one("#doctor-status", Static)
        table = self.query_one("#doctor-checks-table", DataTable)
        table.clear()
        if not res.ok or not isinstance(res.data, dict):
            status.update(f"Doctor failed: {res.message or 'unknown error'}")
            return
        data = res.data
        self.last_doctor_data = data
        self.query_one("#hardware-box", Static).update(self._format_hardware(data))
        checks = data.get("checks") or []
        issues = 0
        seen: set[str] = set()
        for i, c in enumerate(checks):
            if not isinstance(c, dict):
                continue
            cstatus = str(c.get("status") or "").lower()
            cid = str(c.get("id") or f"check-{i}")
            if cstatus == "ok":
                label = Text("[OK]", style="green")
            elif cstatus == "warn":
                label = Text("[WARN]", style="yellow")
                issues += 1
            elif cstatus == "fail":
                label = Text("[FAIL]", style="red")
                issues += 1
            else:
                label = Text(cstatus.upper() or "?", style="dim")
            key = cid
            while key in seen:
                key = f"{cid}-{i}"
            seen.add(key)
            table.add_row(label, cid, str(c.get("message") or ""), key=key)
        if data.get("ok") and issues == 0:
            status.update("Doctor: OK (no problems)")
        else:
            status.update(f"Doctor: {issues} check issue(s) found")

    @staticmethod
    def _format_hardware(data: dict[str, Any]) -> str:
        lines: list[str] = []
        driver = data.get("driver")
        if isinstance(driver, dict):
            dname = driver.get("name") or "unknown"
            dcuda = driver.get("cuda") or "unknown"
        elif driver:
            dname = str(driver)
            dcuda = "unknown"
        else:
            dname = "unknown"
            dcuda = "unknown"
        lines.append(f"Driver: {dname} (CUDA {dcuda})")

        gpus = data.get("gpus") or []
        if isinstance(gpus, list) and gpus:
            for idx, gpu in enumerate(gpus):
                if not isinstance(gpu, dict):
                    continue
                gi = gpu.get("index", idx)
                gname = gpu.get("name") or "unknown"
                arch = gpu.get("arch") or "unknown"
                vram = gpu.get("vram_mib")
                vram_txt = f"{vram} MiB" if isinstance(vram, (int, float)) else "unknown"
                lines.append(f"GPU {gi}: {gname} ({arch}) - {vram_txt} VRAM")
        else:
            lines.append("GPUs: none detected or unknown")

        ram = data.get("ram") if isinstance(data.get("ram"), dict) else {}
        total_mib = ram.get("total_mib")
        avail_mib = ram.get("available_mib")
        if isinstance(total_mib, (int, float)) and isinstance(avail_mib, (int, float)):
            lines.append(
                f"RAM: {avail_mib / 1024:.1f} GiB free / {total_mib / 1024:.1f} GiB total"
            )
        else:
            lines.append("RAM: unknown")

        disk = data.get("disk") if isinstance(data.get("disk"), dict) else {}
        free_b = disk.get("free_bytes")
        tot_b = disk.get("total_bytes")
        dpath = disk.get("path") or "unknown"
        if isinstance(free_b, (int, float)) and isinstance(tot_b, (int, float)):
            lines.append(f"Disk: {fmt_bytes(free_b)} free of {fmt_bytes(tot_b)} at {dpath}")
        else:
            lines.append(f"Disk: unknown at {dpath}")

        cuda = data.get("cuda") if isinstance(data.get("cuda"), dict) else {}
        cublas = cuda.get("cublas")
        if isinstance(cublas, dict):
            found = cublas.get("found")
            ver = cublas.get("version")
            path = cublas.get("path")
            parts = []
            if found is not None:
                parts.append("found" if found else "not found")
            if ver:
                parts.append(f"version {ver}")
            elif cublas.get("name"):
                parts.append(str(cublas.get("name")))
            if path:
                parts.append(f"at {path}")
            lines.append("cuBLAS: " + (", ".join(parts) if parts else "unknown"))
        elif isinstance(cublas, str) and cublas:
            lines.append(f"cuBLAS: {cublas}")
        else:
            lines.append("cuBLAS: unknown")

        py = data.get("python") if isinstance(data.get("python"), dict) else {}
        pver = py.get("version") or "unknown"
        pexe = py.get("executable") or "unknown"
        lines.append(f"Python: {pver} at {pexe}")
        return "\n".join(lines)

    def run_config_check_now(self) -> None:
        if self._cfg_check_running:
            return
        self._cfg_check_running = True
        self.query_one("#btn-run-cfg-check", Button).disabled = True
        root = self.app.root
        cfg_path = self._config_path()
        self.run_worker(lambda: self._cfg_check_worker(root, cfg_path), thread=True)

    def _cfg_check_worker(self, root: Path | str, cfg_path: Path) -> None:
        try:
            res = run_config_check(root, cfg_path)
        except Exception as exc:
            res = ActionResult.failure(f"Config check failed: {exc}")
        self._post(self._apply_config_check_result, res)

    def _apply_config_check_result(self, res: ActionResult) -> None:
        self._cfg_check_running = False
        self.query_one("#btn-run-cfg-check", Button).disabled = False
        data = res.data if isinstance(res.data, dict) else {}
        self.last_config_check_result = data or {"ok": res.ok, "message": res.message}
        box = self.query_one("#config-check-box", Static)
        errors = data.get("errors") or []
        if res.ok and (data.get("ok") is True or ("ok" not in data and not errors)):
            box.update("Config check: OK")
            return
        if errors:
            lines = []
            for err in errors:
                if isinstance(err, dict):
                    lines.append(f"{err.get('path')}: {err.get('message')}")
                else:
                    lines.append(str(err))
            box.update("\n".join(lines))
        else:
            msg = res.message or data.get("message") or "Config check failed."
            box.update(f"Config check: FAILED - {msg}")

    def reload_config_view(self) -> None:
        cfg = self._config_path()
        self._update_config_labels()
        self.run_worker(lambda: self._reload_preview_worker(cfg), thread=True)

    def _reload_preview_worker(self, cfg: Path) -> None:
        try:
            text = cfg.read_text(encoding="utf-8-sig")
        except OSError as exc:
            text = f"Cannot read config file: {exc}"
        self._post(self._apply_preview_text, text)

    def _apply_preview_text(self, text: str) -> None:
        self.query_one("#config-text-view", TextArea).text = text
        self._update_config_labels()

    def _refresh_instances_table(self) -> None:
        table = self.query_one("#instances-table", DataTable)
        table.clear()
        self._inst_row_ids.clear()
        try:
            instances = list(self.app.supervisor.list_instances() or [])
        except Exception:
            instances = []
        for info in instances:
            iid = str(getattr(info, "instance_id", "") or "")
            pid = getattr(info, "pid", None)
            table.add_row(
                iid,
                str(getattr(info, "name", "") or ""),
                str(getattr(info, "port", "") or ""),
                str(pid) if pid is not None else "-",
                "yes" if getattr(info, "owned", False) else "no",
                str(getattr(info, "status", "") or "unknown"),
                key=iid or None,
            )
            self._inst_row_ids.append(iid)

    def _refresh_root_label(self) -> None:
        root = Path(self.app.root)
        exe_win = root / "bin" / "basalt.exe"
        exe_posix = root / "bin" / "basalt"
        found = exe_win.exists() or exe_posix.exists()
        self.query_one("#root-label", Static).update(
            f"Basalt root: {root}\nbin/basalt(.exe): {'present' if found else 'not found'}"
        )

    def _selected_instance_id(self) -> str | None:
        if not self._inst_row_ids:
            return None
        table = self.query_one("#instances-table", DataTable)
        row = max(0, min(table.cursor_row, len(self._inst_row_ids) - 1))
        return self._inst_row_ids[row]

    def _notify(self, message: str) -> None:
        try:
            self.app.notify_info(message)
        except Exception:
            pass

    def _open_config_editor(self) -> None:
        cfg_path = self._config_path()
        client = None
        try:
            mgr = self.app.supervisor.get_instance(self.app.current_instance_id)
            status = str(getattr(mgr.info, "status", "") or "")
            if status == "running":
                client = self.app.current_client()
        except Exception:
            client = None

        def on_closed(result: dict[str, Any] | None) -> None:
            if result and result.get("ok"):
                self.reload_config_view()
                self.run_config_check_now()

        self.app.push_screen(
            ConfigEditorModal(root=self.app.root, config_path=cfg_path, client=client),
            on_closed,
        )

    def _restore_prev(self) -> None:
        cfg = self._config_path()

        def on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return

            def worker() -> None:
                try:
                    res = restore_prev_config(cfg)
                except Exception as exc:
                    res = ActionResult.failure(str(exc))
                self._post(self._after_restore, res)

            self.run_worker(worker, thread=True)

        self.app.push_screen(
            ConfirmModal(
                "Restore previous config",
                f"Replace {cfg.name} with {prev_config_path(cfg).name}?",
            ),
            on_confirm,
        )

    def _after_restore(self, res: ActionResult) -> None:
        self._notify(res.message or ("Config restored." if res.ok else "Restore failed."))
        self.reload_config_view()

    def _new_instance(self) -> None:
        profiles: list[Any] = []
        try:
            profiles = list(self.app.profile_store.list())
        except Exception:
            profiles = []
        profile_opts: list[tuple[str, str]] = [("From current config (default)", "")]
        profile_opts.extend((str(p.name), str(p.id)) for p in profiles)
        ports = []
        try:
            ports = [int(i.port) for i in self.app.supervisor.list_instances() if getattr(i, "port", None)]
        except Exception:
            pass
        next_port = max(8081, (max(ports) + 1) if ports else 8081)
        fields = [
            FormField("name", "Name", value="", kind="text", placeholder="Instance name"),
            FormField("profile", "Profile", value="", kind="select", options=profile_opts),
            FormField("port", "Port", value=next_port, kind="int"),
            FormField("instance_id", "Instance ID (optional)", value="", kind="text", placeholder="auto"),
        ]

        def validate(values: dict[str, Any]) -> str | None:
            if not str(values.get("name") or "").strip():
                return "Name must not be empty."
            port = values.get("port")
            if port is not None and not (1 <= int(port) <= 65535):
                return "Port must be between 1 and 65535."
            return None

        def on_done(values: dict[str, Any] | None) -> None:
            if not values:
                return
            prof_id = values.get("profile") or None
            prof_obj = next((p for p in profiles if str(p.id) == str(prof_id)), None)
            name = str(values.get("name") or "").strip()
            port = values.get("port")
            iid = str(values.get("instance_id") or "").strip() or None

            def worker() -> None:
                try:
                    created = self.app.supervisor.create_instance(
                        name=name,
                        profile=prof_obj,
                        port=port,
                        instance_id=iid,
                    )
                    info = getattr(created, "info", created)
                    cid = getattr(info, "instance_id", iid or name)
                    cport = getattr(info, "port", port)
                    self._post(self._after_instance_op, True, f"Created instance {cid} on port {cport}.")
                except Exception as exc:
                    self._post(self._after_instance_op, False, f"Create failed: {exc}")

            self.run_worker(worker, thread=True)

        self.app.push_screen(
            FormModal("New instance", fields, submit_label="Create", validate=validate),
            on_done,
        )

    def _start_selected(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            return

        def worker() -> None:
            try:
                res = self.app.supervisor.start_instance(instance_id=iid)
                msg = res.message or f"Instance {iid} started."
                self._post(self._after_instance_op, bool(res.ok), msg)
            except Exception as exc:
                self._post(self._after_instance_op, False, f"Start failed: {exc}")

        self.run_worker(worker, thread=True)

    def _stop_selected(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            return

        def on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return

            def worker() -> None:
                try:
                    res = self.app.supervisor.stop_instance(iid)
                    msg = res.message or f"Instance {iid} stopped."
                    self._post(self._after_instance_op, bool(res.ok), msg)
                except Exception as exc:
                    self._post(self._after_instance_op, False, f"Stop failed: {exc}")

            self.run_worker(worker, thread=True)

        self.app.push_screen(
            ConfirmModal("Stop instance", f"Stop instance '{iid}'?", danger=True),
            on_confirm,
        )

    def _remove_selected(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            return

        def on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return

            def worker() -> None:
                try:
                    res = self.app.supervisor.remove_instance(iid)
                    msg = res.message or (f"Removed instance {iid}." if res.ok else f"Could not remove {iid}.")
                    self._post(self._after_instance_op, bool(res.ok), msg)
                except Exception as exc:
                    self._post(self._after_instance_op, False, f"Remove failed: {exc}")

            self.run_worker(worker, thread=True)

        self.app.push_screen(
            ConfirmModal("Remove instance", f"Remove instance '{iid}' from the launcher?", danger=True),
            on_confirm,
        )

    def _after_instance_op(self, ok: bool, message: str) -> None:
        self._refresh_instances_table()
        self._notify(message)

    def _use_selected(self) -> None:
        iid = self._selected_instance_id()
        if not iid:
            return
        self.app.switch_instance(iid)
        self._notify(f"Active instance: {iid}")
        self.refresh_data()

    def _change_root(self) -> None:
        def validate(value: str) -> str | None:
            v = value.strip()
            if not v or not Path(v).is_dir():
                return f"Directory does not exist: {value}"
            return None

        def on_submit(value: str | None) -> None:
            if not value:
                return
            new_root = Path(value.strip())
            self.app.switch_root(new_root)
            try:
                self.app.supervisor.set_root(new_root)
            except Exception as exc:
                self._notify(f"Root changed, supervisor set_root failed: {exc}")
            self._refresh_root_label()
            self._refresh_instances_table()
            self.refresh_data()
            self._notify(f"Basalt root changed to {new_root}")

        self.app.push_screen(
            TextPromptModal(
                "Change Basalt root",
                label="Basalt installation directory (containing bin/):",
                initial=str(self.app.root),
                validate=validate,
                confirm_label="Change",
            ),
            on_submit,
        )

    @on(Button.Pressed)
    def _on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        handlers = {
            "btn-run-doctor": self.run_doctor_check,
            "btn-run-cfg-check": self.run_config_check_now,
            "btn-edit-config": self._open_config_editor,
            "btn-reload-cfg-view": self.reload_config_view,
            "btn-open-cfg-editor": self._open_config_editor,
            "btn-restore-prev": self._restore_prev,
            "btn-inst-refresh": self.refresh_data,
            "btn-inst-new": self._new_instance,
            "btn-inst-start": self._start_selected,
            "btn-inst-stop": self._stop_selected,
            "btn-inst-use": self._use_selected,
            "btn-inst-remove": self._remove_selected,
            "btn-root-change": self._change_root,
        }
        handler = handlers.get(bid)
        if handler is not None:
            event.stop()
            handler()
