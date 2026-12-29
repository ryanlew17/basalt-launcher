"""BasaltLauncherApp: top-level Textual application and AppContext implementation."""

from __future__ import annotations

import os
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.events import Key
from textual.notifications import SeverityLevel
from textual.screen import ModalScreen, Screen
from rich.text import Text
from textual.widgets import ContentSwitcher, Input, Select, Static, Tab, Tabs, TextArea
from textual.widgets._toast import ToastRack

from basalt_launcher import paths
from basalt_launcher.api import BasaltClient
from basalt_launcher.modals import ChoiceModal, HelpModal
from basalt_launcher.process import InstanceSupervisor
from basalt_launcher.profiles import ProfileStore
from basalt_launcher.screens.dashboard import DashboardView
from basalt_launcher.screens.launch import LaunchView
from basalt_launcher.screens.logs import LogsView
from basalt_launcher.screens.models import ModelsView
from basalt_launcher.screens.requests import RequestsView
from basalt_launcher.screens.system import SystemView
from basalt_launcher.theme import load_global_css, register_themes
from basalt_launcher.toasts import MainScreen, polish_toast_rack
from basalt_launcher.types import RuntimeSnapshot, clean_error_message
from basalt_launcher.widgets import StatusBadge, render_key_hints

TAB_DEFINITIONS: list[tuple[str, str, str, str]] = [
    ("dashboard", "nav-dashboard", "view-dashboard", "1 Overview"),
    ("models", "nav-models", "view-models", "2 Models"),
    ("launch", "nav-launch", "view-launch", "3 Launch & Profiles"),
    ("requests", "nav-requests", "view-requests", "4 Requests"),
    ("logs", "nav-logs", "view-logs", "5 Logs"),
    ("system", "nav-system", "view-system", "6 System"),
]

THEME_CYCLE = ["basalt-dark", "dracula", "nord", "catppuccin-mocha", "tokyo-night"]
GLOBAL_VIEW_EXCLUDE = {"1", "2", "3", "4", "5", "6", "o", "t", "q", "question_mark", "slash_question"}


