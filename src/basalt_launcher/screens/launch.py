"""Launch & Profiles management view for Basalt Launcher."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import (
    Button,
    ContentSwitcher,
    DataTable,
    Input,
    Label,
    OptionList,
    Select,
    Static,
    Tab,
    Tabs,
)
from textual.widgets.option_list import Option

from basalt_launcher.config_io import save_json_with_backup
from basalt_launcher.doctor import run_config_check
from basalt_launcher.modals import (
    ChoiceModal,
    ConfirmModal,
    FormField,
    FormModal,
    KeyValueEditModal,
    TextPromptModal,
)
from basalt_launcher.profiles import (
    build_config,
    build_launch_command,
    slugify,
    validate_profile,
)
from basalt_launcher.types import (
    ConfigError,
    EnvironmentProfile,
    FlagSpec,
    ModelRecipe,
)

_ENGINE_NOTE = (
    "Shared engine defaults apply to all models; engine flags a model lacks "
    "are skipped at engine scope (not in model entries)."
)
_SERVER_NOTE = (
    "Server settings apply to the Basalt server process; overrides here take "
    "precedence over catalog defaults."
)
_EXTRA_WARNING = "WARNING: extra_cli flags override matching settings for ALL models globally."
_TAB_TO_LAYER = {
    "layer-server": "server",
    "layer-engine": "engine",
    "layer-models": "models",
    "layer-cli": "cli",
}
_LAYER_TO_TAB = {v: k for k, v in _TAB_TO_LAYER.items()}


def _clone_profile(profile: EnvironmentProfile) -> EnvironmentProfile:
    return EnvironmentProfile.from_dict(profile.to_dict())


def _fmt_val(value: Any) -> str:
    if value is None:
        return "(unset)"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def _short_help(text: str, limit: int = 48) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: max(0, limit - 3)] + "..."


def _validate_port_text(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw.isdigit():
        return "Enter a whole port number between 1 and 65535."
    val = int(raw)
    if not (1 <= val <= 65535):
        return "Port must be between 1 and 65535."
    return None


class LaunchView(Widget):
    """Profile list, layered parameter editor, and live launch/config preview."""

    DEFAULT_CSS = """
    .launch-view {
        height: 1fr;
        width: 1fr;
        layout: vertical;
    }
    .launch-view #launch-body {
        height: 1fr;
        width: 1fr;
        layout: horizontal;
    }
    .launch-view #profiles-pane {
        width: 28;
        min-width: 24;
        height: 1fr;
        border: round $primary 40%;
        background: $surface;
        padding: 0 1;
    }
    .launch-view #editor-pane {
        width: 2fr;
        height: 1fr;
        min-width: 42;
        border: round $primary 40%;
        background: $surface;
        margin-left: 1;
    }
    .launch-view #preview-pane {
        width: 2fr;
        height: 1fr;
        min-width: 38;
        border: round $primary 40%;
        background: $surface;
        margin-left: 1;
        padding: 0 1;
    }
    .launch-view .pane-title {
        height: 1;
        text-style: bold;
        color: $primary;
    }
    .launch-view #profile-list {
        height: 1fr;
        min-height: 4;
        margin: 0 0 1 0;
    }
    .launch-view .btn-stack {
        height: auto;
        layout: vertical;
    }
    .launch-view Button.launch-btn {
        height: 1;
        min-width: 0;
        width: 1fr;
        border: none;
        margin: 0;
        padding: 0 1;
    }
    .launch-view #layer-tabs {
        height: 3;
    }
    .launch-view #editor-switcher {
        height: 1fr;
        width: 1fr;
    }
    .launch-view #layer-note {
        height: auto;
        max-height: 4;
        color: $text-muted;
        padding: 0 1;
    }
    .launch-view #param-filter, .launch-view #recipe-filter {
        height: 3;
        margin: 0 1;
    }
    .launch-view #params-table, .launch-view #recipe-params-table {
        height: 1fr;
        margin: 0 1 1 1;
    }
    .launch-view #recipe-select-row {
        height: 3;
        padding: 0 1;
    }
    .launch-view #recipe-select {
        width: 1fr;
        height: 3;
    }
    .launch-view #recipe-actions {
        height: 1;
        layout: horizontal;
    }
    .launch-view #recipe-actions Button {
        width: 1fr;
        min-width: 0;
    }
    .launch-view .cli-row {
        height: 3;
        padding: 0 1;
    }
    .launch-view .cli-caption {
        height: 1;
        color: $text-muted;
    }
    .launch-view .cli-btn {
        height: 2;
        min-width: 0;
        width: 1fr;
        margin: 0;
        padding: 0 1;
        border: none;
        background: $boost;
    }
    .launch-view #cli-extra-warning {
        height: auto;
        color: $warning;
        padding: 1;
    }
    .launch-view #validation-box {
        height: auto;
        max-height: 6;
        padding: 0 0;
    }
    .launch-view #validation-errors {
        height: auto;
        max-height: 8;
    }
    .launch-view #validation-errors.rules-ok {
        color: $success;
    }
    .launch-view #validation-errors.rules-bad {
        color: $error;
    }
    .launch-view #config-check-result, .launch-view #start-status {
        height: auto;
        max-height: 5;
        color: $text-muted;
    }
    .launch-view .preview-block {
        height: 1fr;
        min-height: 4;
    }
    .launch-view .preview-scroll {
        height: 1fr;
        border: round $boost;
    }
    .launch-view #cmd-preview, .launch-view #config-preview {
        width: 1fr;
        height: auto;
    }
    .launch-view #preview-actions {
        height: auto;
        layout: vertical;
    }
    .launch-view.compact #launch-body {
        overflow-x: auto;
    }
    .launch-view.compact #profiles-pane {
        width: 26;
    }
    .launch-view.compact #editor-pane {
        width: 58;
    }
    .launch-view.compact #preview-pane {
        width: 54;
    }
    """

    BINDINGS = [
        Binding("f2", "save_profile", "Save profile"),
        Binding("ctrl+s", "save_profile", "Save profile", priority=False),
    ]

    def __init__(self, **kwargs: Any) -> None:
        existing = str(kwargs.get("classes") or "").strip()
        kwargs["classes"] = f"{existing} launch-view".strip()
        super().__init__(**kwargs)
        self._profiles: list[EnvironmentProfile] = []
        self._stored_snapshots: dict[str, EnvironmentProfile] = {}
        self._drafts: dict[str, EnvironmentProfile] = {}
        self._working_profile: EnvironmentProfile | None = None
        self._active_profile_id: str | None = None
        self._recipe_index: int = 0
        self._param_layer: str = "server"
        self._loading_list: bool = False
        self._building_table: bool = False
        self._last_config_check: str = ""
        self._start_status: str = ""
        self._validation_errors: list[str] = []
        self._start_in_progress: bool = False
        self._loading_recipe_select: bool = False
        self._queued_tab_syncs: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="launch-body"):
            with Vertical(id="profiles-pane"):
                yield Static("Environment Profiles", classes="pane-title", markup=False)
                yield OptionList(id="profile-list")
                with Vertical(classes="btn-stack"):
                    yield Button("New from cfg", id="btn-prof-new", classes="launch-btn", compact=True)
                    yield Button("Save", id="btn-prof-save", classes="launch-btn", compact=True, variant="primary")
                    yield Button("Duplicate", id="btn-prof-dup", classes="launch-btn", compact=True)
                    yield Button("Delete", id="btn-prof-del", classes="launch-btn", compact=True)
                    yield Button("Import", id="btn-prof-import", classes="launch-btn", compact=True)
                    yield Button("Export", id="btn-prof-export", classes="launch-btn", compact=True)
            with Vertical(id="editor-pane"):
                yield Static("Profile: (none)", classes="pane-title", id="working-title", markup=False)
                yield Tabs(
                    Tab("Server", id="layer-server"),
                    Tab("Engine shared", id="layer-engine"),
                    Tab("Model entries", id="layer-models"),
                    Tab("Process / CLI", id="layer-cli"),
                    id="layer-tabs",
                )
                with ContentSwitcher(initial="pane-params", id="editor-switcher"):
                    with Vertical(id="pane-params"):
                        yield Static(_SERVER_NOTE, id="layer-note", markup=False)
                        yield Input(placeholder="Search settings (key or description)", id="param-filter")
                        yield DataTable(id="params-table")
                    with Vertical(id="pane-models"):
                        with Vertical(id="recipe-select-row"):
                            yield Select([("(loading models)", "0")], value="0", allow_blank=False, id="recipe-select")
                        with Horizontal(id="recipe-actions"):
                            yield Button("Add from family", id="btn-add-model-recipe", compact=True, classes="launch-btn")
                            yield Button("Remove model", id="btn-remove-recipe", compact=True, classes="launch-btn")
                            yield Button("Reset entry", id="btn-reset-recipe", compact=True, classes="launch-btn")
                        yield Input(placeholder="Filter model parameters", id="recipe-filter")
                        yield DataTable(id="recipe-params-table")
                    with VerticalScroll(id="pane-cli"):
                        with Vertical(classes="cli-row"):
                            yield Static("Server port (profile.port)", classes="cli-caption", markup=False)
                            yield Button("Port: 8080", id="cli-port", classes="cli-btn", compact=True)
                        with Vertical(classes="cli-row"):
                            yield Static("Lazy loading", classes="cli-caption", markup=False)
                            yield Button("Follow config", id="cli-lazy", classes="cli-btn", compact=True)
                        with Vertical(classes="cli-row"):
                            yield Static("Mock engine", classes="cli-caption", markup=False)
                            yield Button("Off", id="cli-mock", classes="cli-btn", compact=True)
                        with Vertical(classes="cli-row"):
                            yield Static("Extra CLI arguments", classes="cli-caption", markup=False)
                            yield Button("(none)", id="cli-extra", classes="cli-btn", compact=True)
                        yield Static(_EXTRA_WARNING, id="cli-extra-warning", markup=False)
            with Vertical(id="preview-pane"):
                yield Static("Launch preview", classes="pane-title", markup=False)
                yield Static("", id="validation-box", markup=False)
                yield Static("", id="validation-errors", markup=False)
                yield Static("", id="config-check-result", markup=False)
                yield Static("", id="start-status", markup=False)
                with Vertical(classes="preview-block"):
                    yield Label("Command")
                    with VerticalScroll(classes="preview-scroll"):
                        yield Static("", id="cmd-preview", markup=False)
                with Vertical(classes="preview-block"):
                    yield Label("Config preview")
                    with VerticalScroll(classes="preview-scroll"):
                        yield Static("", id="config-preview", markup=False)
                with Vertical(id="preview-actions"):
                    yield Button("Check config", id="btn-config-check", classes="launch-btn", compact=True)
                    yield Button("Start instance", id="btn-start-profile", classes="launch-btn", compact=True, variant="success")
                    yield Button("Apply to config file", id="btn-apply-config", classes="launch-btn", compact=True, variant="warning")

    def on_mount(self) -> None:
        params = self.query_one("#params-table", DataTable)
        params.cursor_type = "row"
        params.zebra_stripes = True
        if not params.columns:
            params.add_columns("Key", "Value", "Default", "Help")
        recipe_table = self.query_one("#recipe-params-table", DataTable)
        recipe_table.cursor_type = "row"
        recipe_table.zebra_stripes = True
        if not recipe_table.columns:
            recipe_table.add_columns("Key", "Value", "Default", "Help")
        self._update_compact_class()
        self._refresh_preview_and_validation()
        self._load_profiles_initial()

    def on_resize(self, event: Any) -> None:
        self._update_compact_class()

    def _update_compact_class(self) -> None:
        try:
            narrow = self.size.width > 0 and self.size.width < 110
            self.set_class(narrow, "compact")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Profile loading and draft management
    # ------------------------------------------------------------------

    def _load_profiles_initial(self) -> None:
        try:
            quick = list(self.app.profile_store.list(seed=False))
        except Exception:
            quick = []
        if quick:
            prefer = quick[0].id
            self._apply_profile_list(quick, prefer_id=prefer)
        self.run_worker(self._load_profiles_worker, thread=True)

    def _load_profiles_worker(self) -> None:
        try:
            profs = list(self.app.profile_store.list(seed=True))
        except Exception as exc:
            self._call_ui(self._notify, f"Could not load profiles: {exc}")
            return
        prefer = self._active_profile_id
        self._call_ui(lambda: self._apply_profile_list(profs, prefer_id=prefer))

    def _apply_profile_list(
        self,
        profiles: list[EnvironmentProfile],
        prefer_id: str | None = None,
        force_reload_ids: set[str] | None = None,
        removed_ids: set[str] | None = None,
    ) -> None:
        if not self.is_mounted:
            return
        force = set(force_reload_ids or set())
        removed = set(removed_ids or set())
        self._profiles = [_clone_profile(p) for p in profiles]
        self._stored_snapshots = {p.id: _clone_profile(p) for p in self._profiles}
        for pid in removed:
            self._drafts.pop(pid, None)
            self._drafts.pop(slugify(pid), None)
        for p in self._profiles:
            if p.id in force:
                self._drafts[p.id] = _clone_profile(p)

        known_ids = {p.id for p in self._profiles}
        target_id = prefer_id if prefer_id in known_ids else None
        if target_id is None and self._active_profile_id in known_ids:
            target_id = self._active_profile_id
        if target_id is None and self._profiles:
            target_id = self._profiles[0].id

        lst = self.query_one("#profile-list", OptionList)
        self._loading_list = True
        try:
            lst.clear_options()
            options: list[Option] = []
            highlight_idx: int | None = None
            for i, p in enumerate(self._profiles):
                star = " *" if self._is_profile_dirty(p.id) else ""
                options.append(Option(f"{p.name}{star}", id=f"prof-opt-{i}"))
                if p.id == target_id:
                    highlight_idx = i
            if options:
                lst.add_options(options)
                if highlight_idx is not None:
                    lst.highlighted = highlight_idx
        finally:
            self._loading_list = False

        if target_id is None:
            self._active_profile_id = None
            self._working_profile = None
            self._refresh_all_panels()
            return
        if target_id != self._active_profile_id or target_id in force or self._working_profile is None:
            self._activate_profile(target_id, sync_list=False)
        else:
            self._refresh_all_panels()

    def _activate_profile(self, profile_id: str, sync_list: bool = True) -> bool:
        stored = next((p for p in self._profiles if p.id == profile_id), None)
        if stored is None:
            return False
        if profile_id not in self._drafts:
            self._drafts[profile_id] = _clone_profile(stored)
        self._active_profile_id = profile_id
        self._working_profile = self._drafts[profile_id]
        count = len(self._working_profile.models)
        self._recipe_index = min(max(0, self._recipe_index), max(0, count - 1))
        if sync_list:
            idx = next((i for i, p in enumerate(self._profiles) if p.id == profile_id), -1)
            if idx >= 0:
                self._loading_list = True
                try:
                    self.query_one("#profile-list", OptionList).highlighted = idx
                finally:
                    self._loading_list = False
        self._refresh_all_panels()
        return True

    def select_profile(self, profile_id: str) -> bool:
        """Select a profile by id or name and load its working draft."""
        found = next(
            (p for p in self._profiles if p.id == profile_id or p.name.lower() == str(profile_id).lower()),
            None,
        )
        if found is None:
            try:
                stored = self.app.profile_store.get(profile_id)
            except Exception:
                stored = None
            if stored is not None and all(p.id != stored.id for p in self._profiles):
                self._profiles.append(_clone_profile(stored))
                self._stored_snapshots[stored.id] = _clone_profile(stored)
                self._refresh_profile_options(highlight_id=stored.id)
            return self._activate_profile(stored.id) if stored is not None else False
        self._refresh_profile_options(highlight_id=found.id)
        return self._activate_profile(found.id)

    def _refresh_profile_options(self, highlight_id: str | None = None) -> None:
        if not self.is_mounted:
            return
        lst = self.query_one("#profile-list", OptionList)
        self._loading_list = True
        try:
            lst.clear_options()
            hi = None
            for i, p in enumerate(self._profiles):
                star = " *" if self._is_profile_dirty(p.id) else ""
                lst.add_options([Option(f"{p.name}{star}", id=f"prof-opt-{i}")])
                if p.id == (highlight_id or self._active_profile_id):
                    hi = i
            if hi is not None:
                lst.highlighted = hi
        finally:
            self._loading_list = False

    def _is_profile_dirty(self, profile_id: str | None) -> bool:
        if not profile_id or self._working_profile is None:
            return False
        if profile_id != self._active_profile_id:
            return False
        stored = self._stored_snapshots.get(profile_id)
        if stored is None:
            return True
        return self._working_profile.to_dict() != stored.to_dict()

    def _refresh_header(self) -> None:
        title = self.query_one("#working-title", Static)
        if self._working_profile is None:
            title.update("Profile: (none)")
            return
        p = self._working_profile
        star = " *" if self._is_profile_dirty(p.id) else ""
        title.update(f"Profile: {p.name}{star}  (port {p.port})")

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id != "profile-list" or self._loading_list:
            return
        self._select_option_index(event.option_index)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id != "profile-list" or self._loading_list:
            return
        self._select_option_index(event.option_index)

    def _select_option_index(self, index: int | None) -> None:
        if index is None or not (0 <= index < len(self._profiles)):
            return
        pid = self._profiles[index].id
        if pid == self._active_profile_id and self._working_profile is not None:
            return
        self._activate_profile(pid, sync_list=False)

    # ------------------------------------------------------------------
    # Layer switching and parameter tables
    # ------------------------------------------------------------------

    def set_layer(self, layer: str) -> None:
        """Switch editor tab; accepts 'server', 'engine', 'models', 'cli' or tab ids."""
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
        tab_id = event.tab.id or ""
        if event.tabs.id == "layer-tabs" and tab_id in _TAB_TO_LAYER:
            if tab_id in self._queued_tab_syncs:
                self._queued_tab_syncs.remove(tab_id)
                return
            self._activate_layer_tab(tab_id)

    def _activate_layer_tab(self, tab_id: str) -> None:
        if not self.is_mounted:
            return
        layer = _TAB_TO_LAYER.get(tab_id)
        if layer is None:
            return
        switcher = self.query_one("#editor-switcher", ContentSwitcher)
        if layer in ("server", "engine"):
            self._param_layer = layer
            switcher.current = "pane-params"
            self.query_one("#layer-note", Static).update(_SERVER_NOTE if layer == "server" else _ENGINE_NOTE)
            self._rebuild_params_table()
        elif layer == "models":
            switcher.current = "pane-models"
            self._rebuild_recipe_table()
        elif layer == "cli":
            switcher.current = "pane-cli"
            self._refresh_cli_controls()

    def _flag_catalog(self):
        return self.app.flag_catalog_for(self._catalog_root())

    def _catalog_root(self) -> Path:
        p = self._working_profile
        if p is not None and p.basalt_root:
            return Path(p.basalt_root)
        return Path(self.app.root)

    def _basalt_root(self) -> Path:
        p = self._working_profile
        if p is not None and p.basalt_root:
            return Path(p.basalt_root)
        return Path(self.app.root)

    def _server_specs_with_extras(self, flags: Any, prof: EnvironmentProfile) -> list[FlagSpec]:
        specs = list(flags.server_specs())
        seen = {s.key for s in specs}
        for key in sorted(prof.server or {}):
            if key in seen or key in ("lazy", "mock-engine"):
                continue
            spec = flags.get(key) or FlagSpec(key=key, value_type="string", help_text="Custom server value")
            specs.append(spec)
            seen.add(key)
        return specs

    def _engine_specs_ordered(self, flags: Any, prof: EnvironmentProfile) -> list[FlagSpec]:
        specs: list[FlagSpec] = []
        seen: set[str] = set()
        for s in list(flags.model_options_specs()) + list(flags.engine_specs()):
            if s.key not in seen:
                seen.add(s.key)
                specs.append(s)
        for key in sorted(prof.engine or {}):
            if key not in seen and key not in ("model", "alias"):
                spec = flags.get(key) or FlagSpec(key=key, value_type="string", help_text="Custom engine value")
                specs.append(spec)
                seen.add(key)
        return specs

    def _server_display_value(self, prof: EnvironmentProfile, key: str) -> Any:
        if key == "port":
            return prof.server.get("port", prof.port)
        if key == "lazy" and key not in prof.server:
            return prof.lazy
        if key == "mock-engine" and key not in prof.server:
            return True if prof.mock_engine else None
        return (prof.server or {}).get(key)

    def _rebuild_params_table(self) -> None:
        if not self.is_mounted:
            return
        table = self.query_one("#params-table", DataTable)
        prof = self._working_profile
        if prof is None:
            self._building_table = True
            try:
                table.clear()
            finally:
                self._building_table = False
            return
        try:
            flags = self._flag_catalog()
            specs = self._server_specs_with_extras(flags, prof) if self._param_layer == "server" else self._engine_specs_ordered(flags, prof)
        except Exception as exc:
            self._notify(f"Could not load flag catalog: {exc}")
            return
        needle = self.query_one("#param-filter", Input).value.strip().lower()
        self._building_table = True
        try:
            table.clear()
            if not table.columns:
                table.add_columns("Key", "Value", "Default", "Help")
            source = prof.server if self._param_layer == "server" else prof.engine
            for spec in specs:
                if needle and needle not in spec.key.lower() and needle not in (spec.help_text or "").lower():
                    continue
                if self._param_layer == "server":
                    raw = self._server_display_value(prof, spec.key)
                else:
                    raw = (source or {}).get(spec.key)
                val_text = _fmt_val(raw)
                if spec.key not in source and not (self._param_layer == "server" and spec.key in ("port", "lazy", "mock-engine") and raw is not None):
                    val_text = "(unset)" if raw is None else val_text
                default_text = _fmt_val(spec.default) if spec.default is not None else "-"
                table.add_row(spec.key, val_text, default_text, _short_help(spec.help_text), key=spec.key)
        finally:
            self._building_table = False

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "param-filter":
            self._rebuild_params_table()
        elif event.input.id == "recipe-filter":
            self._rebuild_recipe_table()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if self._building_table:
            return
        key = event.row_key.value if hasattr(event.row_key, "value") else str(event.row_key)
        key = str(key)
        tid = event.data_table.id
        if tid == "params-table":
            self._edit_param_key(key, self._param_layer)
        elif tid == "recipe-params-table":
            self._edit_recipe_key(key)

    def _edit_param_key(self, key: str, layer: str | None = None) -> None:
        layer = layer or self._param_layer
        flags = self._flag_catalog()
        spec = flags.get(key) or FlagSpec(key=key, value_type="string")
        prof = self._working_profile
        if prof is None:
            return
        current = self._server_display_value(prof, key) if layer == "server" else (prof.engine or {}).get(key)
        if current is None and spec.default is not None and spec.value_type == "boolean":
            current = bool(spec.default)

        def cb(result: Any, k: str = key, lay: str = layer) -> None:
            self._apply_param_result(lay, k, result)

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
        self._edit_param_key(key, "server")

    def edit_engine_key(self, key: str) -> None:
        self._edit_param_key(key, "engine")

    def _apply_param_result(self, layer: str, key: str, result: Any) -> None:
        prof = self._working_profile
        if prof is None or result is None:
            return
        flags = self._flag_catalog()
        target = prof.server if layer == "server" else prof.engine
        if result == KeyValueEditModal.CLEAR:
            target.pop(key, None)
            if key == "port":
                spec = flags.get("port")
                prof.port = int(spec.default) if spec is not None and isinstance(spec.default, int) else 8080
            elif key == "lazy":
                prof.lazy = None
            elif key == "mock-engine":
                prof.mock_engine = False
        else:
            err = flags.validate_value(key, result)
            if err:
                self._notify(err)
                return
            if key == "port" and layer == "server":
                prof.port = int(result)
                target.pop("port", None)
            elif key == "lazy" and layer == "server":
                prof.lazy = bool(result)
                target.pop("lazy", None)
            elif key == "mock-engine" and layer == "server":
                prof.mock_engine = bool(result)
                target.pop("mock-engine", None)
            else:
                target[key] = result
        self._after_edit(rebuild_params=True, rebuild_recipe=True)

    # ------------------------------------------------------------------
    # Model entries tab
    # ------------------------------------------------------------------

    def _refresh_recipe_select(self) -> None:
        prof = self._working_profile
        sel = self.query_one("#recipe-select", Select)
        models = list(prof.models) if prof is not None else []
        self._recipe_index = min(max(0, self._recipe_index), max(0, len(models) - 1))
        options = [
            (f"{m.alias or Path(m.model).name} [{m.arch or m.family_id or '?'}]", str(i))
            for i, m in enumerate(models)
        ]
        self._loading_recipe_select = True
        sel.set_options(options or [("(no models)", "0")])
        sel.value = str(self._recipe_index) if options else "0"
        sel.disabled = not options
        self.call_after_refresh(self._clear_recipe_select_guard)

    def _clear_recipe_select_guard(self) -> None:
        self._loading_recipe_select = False

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "recipe-select" or self._loading_recipe_select:
            return
        if event.value is Select.NULL or event.value is None:
            return
        val = str(event.value)
        if val.isdigit() and int(val) != self._recipe_index:
            idx = int(val)
            prof = self._working_profile
            if prof is not None and 0 <= idx < len(prof.models):
                self._recipe_index = idx
                self._rebuild_recipe_table()

    def _recipe_specs(self, flags: Any, recipe: ModelRecipe) -> list[FlagSpec]:
        specs = list(flags.entry_specs(arch=recipe.arch or None, include_unapplicable=False))
        seen = {s.key for s in specs}
        for key in sorted((recipe.overrides or {}).keys()):
            if key in seen or key in ("model", "alias"):
                continue
            spec = flags.get(key) or FlagSpec(key=key, value_type="string", help_text="Custom entry override")
            specs.append(spec)
            seen.add(key)
        return specs

    def _rebuild_recipe_table(self) -> None:
        if not self.is_mounted:
            return
        table = self.query_one("#recipe-params-table", DataTable)
        prof = self._working_profile
        recipe = self._current_recipe()
        needle = self.query_one("#recipe-filter", Input).value.strip().lower()
        self._building_table = True
        try:
            table.clear()
            if not table.columns:
                table.add_columns("Key", "Value", "Default", "Help")
            if prof is None or recipe is None:
                return
            flags = self._flag_catalog()
            for spec in self._recipe_specs(flags, recipe):
                if needle and needle not in spec.key.lower() and needle not in (spec.help_text or "").lower():
                    continue
                if spec.key in recipe.overrides:
                    val_text = _fmt_val(recipe.overrides[spec.key])
                elif spec.key in (prof.engine or {}):
                    val_text = f"{_fmt_val(prof.engine[spec.key])} (shared)"
                else:
                    val_text = "(unset)"
                default_text = _fmt_val(spec.default) if spec.default is not None else "-"
                table.add_row(spec.key, val_text, default_text, _short_help(spec.help_text), key=spec.key)
        except Exception as exc:
            self._notify(f"Could not build model parameter rows: {exc}")
        finally:
            self._building_table = False

    def _current_recipe(self) -> ModelRecipe | None:
        prof = self._working_profile
        if prof is None or not prof.models:
            return None
        if not (0 <= self._recipe_index < len(prof.models)):
            self._recipe_index = 0
        return prof.models[self._recipe_index]

    def _edit_recipe_key(self, key: str) -> None:
        prof = self._working_profile
        recipe = self._current_recipe()
        if prof is None or recipe is None:
            return
        flags = self._flag_catalog()
        spec = flags.get(key) or FlagSpec(key=key, value_type="string")
        current = recipe.overrides.get(key, (prof.engine or {}).get(key))

        def cb(result: Any, k: str = key) -> None:
            self._apply_recipe_result(k, result)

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

    def _apply_recipe_result(self, key: str, result: Any) -> None:
        recipe = self._current_recipe()
        if recipe is None or result is None:
            return
        flags = self._flag_catalog()
        if result == KeyValueEditModal.CLEAR:
            recipe.overrides.pop(key, None)
        else:
            err = flags.validate_value(key, result)
            if err is None and key not in ("model", "alias") and not flags.supports_arch(key, recipe.arch or None):
                err = f"{key}: not supported for architecture {recipe.arch or 'unknown'}"
            if err:
                self._notify(err)
                return
            recipe.overrides[key] = result
        self._after_edit(rebuild_params=False, rebuild_recipe=True)

    def _on_add_recipe_pressed(self) -> None:
        try:
            catalog = self.app.family_catalog_for(self._catalog_root())
            families = list(catalog.families())
        except Exception as exc:
            self._notify(f"Could not load model families: {exc}")
            return
        self._show_add_recipe_modal(catalog, families)

    def _show_add_recipe_modal(self, catalog: Any, families: list[Any]) -> None:
        options = [(f"{getattr(f, 'name', f.id)} ({f.arch})", f.id) for f in families]
        default_fam = options[0][1] if options else None
        fields = [
            FormField("model", "Model path (.basalt)", "", "text", placeholder="Path to model file"),
            FormField("alias", "Alias (optional)", "", "text"),
            FormField("family", "Model family", default_fam, "select", options=options),
        ]

        def validate(vals: dict[str, Any]) -> str | None:
            return None if str(vals.get("model") or "").strip() else "Model path must not be empty."

        def cb(vals: dict[str, Any] | None) -> None:
            if not vals:
                return
            fid = str(vals.get("family") or "")
            fam = next((f for f in families if f.id == fid), None)
            try:
                overrides = dict(catalog.default_recipe_overrides(fid)) if fid else {}
            except Exception:
                overrides = {}
            recipe = ModelRecipe(
                model=str(vals.get("model") or "").strip(),
                alias=str(vals.get("alias") or "").strip(),
                overrides=overrides,
                family_id=fid,
                arch=str(getattr(fam, "arch", "") or "") if fam is not None else "",
            )
            self.add_model_recipe(recipe)

        self._push_modal(FormModal("Add model recipe", fields, validate=validate), cb)

    def add_model_recipe(self, recipe: ModelRecipe) -> None:
        """Append a ModelRecipe to the working draft and select it."""
        prof = self._working_profile
        if prof is None:
            return
        if not recipe.model.strip():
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
        label = recipe.alias or Path(recipe.model).name

        def cb(ok: bool) -> None:
            if ok and self._working_profile is not None and len(self._working_profile.models) > 1:
                self._working_profile.models.pop(self._recipe_index)
                self._recipe_index = min(self._recipe_index, len(self._working_profile.models) - 1)
                self._refresh_recipe_select()
                self._after_edit(rebuild_params=False, rebuild_recipe=True)

        self._push_modal(ConfirmModal("Remove model recipe", f"Remove '{label}' from this profile?", danger=True), cb)

    def _on_reset_recipe_pressed(self) -> None:
        recipe = self._current_recipe()
        if recipe is None:
            return
        label = recipe.alias or Path(recipe.model).name

        def cb(ok: bool) -> None:
            if not ok:
                return
            rec = self._current_recipe()
            if rec is None:
                return
            defaults: dict[str, Any] = {}
            if rec.family_id:
                try:
                    defaults = dict(self.app.family_catalog_for(self._catalog_root()).default_recipe_overrides(rec.family_id))
                except Exception:
                    defaults = {}
            rec.overrides = defaults
            self._after_edit(rebuild_params=False, rebuild_recipe=True)

        self._push_modal(ConfirmModal("Reset model entry", f"Reset overrides for '{label}' to defaults?", danger=False), cb)

    # ------------------------------------------------------------------
    # Process / CLI controls
    # ------------------------------------------------------------------

    def _refresh_cli_controls(self) -> None:
        prof = self._working_profile
        if prof is None:
            return
        lazy_label = "Follow config" if prof.lazy is None else ("Force lazy on" if prof.lazy else "Force lazy off")
        extra_label = shlex.join(prof.extra_cli) if prof.extra_cli else "(none)"
        self.query_one("#cli-port", Button).label = f"Port: {prof.port}"
        self.query_one("#cli-lazy", Button).label = f"Lazy: {lazy_label}"
        self.query_one("#cli-mock", Button).label = f"Mock engine: {'On' if prof.mock_engine else 'Off'}"
        self.query_one("#cli-extra", Button).label = f"extra_cli: {extra_label}"

    def _edit_cli_port(self) -> None:
        prof = self._working_profile
        if prof is None:
            return

        def cb(text: str | None) -> None:
            if text is not None and self._working_profile is not None:
                self._working_profile.port = int(text.strip())
                self._after_edit(rebuild_params=True, rebuild_recipe=False)

        self._push_modal(TextPromptModal("Server port", label="Port (1-65535)", initial=str(prof.port), validate=_validate_port_text), cb)

    def _edit_cli_lazy(self) -> None:
        if self._working_profile is None:
            return

        def cb(choice: Any) -> None:
            if choice is None or self._working_profile is None:
                return
            val = {"follow": None, "on": True, "off": False}.get(str(choice))
            self._working_profile.lazy = val
            self._working_profile.server.pop("lazy", None)
            self._after_edit(rebuild_params=True, rebuild_recipe=False)

        self._push_modal(
            ChoiceModal("Lazy loading", [("follow", "Follow config"), ("on", "Force lazy on"), ("off", "Force lazy off")]),
            cb,
        )

    def _edit_cli_mock(self) -> None:
        if self._working_profile is None:
            return

        def cb(choice: Any) -> None:
            if choice is None or self._working_profile is None:
                return
            self._working_profile.mock_engine = str(choice) == "on"
            self._working_profile.server.pop("mock-engine", None)
            self._after_edit(rebuild_params=True, rebuild_recipe=False)

        self._push_modal(ChoiceModal("Mock engine", [("off", "Off"), ("on", "On")]), cb)

    def _edit_cli_extra(self) -> None:
        prof = self._working_profile
        if prof is None:
            return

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
            TextPromptModal("Extra CLI arguments", label="Shell-style arguments appended to launch command", initial=shlex.join(prof.extra_cli)),
            cb,
        )

    # ------------------------------------------------------------------
    # Validation and previews
    # ------------------------------------------------------------------

    def _preview_config_path(self) -> Path:
        try:
            iid = getattr(self.app, "current_instance_id", None)
            inst = self.app.supervisor.get_instance(iid)
            cfg = getattr(inst.info, "config_path", "")
            if cfg:
                return Path(cfg)
        except Exception:
            pass
        return Path(self.app.root) / "basalt_config.json"

    def _refresh_preview_and_validation(self) -> None:
        if not self.is_mounted:
            return
        prof = self._working_profile
        box = self.query_one("#validation-box", Static)
        err_box = self.query_one("#validation-errors", Static)
        cmd_view = self.query_one("#cmd-preview", Static)
        cfg_view = self.query_one("#config-preview", Static)
        check_view = self.query_one("#config-check-result", Static)
        status_view = self.query_one("#start-status", Static)
        check_view.update(self._last_config_check)
        status_view.update(self._start_status)
        if prof is None:
            box.update("No profile selected.")
            err_box.update("")
            cmd_view.update("")
            cfg_view.update("")
            return

        try:
            kv_default = self._flag_catalog().get("kv")
            kv_def = kv_default.default if kv_default is not None and kv_default.default is not None else "fp16"
        except Exception:
            kv_def = "fp16"
        lines: list[str] = []
        for r in prof.models:
            ov = r.overrides or {}
            kv = ov.get("kv", (prof.engine or {}).get("kv", kv_def))
            ctx = ov.get("max-context", (prof.engine or {}).get("max-context", "-"))
            gpu = ov.get("gpu", (prof.engine or {}).get("gpu", "0"))
            label = r.alias or Path(r.model).name or "model"
            lines.append(f"{label}: kv={kv} ctx={ctx if ctx is not None else '-'} gpu={gpu}")
        summary = "\n".join(lines) if lines else "(no models configured)"

        try:
            errors = list(validate_profile(prof, self._flag_catalog()))
        except Exception as exc:
            errors = [f"Validation error: {exc}"]
        self._validation_errors = errors
        if errors:
            headline = f"Rules check: {len(errors)} issue(s):"
        else:
            headline = "Rules check: OK"
        box_lines = [summary, headline]
        if self._start_status:
            box_lines.append(self._start_status)
        box.update("\n".join(box_lines))
        if errors:
            shown = "\n".join(f"- {e}" for e in errors[:6])
            text = f"{headline}\n{shown}"
            err_box.set_class(True, "rules-bad")
            err_box.set_class(False, "rules-ok")
        else:
            text = "Rules check: OK"
            err_box.set_class(True, "rules-ok")
            err_box.set_class(False, "rules-bad")
        if self._last_config_check:
            text = f"{text}\n{self._last_config_check}"
        err_box.update(text)

        base_dir = self._basalt_root()
        cfg_path = self._preview_config_path()
        try:
            cmd = build_launch_command(prof, cfg_path, base_dir, port=prof.port, api_key=prof.api_key or None)
            cmd_text = subprocess.list2cmdline(list(cmd))
        except Exception as exc:
            cmd_text = f"Could not build launch command: {exc}"
        try:
            cfg = build_config(prof, base_dir=base_dir)
            cfg_text = json.dumps(cfg, indent=2)
        except Exception as exc:
            cfg_text = f"Could not build config: {exc}"
        cmd_view.update(cmd_text)
        cfg_view.update(cfg_text)

    def _refresh_all_panels(self) -> None:
        if not self.is_mounted:
            return
        self._refresh_header()
        self._refresh_recipe_select()
        self._rebuild_params_table()
        self._rebuild_recipe_table()
        self._refresh_cli_controls()
        self._refresh_preview_and_validation()

    def _after_edit(self, rebuild_params: bool = True, rebuild_recipe: bool = False) -> None:
        self._refresh_header()
        if rebuild_params:
            self._rebuild_params_table()
        if rebuild_recipe:
            self._rebuild_recipe_table()
        self._refresh_cli_controls()
        self._refresh_preview_and_validation()

    # ------------------------------------------------------------------
    # Profile CRUD
    # ------------------------------------------------------------------

    def action_save_profile(self) -> None:
        self.save_profile()

    def save_profile(self, profile: EnvironmentProfile | None = None) -> None:
        """Persist profile draft (keeps builtin flag as-is; sets id via slugify if empty)."""
        target = profile or self._working_profile
        if target is None:
            return
        snapshot = _clone_profile(target)
        if not snapshot.id:
            snapshot.id = slugify(snapshot.name)
        snapshot.id = slugify(snapshot.id)
        target.id = snapshot.id

        def job() -> None:
            try:
                self.app.profile_store.save(snapshot)
                profs = list(self.app.profile_store.list(seed=False))
            except Exception as exc:
                self._call_ui(self._notify, f"Save failed: {exc}")
                return
            self._call_ui(lambda: self._on_profiles_saved(profs, snapshot.id, "Saved"))

        self.run_worker(job, thread=True)

    def _on_profiles_saved(self, profs: list[EnvironmentProfile], selected_id: str, verb: str) -> None:
        self._apply_profile_list(profs, prefer_id=selected_id, force_reload_ids={selected_id})
        self._notify(f"{verb} profile '{selected_id}'.")

    def _on_new_profile_pressed(self) -> None:
        default_cfg = self._default_config_path()

        def cb(name: str | None) -> None:
            clean = (name or "").strip()
            if not clean:
                return
            snapshot_name = clean
            cfg_path = default_cfg

            def job() -> None:
                try:
                    store = self.app.profile_store
                    prof = store.profile_from_config(snapshot_name, cfg_path)
                    base_id = prof.id or slugify(snapshot_name)
                    cand = base_id
                    seq = 2
                    while store.get(cand) is not None or (store.directory / f"{cand}.json").exists():
                        cand = f"{base_id}-{seq}"
                        seq += 1
                    prof.id = cand
                    store.save(prof)
                    profs = list(store.list(seed=False))
                except (ConfigError, OSError, ValueError) as exc:
                    self._call_ui(self._notify, f"New from cfg failed: {exc}")
                    return
                except Exception as exc:
                    self._call_ui(self._notify, f"New from cfg failed: {exc}")
                    return
                self._call_ui(lambda: self._on_profiles_saved(profs, prof.id, "Created"))

            self.run_worker(job, thread=True)

        self._push_modal(
            TextPromptModal("New profile from config", label=f"Config: {default_cfg}", initial="New profile", placeholder="Profile name", validate=lambda s: None if s.strip() else "Name must not be empty."),
            cb,
        )

    def _default_config_path(self) -> Path:
        try:
            inst = self.app.supervisor.get_instance(getattr(self.app, "current_instance_id", None))
            cfg = getattr(inst.info, "config_path", "")
            if cfg and Path(cfg).is_file():
                return Path(cfg)
        except Exception:
            pass
        root_cfg = Path(self.app.root) / "basalt_config.json"
        if root_cfg.is_file():
            return root_cfg
        return Path(self.app.root) / "basalt_config.json"

    def duplicate_profile(self, new_name: str | None = None) -> None:
        """Duplicate current profile; opens a prompt when new_name is None."""
        cur = self._working_profile
        if cur is None:
            return
        if not cur.id:
            self.save_profile()
            return
        if new_name is None:
            self._push_modal(
                TextPromptModal("Duplicate profile", initial=f"{cur.name} copy", validate=lambda s: None if s.strip() else "Name must not be empty."),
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
                self._call_ui(self._notify, f"Duplicate failed: {exc}")
                return
            self._call_ui(lambda: self._on_profiles_saved(profs, dup.id, "Duplicated"))

        self.run_worker(job, thread=True)

    def delete_profile(self, confirmed: bool = False) -> None:
        """Delete current profile after confirmation (unless confirmed=True)."""
        cur = self._working_profile
        if cur is None:
            return
        if not confirmed:
            self._push_modal(
                ConfirmModal("Delete profile", f"Delete profile '{cur.name}'? This removes its profile file.", danger=True),
                lambda ok: self.delete_profile(confirmed=True) if ok else None,
            )
            return
        pid = cur.id
        remaining = [p.id for p in self._profiles if p.id != pid]
        fallback = remaining[0] if remaining else None

        def job() -> None:
            try:
                self.app.profile_store.delete(pid)
                profs = list(self.app.profile_store.list(seed=False))
            except Exception as exc:
                self._call_ui(self._notify, f"Delete failed: {exc}")
                return
            self._call_ui(lambda: self._finish_delete(profs, pid, fallback))

        self.run_worker(job, thread=True)

    def _finish_delete(self, profs: list[EnvironmentProfile], deleted_id: str, fallback: str | None) -> None:
        prefer = fallback if fallback in {p.id for p in profs} else (profs[0].id if profs else None)
        self._drafts.pop(deleted_id, None)
        self._active_profile_id = None
        self._working_profile = None
        self._apply_profile_list(profs, prefer_id=prefer)
        self._notify(f"Deleted profile '{deleted_id}'.")

    def _on_import_pressed(self) -> None:
        def cb(text: str | None) -> None:
            path = (text or "").strip().strip('"')
            if not path:
                return

            def job() -> None:
                try:
                    store = self.app.profile_store
                    prof = store.import_file(Path(path).expanduser())
                    profs = list(store.list(seed=False))
                except Exception as exc:
                    self._call_ui(self._notify, f"Import failed: {exc}")
                    return
                self._call_ui(lambda: self._on_profiles_saved(profs, prof.id, "Imported"))

            self.run_worker(job, thread=True)

        self._push_modal(TextPromptModal("Import profile", label="Path to profile JSON/JSONC file", placeholder="C:/path/to/profile.json"), cb)

    def _on_export_pressed(self) -> None:
        cur = self._working_profile
        if cur is None or not cur.id:
            return
        initial = str(Path(self.app.root) / f"{cur.id}.json")

        def cb(text: str | None) -> None:
            path = (text or "").strip().strip('"')
            if not path:
                return
            pid = cur.id

            def job() -> None:
                try:
                    dest = self.app.profile_store.export_file(pid, Path(path).expanduser())
                except Exception as exc:
                    self._call_ui(self._notify, f"Export failed: {exc}")
                    return
                self._call_ui(self._notify, f"Exported profile to {dest}")

            self.run_worker(job, thread=True)

        self._push_modal(TextPromptModal("Export profile", label="Destination JSON path", initial=initial), cb)

    # ------------------------------------------------------------------
    # Config check, Start, Apply to config file
    # ------------------------------------------------------------------

    def check_config(self, in_thread: bool = True) -> None:
        """Run basalt config check on a temp config file (never blocks UI thread)."""
        prof = self._working_profile
        if prof is None:
            return
        snapshot = _clone_profile(prof)
        self._last_config_check = "config check: running..."
        self._refresh_preview_and_validation()
        if in_thread:
            self.run_worker(lambda: self._config_check_worker(snapshot), thread=True)
        else:
            self._config_check_worker(snapshot)

    def _config_check_worker(self, profile: EnvironmentProfile) -> None:
        tmp_dir = Path(tempfile.mkdtemp(prefix="bl-check-"))
        try:
            dest = tmp_dir / "basalt_config.json"
            try:
                cfg_path = self.app.profile_store.write_environment_config(profile, dest_path=dest)
            except Exception:
                dest.write_text(json.dumps(build_config(profile, base_dir=self._basalt_root()), indent=2) + "\n", encoding="utf-8")
                cfg_path = dest
            root_for_check = Path(profile.basalt_root) if profile.basalt_root else Path(self.app.root)
            res = run_config_check(root_for_check, cfg_path)
            data = getattr(res, "data", None)
            lines: list[str] = []
            errors_list = data.get("errors") if isinstance(data, dict) else None
            data_ok = data.get("ok") if isinstance(data, dict) else None
            if getattr(res, "ok", False) and data_ok is not False:
                summary = "config check: OK"
            elif isinstance(errors_list, list) and errors_list:
                lines.append("config check: FAILED")
                for item in errors_list[:12]:
                    if isinstance(item, dict):
                        lines.append(f"{item.get('path', '?')}: {item.get('message', '')}")
                    else:
                        lines.append(str(item))
                summary = "\n".join(lines)
            else:
                summary = f"config check: FAILED - {getattr(res, 'message', '') or 'check failed'}"
        except Exception as exc:
            summary = f"config check: FAILED - {exc}"
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        self._call_ui(self._set_config_check_result, summary)

    def _set_config_check_result(self, summary: str) -> None:
        self._last_config_check = summary
        if self.is_mounted:
            self._refresh_preview_and_validation()

    def start_profile(self, profile: EnvironmentProfile | None = None, in_thread: bool = True) -> bool:
        """Validate and start (or reuse) an instance for a profile. Returns False if blocked."""
        target = profile or self._working_profile
        if target is None:
            return False
        snapshot = _clone_profile(target)
        if not snapshot.id:
            snapshot.id = slugify(snapshot.name)
        try:
            errors = list(validate_profile(snapshot, self._flag_catalog()))
        except Exception as exc:
            errors = [f"Validation failed: {exc}"]
        if errors:
            detail = "; ".join(errors[:2])
            self._start_status = f"Start blocked by validation: {detail}"
            self._refresh_preview_and_validation()
            self._notify(f"Start blocked ({len(errors)} validation issue(s)): {detail}")
            return False
        self._start_in_progress = True
        self._start_status = f"Starting Basalt on port {snapshot.port} (watch Logs tab for progress)"
        self._refresh_preview_and_validation()
        if in_thread:
            self.run_worker(lambda: self._start_worker(snapshot), thread=True)
        else:
            self._start_worker(snapshot)
        return True

    def _start_worker(self, profile_snapshot: EnvironmentProfile) -> None:
        snapshot = _clone_profile(profile_snapshot)
        try:
            try:
                self.app.profile_store.save(snapshot)
            except Exception as exc:
                self._notify(f"Could not save profile before start: {exc}")

            sup = self.app.supervisor
            inst = None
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
                    status = str(getattr(cand.info, "status", "")).lower()
                    prof_id = getattr(cand.info, "profile_id", "") or ""
                    if status in ("stopped", "exited", "") and prof_id in ("", "imported-current-config", snapshot.id):
                        inst = cand
                except Exception:
                    inst = None

            if inst is None:
                inst = sup.create_instance(name=snapshot.name, profile=snapshot, port=snapshot.port)

            inst.info.port = int(snapshot.port)
            inst.info.profile_id = snapshot.id
            res = inst.start(profile=snapshot, mock=bool(snapshot.mock_engine), detach=False)
            ok = bool(getattr(res, "ok", False))
            message = str(getattr(res, "message", "") or ("Started." if ok else "Start failed."))
            iid = inst.info.instance_id
        except Exception as exc:
            ok = False
            message = f"Start failed: {exc}"
            iid = ""
        self._call_ui(self._finish_start, iid, ok, message, snapshot)

    def _finish_start(self, instance_id: str, ok: bool, message: str, snapshot: EnvironmentProfile) -> None:
        self._start_in_progress = False
        if ok and instance_id:
            try:
                self.app.switch_instance(instance_id)
            except Exception as exc:
                self._notify(f"Started, but could not switch view: {exc}")
            self._start_status = f"Started {snapshot.name} on port {snapshot.port} (instance {instance_id})."
        else:
            self._start_status = f"Start failed: {message}"
        if self.is_mounted:
            self._refresh_preview_and_validation()
        self._notify(self._start_status)
        if ok:
            self.refresh_data()

    def apply_to_config(self, confirmed: bool = False) -> None:
        """Write draft to <root>/basalt_config.json with backup after confirmation."""
        prof = self._working_profile
        if prof is None:
            return
        target = Path(self.app.root) / "basalt_config.json"
        if not confirmed:
            msg = (
                f"Write {prof.name} to {target}?\n"
                "Existing file will be backed up as .prev.json. Restart server to apply."
            )
            self._push_modal(
                ConfirmModal("Apply profile to config file?", msg, danger=True),
                lambda ok: self.apply_to_config(confirmed=True) if ok else None,
            )
            return
        snapshot = _clone_profile(prof)

        def job() -> None:
            try:
                cfg = build_config(snapshot, base_dir=target.parent)
                bak = save_json_with_backup(target, cfg, backup=True)
            except Exception as exc:
                self._call_ui(self._notify, f"Apply config failed: {exc}")
                return
            bak_text = str(bak) if bak is not None else f"{target.with_name(target.stem + '.prev.json')}"
            self._call_ui(self._notify, f"Applied profile '{snapshot.name}' to {target} (backup: {bak_text}).")

        self.run_worker(job, thread=True)

    # ------------------------------------------------------------------
    # Public refresh, events, helpers
    # ------------------------------------------------------------------

    def refresh_data(self) -> None:
        """Non-blocking refresh of profile list and previews, preserving unsaved drafts."""
        if not self.is_mounted:
            return
        self._refresh_preview_and_validation()

        def job() -> None:
            try:
                profs = list(self.app.profile_store.list(seed=False))
            except Exception:
                return
            prefer = self._active_profile_id
            self._call_ui(lambda: self._apply_profile_list(profs, prefer_id=prefer))

        self.run_worker(job, thread=True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        handlers: dict[str, Callable[[], None]] = {
            "btn-prof-new": self._on_new_profile_pressed,
            "btn-prof-save": self.save_profile,
            "btn-prof-dup": self.duplicate_profile,
            "btn-prof-del": self.delete_profile,
            "btn-prof-import": self._on_import_pressed,
            "btn-prof-export": self._on_export_pressed,
            "btn-add-model-recipe": self._on_add_recipe_pressed,
            "btn-remove-recipe": self._on_remove_recipe_pressed,
            "btn-reset-recipe": self._on_reset_recipe_pressed,
            "cli-port": self._edit_cli_port,
            "cli-lazy": self._edit_cli_lazy,
            "cli-mock": self._edit_cli_mock,
            "cli-extra": self._edit_cli_extra,
            "btn-config-check": self.check_config,
            "btn-start-profile": self.start_profile,
            "btn-apply-config": self.apply_to_config,
        }
        fn = handlers.get(bid)
        if fn is not None:
            event.stop()
            fn()

    def _push_modal(self, modal: Any, callback: Callable[[Any], None]) -> None:
        try:
            if isinstance(self.app.screen, ModalScreen):
                self._notify("Close the open dialog first.")
                return
            self.app.push_screen(modal, callback)
        except Exception as exc:
            self._notify(f"Could not open dialog: {exc}")

    def _notify(self, message: str) -> None:
        try:
            self.app.notify_info(str(message))
        except Exception:
            pass

    def _call_ui(self, callback: Callable[..., Any], *args: Any) -> None:
        try:
            self.app.call_from_thread(callback, *args)
        except RuntimeError:
            if self.is_mounted:
                try:
                    callback(*args)
                except Exception:
                    pass
