"""BasaltLauncherApp: top-level Textual application and AppContext implementation."""

from __future__ import annotations

import os
import subprocess
import threading
import webbrowser
from pathlib import Path
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, ContentSwitcher, Footer, Select, Static, Tab, Tabs

from basalt_launcher import paths
from basalt_launcher.process import InstanceSupervisor
from basalt_launcher.modals import ChoiceModal, HelpModal
from basalt_launcher.profiles import ProfileStore
from basalt_launcher.screens.dashboard import DashboardView
from basalt_launcher.screens.launch import LaunchView
from basalt_launcher.screens.logs import LogsView
from basalt_launcher.screens.models import ModelsView
from basalt_launcher.screens.requests import RequestsView
from basalt_launcher.screens.system import SystemView
from basalt_launcher.theme import load_global_css, register_themes
from basalt_launcher.types import RuntimeSnapshot
from basalt_launcher.widgets import StatusBadge

TAB_DEFINITIONS: list[tuple[str, str, str, str]] = [
    ("dashboard", "nav-dashboard", "view-dashboard", "1 Overview"),
    ("models", "nav-models", "view-models", "2 Models"),
    ("launch", "nav-launch", "view-launch", "3 Launch & Profiles"),
    ("requests", "nav-requests", "view-requests", "4 Requests"),
    ("logs", "nav-logs", "view-logs", "5 Logs"),
    ("system", "nav-system", "view-system", "6 System"),
]

THEME_CYCLE = ["basalt-dark", "dracula", "nord", "catppuccin-mocha", "tokyo-night"]


