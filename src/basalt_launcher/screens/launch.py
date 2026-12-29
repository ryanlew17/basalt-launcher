"""Launch and environment profile studio for Basalt Launcher."""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    ContentSwitcher,
    DataTable,
    Input,
    OptionList,
    Select,
    Static,
    Tab,
    TabbedContent,
    TextArea,
    TabPane,
    Tabs,
)
from textual.widgets.option_list import Option

from basalt_launcher import paths
from basalt_launcher.config_io import load_jsonc, save_json_with_backup
from basalt_launcher.doctor import run_config_check, run_doctor
from basalt_launcher.flags_catalog import FlagCatalog, validate_adapter_spec
from basalt_launcher.modals import (
    ChoiceModal,
    ConfirmModal,
    FormField,
    FormModal,
    KeyValueEditModal,
    TextPromptModal,
)
from basalt_launcher.profiles import (
    ADAPTER_ENTRY_OPTIONS,
    build_config,
    build_family_profile,
    build_launch_command,
    merge_profile_into_config,
    profile_belongs_to_family,
    prune_profile_defaults,
    slugify,
    value_differs_from_default,
    validate_profile,
)
from basalt_launcher.types import (
    EnvironmentProfile,
    FlagSpec,
    ModelRecipe,
    clean_error_message,
)

_SERVER_NOTE = "Server-wide options (apply to whole process)"
_ENGINE_NOTE = "Shared defaults for models (unknown engine flags auto-skipped)"
_FAMILY_ENGINE_NOTE = "Family shared overrides: applied only to model entries of this family when merging"
_CHANGED_ONLY_NOTE = "Changed-only: showing values different from defaults (uncheck Changed only to browse all)"
_EXTRA_WARNING = "Extra CLI args bypass config checks and override config settings."
_TAB_TO_LAYER = {
    "layer-server": "server",
    "layer-engine": "engine",
    "layer-models": "models",
    "layer-cli": "cli",
}
_LAYER_TO_TAB = {v: k for k, v in _TAB_TO_LAYER.items()}


def _clone_profile(profile: EnvironmentProfile) -> EnvironmentProfile:
    return EnvironmentProfile.from_dict(profile.to_dict())


def _fmt_value(value: Any) -> str:
    if value is None:
        return "(unset)"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=True)
    return str(value)


def _fmt_default(value: Any) -> str:
    if value is None:
        return "-"
    return _fmt_value(value)


def _short(text: Any, limit: int = 72) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 3)].rstrip() + "..."