class BasaltLauncherApp(App):
    """Standalone terminal manager for one or more Basalt servers."""

    CSS = load_global_css() + """
    #header-main {
        height: 3;
        width: 1fr;
        layout: horizontal;
        align-vertical: middle;
        background: $surface;
        padding: 0 1;
    }

    #app-title {
        width: auto;
        height: 1;
        margin-top: 1;
        content-align: left middle;
        padding: 0;
    }

    #header-version {
        width: auto;
        height: 1;
        margin-top: 1;
        margin-left: 1;
        margin-right: 0;
        color: #9fb0c9;
        background: #1f2d44;
        padding: 0 1;
    }

    #root-label {
        width: 1fr;
        height: 1;
        margin-top: 1;
        margin-left: 2;
        margin-right: 2;
        content-align: left middle;
        color: #7d8ea8;
        text-overflow: ellipsis;
    }

    #global-toks {
        width: auto;
        height: 1;
        margin-top: 1;
        margin-left: 2;
        content-align: right middle;
        color: $success;
        text-style: bold;
        padding: 0;
    }

    #global-status-badge {
        height: 1;
        width: auto;
        margin-top: 1;
        margin-left: 2;
        margin-right: 0;
    }

    #global-instance-select {
        width: 26;
        height: 3;
        margin-left: 2;
        margin-right: 0;
    }

    #nav-tabs {
        height: 2;
        width: 1fr;
        background: $surface;
    }

    #nav-tabs Tab {
        padding: 0 2;
    }

    #main-switcher {
        width: 1fr;
        height: 1fr;
    }

    #keybar {
        height: 2;
        width: 1fr;
        border-top: solid #334155;
        background: #0a0e16;
        color: $foreground;
        padding: 0 1;
        overflow: hidden hidden;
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
        self._quitting = False
        self._switching_tab = False
        self._inst_select_guard_until = 0.0
        self._focus_timer = None
        self._focus_attempts = 0
        self.active_view_id = "view-dashboard"
        register_themes(self)

    @property
    def root(self) -> Path:  # type: ignore[override]
        return self._root

    @root.setter
    def root(self, value: Path | str) -> None:
        self._root = Path(value).expanduser().resolve()

    def compose(self) -> ComposeResult:
        with Horizontal(id="header-main"):
            title = Text()
            title.append("Basalt ", style="bold #2dd4bf")
            title.append("Launcher", style="bold #f8fafc")
            yield Static(title, id="app-title", markup=False)
            yield Static("", id="header-version", markup=False)
            yield Static(str(self._root), id="root-label", markup=False)
            yield Static("", id="global-toks", markup=False)
            yield StatusBadge("Stopped", "muted", id="global-status-badge")
            sel = Select([("All instances", "__all__")], value="__all__", allow_blank=False, id="global-instance-select")
            sel.tooltip = "Switch active Basalt instance"
            yield sel
        yield Tabs(*(Tab(label, id=nav_id) for _, nav_id, _, label in TAB_DEFINITIONS), id="nav-tabs")
        with ContentSwitcher(initial="view-dashboard", id="main-switcher"):
            yield DashboardView(id="view-dashboard")
            yield ModelsView(id="view-models")
            yield LaunchView(id="view-launch")
            yield RequestsView(id="view-requests")
            yield LogsView(id="view-logs")
            yield SystemView(id="view-system")
        yield Static("", id="keybar", markup=False)

    def on_mount(self) -> None:
        self.title = "Basalt Launcher"
        try:
            if self.current_instance_id is None:
                self.current_instance_id = self.supervisor.get_instance(None).info.instance_id
        except Exception:
            if self.current_instance_id is None:
                self.current_instance_id = "default"
        self._refresh_instance_select_options()
        self._switching_tab = True
        try:
            self.query_one("#nav-tabs", Tabs).active = "nav-dashboard"
            self.query_one("#main-switcher", ContentSwitcher).current = "view-dashboard"
        finally:
            self._switching_tab = False
        self._activate_view("view-dashboard", move_focus=True)
        self.set_interval(2.0, self._schedule_header_tick)
        self.run_worker(self._initial_bootstrap, thread=True, name="bootstrap")
        self._schedule_header_tick()

    # ------------------------------------------------------------------
    # AppContext services
    # ------------------------------------------------------------------

    def _resolve_client_instance_id(self, instance_id: str | None = None) -> str:
        iid = instance_id if instance_id is not None else self.current_instance_id
        if iid is not None:
            return str(iid)
        return str(self.supervisor.get_instance(None).info.instance_id)

    def current_client(self, timeout: float | None = None):
        """Shared poller client for current instance (do NOT close)."""
        return self.supervisor.client_for(self._resolve_client_instance_id(), timeout=timeout)

    def client_for(self, instance_id: str, timeout: float | None = None):
        return self.supervisor.client_for(instance_id, timeout=timeout)

    def new_client(self, instance_id: str | None = None, timeout: float | None = None) -> BasaltClient:
        """Private caller-owned client; caller MUST close() it in finally. Safe for control actions."""
        iid = self._resolve_client_instance_id(instance_id)
        factory = getattr(self.supervisor, "new_client", None)
        if callable(factory):
            return factory(iid, timeout=timeout)
        return BasaltClient(host="127.0.0.1", port=8080, api_key=self.api_key, timeout=timeout or 5.0)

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
            self.notify_info(f"Root changed locally ({clean_error_message(exc, 70)})")
        self.query_one("#root-label", Static).update(str(p))
        try:
            settings = paths.load_settings()
            settings["root"] = str(p)
            paths.save_settings(settings)
        except OSError:
            pass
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

    def get_default_screen(self) -> Screen:
        return MainScreen(id="_default")

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
        markup: bool = False,
    ) -> None:
        super().notify(message, title=title, severity=severity, timeout=timeout, markup=markup)

    def _refresh_notifications(self) -> None:
        try:
            screen = self.screen
        except Exception:
            return
        rack = next((child for child in screen.children if isinstance(child, ToastRack)), None)
        if rack is not None:
            polish_toast_rack(rack)
            self.call_later(rack.show, self._notifications)

    def notify_info(
        self,
        message: str,
        severity: SeverityLevel = "information",
        title: str = "",
        timeout: float = 3.5,
    ) -> None:
        clean = clean_error_message(message, 160)
        sev: SeverityLevel = severity if severity in ("information", "warning", "error") else "information"
        clean_title = clean_error_message(title, 48) if title else ""

        def _do() -> None:
            try:
                self.notify(clean, title=clean_title, severity=sev, timeout=timeout, markup=False)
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

    def open_prompt_lab(self) -> None:
        from basalt_launcher.prompt_lab import PromptLabModal

        modal = PromptLabModal(
            root=self._root,
            client_factory=lambda: self.new_client(timeout=10.0),
            initial_model=(self._last_snap.models[0].get("id") if self._last_snap and self._last_snap.models else None) or None,
        )
        self.push_screen(modal)

    def open_benchmark(self) -> None:
        from basalt_launcher.prompt_lab import BenchmarkModal

        def _status() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            try:
                infos = self.supervisor.list_instances()
            except Exception:
                infos = []
            seen_ports: set[int] = set()
            for info in infos:
                if info.port in seen_ports:
                    continue
                seen_ports.add(info.port)
                loaded = False
                running = False
                c = self.new_client(instance_id=info.instance_id, timeout=1.0)
                try:
                    h = c.health(timeout=1.0)
                    running = h.get("service") == "basalt"
                    loaded = bool(h.get("loaded")) or bool(h.get("loading"))
                except Exception:
                    running = False
                finally:
                    try:
                        c.close()
                    except Exception:
                        pass
                out.append({"instance_id": info.instance_id, "port": info.port, "loaded": loaded, "running": running})
            return out

        cfg_path = self.supervisor.get_instance(self._resolve_client_instance_id()).info.config_path
        modal = BenchmarkModal(
            root=self._root,
            config_path=cfg_path,
            server_status_fn=_status,
        )
        self.push_screen(modal)

    # ------------------------------------------------------------------
    # Tab, focus, and key routing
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
        self._switching_tab = True
        try:
            self.query_one("#main-switcher", ContentSwitcher).current = target
            self.query_one("#nav-tabs", Tabs).active = nav_id
        finally:
            self._switching_tab = False
        self._activate_view(target, move_focus=True)

    def open_family_profiles(self, family_id: str, prefer_profile_id: str | None = None) -> None:
        """Switch to Launch & Profiles filtered to a model family (Models <-> Profiles linkage)."""
        self.switch_tab("launch")
        try:
            lv = self.query_one("#view-launch")
            fn = getattr(lv, "open_for_family", None)
            if callable(fn):
                fn(family_id, prefer_profile_id)
        except Exception as exc:
            self.notify_info(f"Could not open family profiles: {clean_error_message(exc)}")

    def open_models_for_family(self, family_id: str) -> None:
        """Switch to Models focused on a model family (Launch <-> Models linkage)."""
        self.switch_tab("models")
        try:
            mv = self.query_one("#view-models")
            fn = getattr(mv, "show_family", None)
            if callable(fn):
                fn(family_id)
        except Exception as exc:
            self.notify_info(f"Could not open models family: {clean_error_message(exc)}")

    def _activate_view(self, view_id: str, move_focus: bool = False) -> None:
        self.active_view_id = view_id
        for _, _, vid, _ in TAB_DEFINITIONS:
            v = self.query_one(f"#{vid}")
            setter = getattr(v, "set_active", None)
            if callable(setter):
                try:
                    setter(vid == view_id)
                except Exception:
                    pass
        self._update_keybar()
        if move_focus:
            self._schedule_view_focus()

    def _schedule_view_focus(self) -> None:
        if self._focus_timer is not None:
            try:
                self._focus_timer.stop()
            except Exception:
                pass
        self._focus_attempts = 0
        self._focus_timer = self.set_timer(0.05, self._focus_tick)

    def _focus_tick(self) -> None:
        if self._quitting or not self.is_running:
            self._focus_timer = None
            return
        try:
            self._focus_attempts += 1
            self._focus_active_view()
            view = self.query_one(f"#{self.active_view_id}")
            inside = self.focused is not None and (self.focused is view or view in self.focused.ancestors_with_self)
            if not inside and self._focus_attempts < 5:
                self._focus_timer = self.set_timer(0.06, self._focus_tick)
            else:
                self._focus_timer = None
        except Exception:
            self._focus_timer = None

    def _focus_active_view(self) -> None:
        try:
            view = self.query_one(f"#{self.active_view_id}")
            focus_fn = getattr(view, "focus_default", None)
            if callable(focus_fn):
                focus_fn()
            if self.focused is None or (self.focused is not view and view not in self.focused.ancestors_with_self):
                focused_any = False
                for child in view.query("*"):
                    if getattr(child, "focusable", False) and child.display and child.visible:
                        child.focus()
                        focused_any = True
                        break
                if not focused_any and self.focused is not None:
                    view.can_focus = True
                    view.focus()
        except Exception:
            pass

    def _update_keybar(self) -> None:
        hints: list[tuple[str, str]] = []
        try:
            view = self.query_one(f"#{self.active_view_id}")
            getter = getattr(view, "key_hints", None)
            if callable(getter):
                hints = list(getter() or [])[:7]
        except Exception:
            hints = []
        right_hints = [("1-6", "Tabs"), ("Ctrl+K", "Palette"), ("?", "Help"), ("q", "Quit")]
        try:
            kb = self.query_one("#keybar", Static)
        except Exception:
            return
        inner_w = kb.size.width
        content_w = inner_w if inner_w > 0 else max(0, self.size.width - 2)
        kb.update(render_key_hints(hints, right_hints, width=content_w))

    def on_resize(self) -> None:
        self._update_keybar()

    def on_key(self, event: Key) -> None:
        if len(self.screen_stack) > 1 or isinstance(self.screen, ModalScreen):
            return
        focused = self.focused
        if isinstance(focused, (Input, TextArea, Select)):
            return
        if event.key == "slash":
            key = "/"
        elif event.character and len(event.character) == 1:
            key = event.character
        else:
            return
        if key in GLOBAL_VIEW_EXCLUDE or key.lower() in {"1", "2", "3", "4", "5", "6"}:
            return
        try:
            view = self.query_one(f"#{self.active_view_id}")
            handler = getattr(view, "handle_shortcut", None)
            if callable(handler) and handler(key):
                event.stop()
                event.prevent_default()
                self._update_keybar()
        except Exception as exc:
            event.stop()
            event.prevent_default()
            self.notify_info(f"Action failed: {clean_error_message(exc)}")

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        if self._switching_tab:
            return
        tab_id = event.tab.id or ""
        for _, nav_id, view_id, _ in TAB_DEFINITIONS:
            if tab_id == nav_id:
                switcher = self.query_one("#main-switcher", ContentSwitcher)
                if switcher.current != view_id:
                    switcher.current = view_id
                if self.active_view_id != view_id or self.focused is None or view_id not in (self.focused.id or ""):
                    self._activate_view(view_id, move_focus=True)
                break

    def _refresh_instance_select_options(self) -> None:
        sel = self.query_one("#global-instance-select", Select)
        try:
            infos = self.supervisor.list_instances()
        except Exception:
            infos = []
        opts: list[tuple[str, str]] = [("All instances", "__all__")]
        for info in infos:
            opts.append((f"{info.name} ({info.port})", str(info.instance_id)))
        value = "__all__" if self.current_instance_id is None else str(self.current_instance_id)
        if value != "__all__" and all(v != value for _, v in opts):
            opts.append((f"{value} (unregistered)", value))
        self._inst_select_guard_until = time.monotonic() + 0.4
        sel.set_options(opts)
        sel.value = value

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "global-instance-select":
            return
        if time.monotonic() < self._inst_select_guard_until:
            return
        if event.value != event.select.value or str(event.value) == "Select.NULL":
            return
        val = str(event.value)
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
            snap = self.supervisor.snapshot(iid) if iid is not None else None
            self.call_from_thread(self._apply_header_snapshot, snap)
        except Exception:
            try:
                self.call_from_thread(self._apply_header_error, "Status unavailable")
            except Exception:
                pass
        finally:
            self._tick_running = False

    def _apply_header_snapshot(self, snap: RuntimeSnapshot | None) -> None:
        if self._quitting:
            return
        badge = self.query_one("#global-status-badge", StatusBadge)
        toks = self.query_one("#global-toks", Static)
        if snap is None:
            try:
                infos = self.supervisor.list_instances()
                running_n = sum(1 for i in infos if i.status == "running")
                badge.update_badge(f"{running_n}/{len(infos)} running", "accent" if running_n else "muted")
            except Exception:
                badge.update_badge("All", "accent")
            toks.update("-")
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
        badge.update_badge(str(label), kind)
        toks.update(f"{snap.tok_s:.1f} tok/s" if isinstance(snap.tok_s, (int, float)) else (f"q:{snap.queued}" if snap.queued else ""))

    def _apply_header_error(self, message: str) -> None:
        self.query_one("#global-status-badge", StatusBadge).update_badge("Status unavailable", "warn")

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
            if version_text:
                self.query_one("#header-version", Static).update(version_text)
            self._refresh_instance_select_options()
            self._refresh_all_views()
            self._schedule_view_focus()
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
            ("1 - 6", "Switch Overview, Models, Launch, Requests, Logs, System"),
            ("Ctrl+K / Ctrl+P", "Open command palette"),
            ("F1 / ?", "Keyboard help (when not typing in an input)"),
            ("Tab / Shift+Tab", "Move focus between controls"),
            ("Arrows / Enter", "Navigate list/table rows and activate"),
            ("Esc", "Close modal or cancel dialog"),
            ("Ctrl+R", "Refresh the current view"),
            ("o", "Open Basalt web console in browser"),
            ("t", "Cycle color theme"),
            ("q", "Quit launcher (asks what to do when servers are running)"),
        ]
        view_hints: list[tuple[str, str]] = []
        try:
            v = self.query_one(f"#{self.active_view_id}")
            hints_fn = getattr(v, "key_hints", None)
            if callable(hints_fn):
                view_hints = [(k, f"Current view: {label}") for k, label in (hints_fn() or [])]
        except Exception:
            view_hints = []
        extra = "View-specific keys are shown in the bottom key bar and also listed below when active. All panels support mouse clicks and wheel scrolling. Servers keep running when you close the launcher unless you choose to stop them."
        self.push_screen(HelpModal(bindings=view_hints + bindings, title="Basalt Launcher - Keyboard and mouse guide", extra_text=extra))

    def action_open_web(self) -> None:
        if self._last_snap is not None and self._last_snap.web_url:
            self.open_url(f"{self._last_snap.web_url}/")
            return
        try:
            info = self.supervisor.get_instance(self._resolve_client_instance_id()).info
            self.open_url(f"{info.web_url}/")
        except Exception:
            self.notify_info("No instance URL available")

    def action_cycle_theme(self) -> None:
        available = [t for t in THEME_CYCLE if t in self.available_themes]
        if not available:
            return
        idx = available.index(self.theme) if self.theme in available else -1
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
            extra.append((f"Go to {label[2:]}", f"Switch to {short} view", lambda s=short: self.switch_tab(s), True))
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
            ("Open Prompt Lab (test chat)", "Chat with a model to verify generation and Answer Now", self.open_prompt_lab, True),
            ("Run Benchmark (basalt-bench)", "Run standard benchmark presets (checks GPU is idle)", self.open_benchmark, True),
            ("Run Basalt doctor", "Open System tab and run doctor", self._palette_run_doctor, True),
            ("Open web console", "Open Basalt web UI in browser", self.action_open_web, True),
            ("Copy OpenAI API base URL", "Copy current server /v1 URL to clipboard", self._palette_copy_api, True),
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
        snap = self._last_snap
        url = (snap.api_url if snap else "") or self.current_client().base_url
        self.copy_text(f"{url}/v1")
        self.notify_info("Copied OpenAI API base URL")

    def _palette_run_doctor(self) -> None:
        self.switch_tab("system")
        sys_view = self.query_one("#view-system", SystemView)
        self.call_after_refresh(getattr(sys_view, "run_doctor_check"))

    def action_request_quit(self) -> None:
        if self._quitting:
            return
        if not self._has_running_instances():
            self._quitting = True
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
        if self._focus_timer is not None:
            try:
                self._focus_timer.stop()
            except Exception:
                pass
            self._focus_timer = None
        try:
            close_fn = getattr(self.supervisor, "close", None)
            if callable(close_fn):
                close_fn()
        except Exception:
            pass