class BasaltLauncherApp(App):
    """Standalone terminal manager for one or more Basalt servers."""

    CSS = load_global_css() + """
    BasaltLauncherApp {
        background: $background;
    }

    #app-topbar {
        height: auto;
        dock: top;
        background: $surface;
        border-bottom: solid $primary;
    }

    #header-main {
        height: 3;
        layout: horizontal;
        align-vertical: middle;
        padding: 0 1;
    }

    #app-title {
        width: auto;
        text-style: bold;
        color: $primary;
        padding-right: 2;
    }

    #header-version {
        width: auto;
        color: $text-muted;
        padding-right: 2;
    }

    #root-label {
        width: 1fr;
        color: $secondary;
        text-overflow: ellipsis;
    }

    #global-instance-select {
        width: 28;
        height: 3;
    }

    #global-status-badge {
        margin-left: 1;
        margin-right: 1;
    }

    #global-toks {
        width: auto;
        min-width: 12;
        color: $success;
        text-style: bold;
    }

    #nav-tabs {
        height: 3;
        dock: top;
    }

    #main-switcher {
        width: 1fr;
        height: 1fr;
    }

    Footer {
        dock: bottom;
    }
    """

    BINDINGS = [
        Binding("1", "go_tab('dashboard')", "Overview", priority=False, show=False),
        Binding("2", "go_tab('models')", "Models", priority=False, show=False),
        Binding("3", "go_tab('launch')", "Launch", priority=False, show=False),
        Binding("4", "go_tab('requests')", "Requests", priority=False, show=False),
        Binding("5", "go_tab('logs')", "Logs", priority=False, show=False),
        Binding("6", "go_tab('system')", "System", priority=False, show=False),
        Binding("ctrl+k", "command_palette", "Command palette", priority=True),
        Binding("f1", "show_help", "Help", priority=True),
        Binding("question_mark", "show_help", "Help", priority=False, show=False),
        Binding("o", "open_web", "Open web console", priority=False),
        Binding("t", "cycle_theme", "Theme", priority=False),
        Binding("ctrl+r", "refresh_active", "Refresh view", priority=False, show=False),
        Binding("q", "request_quit", "Quit", priority=False),
    ]

    def __init__(
        self,
        root: Path | str | None = None,
        instance_id: str | None = None,
        api_key: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        resolved = Path(root).expanduser().resolve() if root is not None else (paths.resolve_basalt_root() or Path.cwd())
        self._root = resolved
        self.api_key = api_key if api_key is not None else (os.environ.get("BASALT_API_KEY") or None)
        self.supervisor: Any = InstanceSupervisor(root=resolved, api_key=self.api_key)
        self.current_instance_id: str | None = instance_id
        self.profile_store: Any = ProfileStore()
        self._families: dict[str, Any] = {}
        self._flags: dict[str, Any] = {}
        self._last_snap: RuntimeSnapshot | None = None
        self._tick_running = False
        self._initializing = False
        self._syncing_inst_select = False
        self._quitting = False
        self.active_view_id = "view-dashboard"
        register_themes(self)

    @property
    def root(self) -> Path:  # type: ignore[override]
        return self._root

    @root.setter
    def root(self, value: Path | str) -> None:
        self._root = Path(value).expanduser().resolve()

    def compose(self) -> ComposeResult:
        with Vertical(id="app-topbar"):
            with Horizontal(id="header-main"):
                yield Static("Basalt Launcher", id="app-title", markup=False)
                yield Static("", id="header-version", markup=False)
                yield Static(str(self._root), id="root-label", markup=False)
                yield Select([("All instances", "__all__")], value="__all__", allow_blank=False, compact=True, id="global-instance-select")
                yield StatusBadge("Starting", "muted", id="global-status-badge")
                yield Static("", id="global-toks", markup=False)
            yield Tabs(*(Tab(label, id=nav_id) for _, nav_id, _, label in TAB_DEFINITIONS), id="nav-tabs")
        with ContentSwitcher(initial="view-dashboard", id="main-switcher"):
            yield DashboardView(id="view-dashboard")
            yield ModelsView(id="view-models")
            yield LaunchView(id="view-launch")
            yield RequestsView(id="view-requests")
            yield LogsView(id="view-logs")
            yield SystemView(id="view-system")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Basalt Launcher"
        self.query_one("#main-switcher", ContentSwitcher).current = "view-dashboard"
        try:
            default_info = self.supervisor.get_instance(None).info
            if self.current_instance_id is None:
                self.current_instance_id = default_info.instance_id
        except Exception:
            pass
        self._refresh_instance_select_options()

        tabs = self.query_one("#nav-tabs", Tabs)
        tabs.active = "nav-dashboard"
        self.query_one("#main-switcher", ContentSwitcher).current = "view-dashboard"

        for vid in ("view-requests", "view-logs"):
            v = self.query_one(f"#{vid}")
            setter = getattr(v, "set_active", None)
            if callable(setter):
                setter(False)

        self._initializing = True
        self.set_interval(2.0, self._schedule_header_tick)
        self.run_worker(self._initial_bootstrap, thread=True, name="bootstrap")
        self._schedule_header_tick()

    # ------------------------------------------------------------------
    # AppContext services
    # ------------------------------------------------------------------

    def current_client(self, timeout: float | None = None):
        iid = self.current_instance_id
        if iid is None:
            iid = self.supervisor.get_instance(None).info.instance_id
        return self.supervisor.get_instance(iid).client(timeout=timeout)

    def client_for(self, instance_id: str, timeout: float | None = None):
        return self.supervisor.get_instance(instance_id).client(timeout=timeout)

    def family_catalog_for(self, root: Path | str | None = None):
        key = str(Path(root).resolve() if root is not None else self._root)
        if key not in self._families:
            from basalt_launcher.model_family import ModelFamilyCatalog

            self._families[key] = ModelFamilyCatalog(key, cache_path=paths.model_cache_path())
        return self._families[key]

    def flag_catalog_for(self, root: Path | str | None = None):
        key = str(Path(root).resolve() if root is not None else self._root)
        if key not in self._flags:
            from basalt_launcher.flags_catalog import FlagCatalog

            self._flags[key] = FlagCatalog(key)
        return self._flags[key]

    def switch_instance(self, instance_id: str | None) -> None:
        self.current_instance_id = instance_id
        self._refresh_instance_select_options()
        self._refresh_all_views()
        self._schedule_header_tick()

    def switch_root(self, root: Path | str) -> None:
        p = Path(root).expanduser().resolve()
        self._root = p
        try:
            self.supervisor.set_root(p)
        except Exception as exc:
            self.notify_info(f"Root changed locally (supervisor set_root failed: {exc})")
        self.query_one("#root-label", Static).update(str(p))
        try:
            settings = paths.load_settings()
            settings["root"] = str(p)
            paths.save_settings(settings)
        except OSError:
            pass
        self._families.clear()
        self._flags.clear()
        self._refresh_instance_select_options()
        self._refresh_all_views()

    def copy_text(self, text: str) -> None:
        try:
            self.copy_to_clipboard(text)
        except Exception:
            pass
        if os.name == "nt":
            def _clip() -> None:
                try:
                    payload = b"\xff\xfe" + text.encode("utf-16-le")
                    subprocess.run(
                        ["clip.exe"],
                        input=payload,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        timeout=3,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass

            threading.Thread(target=_clip, name="clip-copy", daemon=True).start()

    def notify_info(self, message: str) -> None:
        def _do() -> None:
            try:
                self.notify(message, timeout=4)
            except Exception:
                pass

        try:
            if threading.current_thread() is threading.main_thread():
                _do()
            else:
                self.call_from_thread(_do)
        except Exception:
            pass

    def open_url(self, url: str) -> None:
        try:
            webbrowser.open(url, new=2)
        except Exception as exc:
            self.notify_info(f"Could not open browser: {exc}")

    # ------------------------------------------------------------------
    # Tab and instance selection
    # ------------------------------------------------------------------

    def switch_tab(self, name: str) -> None:
        target = name
        for short, nav_id, view_id, _ in TAB_DEFINITIONS:
            if name in (short, view_id, nav_id):
                target = view_id
                break
        if not any(view_id == target for _, _, view_id, _ in TAB_DEFINITIONS):
            return
        nav_id = next(nav_id for _, nav_id, view_id, _ in TAB_DEFINITIONS if view_id == target)
        self.query_one("#main-switcher", ContentSwitcher).current = target
        self.query_one("#nav-tabs", Tabs).active = nav_id
        self._activate_view(target)

    def _activate_view(self, view_id: str) -> None:
        self.active_view_id = view_id
        for _, _, vid, _ in TAB_DEFINITIONS:
            v = self.query_one(f"#{vid}")
            setter = getattr(v, "set_active", None)
            if callable(setter):
                try:
                    setter(vid == view_id)
                except Exception:
                    pass
        v = self.query_one(f"#{view_id}")
        refresher = getattr(v, "refresh_data", None)
        if callable(refresher):
            try:
                refresher()
            except Exception:
                pass

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        tab_id = event.tab.id or ""
        for _, nav_id, view_id, _ in TAB_DEFINITIONS:
            if tab_id == nav_id:
                switcher = self.query_one("#main-switcher", ContentSwitcher)
                if switcher.current != view_id:
                    switcher.current = view_id
                self._activate_view(view_id)
                break

    def _refresh_instance_select_options(self) -> None:
        sel = self.query_one("#global-instance-select", Select)
        try:
            infos = self.supervisor.list_instances()
        except Exception:
            infos = []
        opts: list[tuple[str, str]] = [("All instances", "__all__")]
        for info in infos:
            label = f"{info.name} ({info.port})"
            opts.append((label, str(info.instance_id)))
        value = "__all__" if self.current_instance_id is None else str(self.current_instance_id)
        if value != "__all__" and all(v != value for _, v in opts):
            opts.append((f"{value} (unregistered)", value))
        self._syncing_inst_select = True
        try:
            sel.set_options(opts)
            sel.value = value
        finally:
            self._syncing_inst_select = False

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "global-instance-select":
            return
        if self._syncing_inst_select:
            return
        val = str(event.value)
        if val == "Select.NULL" or val == "None":
            return
        target: str | None = None if val == "__all__" else val
        if target != self.current_instance_id:
            self.current_instance_id = target
            self._refresh_all_views()
            self._schedule_header_tick()

    # ------------------------------------------------------------------
    # Background status tick and initial discovery
    # ------------------------------------------------------------------

    def _schedule_header_tick(self) -> None:
        if self._tick_running or self._quitting or not self.is_running:
            return
        self._tick_running = True
        self.run_worker(self._tick_worker, thread=True, name="header-tick")

    def _tick_worker(self) -> None:
        try:
            iid = self.current_instance_id
            if iid is None:
                snap = None
            else:
                snap = self.supervisor.snapshot(iid)
            self.call_from_thread(self._apply_header_snapshot, snap)
        except Exception as exc:
            try:
                self.call_from_thread(self._apply_header_error, str(exc))
            except Exception:
                pass
        finally:
            self._tick_running = False

    def _apply_header_snapshot(self, snap: RuntimeSnapshot | None) -> None:
        badge = self.query_one("#global-status-badge", StatusBadge)
        toks = self.query_one("#global-toks", Static)
        if snap is None:
            if self.current_instance_id is None:
                try:
                    infos = self.supervisor.list_instances()
                    badge.update_badge(f"{len(infos)} instance(s)", "accent")
                    toks.update("all instances")
                except Exception:
                    badge.update_badge("All", "accent")
            return
        self._last_snap = snap
        kind = "muted"
        if snap.paused or snap.phase == "paused":
            kind = "accent"
        elif snap.mode == "runtime" and snap.phase in ("running", "idle"):
            kind = "ok"
        elif snap.phase in ("loading", "starting") or snap.mode == "runtime":
            kind = "warn"
        label = snap.status or "Stopped"
        badge.update_badge(f"{label} #{snap.port}", kind)
        tok_txt = f"{snap.tok_s:.1f} tok/s" if isinstance(snap.tok_s, (int, float)) else (f"q:{snap.queued}" if snap.queued else "-")
        toks.update(tok_txt)

    def _apply_header_error(self, message: str) -> None:
        badge = self.query_one("#global-status-badge", StatusBadge)
        badge.update_badge("Status unavailable", "warn")

    def _initial_bootstrap(self) -> None:
        try:
            self.supervisor.discover_external()
        except Exception:
            pass
        version_text = ""
        exe = paths.basalt_executable(self._root)
        if exe.is_file():
            try:
                proc = subprocess.run(
                    [str(exe), "--version"],
                    cwd=str(self._root),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                first = (proc.stdout or "").strip().splitlines()
                version_text = first[0].strip() if first else ""
            except (OSError, subprocess.SubprocessError):
                pass

        def _apply() -> None:
            if self._quitting:
                return
            self._initializing = False
            if version_text:
                self.query_one("#header-version", Static).update(version_text)
            self._refresh_instance_select_options()
            self._refresh_all_views()
            self._schedule_header_tick()

        try:
            self.call_from_thread(_apply)
        except Exception:
            pass

    def _refresh_all_views(self) -> None:
        if not self.is_running:
            return
        for _, _, vid, _ in TAB_DEFINITIONS:
            try:
                v = self.query_one(f"#{vid}")
                refresher = getattr(v, "refresh_data", None)
                if callable(refresher):
                    refresher()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Actions and palette
    # ------------------------------------------------------------------

    def action_go_tab(self, name: str) -> None:
        self.switch_tab(name)

    def action_show_help(self) -> None:
        bindings = [
            ("1 - 6", "Switch between Overview, Models, Launch, Requests, Logs, System"),
            ("Ctrl+K / Ctrl+P", "Open fuzzy command palette"),
            ("F1 / ?", "Show this keyboard help overlay"),
            ("Tab / Shift+Tab", "Move keyboard focus between panels and controls"),
            ("j / k or arrows", "Move selection in lists and tables"),
            ("/", "Focus filter box on Models, Requests and Logs views"),
            ("Enter", "Open selected item details or actions"),
            ("Esc", "Close modal / cancel dialog"),
            ("r / Ctrl+R", "Refresh current view data"),
            ("o / b", "Open Basalt web console in browser (b on Overview)"),
            ("t", "Cycle terminal color themes"),
            ("s", "Stop / start server on Overview; sleep on Models"),
            ("l / u / w", "Load / Unload / Wake model on Models view"),
            ("g", "Run --gpu-plan VRAM fit precheck on Models view"),
            ("e", "Edit selected model entry overrides on Models view"),
            ("a", "Answer now for thinking request on Requests view"),
            ("f / p", "Follow / pause buffer on Logs view"),
            ("q", "Quit launcher (asks before stopping or leaving running servers)"),
        ]
        extra = "All views support mouse clicks and wheel scrolling. Server processes keep running when you leave the launcher open or closed unless explicitly stopped."
        self.push_screen(HelpModal(bindings=bindings, title="Basalt Launcher - Keyboard and mouse guide", extra_text=extra))

    def action_open_web(self) -> None:
        snap = self._last_snap
        if snap is not None and snap.web_url:
            self.open_url(f"{snap.web_url}/")
            return
        try:
            info = self.supervisor.get_instance(self.current_instance_id).info
            self.open_url(f"{info.web_url}/")
        except Exception:
            self.notify_info("No instance URL available")

    def action_cycle_theme(self) -> None:
        available = [t for t in THEME_CYCLE if t in self.available_themes]
        if not available:
            return
        current = self.theme
        idx = available.index(current) if current in available else -1
        self.theme = available[(idx + 1) % len(available)]
        self.notify_info(f"Theme: {self.theme}")

    def action_refresh_active(self) -> None:
        v = self.query_one(f"#{self.active_view_id}")
        refresher = getattr(v, "refresh_data", None)
        if callable(refresher):
            refresher()

    def get_system_commands(self, screen: Any) -> list[Any]:
        base = list(super().get_system_commands(screen))
        extra: list[tuple[str, str, Any, bool]] = []
        for short, _, _, label in TAB_DEFINITIONS:
            extra.append((f"Go to {label[2:]}", f"Switch to tab {short}", lambda s=short: self.switch_tab(s), True))
        try:
            for info in self.supervisor.list_instances():
                iid = str(info.instance_id)
                extra.append((
                    f"Switch to instance {info.name} ({info.port})",
                    f"Select instance {iid}",
                    lambda i=iid: self.switch_instance(i),
                    True,
                ))
        except Exception:
            pass
        extra.extend([
            ("Show all instances overview", "Dashboard with all instances", lambda: (self.switch_instance(None), self.switch_tab("dashboard")), True),
            ("Run Basalt doctor", "Open System tab and run doctor", lambda: self._palette_run_doctor(), True),
            ("Open web console", "Open server web UI in browser", self.action_open_web, True),
            ("Copy OpenAI API base URL", "Copy current server /v1 URL to clipboard", self._palette_copy_api, True),
            ("Open configuration file editor", "Edit basalt_config.json with validation", self._palette_edit_config, True),
            ("Refresh all views", "Reload data on every management view", self._refresh_all_views, True),
        ])
        for name in THEME_CYCLE:
            if name in self.available_themes:
                extra.append((f"Switch theme to {name}", "Change terminal color theme", lambda n=name: self._set_theme(n), False))
        return base + extra

    def _set_theme(self, name: str) -> None:
        if name in self.available_themes:
            self.theme = name

    def _palette_copy_api(self) -> None:
        try:
            self.copy_text(f"{self.current_client().base_url}/v1")
            self.notify_info("Copied OpenAI API base URL")
        except Exception as exc:
            self.notify_info(f"Copy failed: {exc}")

    def _palette_run_doctor(self) -> None:
        self.switch_tab("system")
        sys_view = self.query_one("#view-system", SystemView)
        self.call_after_refresh(sys_view.run_doctor_check)

    def _palette_edit_config(self) -> None:
        self.switch_tab("system")
        sys_view = self.query_one("#view-system", SystemView)
        self.call_after_refresh(lambda: sys_view.query_one("#btn-open-cfg-editor", Button).press())

    def action_request_quit(self) -> None:
        if self._quitting:
            return
        running = self._has_running_instances()
        if not running:
            self.exit()
            return
        choices = [
            ("leave", "Leave Basalt server(s) running and quit launcher"),
            ("stop", "Stop current Basalt instance and quit"),
            ("cancel", "Cancel - stay in launcher"),
        ]
        self.push_screen(ChoiceModal("Basalt is still running - what should happen on quit?", choices), self._on_quit_choice)

    def _has_running_instances(self) -> bool:
        if self._last_snap is not None and self._last_snap.mode == "runtime":
            return True
        try:
            for info in self.supervisor.list_instances():
                if info.status == "running":
                    return True
        except Exception:
            pass
        return False

    def _on_quit_choice(self, choice: Any) -> None:
        if choice == "leave":
            self._quitting = True
            self.exit()
        elif choice == "stop":
            self._quitting = True
            iid = self.current_instance_id
            def _stop_then_exit() -> None:
                try:
                    self.supervisor.stop_instance(iid)
                except Exception:
                    pass
                try:
                    self.call_from_thread(self.exit)
                except Exception:
                    pass

            threading.Thread(target=_stop_then_exit, name="quit-stop", daemon=True).start()

    def on_shutdown(self) -> None:
        self._quitting = True
        try:
            close_fn = getattr(self.supervisor, "close", None)
            if callable(close_fn):
                close_fn()
        except Exception:
            pass