def _validate_port_text(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw.isdigit():
        return "Enter a whole port number between 1 and 65535."
    if not (1 <= int(raw) <= 65535):
        return "Port must be between 1 and 65535."
    return None


def _fixed_button(label: str, bid: str, width: int, variant: str = "default") -> Button:
    btn = Button(label, id=bid, variant=variant)
    btn.styles.width = width
    return btn


class StartupErrorModal(ModalScreen[None]):
    """Scrollable startup failure details with fixed close and Logs actions."""

    BINDINGS = [Binding("escape", "close", "Close")]

    DEFAULT_CSS = """
    StartupErrorModal {
        align: center middle;
        background: $background 65%;
    }
    StartupErrorModal #startup-error-body {
        height: 1fr;
        width: 100%;
    }
    """

    def __init__(self, message: str, log_path: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.detail_text = str(message or "Server exited without an error message.")
        if log_path:
            self.detail_text += f"\n\nLog file: {log_path}"

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-dialog tall-dialog"):
            yield Static("Start failed - server output", classes="modal-title", markup=False)
            yield TextArea(self.detail_text, read_only=True, show_line_numbers=False, id="startup-error-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Open Logs tab", id="open-logs")
                yield Button("Close", id="close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "open-logs":
            self.dismiss(None)
            switch_tab = getattr(self.app, "switch_tab", None)
            if callable(switch_tab):
                switch_tab("logs")
        else:
            self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class LaunchView(Widget):
    """Three-column profile editor with compact-mode preview switching."""

    DEFAULT_CSS = """
    #launch-body {
        height: 1fr;
        width: 1fr;
        layout: horizontal;
    }
    #compact-bar {
        height: 3;
        width: 100%;
        layout: horizontal;
        background: $panel;
        padding: 0 1;
    }
    #compact-bar #compact-label {
        width: 9;
        height: 1;
        margin-top: 1;
        color: $text-muted;
    }
    #compact-profile-select {
        width: 28;
        min-width: 20;
        height: 3;
        margin-right: 1;
    }
    #compact-bar Button {
        height: 3;
        min-width: 6;
        margin-right: 1;
        padding: 0 1;
    }
    #profiles-pane {
        width: 28;
        min-width: 28;
        height: 1fr;
        border: solid #26334a;
        background: $surface;
        padding: 0 1;
    }
    #profiles-pane #profiles-title {
        height: 1;
        text-style: bold;
        color: $primary;
    }
    #profile-family-filter {
        height: 3;
        width: 100%;
        margin-bottom: 1;
    }
    #profile-list {
        height: 1fr;
        width: 100%;
        min-height: 4;
    }
    #profile-actions {
        height: 9;
        width: 100%;
        grid-size: 2 3;
        grid-columns: 1fr 1fr;
        grid-rows: 3 3 3;
        grid-gutter: 0 1;
    }
    #profile-actions Button {
        height: 3;
        width: 100%;
        min-width: 0;
        padding: 0 1;
    }
    #editor-pane {
        width: 1fr;
        min-width: 44;
        height: 1fr;
        border: solid #26334a;
        background: $surface;
        layout: vertical;
    }
    #working-title {
        height: 1;
        text-style: bold;
        color: $primary;
        padding: 0 1;
        background: $panel;
    }
    #family-bar {
        height: 3;
        width: 100%;
        layout: horizontal;
        background: $panel;
        padding: 0 1;
        border-bottom: solid #26334a;
    }
    #profile-family-select {
        width: 1fr;
        min-width: 22;
        height: 3;
        margin-right: 1;
    }
    #only-changed-check {
        width: 19;
        min-width: 18;
        height: 1;
        margin-top: 1;
        margin-right: 1;
    }
    #btn-family-models {
        width: 11;
        min-width: 11;
        height: 3;
        padding: 0 1;
    }
    #layer-tabs {
        height: 2;
        width: 100%;
    }
    #editor-switcher {
        height: 1fr;
        width: 100%;
    }
    #editor-switcher > Vertical {
        height: 1fr;
        width: 100%;
        layout: vertical;
    }
    #pane-cli {
        height: 1fr;
        width: 100%;
    }
    #layer-note {
        height: 1;
        width: 100%;
        color: $text-muted;
        padding: 0 1;
    }
    #param-filter, #recipe-filter {
        height: 3;
        width: 100%;
    }
    #params-table, #recipe-params-table {
        height: 1fr;
        width: 100%;
    }
    #recipe-select {
        height: 3;
        width: 100%;
    }
    #recipe-actions {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    #recipe-actions Button {
        height: 3;
        min-width: 8;
        margin-right: 1;
        padding: 0 1;
    }
    .cli-row {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    .cli-caption {
        width: 13;
        min-width: 13;
        height: 1;
        margin-top: 1;
        color: $text-muted;
    }
    .cli-row Button {
        width: 1fr;
        min-width: 22;
        height: 3;
        padding: 0 1;
    }
    #cli-extra-warning {
        height: 2;
        width: 100%;
        color: $warning;
        padding: 0 1;
    }
    #preview-pane {
        width: 1fr;
        min-width: 34;
        height: 1fr;
        border: solid #26334a;
        background: $surface;
        layout: vertical;
        padding: 0 1;
    }
    #preview-pane .pane-title {
        height: 1;
        text-style: bold;
        color: $secondary;
    }
    #validation-box {
        height: auto;
        max-height: 6;
        width: 100%;
    }
    #validation-errors {
        height: auto;
        max-height: 5;
        width: 100%;
        color: #ff6b6b;
    }
    #validation-errors.rules-ok {
        color: $text-muted;
    }
    #config-check-result {
        height: auto;
        max-height: 2;
        width: 100%;
        color: $text-muted;
    }
    #start-status {
        height: 1;
        width: 100%;
        color: $accent;
    }
    #preview-tabs {
        height: 1fr;
        width: 100%;
    }
    #preview-tabs TabPane {
        height: 1fr;
        width: 100%;
        padding: 0;
    }
    .preview-scroll {
        height: 1fr;
        width: 100%;
    }
    #cmd-preview, #config-preview {
        height: auto;
        width: 100%;
    }
    #launch-actions {
        height: 3;
        width: 100%;
        layout: horizontal;
        background: $panel;
        padding: 0 1;
    }
    #launch-actions Button {
        height: 3;
        min-width: 8;
        margin-right: 1;
        padding: 0 1;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.styles.width = "1fr"
        self.styles.height = "1fr"
        self.styles.layout = "vertical"

        self._profiles: list[EnvironmentProfile] = []
        self._stored_snapshots: dict[str, EnvironmentProfile] = {}
        self._drafts: dict[str, EnvironmentProfile] = {}
        self._working_profile: EnvironmentProfile | None = None
        self._active_profile_id: str | None = None
        self._recipe_index: int = 0
        self._layer: str = "server"
        self._param_layer: str = "server"

        self._in_flight = False
        self._unmounted = False
        self._active = True
        self._loading_list = False
        self._loading_recipe_select = False
        self._loading_compact_select = False
        self._building_table = False
        self._updating_layout = False
        self._is_compact = False
        self._compact_show_preview = False
        self._queued_tab_syncs: list[str] = []

        self._last_config_check = ""
        self._last_config_check_ok: bool | None = None
        self._start_status = ""
        self._start_in_progress = False
        self._validation_errors: list[str] = []
        self._flag_catalog_cache: tuple[str, Any] | None = None
        self._param_row_keys: list[str] = []
        self._recipe_row_keys: list[str] = []
        self._profile_family_filter: str = "all"
        self._loading_family_filter = False
        self._loading_family_select = False
        self._loading_only_changed = False
        self._list_seq = 0

    # ------------------------------------------------------------------
    # Composition and lifecycle
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="compact-bar") as bar:
            bar.display = False
            yield Static("Profile:", id="compact-label", markup=False)
            yield Select([("(loading)", "")], value="", allow_blank=False, id="compact-profile-select")
            yield _fixed_button("New", "btn-compact-new", 8)
            yield _fixed_button("Save", "btn-compact-save", 8, "primary")
            yield _fixed_button("Delete", "btn-compact-del", 10)

        with Horizontal(id="launch-body"):
            with Vertical(id="profiles-pane"):
                yield Static("Profiles", id="profiles-title", markup=False)
                yield Select([("All profiles", "all")], value="all", allow_blank=False, id="profile-family-filter")
                yield OptionList(id="profile-list")
                with Grid(id="profile-actions"):
                    yield Button("New", id="btn-prof-new")
                    yield Button("Save", id="btn-prof-save", variant="primary")
                    yield Button("Clone", id="btn-prof-dup")
                    yield Button("Import", id="btn-prof-import")
                    yield Button("Export", id="btn-prof-export")
                    yield Button("Delete", id="btn-prof-del", variant="error")

            with Vertical(id="editor-pane"):
                yield Static("(loading profiles...)", id="working-title", markup=False)
                with Horizontal(id="family-bar"):
                    yield Select([("Global (all models)", "")], value="", allow_blank=False, id="profile-family-select")
                    yield Checkbox("Changed only", value=False, id="only-changed-check")
                    yield Button("Models", id="btn-family-models")
                yield Tabs(
                    Tab("Server", id="layer-server"),
                    Tab("Engine", id="layer-engine"),
                    Tab("Models", id="layer-models"),
                    Tab("CLI", id="layer-cli"),
                    id="layer-tabs",
                )
                with ContentSwitcher(initial="pane-params", id="editor-switcher"):
                    with Vertical(id="pane-params"):
                        yield Static(_SERVER_NOTE, id="layer-note", markup=False)
                        yield Input(placeholder="Search keys or descriptions", id="param-filter")
                        yield DataTable(id="params-table")
                        yield Static("", id="param-help", markup=False)
                    with Vertical(id="pane-models"):
                        yield Select([("(loading)", "0")], value="0", allow_blank=False, id="recipe-select")
                        with Horizontal(id="recipe-actions"):
                            yield _fixed_button("Add", "btn-add-model-recipe", 10)
                            yield _fixed_button("Remove", "btn-remove-recipe", 12)
                            yield _fixed_button("Reset", "btn-reset-recipe", 10)
                        yield Input(placeholder="Filter model settings", id="recipe-filter")
                        yield DataTable(id="recipe-params-table")
                    with VerticalScroll(id="pane-cli"):
                        with Horizontal(classes="cli-row"):
                            yield Static("Port", classes="cli-caption", markup=False)
                            yield Button("Port: 8080", id="cli-port")
                        with Horizontal(classes="cli-row"):
                            yield Static("Lazy", classes="cli-caption", markup=False)
                            yield Button("Lazy: Follow config", id="cli-lazy")
                        with Horizontal(classes="cli-row"):
                            yield Static("Mock engine", classes="cli-caption", markup=False)
                            yield Button("Mock engine: Off", id="cli-mock")
                        with Horizontal(classes="cli-row"):
                            yield Static("Python exe", classes="cli-caption", markup=False)
                            yield Button("Python: auto", id="cli-python")
                        with Horizontal(classes="cli-row"):
                            yield Static("API key", classes="cli-caption", markup=False)
                            yield Button("API key: (not set)", id="cli-api-key")
                        with Horizontal(classes="cli-row"):
                            yield Static("Extra CLI", classes="cli-caption", markup=False)
                            yield Button("Extra: (none)", id="cli-extra")
                        yield Static(_EXTRA_WARNING, id="cli-extra-warning", markup=False)

            with Vertical(id="preview-pane"):
                yield Static("Preview", classes="pane-title", markup=False)
                yield Static("", id="validation-box", markup=False)
                yield Static("", id="validation-errors", markup=False)
                yield Static("config check: not run", id="config-check-result", markup=False)
                yield Static("", id="start-status", markup=False)
                with TabbedContent(id="preview-tabs"):
                    with TabPane("Command", id="preview-command-pane"):
                        with VerticalScroll(classes="preview-scroll"):
                            yield Static("", id="cmd-preview", markup=False)
                    with TabPane("Config", id="preview-config-pane"):
                        with VerticalScroll(classes="preview-scroll"):
                            yield Static("", id="config-preview", markup=False)

        with Horizontal(id="launch-actions"):
            yield _fixed_button("Check config", "btn-config-check", 18)
            yield _fixed_button("Start", "btn-start-profile", 12, "primary")
            yield _fixed_button("Apply", "btn-apply-config", 12, "default")
            yield _fixed_button("Preview", "btn-toggle-preview", 13)

    def on_mount(self) -> None:
        self._unmounted = False
        for table_id in ("#params-table", "#recipe-params-table"):
            table = self.query_one(table_id, DataTable)
            table.cursor_type = "row"
            table.zebra_stripes = True
            if not table.columns:
                table.add_column("Key", width=24)
                table.add_column("Value", width=14)
                table.add_column("Default", width=12)
        self._apply_responsive(self.app.size.width or self.size.width or 140)
        self._refresh_all_panels()
        self._schedule_profile_load(seed=True, prefer_id=None)

    def on_unmount(self) -> None:
        self._unmounted = True
        self._active = False

    def on_resize(self, event: Any) -> None:
        width = getattr(getattr(event, "size", None), "width", 0) or self.size.width
        self._apply_responsive(width)

    def _apply_responsive(self, width: int) -> None:
        if self._updating_layout:
            return
        self._updating_layout = True
        try:
            w = int(width or self.size.width or self.app.size.width or 140)
            compact = w < 125
            self._is_compact = compact
            self.set_class(compact, "compact")
            profiles = self.query_one("#profiles-pane")
            cbar = self.query_one("#compact-bar")
            editor = self.query_one("#editor-pane")
            preview = self.query_one("#preview-pane")
            cbar.display = compact
            if compact:
                profiles.display = False
                editor.styles.width = "1fr"
                editor.styles.min_width = 0
                editor.styles.margin_left = 0
                preview.styles.width = "1fr"
                preview.styles.min_width = 0
                preview.styles.margin_left = 0
                editor.display = not self._compact_show_preview
                preview.display = self._compact_show_preview
            else:
                profiles.display = True
                editor.styles.width = "1fr"
                editor.styles.min_width = 44
                editor.styles.margin_left = 1
                preview.styles.width = "1fr"
                preview.styles.min_width = 34
                preview.styles.margin_left = 1
                editor.display = True
                preview.display = True
        finally:
            self._updating_layout = False

    # ------------------------------------------------------------------
    # View contract methods
    # ------------------------------------------------------------------

    def refresh_data(self) -> None:
        self._schedule_profile_load(seed=False, prefer_id=self._active_profile_id, preserve_drafts=True)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if active:
            self.refresh_data()

    def focus_default(self) -> None:
        try:
            if self._is_compact and self._compact_show_preview:
                self.query_one("#preview-tabs").focus()
                return
            target = {
                "server": "#params-table",
                "engine": "#params-table",
                "models": "#recipe-params-table",
                "cli": "#cli-port",
            }.get(self._layer, "#params-table")
            self.query_one(target).focus()
        except Exception:
            try:
                self.focus()
            except Exception:
                pass

    def handle_shortcut(self, key: str) -> bool:
        if key == "/":
            if self._layer in ("models", "cli"):
                self.set_layer("models" if self._layer == "models" else "server")
            target = "#recipe-filter" if self._layer == "models" else "#param-filter"
            self.query_one(target, Input).focus()
            return True
        if key in ("n", "N"):
            self._prompt_new_profile()
            return True
        if key in ("s", "S"):
            self.save_profile()
            return True
        if key in ("c", "C"):
            self.check_config()
            return True
        if key in ("p", "P"):
            self.toggle_preview()
            return True
        if key in ("e", "E"):
            if self._layer == "models":
                recipe = self._current_recipe()
                if recipe is not None and self._recipe_row_keys:
                    row = min(max(0, self.query_one("#recipe-params-table", DataTable).cursor_row), len(self._recipe_row_keys) - 1)
                    self._edit_recipe_key(self._recipe_row_keys[row])
                    return True
            elif self._layer in ("server", "engine"):
                if self._param_row_keys:
                    row = min(max(0, self.query_one("#params-table", DataTable).cursor_row), len(self._param_row_keys) - 1)
                    self._edit_param_key(self._param_row_keys[row], self._layer)
                    return True
        return False

    def key_hints(self) -> list[tuple[str, str]]:
        return [
            ("n", "New"),
            ("s", "Save"),
            ("e", "Edit"),
            ("c", "Check"),
            ("p", "Preview"),
            ("/", "Filter"),
            ("F2", "Rename"),
        ]

    def on_key(self, event: Any) -> None:
        key = getattr(event, "key", "")
        if key == "f2":
            event.stop()
            event.prevent_default()
            self._prompt_rename_profile()
        elif key == "f3":
            event.stop()
            event.prevent_default()
            self.toggle_preview()

    # ------------------------------------------------------------------
    # Profile loading, drafts and selection
    # ------------------------------------------------------------------

    def _call_ui(self, callback: Callable[..., Any], *args: Any) -> None:
        if self._unmounted:
            return
        try:
            if threading.get_ident() == threading.main_thread().ident:
                callback(*args)
            else:
                self.app.call_from_thread(callback, *args)
        except RuntimeError:
            if not self._unmounted:
                try:
                    callback(*args)
                except Exception:
                    pass

    def _notify(self, message: Any) -> None:
        if self._unmounted:
            return
        try:
            self.app.notify_info(clean_error_message(message, 150))
        except Exception:
            pass

    def _push_modal(self, modal: ModalScreen, callback: Callable[[Any], None]) -> bool:
        try:
            if isinstance(self.app.screen, ModalScreen):
                self._notify("Close the open dialog first.")
                return False
            self.app.push_screen(modal, callback)
            return True
        except Exception as exc:
            self._notify(f"Could not open dialog: {exc}")
            return False

    def _schedule_profile_load(
        self,
        seed: bool,
        prefer_id: str | None,
        preserve_drafts: bool = True,
        force_ids: set[str] | None = None,
        removed_ids: set[str] | None = None,
    ) -> None:
        if self._in_flight or self._unmounted:
            return
        self._in_flight = True
        self._list_seq += 1
        seq = self._list_seq

        def job() -> None:
            profs: list[EnvironmentProfile] | None = None
            error: str = ""
            try:
                store = self.app.profile_store
                profs = list(store.list(seed=seed)) if seed else list(store.list(seed=False))
            except Exception as exc:
                error = clean_error_message(exc)
            self._in_flight = False
            if profs is not None:
                self._call_ui(
                    self._apply_profile_list,
                    profs,
                    prefer_id,
                    preserve_drafts,
                    set(force_ids or set()),
                    set(removed_ids or set()),
                    seq,
                )
            elif error:
                self._call_ui(self._notify, f"Profile load failed: {error}")

        self.run_worker(job, thread=True)

    def _apply_profile_list(
        self,
        profiles: list[EnvironmentProfile],
        prefer_id: str | None = None,
        preserve_drafts: bool = True,
        force_ids: set[str] | None = None,
        removed_ids: set[str] | None = None,
        seq: int | None = None,
    ) -> None:
        if self._unmounted:
            return
        if seq is not None and seq != self._list_seq:
            return
        force = set(force_ids or set())
        removed = set(removed_ids or set())
        prev_drafts = self._drafts if preserve_drafts else {}
        self._profiles = [_clone_profile(p) for p in profiles]
        self._stored_snapshots = {p.id: _clone_profile(p) for p in self._profiles}
        known_ids = {p.id for p in self._profiles}
        self._drafts = {pid: d for pid, d in prev_drafts.items() if pid in known_ids and pid not in removed}
        for p in self._profiles:
            if p.id not in self._drafts or p.id in force or p.id in removed:
                self._drafts[p.id] = _clone_profile(p)

        visible = self._visible_profiles()
        visible_ids = {p.id for p in visible}
        target_id: str | None = None
        for cand in (prefer_id, self._active_profile_id, "imported-current-config"):
            if cand and cand in known_ids and cand in visible_ids:
                target_id = cand
                break
        if target_id is None and visible:
            target_id = visible[0].id
        if target_id is None and self._profiles:
            self._profile_family_filter = "all"
            target_id = prefer_id if prefer_id in known_ids else self._profiles[0].id

        self._refresh_profile_options(target_id)
        if target_id is None:
            self._active_profile_id = None
            self._working_profile = None
            self._refresh_all_panels()
            return
        self._activate_profile(target_id, sync_list=False)

    def _refresh_profile_options(self, highlight_id: str | None = None) -> None:
        try:
            lst = self.query_one("#profile-list", OptionList)
            sel = self.query_one("#compact-profile-select", Select)
            ff = self.query_one("#profile-family-filter", Select)
        except Exception:
            return
        visible = self._visible_profiles()
        target = highlight_id or self._active_profile_id
        self._loading_list = True
        self._loading_compact_select = True
        self._loading_family_filter = True
        try:
            fopts = self._family_filter_options()
            ff.set_options(fopts)
            ff.value = self._profile_family_filter if self._profile_family_filter in {v for _, v in fopts} else "all"
            lst.clear_options()
            hi: int | None = None
            short_labels: dict[str, str] = {}
            for i, p in enumerate(visible):
                star = "*" if self._is_profile_dirty(p.id) else ""
                raw_name = "Current config" if p.name == "Current basalt_config.json" else p.name
                base_short = raw_name if len(raw_name) <= 18 else raw_name[:15] + "..."
                short_labels[p.id] = base_short
                lst.add_options([Option(f"{base_short}{star}", id=f"prof-opt-{i}")])
                if p.id == target:
                    hi = i
            if hi is not None:
                lst.highlighted = hi
            opts = [(short_labels.get(p.id, p.name[:20]), p.id) for p in visible]
            sel.set_options(opts or [("(no profiles)", "")])
            sel.value = target if target in {p.id for p in visible} else (visible[0].id if visible else "")
        finally:
            self.call_after_refresh(self._reset_select_guards)

    def _reset_select_guards(self) -> None:
        self._loading_list = False
        self._loading_compact_select = False
        self._loading_recipe_select = False
        self._loading_family_filter = False
        self._loading_family_select = False
        self._loading_only_changed = False

    def _is_profile_dirty(self, profile_id: str | None) -> bool:
        if not profile_id:
            return False
        draft = self._drafts.get(profile_id)
        stored = self._stored_snapshots.get(profile_id)
        if draft is None:
            return False
        if stored is None:
            return True
        return draft.to_dict() != stored.to_dict()

    def _activate_profile(self, profile_id: str, sync_list: bool = True) -> bool:
        stored = next((p for p in self._profiles if p.id == profile_id), None)
        if stored is None:
            return False
        if profile_id not in self._drafts:
            self._drafts[profile_id] = _clone_profile(stored)
        self._active_profile_id = profile_id
        self._working_profile = self._drafts[profile_id]
        models_len = len(self._working_profile.models)
        self._recipe_index = min(max(0, self._recipe_index), max(0, models_len - 1))
        if sync_list:
            self._refresh_profile_options(profile_id)
        self._refresh_all_panels()
        return True

    def select_profile(self, profile_id: str) -> bool:
        found = next(
            (p for p in self._profiles if p.id == profile_id or p.name.lower() == str(profile_id).lower()),
            None,
        )
        if found is None:
            try:
                stored = self.app.profile_store.get(profile_id)
            except Exception:
                stored = None
            if stored is None:
                return False
            if all(p.id != stored.id for p in self._profiles):
                self._profiles.append(_clone_profile(stored))
                self._stored_snapshots[stored.id] = _clone_profile(stored)
            found = stored
        self._activate_profile(found.id, sync_list=True)
        return True

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id != "profile-list" or self._loading_list:
            return
        self._select_profile_index(event.option_index)

    def _select_profile_index(self, index: int | None) -> None:
        visible = self._visible_profiles()
        if index is None or not (0 <= index < len(visible)):
            return
        pid = visible[index].id
        if pid != self._active_profile_id or self._working_profile is None:
            self._activate_profile(pid, sync_list=False)
            self._refresh_profile_options(pid)

    # ------------------------------------------------------------------
    # Family-scoped profile navigation and linkage
    # ------------------------------------------------------------------

    def _visible_profiles(self) -> list[EnvironmentProfile]:
        f = (self._profile_family_filter or "all").strip()
        if f in ("", "all"):
            return list(self._profiles)
        return [p for p in self._profiles if profile_belongs_to_family(p, f)]

    def _family_ids(self) -> list[str]:
        ids: list[str] = []
        try:
            cat = self.app.family_catalog_for(self._catalog_root())
            for f in list(cat.families()):
                fid = str(getattr(f, "id", "") or "").strip()
                if fid and fid not in ids:
                    ids.append(fid)
        except Exception:
            pass
        for p in self._profiles:
            fid = (p.family_id or "").strip()
            if fid and fid not in ids:
                ids.append(fid)
        return ids

    def _family_label(self, fid: str) -> str:
        try:
            fam = self.app.family_catalog_for(self._catalog_root()).get_family(fid)
            if fam is not None and getattr(fam, "name", ""):
                return str(fam.name)
        except Exception:
            pass
        return fid

    def _family_filter_options(self) -> list[tuple[str, str]]:
        fids = self._family_ids()
        cur = (self._profile_family_filter or "").strip()
        if cur and cur != "all" and cur not in fids:
            fids.append(cur)
        return [("All profiles", "all")] + [(self._family_label(fid), fid) for fid in fids]

    def filter_family(self, family_id: str | None) -> None:
        val = str(family_id or "").strip() or "all"
        self._profile_family_filter = val
        visible = self._visible_profiles()
        ids = {p.id for p in visible}
        target = self._active_profile_id if self._active_profile_id in ids else (visible[0].id if visible else None)
        if target is not None:
            self._activate_profile(target, sync_list=True)
        else:
            self._active_profile_id = None
            self._working_profile = None
            self._refresh_all_panels()

    def set_working_family(self, family_id: str | None) -> None:
        prof = self._working_profile
        if prof is None:
            return
        fid = (family_id or "").strip()
        if (prof.family_id or "").strip() == fid:
            return
        prof.family_id = fid
        self._refresh_header()
        self._rebuild_params_table()
        self._rebuild_recipe_table()
        self._refresh_recipe_select()
        self._refresh_preview_and_validation()
        self._refresh_profile_options(self._active_profile_id)
        self._sync_family_bar()

    def _sync_family_bar(self) -> None:
        prof = self._working_profile
        cur_fid = (prof.family_id or "").strip() if prof is not None else ""
        fids = self._family_ids()
        fopts: list[tuple[str, str]] = [("Global (all models)", "")] + [(self._family_label(fid), fid) for fid in fids]
        if cur_fid and cur_fid not in {v for _, v in fopts}:
            fopts.append((cur_fid, cur_fid))
        try:
            fsel = self.query_one("#profile-family-select", Select)
            self._loading_family_select = True
            fsel.set_options(fopts)
            fsel.value = cur_fid if cur_fid in {v for _, v in fopts} else ""
            chk = self.query_one("#only-changed-check", Checkbox)
            self._loading_only_changed = True
            chk.value = bool(prof.only_changed) if prof is not None else False
        except Exception:
            pass
        finally:
            self.call_after_refresh(self._reset_select_guards)

    def open_for_family(self, family_id: str, prefer_profile_id: str | None = None) -> None:
        fid = (family_id or "").strip()
        if not fid:
            self.filter_family("all")
            return
        self._list_seq += 1

        def job() -> None:
            try:
                store = self.app.profile_store
                profs = list(store.list(seed=False))
                fam_profs = [p for p in profs if profile_belongs_to_family(p, fid)]
                fam_profs.sort(key=lambda p: (0 if (p.family_id or "") == fid else 1, p.name.lower()))
                created_id: str | None = None
                if fam_profs:
                    ids = {p.id for p in fam_profs}
                    target_id = prefer_profile_id if prefer_profile_id in ids else fam_profs[0].id
                else:
                    root = Path(self.app.root)
                    cat = None
                    try:
                        cat = self.app.family_catalog_for(root)
                    except Exception:
                        cat = None
                    cfg_path = root / "basalt_config.json"
                    if not cfg_path.is_file():
                        cfg_path = self._default_config_path()
                    prof = build_family_profile(f"{fid} preset", fid, cfg_path, catalog=cat)
                    base_id = slugify(family_id) or "family"
                    cand = base_id
                    seq = 2
                    while store.get(cand) is not None:
                        cand = f"{base_id}-{seq}"
                        seq += 1
                    prof.id = cand
                    prof.only_changed = True
                    store.save(prof)
                    created_id = prof.id
                    target_id = prof.id
                    profs = list(store.list(seed=False))
                self._call_ui(self._apply_family_view, fid, target_id, profs, created_id)
            except Exception as exc:
                self._call_ui(self._notify, f"Could not open family profiles: {clean_error_message(exc)}")

        self.run_worker(job, thread=True)

    def _apply_family_view(self, family_id: str, prefer_id: str, profs: list[EnvironmentProfile], created_id: str | None = None) -> None:
        self._profile_family_filter = family_id
        force = {created_id} if created_id else None
        self._apply_profile_list(profs, prefer_id=prefer_id, preserve_drafts=True, force_ids=force)
        self.set_layer("engine")

    def jump_to_family_models(self) -> None:
        prof = self._working_profile
        fid = (prof.family_id or "").strip() if prof is not None else ""
        if not fid or fid == "all":
            fid = self._profile_family_filter.strip()
        if not fid or fid == "all":
            self._notify("Select a model family for this profile first")
            return
        fn = getattr(self.app, "open_models_for_family", None)
        if callable(fn):
            fn(fid)
            return
        sw = getattr(self.app, "switch_tab", None)
        if callable(sw):
            sw("models")
        try:
            mv = self.app.query_one("#view-models")
            show = getattr(mv, "show_family", None)
            if callable(show):
                show(fid)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Layer tabs and parameter tables
    # ------------------------------------------------------------------

    def set_layer(self, layer: str) -> None:
        if layer in _TAB_TO_LAYER:
            layer_key = _TAB_TO_LAYER[layer]
        elif layer in _LAYER_TO_TAB:
            layer_key = layer
        else:
            return
        tab_id = _LAYER_TO_TAB[layer_key]
        tabs = self.query_one("#layer-tabs", Tabs)
        if tabs.active != tab_id:
            self._queued_tab_syncs.append(tab_id)
            tabs.active = tab_id
        self._activate_layer_tab(tab_id)

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        if event.tabs.id != "layer-tabs":
            return
        tab_id = event.tab.id or ""
        if tab_id not in _TAB_TO_LAYER:
            return
        if tab_id in self._queued_tab_syncs:
            self._queued_tab_syncs.remove(tab_id)
            return
        self._activate_layer_tab(tab_id)

    def _activate_layer_tab(self, tab_id: str) -> None:
        layer = _TAB_TO_LAYER.get(tab_id)
        if layer is None:
            return
        self._layer = layer
        switcher = self.query_one("#editor-switcher", ContentSwitcher)
        if layer in ("server", "engine"):
            self._param_layer = layer
            switcher.current = "pane-params"
            self.query_one("#layer-note", Static).update(self._layer_note_text(layer))
            self._rebuild_params_table()
        elif layer == "models":
            switcher.current = "pane-models"
            self._rebuild_recipe_table()
        elif layer == "cli":
            switcher.current = "pane-cli"
            self._refresh_cli_controls()

    def _catalog_root(self) -> Path:
        prof = self._working_profile
        if prof is not None and prof.basalt_root:
            return Path(prof.basalt_root)
        return Path(self.app.root)

    def _flag_catalog(self) -> FlagCatalog:
        root = self._catalog_root()
        key = str(root)
        if self._flag_catalog_cache is not None and self._flag_catalog_cache[0] == key:
            return self._flag_catalog_cache[1]
        flags = self.app.flag_catalog_for(root)
        self._flag_catalog_cache = (key, flags)
        return flags

    def _server_value(self, prof: EnvironmentProfile, key: str) -> Any:
        if key == "port":
            return prof.port
        if key == "lazy":
            return prof.server["lazy"] if "lazy" in prof.server else prof.lazy
        if key == "mock-engine":
            return prof.server["mock-engine"] if "mock-engine" in prof.server else (True if prof.mock_engine else None)
        return (prof.server or {}).get(key)

    def _rebuild_params_table(self) -> None:
        table = self.query_one("#params-table", DataTable)
        prof = self._working_profile
        needle = self.query_one("#param-filter", Input).value.strip().lower()
        old_cursor = table.cursor_row
        old_y = table.scroll_y
        self._building_table = True
        try:
            table.clear()
            self._param_row_keys = []
            if prof is None:
                return
            flags = self._flag_catalog()
            layer = self._param_layer
            self.query_one("#layer-note", Static).update(self._layer_note_text(layer))
            if layer == "server":
                spec_map: dict[str, FlagSpec] = {}
                for s in flags.server_specs():
                    spec_map[s.key] = s
                for k in prof.server or {}:
                    if k not in spec_map:
                        spec_map[k] = flags.get(k) or FlagSpec(key=k, help_text="Custom server setting")
                keys = sorted(spec_map)
                if prof.only_changed:
                    kept_keys: list[str] = []
                    for k in keys:
                        v = self._server_value(prof, k)
                        if v is not None and value_differs_from_default(flags, k, v):
                            kept_keys.append(k)
                    keys = kept_keys
            else:
                seen: dict[str, FlagSpec] = {}
                if prof.only_changed:
                    for k, v in (prof.engine or {}).items():
                        if k in ("model", "alias", "base", "adapter"):
                            continue
                        if value_differs_from_default(flags, k, v):
                            seen[k] = flags.get(k) or FlagSpec(key=k, help_text="Explicit engine setting")
                    keys = sorted(seen)
                else:
                    for s in list(flags.model_options_specs()) + list(flags.engine_specs()):
                        if s.key not in seen:
                            seen[s.key] = s
                    for k in (prof.engine or {}):
                        if k not in seen and k not in ("model", "alias"):
                            seen[k] = flags.get(k) or FlagSpec(key=k, help_text="Custom engine setting")
                    keys = sorted(seen, key=lambda k: (0 if k in (prof.engine or {}) else 1, k))
                spec_map = seen

            source = (prof.server or {}) if layer == "server" else (prof.engine or {})
            for k in keys:
                spec = spec_map[k]
                if needle and needle not in k.lower() and needle not in (spec.help_text or "").lower():
                    continue
                raw = self._server_value(prof, k) if layer == "server" else source.get(k)
                val_text = _fmt_value(raw)
                if raw is None and not (layer == "server" and k == "port"):
                    val_text = "(unset)"
                table.add_row(k, val_text, _fmt_default(spec.default), key=k)
                self._param_row_keys.append(k)
                hmap = getattr(self, "_param_help_map", None)
                if hmap is None:
                    self._param_help_map = hmap = {}
                hmap[k] = spec.help_text or ""
            if self._param_row_keys:
                row = min(max(0, old_cursor), len(self._param_row_keys) - 1)
                table.move_cursor(row=row, animate=False)
                table.scroll_to(y=old_y, animate=False)
                self._sync_param_help()
        except Exception as exc:
            self._notify(f"Could not build parameter rows: {clean_error_message(exc)}")
        finally:
            self._building_table = False

    def _refresh_recipe_select(self) -> None:
        prof = self._working_profile
        sel = self.query_one("#recipe-select", Select)
        models = list(prof.models) if prof is not None else []
        self._recipe_index = min(max(0, self._recipe_index), max(0, len(models) - 1))
        options = [
            (
                f"{m.alias or (Path(m.model).name if m.model else m.base)} "
                f"[{('adapter of ' + m.base.strip()) if m.is_adapter else (m.arch or m.family_id or '?')}]",
                str(i),
            )
            for i, m in enumerate(models)
        ]
        self._loading_recipe_select = True
        sel.set_options(options or [("(no models)", "0")])
        sel.value = str(self._recipe_index) if options else "0"
        sel.disabled = not options
        self.call_after_refresh(self._reset_select_guards)

    def _current_recipe(self) -> ModelRecipe | None:
        prof = self._working_profile
        if prof is None or not prof.models:
            return None
        if not (0 <= self._recipe_index < len(prof.models)):
            self._recipe_index = 0
        return prof.models[self._recipe_index]

    def _layer_note_text(self, layer: str) -> str:
        prof = self._working_profile
        if prof is not None and prof.only_changed:
            return _CHANGED_ONLY_NOTE
        if layer == "server":
            return _SERVER_NOTE
        if layer == "engine" and prof is not None and (prof.family_id or "").strip():
            return _FAMILY_ENGINE_NOTE
        return _ENGINE_NOTE

    def _rebuild_recipe_table(self) -> None:
        table = self.query_one("#recipe-params-table", DataTable)
        prof = self._working_profile
        recipe = self._current_recipe()
        needle = self.query_one("#recipe-filter", Input).value.strip().lower()
        old_cursor = table.cursor_row
        old_y = table.scroll_y
        self._building_table = True
        try:
            table.clear()
            self._recipe_row_keys = []
            if prof is None or recipe is None:
                return
            flags = self._flag_catalog()
            specs: dict[str, FlagSpec] = {}
            if recipe.is_adapter:
                for k in sorted(ADAPTER_ENTRY_OPTIONS):
                    s = flags.get(k)
                    specs[k] = s if s is not None else FlagSpec(key=k, in_model=True, value_type="string", help_text="Sampling/thinking override on this adapter entry")
                for k in (recipe.overrides or {}):
                    if k not in specs:
                        specs[k] = FlagSpec(key=k, in_model=True, help_text="Not an adapter setting: select to clear")
                specs["base"] = FlagSpec(key="base", in_model=True, help_text="Alias of the base model entry this adapter runs on")
                specs["adapter"] = FlagSpec(key="adapter", in_model=True, help_text="Adapter file path, JSON object, or JSON list of them")
                ov_keys = set(recipe.overrides or {})
                keys = sorted(specs, key=lambda k: (0 if k in ("base", "adapter") else (1 if k in ov_keys else 2), k))
            else:
                specs = {
                    s.key: s
                    for s in flags.entry_specs(arch=recipe.arch or None, include_unapplicable=False)
                }
                for k in (recipe.overrides or {}):
                    if k in ("model", "alias", "base"):
                        continue
                    if k not in specs:
                        specs[k] = flags.get(k) or FlagSpec(key=k, help_text="Custom entry override")
                ov_keys = {k for k in (recipe.overrides or {}) if k not in ("model", "alias")}
                keys = sorted(specs, key=lambda k: (0 if k in ov_keys else 1, k))
            if prof.only_changed:
                if recipe.is_adapter:
                    keys = [
                        k for k in keys
                        if k in ("base", "adapter")
                        or (k in (recipe.overrides or {}) and value_differs_from_default(flags, k, recipe.overrides[k]))
                    ]
                else:
                    keys = [
                        k for k in keys
                        if k in (recipe.overrides or {}) and value_differs_from_default(flags, k, recipe.overrides[k])
                    ]
            for k in keys:
                spec = specs[k]
                if needle and needle not in k.lower() and needle not in (spec.help_text or "").lower():
                    continue
                if recipe.is_adapter and k == "base":
                    val_text = recipe.base or "(unset)"
                elif recipe.is_adapter and k == "adapter":
                    val_text = _fmt_value(recipe.adapter) if recipe.adapter is not None else "(unset)"
                elif k in ov_keys:
                    val_text = _fmt_value(recipe.overrides[k])
                elif k in (prof.engine or {}):
                    val_text = f"{_fmt_value(prof.engine[k])} (shared)"
                else:
                    val_text = "(unset)"
                table.add_row(k, val_text, _fmt_default(spec.default), key=k)
                self._recipe_row_keys.append(k)
                hmap2 = getattr(self, "_param_help_map", None)
                if hmap2 is None:
                    self._param_help_map = hmap2 = {}
                hmap2[k] = spec.help_text or ""
            if self._recipe_row_keys:
                row = min(max(0, old_cursor), len(self._recipe_row_keys) - 1)
                table.move_cursor(row=row, animate=False)
                table.scroll_to(y=old_y, animate=False)
        except Exception as exc:
            self._notify(f"Could not build model rows: {clean_error_message(exc)}")
        finally:
            self._building_table = False

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "param-filter":
            self._rebuild_params_table()
        elif event.input.id == "recipe-filter":
            self._rebuild_recipe_table()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id != "only-changed-check" or self._loading_only_changed:
            return
        prof = self._working_profile
        if prof is None:
            return
        val = bool(event.value)
        if prof.only_changed != val:
            prof.only_changed = val
            self._refresh_all_panels()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "param-filter":
            key = (event.value or "").strip()
            if key and self._working_profile is not None:
                flags = self._flag_catalog()
                spec = flags.get(key) if hasattr(flags, "get") else None
                self._edit_param_key(spec.key if spec is not None else key, self._param_layer)
        elif event.input.id == "recipe-filter":
            key = (event.value or "").strip()
            if key:
                self._edit_recipe_key(key)

    def on_select_changed(self, event: Select.Changed) -> None:
        sid = event.select.id
        if sid == "profile-family-filter":
            if self._loading_family_filter or event.value is Select.NULL or event.value != event.select.value:
                return
            val = str(event.value)
            if val != self._profile_family_filter:
                self.filter_family(val)
            return
        if sid == "profile-family-select":
            if self._loading_family_select or event.value is Select.NULL or event.value is None or event.value != event.select.value:
                return
            val = str(event.value)
            prof = self._working_profile
            if prof is not None and val != (prof.family_id or ""):
                self.set_working_family(val)
            return
        if sid == "recipe-select":
            if self._loading_recipe_select or event.value is Select.NULL or event.value is None or event.value != event.select.value:
                return
            val = str(event.value)
            if val.isdigit():
                idx = int(val)
                prof = self._working_profile
                if prof is not None and 0 <= idx < len(prof.models) and idx != self._recipe_index:
                    self._recipe_index = idx
                    self._rebuild_recipe_table()
        elif sid == "compact-profile-select":
            if self._loading_compact_select or event.value is Select.NULL or event.value is None or event.value != event.select.value:
                return
            pid = str(event.value)
            if pid and pid != self._active_profile_id:
                self.select_profile(pid)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if self._building_table:
            return
        key = str(event.row_key.value if hasattr(event.row_key, "value") else event.row_key)
        if event.data_table.id == "params-table":
            self._edit_param_key(key, self._param_layer)
        elif event.data_table.id == "recipe-params-table":
            self._edit_recipe_key(key)

    def _edit_param_key(self, key: str, layer: str | None = None) -> None:
        prof = self._working_profile
        if prof is None:
            return
        lay = layer or self._param_layer
        if lay not in ("server", "engine"):
            lay = "server"
        flags = self._flag_catalog()
        spec = flags.get(key) or FlagSpec(key=key, value_type="string")
        current = self._server_value(prof, key) if lay == "server" else (prof.engine or {}).get(key)
        if current is None and isinstance(spec.default, bool):
            current = spec.default

        def cb(result: Any) -> None:
            self._apply_param_result(lay, key, result)

        self._push_modal(
            KeyValueEditModal(
                key,
                value=current,
                value_type=spec.value_type,
                choices=spec.choices,
                default=spec.default,
                help_text=spec.help_text,
            ),
            cb,
        )

    def _edit_server_key(self, key: str) -> None:
        self._edit_param_key(key, "server")

    def _edit_engine_key(self, key: str) -> None:
        self._edit_param_key(key, "engine")

    def edit_server_key(self, key: str) -> None:
        self._edit_server_key(key)

    def edit_engine_key(self, key: str) -> None:
        self._edit_engine_key(key)

    def _apply_param_result(self, layer: str, key: str, result: Any) -> bool:
        prof = self._working_profile
        if prof is None or result is None:
            return False
        lay = "engine" if layer == "engine" else "server"
        flags = self._flag_catalog()
        target = prof.server if lay == "server" else prof.engine
        if result == KeyValueEditModal.CLEAR:
            target.pop(key, None)
            if lay == "server" and key == "port":
                prof.port = 8080
            elif lay == "server" and key == "lazy":
                prof.lazy = None
            elif lay == "server" and key == "mock-engine":
                prof.mock_engine = False
        else:
            err = flags.validate_value(key, result)
            if err:
                self._notify(err)
                return False
            if lay == "server" and key == "port":
                prof.port = int(result)
                target.pop("port", None)
            elif lay == "server" and key == "lazy":
                prof.lazy = bool(result)
                target.pop("lazy", None)
            elif lay == "server" and key == "mock-engine":
                prof.mock_engine = bool(result)
                target.pop("mock-engine", None)
            else:
                target[key] = result
        self._after_edit(rebuild_params=True, rebuild_recipe=True)
        return True

    def _edit_recipe_key(self, key: str) -> None:
        prof = self._working_profile
        recipe = self._current_recipe()
        if prof is None or recipe is None:
            return
        if recipe.is_adapter and key in ("base", "adapter"):
            current: Any = recipe.base if key == "base" else recipe.adapter
            if key == "adapter" and isinstance(current, (dict, list)):
                current = json.dumps(current, ensure_ascii=True)
            help_text = (
                "Alias of the base model entry this adapter runs on"
                if key == "base"
                else 'Adapter file path, JSON object ({"file": ..., "scale": ...}), or JSON list'
            )
            self._push_modal(
                KeyValueEditModal(key, value=current, value_type="string", help_text=help_text),
                lambda result: self._apply_recipe_result(key, result),
            )
            return
        flags = self._flag_catalog()
        spec = flags.get(key) or FlagSpec(key=key, value_type="string")
        current = recipe.overrides.get(key, (prof.engine or {}).get(key))

        def cb(result: Any) -> None:
            self._apply_recipe_result(key, result)

        self._push_modal(
            KeyValueEditModal(
                key,
                value=current,
                value_type=spec.value_type,
                choices=spec.choices,
                default=spec.default,
                help_text=spec.help_text,
            ),
            cb,
        )

    def edit_recipe_key(self, key: str) -> None:
        self._edit_recipe_key(key)

    def _apply_recipe_result(self, key: str, result: Any) -> bool:
        recipe = self._current_recipe()
        if recipe is None or result is None:
            return False
        flags = self._flag_catalog()
        if recipe.is_adapter and key == "base":
            recipe.base = "" if result == KeyValueEditModal.CLEAR else str(result).strip()
            self._after_edit(rebuild_params=False, rebuild_recipe=True)
            return True
        spec_adapter = flags.get("adapter")
        is_adapter_key = key == "adapter" and (recipe.is_adapter or key in (recipe.overrides or {}) or bool(spec_adapter and spec_adapter.in_model))
        if is_adapter_key:
            if result == KeyValueEditModal.CLEAR or (isinstance(result, str) and not result.strip()):
                if recipe.is_adapter:
                    recipe.adapter = None
                else:
                    recipe.overrides.pop("adapter", None)
            else:
                parsed = result
                if isinstance(result, str):
                    s = result.strip()
                    if s.startswith("{") or s.startswith("["):
                        try:
                            parsed = json.loads(s)
                        except ValueError as exc:
                            self._notify(f"Invalid adapter JSON: {clean_error_message(exc)}")
                            return False
                    else:
                        parsed = s
                aerr = validate_adapter_spec(parsed, "adapter")
                if aerr:
                    self._notify(aerr)
                    return False
                if recipe.is_adapter:
                    recipe.adapter = parsed
                else:
                    recipe.overrides["adapter"] = parsed
            self._after_edit(rebuild_params=False, rebuild_recipe=True)
            return True
        if result == KeyValueEditModal.CLEAR:
            recipe.overrides.pop(key, None)
        else:
            if recipe.is_adapter and key not in ADAPTER_ENTRY_OPTIONS:
                self._notify(f"{key}: only sampling/thinking settings or base/adapter can be set on an adapter recipe")
                return False
            err = flags.validate_value(key, result)
            if err is None and (key in ("model", "alias", "base") or not flags.supports_arch(key, recipe.arch or None)):
                err = f"{key}: not supported for architecture {recipe.arch or 'unknown'}"
            if err:
                self._notify(err)
                return False
            recipe.overrides[key] = result
        self._after_edit(rebuild_params=False, rebuild_recipe=True)
        return True

    # ------------------------------------------------------------------
    # Model recipe CRUD and CLI controls
    # ------------------------------------------------------------------

    def _on_add_recipe_pressed(self) -> None:
        root = self._catalog_root()

        def job() -> None:
            try:
                catalog = self.app.family_catalog_for(root)
                families = list(catalog.families())
                defaults = {f.id: {} for f in families}
            except Exception as exc:
                self._call_ui(self._notify, f"Could not load families: {clean_error_message(exc)}")
                return
            self._call_ui(self._show_add_recipe_modal, families, defaults)

        self.run_worker(job, thread=True)

    def _show_add_recipe_modal(self, families: list[Any], defaults: dict[str, dict[str, Any]]) -> None:
        options = [(f"{getattr(f, 'name', f.id)} ({f.arch})", f.id) for f in families]
        prof = self._working_profile
        prof_fid = (prof.family_id or "") if prof is not None else ""
        default_fam = prof_fid if prof_fid in {v for _, v in options} else (options[0][1] if options else None)
        fields = [
            FormField("model", "Model path (.basalt)", "", "text", placeholder="Path to model file"),
            FormField("alias", "Alias (optional)", "", "text"),
            FormField("family", "Model family", default_fam, "select", options=options),
        ]

        def cb(vals: dict[str, Any] | None) -> None:
            if not vals:
                return
            model = str(vals.get("model") or "").strip()
            if not model:
                self._notify("Model path must not be empty.")
                return
            fid = str(vals.get("family") or "")
            fam = next((f for f in families if f.id == fid), None)
            recipe = ModelRecipe(
                model=model,
                alias=str(vals.get("alias") or "").strip(),
                overrides=dict(defaults.get(fid, {})),
                family_id=fid or prof_fid,
                arch=str(getattr(fam, "arch", "") or "") if fam is not None else "",
            )
            self.add_model_recipe(recipe)

        self._push_modal(
            FormModal("Add model recipe", fields, validate=lambda v: None if str(v.get("model") or "").strip() else "Model path is required."),
            cb,
        )

    def add_model_recipe(self, recipe: ModelRecipe) -> None:
        prof = self._working_profile
        if prof is None:
            return
        if recipe.is_adapter:
            if not recipe.alias.strip():
                self._notify("Adapter recipe needs an alias.")
                return
            aerr = validate_adapter_spec(recipe.adapter, "adapter") if recipe.adapter is not None else "adapter: adapter spec is required"
            if aerr:
                self._notify(aerr)
                return
        elif not recipe.model.strip():
            self._notify("Model path must not be empty.")
            return
        prof.models.append(recipe)
        self._recipe_index = len(prof.models) - 1
        self._refresh_recipe_select()
        self._after_edit(rebuild_params=False, rebuild_recipe=True)

    def _on_remove_recipe_pressed(self) -> None:
        prof = self._working_profile
        recipe = self._current_recipe()
        if prof is None or recipe is None:
            return
        if len(prof.models) <= 1:
            self._notify("Basalt needs at least one model; cannot remove the last recipe.")
            return
        if not recipe.is_adapter and (recipe.alias or "").strip():
            aname = recipe.alias.strip()
            dependents = [r.alias or f"models[{i}]" for i, r in enumerate(prof.models) if r.is_adapter and r.base.strip() == aname]
            if dependents:
                self._notify(f"Remove adapter recipes based on '{aname}' first: {', '.join(dependents[:4])}")
                return
        label = recipe.alias or (Path(recipe.model).name if recipe.model else recipe.base)
        index = self._recipe_index

        def cb(ok: bool) -> None:
            if ok and self._working_profile is not None and len(self._working_profile.models) > 1:
                cur_rec = self._working_profile.models[index] if 0 <= index < len(self._working_profile.models) else None
                if cur_rec is not None and not cur_rec.is_adapter and (cur_rec.alias or "").strip():
                    aname = cur_rec.alias.strip()
                    if any(r.is_adapter and r.base.strip() == aname for r in self._working_profile.models):
                        self._notify(f"Remove adapter recipes based on '{aname}' first.")
                        return
                self._working_profile.models.pop(min(index, len(self._working_profile.models) - 1))
                self._recipe_index = min(index, len(self._working_profile.models) - 1)
                self._refresh_recipe_select()
                self._after_edit(rebuild_params=False, rebuild_recipe=True)

        self._push_modal(ConfirmModal("Remove model recipe", f"Remove '{label}' from this profile?", danger=True), cb)

    def _on_reset_recipe_pressed(self) -> None:
        recipe = self._current_recipe()
        if recipe is None:
            return
        recipe.overrides = {}
        self._after_edit(rebuild_params=False, rebuild_recipe=True)
        self._notify("Recipe overrides cleared.")

    def _refresh_cli_controls(self) -> None:
        prof = self._working_profile
        if prof is None:
            return
        lazy_text = "Follow config" if prof.lazy is None else ("Force on" if prof.lazy else "Force off")
        py = prof.python_exe or "auto"
        extra = shlex.join(prof.extra_cli) if prof.extra_cli else "(none)"
        self.query_one("#cli-port", Button).label = f"Port: {prof.port}"
        self.query_one("#cli-lazy", Button).label = f"Lazy: {lazy_text}"
        self.query_one("#cli-mock", Button).label = f"Mock engine: {'On' if prof.mock_engine else 'Off'}"
        self.query_one("#cli-python", Button).label = f"Python: {_short(py, 40)}"
        self.query_one("#cli-api-key", Button).label = f"API key: {'set (CLI only)' if prof.api_key else '(not set)'}"
        self.query_one("#cli-extra", Button).label = f"Extra: {_short(extra, 60)}"

    def _edit_cli_port(self) -> None:
        prof = self._working_profile
        if prof is None:
            return

        def cb(text: str | None) -> None:
            if text is not None and self._working_profile is not None:
                self._working_profile.port = int(text.strip())
                self._after_edit(rebuild_params=True, rebuild_recipe=False)

        self._push_modal(
            TextPromptModal("Server port", label="Port (1-65535)", initial=str(prof.port), validate=_validate_port_text),
            cb,
        )

    def _edit_cli_lazy(self) -> None:
        if self._working_profile is None:
            return

        def cb(choice: Any) -> None:
            if choice is None or self._working_profile is None:
                return
            self._working_profile.lazy = {"follow": None, "on": True, "off": False}.get(str(choice))
            self._working_profile.server.pop("lazy", None)
            self._after_edit(rebuild_params=True, rebuild_recipe=False)

        self._push_modal(
            ChoiceModal("Lazy loading", [("follow", "Follow config"), ("on", "Force on"), ("off", "Force off")]),
            cb,
        )

    def _edit_cli_mock(self) -> None:
        if self._working_profile is None:
            return
        self._working_profile.mock_engine = not self._working_profile.mock_engine
        self._working_profile.server.pop("mock-engine", None)
        self._after_edit(rebuild_params=True, rebuild_recipe=False)

    def _edit_cli_python(self) -> None:
        prof = self._working_profile
        if prof is None:
            return

        def cb(text: str | None) -> None:
            if text is not None and self._working_profile is not None:
                self._working_profile.python_exe = text.strip()
                self._after_edit(rebuild_params=False, rebuild_recipe=False)

        self._push_modal(
            TextPromptModal("Python executable", label="Blank uses the Basalt venv default", initial=prof.python_exe),
            cb,
        )

    def _edit_cli_api_key(self) -> None:
        prof = self._working_profile
        if prof is None:
            return

        def cb(text: str | None) -> None:
            if text is not None and self._working_profile is not None:
                self._working_profile.api_key = text.strip()
                self._after_edit(rebuild_params=False, rebuild_recipe=False)

        self._push_modal(
            TextPromptModal("API key (CLI only)", label="Passed via --api-key on the command line, never in config JSON", initial=prof.api_key),
            cb,
        )

    def _edit_cli_extra(self) -> None:
        prof = self._working_profile
        if prof is None:
            return

        def validate(text: str) -> str | None:
            try:
                shlex.split(text, posix=True)
            except ValueError as exc:
                self._notify(f"Invalid extra_cli quoting: {exc}")
                return f"Invalid quoting: {clean_error_message(exc, 70)}"
            return None

        def cb(text: str | None) -> None:
            if text is None or self._working_profile is None:
                return
            try:
                tokens = shlex.split(text, posix=True)
            except ValueError as exc:
                self._notify(f"Invalid extra_cli quoting: {exc}")
                return
            self._working_profile.extra_cli = list(tokens)
            self._after_edit(rebuild_params=False, rebuild_recipe=False)

        self._push_modal(
            TextPromptModal(
                "Extra CLI arguments",
                label="Shell-style arguments appended to the launch command",
                initial=shlex.join(prof.extra_cli),
                validate=validate,
            ),
            cb,
        )

    # ------------------------------------------------------------------
    # Validation and previews (pure Python, synchronous on UI thread)
    # ------------------------------------------------------------------

    def _preview_config_path(self, prof: EnvironmentProfile) -> Path:
        pid = prof.id or slugify(prof.name)
        try:
            return Path(paths.environments_dir()) / f"{pid}.json"
        except Exception:
            return Path(self.app.root) / f"{pid}.json"

    def _refresh_header(self) -> None:
        title = self.query_one("#working-title", Static)
        p = self._working_profile
        if p is None:
            title.update("(no profile selected)")
            return
        star = " *" if self._is_profile_dirty(p.id) else ""
        title.update(f"{p.name}{star} (port {p.port})")

    def _refresh_preview_and_validation(self) -> None:
        box = self.query_one("#validation-box", Static)
        err_box = self.query_one("#validation-errors", Static)
        cmd_view = self.query_one("#cmd-preview", Static)
        cfg_view = self.query_one("#config-preview", Static)
        self.query_one("#config-check-result", Static).update(self._last_config_check or "config check: not run")
        self.query_one("#start-status", Static).update(self._start_status)

        prof = self._working_profile
        if prof is None:
            box.update("No profile selected.")
            err_box.update("")
            cmd_view.update("")
            cfg_view.update("")
            return

        try:
            flags = self._flag_catalog()
            errors = list(validate_profile(prof, flags))
        except Exception as exc:
            errors = [f"Validation could not run: {clean_error_message(exc, 100)}"]
        self._validation_errors = errors

        headline = f"Rules check: {len(errors)} issue(s)" if errors else "Rules check: OK"
        box_lines = [headline]
        eng = prof.engine or {}
        for r in prof.models[:4]:
            ov = r.overrides or {}
            ctx = ov.get("max-context", eng.get("max-context"))
            kv = ov.get("kv", eng.get("kv"))
            gpu = ov.get("gpu", eng.get("gpu"))
            ctx_s = str(ctx) if ctx is not None else "def"
            kv_s = str(kv) if kv is not None else "def"
            gpu_s = str(gpu) if gpu is not None else "def"
            label = r.alias or Path(r.model).name or "model"
            box_lines.append(f"{label}: ctx={ctx_s} kv={kv_s} gpu={gpu_s}")
        if len(prof.models) > 4:
            box_lines.append(f"... and {len(prof.models) - 4} more model(s)")
        box.update("\n".join(box_lines))

        err_lines: list[str] = []
        if errors:
            err_lines.extend(f"- {e}" for e in errors[:4])
        if self._last_config_check_ok is False and self._last_config_check:
            for line in self._last_config_check.splitlines():
                if line.strip() and line not in err_lines:
                    err_lines.append(line)
        if err_lines:
            err_box.update("\n".join(err_lines[:6]))
            err_box.set_class(False, "rules-ok")
        else:
            err_box.update(self._last_config_check if self._last_config_check else "Run Check config for binary validation")
            err_box.set_class(True, "rules-ok")

        base_dir = Path(prof.basalt_root) if prof.basalt_root else Path(self.app.root)
        cfg_path = self._preview_config_path(prof)
        try:
            cmd = build_launch_command(prof, cfg_path, base_dir, port=prof.port)
            cl = list(cmd)
            lines_cmd: list[str] = []
            head_parts: list[str] = []
            i_c = 0
            while i_c < len(cl) and not str(cl[i_c]).startswith("--"):
                head_parts.append(str(cl[i_c]))
                i_c += 1
            if head_parts:
                lines_cmd.append(subprocess.list2cmdline(head_parts))
            while i_c < len(cl):
                tok = str(cl[i_c])
                pair = [tok]
                if tok.startswith("--") and i_c + 1 < len(cl) and not str(cl[i_c + 1]).startswith("--"):
                    pair.append(str(cl[i_c + 1]))
                    i_c += 2
                else:
                    i_c += 1
                lines_cmd.append("  " + subprocess.list2cmdline(pair))
            cmd_text = "\n".join(lines_cmd)
        except Exception as exc:
            cmd_text = f"Could not build launch command: {clean_error_message(exc)}"
        try:
            cfg_text = json.dumps(self._config_for_preview(prof), indent=2, ensure_ascii=True)
        except Exception as exc:
            cfg_text = f"Could not build config: {clean_error_message(exc)}"
        cmd_view.update(cmd_text)
        cfg_view.update(cfg_text)

    def _refresh_all_panels(self) -> None:
        self._refresh_header()
        self._sync_family_bar()
        self._refresh_recipe_select()
        self._rebuild_params_table()
        self._rebuild_recipe_table()
        self._refresh_cli_controls()
        self._refresh_preview_and_validation()
        self._refresh_profile_options(self._active_profile_id)

    def _sync_param_help(self, key: str | None = None) -> None:
        try:
            import textwrap as _tw
            w = self.query_one("#param-help", Static)
            k = key
            if k is None and self._param_row_keys:
                table = self.query_one("#params-table", DataTable)
                row = max(0, min(len(self._param_row_keys) - 1, table.cursor_row or 0))
                k = self._param_row_keys[row]
            hmap = getattr(self, "_param_help_map", {}) or {}
            txt = hmap.get(k or "", "") or "Select a row and press Enter to edit. Clear removes an override."
            w.update("\n".join(_tw.wrap(str(txt), width=95)[:2]))
        except Exception:
            pass

    def on_data_table_row_highlighted(self, event: Any) -> None:
        try:
            if getattr(event.data_table, "id", None) == "params-table" and event.row_key is not None and event.row_key.value is not None:
                self._sync_param_help(str(event.row_key.value))
        except Exception:
            pass

    def _after_edit(self, rebuild_params: bool = True, rebuild_recipe: bool = False) -> None:
        self._refresh_header()
        if rebuild_params and self._layer in ("server", "engine"):
            self._rebuild_params_table()
        if rebuild_recipe and self._layer == "models":
            self._rebuild_recipe_table()
        self._refresh_cli_controls()
        self._refresh_preview_and_validation()
        self._refresh_profile_options(self._active_profile_id)

    # ------------------------------------------------------------------
    # Profile CRUD
    # ------------------------------------------------------------------

    def save_profile(self, profile: EnvironmentProfile | None = None) -> None:
        target = profile or self._working_profile
        if target is None:
            return
        snapshot = _clone_profile(target)
        if not snapshot.id:
            snapshot.id = slugify(snapshot.name)
        else:
            snapshot.id = slugify(snapshot.id)
        if snapshot.only_changed:
            try:
                prune_profile_defaults(snapshot, self._flag_catalog())
            except Exception:
                pass
        target.id = snapshot.id
        prev_active = self._active_profile_id

        def job() -> None:
            try:
                store = self.app.profile_store
                store.save(snapshot)
                profs = list(store.list(seed=False))
            except Exception as exc:
                self._call_ui(self._notify, f"Save failed: {clean_error_message(exc)}")
                return
            self._call_ui(self._finish_save, profs, snapshot.id, prev_active)

        self.run_worker(job, thread=True)

    def _finish_save(self, profs: list[EnvironmentProfile], saved_id: str, prev_active: str | None) -> None:
        if prev_active and prev_active != saved_id and prev_active not in {p.id for p in profs}:
            self._drafts.pop(prev_active, None)
        prefer = saved_id if self._active_profile_id in (None, prev_active) else self._active_profile_id
        self._active_profile_id = None
        self._apply_profile_list(profs, prefer_id=prefer, preserve_drafts=True, force_ids={saved_id})
        self._notify(f"Saved profile '{saved_id}'.")

    def _default_config_path(self) -> Path:
        try:
            cur_id = getattr(self.app, "current_instance_id", None)
            inst = self.app.supervisor.get_instance(cur_id)
            cfg = getattr(inst.info, "config_path", "")
            if cfg:
                return Path(cfg)
        except Exception:
            pass
        return Path(self.app.root) / "basalt_config.json"

    def _prompt_new_profile(self) -> None:
        cfg_path = self._default_config_path()

        def cb(name: str | None) -> None:
            clean = (name or "").strip()
            if not clean:
                return

            def job() -> None:
                try:
                    store = self.app.profile_store
                    fam_id = ""
                    cur_filter = (self._profile_family_filter or "").strip()
                    if cur_filter and cur_filter != "all":
                        fam_id = cur_filter
                    elif self._working_profile is not None and (self._working_profile.family_id or "").strip():
                        fam_id = self._working_profile.family_id.strip()
                    else:
                        try:
                            cat0 = self.app.family_catalog_for(Path(self.app.root))
                            raw0 = load_jsonc(cfg_path)
                            for e0 in (raw0.get("models") or []):
                                if isinstance(e0, dict) and e0.get("model") and "base" not in e0:
                                    mp0 = Path(str(e0["model"]))
                                    mp0 = mp0 if mp0.is_absolute() else (cfg_path.parent / mp0)
                                    m0 = cat0.inspect_model(str(mp0))
                                    if getattr(m0, "family_id", ""):
                                        fam_id = str(m0.family_id)
                                        break
                        except Exception:
                            fam_id = ""
                    if fam_id:
                        cat = self.app.family_catalog_for(Path(self.app.root))
                        prof = build_family_profile(clean, fam_id, cfg_path, catalog=cat)
                    else:
                        prof = store.profile_from_config(clean, cfg_path)
                        prof.only_changed = True
                    base_id = prof.id or slugify(clean)
                    cand = base_id
                    seq = 2
                    while store.get(cand) is not None:
                        cand = f"{base_id}-{seq}"
                        seq += 1
                    prof.id = cand
                    store.save(prof)
                    profs = list(store.list(seed=False))
                except Exception as exc:
                    self._call_ui(self._notify, f"New profile failed: {clean_error_message(exc)}")
                    return
                self._call_ui(self._finish_create_profile, profs, prof.id, "Created")

            self.run_worker(job, thread=True)

        self._push_modal(
            TextPromptModal(
                "New profile from current config",
                label=f"Base config: {cfg_path}",
                initial="New profile",
                validate=lambda s: None if s.strip() else "Name must not be empty.",
            ),
            cb,
        )

    def _finish_create_profile(self, profs: list[EnvironmentProfile], selected_id: str, verb: str) -> None:
        self._active_profile_id = None
        self._apply_profile_list(profs, prefer_id=selected_id, preserve_drafts=True, force_ids={selected_id})
        self._notify(f"{verb} profile '{selected_id}'.")

    def _prompt_rename_profile(self) -> None:
        prof = self._working_profile
        if prof is None:
            return
        pid = prof.id

        def cb(name: str | None) -> None:
            clean = (name or "").strip()
            draft = self._drafts.get(pid)
            if not clean or draft is None:
                return
            draft.name = clean
            if self._active_profile_id == pid:
                self._working_profile = draft
                self._after_edit(rebuild_params=False, rebuild_recipe=False)
            self._refresh_profile_options(self._active_profile_id)
            self._notify("Renamed draft; press Save to persist.")

        self._push_modal(
            TextPromptModal(
                "Rename profile",
                label="Profile id stays unchanged",
                initial=prof.name,
                validate=lambda s: None if s.strip() else "Name must not be empty.",
            ),
            cb,
        )

    def duplicate_profile(self, new_name: str | None = None) -> None:
        cur = self._working_profile
        if cur is None:
            return
        if not cur.id:
            self.save_profile()
            return
        if new_name is None:
            self._push_modal(
                TextPromptModal("Clone profile", initial=f"{cur.name} copy", validate=lambda s: None if s.strip() else "Name must not be empty."),
                lambda name: self.duplicate_profile(name) if name else None,
            )
            return
        clean = new_name.strip()
        if not clean:
            return
        source_id = cur.id

        def job() -> None:
            try:
                store = self.app.profile_store
                dup = store.duplicate(source_id, clean)
                profs = list(store.list(seed=False))
            except Exception as exc:
                self._call_ui(self._notify, f"Clone failed: {clean_error_message(exc)}")
                return
            self._call_ui(self._finish_create_profile, profs, dup.id, "Cloned")

        self.run_worker(job, thread=True)

    def delete_profile(self, confirmed: bool = False) -> None:
        cur = self._working_profile
        if cur is None:
            return
        if not confirmed:
            warn = " (builtin profile)" if cur.builtin else ""
            self._push_modal(
                ConfirmModal(
                    "Delete profile",
                    f"Delete profile '{cur.name}'{warn}? This removes its profile file.",
                    confirm_label="Delete",
                    danger=True,
                ),
                lambda ok: self.delete_profile(confirmed=True) if ok else None,
            )
            return
        pid = cur.id
        remaining = [p.id for p in self._profiles if p.id != pid]
        fallback = remaining[0] if remaining else None

        def job() -> None:
            try:
                store = self.app.profile_store
                store.delete(pid)
                profs = list(store.list(seed=False))
            except Exception as exc:
                self._call_ui(self._notify, f"Delete failed: {clean_error_message(exc)}")
                return
            self._call_ui(self._finish_delete, profs, pid, fallback)

        self.run_worker(job, thread=True)

    def _finish_delete(self, profs: list[EnvironmentProfile], deleted_id: str, fallback: str | None) -> None:
        self._drafts.pop(deleted_id, None)
        self._active_profile_id = None
        self._working_profile = None
        prefer = fallback if fallback in {p.id for p in profs} else (profs[0].id if profs else None)
        self._apply_profile_list(profs, prefer_id=prefer, preserve_drafts=True)
        self._notify(f"Deleted profile '{deleted_id}'.")

    def _prompt_import(self) -> None:
        def cb(text: str | None) -> None:
            raw = (text or "").strip().strip('"')
            if not raw:
                return
            path = Path(raw).expanduser()

            def job() -> None:
                try:
                    store = self.app.profile_store
                    prof = store.import_file(path)
                    profs = list(store.list(seed=False))
                except Exception as exc:
                    self._call_ui(self._notify, f"Import failed: {clean_error_message(exc)}")
                    return
                self._call_ui(self._finish_create_profile, profs, prof.id, "Imported")

            self.run_worker(job, thread=True)

        self._push_modal(TextPromptModal("Import profile", label="Path to profile JSON or JSONC file"), cb)

    def _prompt_export(self) -> None:
        cur = self._working_profile
        if cur is None or not cur.id:
            return
        pid = cur.id
        initial = str(Path(self.app.root) / f"{pid}.json")

        def cb(text: str | None) -> None:
            raw = (text or "").strip().strip('"')
            if not raw:
                return
            path = Path(raw).expanduser()

            def job() -> None:
                try:
                    dest = self.app.profile_store.export_file(pid, path)
                except Exception as exc:
                    self._call_ui(self._notify, f"Export failed: {clean_error_message(exc)}")
                    return
                self._call_ui(self._notify, f"Exported profile to {dest.name}")

            self.run_worker(job, thread=True)

        self._push_modal(TextPromptModal("Export profile", label="Destination JSON path", initial=initial), cb)

    # ------------------------------------------------------------------
    # Config check, Start, Apply
    # ------------------------------------------------------------------

    def check_config(self, in_thread: bool = True) -> None:
        prof = self._working_profile
        if prof is None:
            return
        snapshot = _clone_profile(prof)
        self._last_config_check = "config check: running..."
        self._last_config_check_ok = None
        self._refresh_preview_and_validation()
        if in_thread:
            self.run_worker(lambda: self._config_check_job(snapshot), thread=True)
        else:
            self._config_check_job(snapshot)

    def _config_for_preview(self, profile: EnvironmentProfile) -> dict[str, Any]:
        if (profile.family_id or "").strip():
            root = Path(profile.basalt_root) if profile.basalt_root else Path(self.app.root)
            base_cfg_path = root / "basalt_config.json"
            base_cfg: dict[str, Any] = {}
            if base_cfg_path.is_file():
                try:
                    loaded = load_jsonc(base_cfg_path)
                    if isinstance(loaded, dict):
                        base_cfg = loaded
                except Exception:
                    base_cfg = {}
            if base_cfg.get("models"):
                cat = None
                try:
                    cat = self.app.family_catalog_for(root)
                except Exception:
                    cat = None
                flags = None
                try:
                    flags = self._flag_catalog()
                except Exception:
                    flags = None
                return merge_profile_into_config(
                    profile,
                    base_cfg,
                    config_dir=base_cfg_path.parent,
                    flags=flags,
                    catalog=cat,
                )
            return build_config(profile, base_dir=root)
        return build_config(profile)

    def _config_check_job(self, profile: EnvironmentProfile) -> None:
        root = Path(profile.basalt_root) if profile.basalt_root else Path(self.app.root)
        summary = ""
        ok = False
        try:
            with tempfile.TemporaryDirectory(prefix="bl-check-") as tmp:
                cfg_path = Path(tmp) / "basalt_config.json"
                cfg = self._config_for_preview(profile)
                cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=True), encoding="utf-8")
                res = run_config_check(root, cfg_path)
                data = getattr(res, "data", None)
                errors_list = data.get("errors") if isinstance(data, dict) else None
                data_ok = data.get("ok") if isinstance(data, dict) else None
                if getattr(res, "ok", False) and data_ok is not False:
                    ok = True
                    summary = "config check: OK"
                elif isinstance(errors_list, list) and errors_list:
                    lines = ["config check: FAILED"]
                    for item in errors_list[:12]:
                        if isinstance(item, dict):
                            lines.append(f"{item.get('path', '?')}: {item.get('message', '')}")
                        else:
                            lines.append(str(item))
                    summary = "\n".join(lines)
                else:
                    summary = f"config check: FAILED - {clean_error_message(getattr(res, 'message', '') or 'check failed', 140)}"

                if profile.extra_cli:
                    try:
                        dres = run_doctor(root, cfg_path, extra_args=list(profile.extra_cli), timeout=30)
                        ddata = dres.data if isinstance(dres.data, dict) else {}
                        arg_errors: list[str] = []
                        for chk in ddata.get("checks") or []:
                            if not isinstance(chk, dict):
                                continue
                            label = f"{chk.get('id') or ''} {chk.get('name') or ''}".lower()
                            status = str(chk.get("status") or "").lower()
                            failed = chk.get("ok") is False or status in ("fail", "failed", "error")
                            if "argument" in label and failed:
                                msg = chk.get("summary") or chk.get("message") or chk.get("detail") or "argument check failed"
                                arg_errors.append(f"extra_cli: {_short(msg, 120)}")
                        if arg_errors:
                            ok = False
                            summary += "\n" + "\n".join(arg_errors[:4])
                        elif not getattr(dres, "ok", True):
                            summary += f"\nextra_cli check failed: {clean_error_message(getattr(dres, 'message', ''), 90)}"
                    except Exception as exc:
                        summary += f"\nextra_cli check error: {clean_error_message(exc, 90)}"
        except Exception as exc:
            ok = False
            summary = f"config check: FAILED - {clean_error_message(exc, 140)}"
        self._call_ui(self._set_config_check_result, summary, ok)

    def _set_config_check_result(self, summary: str, ok: bool) -> None:
        if self._unmounted:
            return
        self._last_config_check = summary
        self._last_config_check_ok = ok
        self._refresh_preview_and_validation()

    def start_profile(self, profile: EnvironmentProfile | None = None, in_thread: bool = True) -> bool:
        target = profile if profile is not None else self._working_profile
        if target is None:
            return False
        snapshot = _clone_profile(target)
        if not snapshot.id:
            snapshot.id = slugify(snapshot.name)
        try:
            errors = list(validate_profile(snapshot, self._flag_catalog()))
        except Exception as exc:
            errors = [f"Validation failed: {clean_error_message(exc)}"]
        self._validation_errors = errors
        if errors:
            self._start_status = f"Start blocked: {len(errors)} validation issue(s)"
            self._refresh_preview_and_validation()
            self.query_one("#validation-errors", Static).update("\n".join(f"- {e}" for e in errors[:4]))
            self._notify("Fix validation errors before starting")
            return False
        if self._start_in_progress:
            self._notify("Start already in progress.")
            return False

        self._start_in_progress = True
        self._start_status = f"Starting {snapshot.name} on port {snapshot.port}..."
        self._refresh_preview_and_validation()
        if in_thread:
            self.run_worker(lambda: self._start_worker(snapshot), thread=True)
        else:
            self._start_worker(snapshot)
        return True

    def _start_worker(self, profile_snapshot: EnvironmentProfile) -> None:
        snapshot = _clone_profile(profile_snapshot)
        inst: Any = None
        try:
            try:
                self.app.profile_store.save(snapshot)
            except Exception:
                pass
            sup = self.app.supervisor
            try:
                for info in sup.list_instances():
                    if snapshot.id and getattr(info, "profile_id", "") == snapshot.id:
                        inst = sup.get_instance(info.instance_id)
                        break
            except Exception:
                inst = None

            if inst is None:
                try:
                    cur_id = getattr(self.app, "current_instance_id", None)
                    cand = sup.get_instance(cur_id)
                    status = str(getattr(cand.info, "status", "") or "").lower()
                    if status in ("stopped", "exited", ""):
                        inst = cand
                except Exception:
                    inst = None

            if inst is None:
                inst = sup.create_instance(name=snapshot.name, profile=snapshot, port=snapshot.port)

            inst.info.profile_id = snapshot.id
            inst.info.port = int(snapshot.port)
            res = inst.start(profile=snapshot, mock=bool(snapshot.mock_engine), detach=False)
            ok = bool(getattr(res, "ok", False))
            message = str(getattr(res, "message", "") or ("Started." if ok else "Start failed."))
            iid = str(getattr(inst.info, "instance_id", ""))
            log_file = str(getattr(inst.info, "log_file", "") or "")
            data = getattr(res, "data", None)
            if not log_file and isinstance(data, dict):
                log_file = str(data.get("log_file") or data.get("log") or "")
        except Exception as exc:
            ok = False
            message = str(exc) or clean_error_message(exc)
            iid = str(getattr(inst.info, "instance_id", "") or "") if inst is not None else ""
            log_file = str(getattr(inst.info, "log_file", "") or "") if inst is not None else ""
        self._call_ui(self._finish_start, iid, ok, message, log_file, snapshot)

    def _finish_start(self, instance_id: str, ok: bool, message: str, log_file: str, snapshot: EnvironmentProfile) -> None:
        self._start_in_progress = False
        if ok and instance_id:
            try:
                self.app.switch_instance(instance_id)
            except Exception as exc:
                self._notify(f"Started, but switch failed: {clean_error_message(exc)}")
            self._start_status = f"Started on port {snapshot.port}"
            if self._working_profile is not None and self._working_profile.id == snapshot.id:
                self._stored_snapshots[snapshot.id] = _clone_profile(snapshot)
            self._notify(f"Started on port {snapshot.port}")
            self._refresh_all_panels()
        else:
            self._start_status = f"Start failed on port {snapshot.port}"
            self._refresh_preview_and_validation()
            self._notify("Start failed (see details)")
            if not self._unmounted:
                try:
                    self.app.push_screen(StartupErrorModal(message, log_file))
                except Exception:
                    pass

    def apply_to_config(self, confirmed: bool = False) -> None:
        prof = self._working_profile
        if prof is None:
            return
        target = Path(self.app.root) / "basalt_config.json"
        is_family = bool((prof.family_id or "").strip())
        if not confirmed:
            if is_family:
                msg = (
                    f"Merge family '{prof.family_id}' parameters from '{prof.name}' into {target}?\n"
                    "Other model families and config port stay unchanged. The existing file is backed up as "
                    ".prev.json. Restart Basalt after applying."
                )
            else:
                msg = (
                    f"Write '{prof.name}' to {target}?\n"
                    "The existing file is backed up as .prev.json. Restart Basalt after applying."
                )
            self._push_modal(
                ConfirmModal("Apply to config file", msg, confirm_label="Apply", danger=True),
                lambda ok: self.apply_to_config(confirmed=True) if ok else None,
            )
            return
        snapshot = _clone_profile(prof)

        def job() -> None:
            try:
                if is_family:
                    base_cfg = load_jsonc(target) if target.is_file() else {}
                    flags = None
                    try:
                        flags = self._flag_catalog()
                    except Exception:
                        flags = None
                    cat = None
                    try:
                        cat = self.app.family_catalog_for(target.parent if (target.parent / "docs").is_dir() else Path(self.app.root))
                    except Exception:
                        cat = None
                    cfg = merge_profile_into_config(
                        snapshot,
                        base_cfg if isinstance(base_cfg, dict) else {},
                        config_dir=target.parent,
                        flags=flags,
                        catalog=cat,
                    )
                else:
                    cfg = build_config(snapshot, base_dir=target.parent)
                bak = save_json_with_backup(target, cfg, backup=True)
            except Exception as exc:
                self._call_ui(self._notify, f"Apply failed: {clean_error_message(exc)}")
                return
            backup_name = Path(bak).name if bak is not None else target.with_name(target.stem + ".prev.json").name
            self._call_ui(self._notify, f"Applied to {target.name}; backup: {backup_name}")

        self.run_worker(job, thread=True)

    # ------------------------------------------------------------------
    # Event dispatch and small actions
    # ------------------------------------------------------------------

    def toggle_preview(self) -> None:
        if self._is_compact:
            self._compact_show_preview = not self._compact_show_preview
            self._refresh_preview_and_validation()
            self._apply_responsive(self.size.width or self.app.size.width)
            self.call_after_refresh(self.focus_default)
        else:
            try:
                self.query_one("#preview-tabs").focus()
            except Exception:
                pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        handlers: dict[str, Callable[[], Any]] = {
            "btn-prof-new": self._prompt_new_profile,
            "btn-prof-save": self.save_profile,
            "btn-prof-dup": self.duplicate_profile,
            "btn-prof-del": self.delete_profile,
            "btn-prof-import": self._prompt_import,
            "btn-prof-export": self._prompt_export,
            "btn-compact-new": self._prompt_new_profile,
            "btn-compact-save": self.save_profile,
            "btn-compact-del": self.delete_profile,
            "btn-add-model-recipe": self._on_add_recipe_pressed,
            "btn-remove-recipe": self._on_remove_recipe_pressed,
            "btn-reset-recipe": self._on_reset_recipe_pressed,
            "cli-port": self._edit_cli_port,
            "cli-lazy": self._edit_cli_lazy,
            "cli-mock": self._edit_cli_mock,
            "cli-python": self._edit_cli_python,
            "cli-api-key": self._edit_cli_api_key,
            "cli-extra": self._edit_cli_extra,
            "btn-config-check": self.check_config,
            "btn-start-profile": self.start_profile,
            "btn-apply-config": self.apply_to_config,
            "btn-toggle-preview": self.toggle_preview,
            "btn-family-models": self.jump_to_family_models,
        }
        fn = handlers.get(bid)
        if fn is not None:
            event.stop()
            fn()
