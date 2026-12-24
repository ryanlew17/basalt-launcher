"""Management view: ModelsView and GPU plan modal."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, Markdown, Select, Static, TabPane, TabbedContent, Tree

from basalt_launcher import paths as app_paths
from basalt_launcher.config_io import load_jsonc, save_json_with_backup
from basalt_launcher.doctor import run_config_check
from basalt_launcher.modals import ChoiceModal, ConfirmModal, FormField, FormModal
from basalt_launcher.planner import run_gpu_plan
from basalt_launcher.profiles import build_config
from basalt_launcher.types import ApiError, EnvironmentProfile, GpuPlanResult, ModelMeta, ModelRecipe
from basalt_launcher.widgets import fmt_bytes

_COMMON_KVS = ["fp16", "int8", "nvfp4", "fp8", "k8v4", "k8v5"]
_KV_FORMATS = ["int8", "nvfp4", "fp8", "fp16", "k8v4", "k8v5"]
_VERDICT_LABELS = {
    "fits": "VERDICT: FITS",
    "ram": "VERDICT: SPILLS EXPERTS TO RAM",
    "no": "VERDICT: NO - CANNOT START",
    "error": "VERDICT: ERROR",
}


def _norm_path(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path or "")))


def _abs_model_path(model: str, base_dir: Path) -> str:
    p = Path(str(model or ""))
    if not p.is_absolute():
        p = base_dir / p
    return os.path.normpath(os.path.abspath(str(p)))


def _nonempty(value: Any) -> bool:
    return value is not None and value != ""


def _str_or_empty(value: Any) -> str:
    return "" if value is None else str(value)


def _dedup(items: list[str]) -> list[str]:
    out: list[str] = []
    for it in items:
        s = str(it)
        if s not in out:
            out.append(s)
    return out


def _node_children(node: Any) -> list[Any]:
    return list(getattr(node, "children", ()) or ())


def _find_leaf(node: Any, key: str) -> Any | None:
    data = getattr(node, "data", None)
    if isinstance(data, tuple) and len(data) == 2 and data[0] == "model" and data[1] == key:
        return node
    for child in _node_children(node):
        found = _find_leaf(child, key)
        if found is not None:
            return found
    return None


class GpuPlanModal(ModalScreen[dict[str, Any] | None]):
    """Dry-run GPU memory plan dialog. Dismisses {kv, max-context} on Use suggested."""

    BINDINGS = [Binding("escape", "cancel", "Close")]

    SCOPED_CSS = False

    DEFAULT_CSS = """
    GpuPlanModal {
        align: center middle;
        background: $background 60%;
    }
    GpuPlanModal .modal-dialog.gpu-plan-dialog {
        width: 88;
        max-width: 96%;
        height: auto;
        max-height: 92%;
    }
    GpuPlanModal .plan-row {
        height: auto;
        margin-bottom: 1;
    }
    GpuPlanModal .plan-row Select, GpuPlanModal .plan-row Input {
        width: 1fr;
        margin-right: 1;
    }
    GpuPlanModal #plan-result-scroll {
        height: 24;
        max-height: 45%;
        border: round $boost;
        margin-top: 1;
        padding: 0 1;
    }
    GpuPlanModal #gpu-plan-result {
        height: auto;
    }
    """

    def __init__(
        self,
        model_path: str,
        root: Path | str,
        default_kv: str = "int8",
        default_context: int = 262144,
        default_gpu: str = "0",
        kv_choices: list[str] | tuple[str, ...] = (),
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._model_path = str(model_path)
        self._root = Path(root)
        self._default_kv = str(default_kv or "int8")
        self._default_context = int(default_context or 262144)
        self._default_gpu = str(default_gpu or "0")
        self._kv_choices = list(kv_choices or ())
        self._last_result: GpuPlanResult | None = None
        self._planning = False

    def compose(self) -> ComposeResult:
        gpu_opts = _dedup(["0", "1", "all", self._default_gpu])
        kv_opts = _dedup([self._default_kv, *self._kv_choices, *_KV_FORMATS])
        with Vertical(classes="modal-dialog gpu-plan-dialog"):
            yield Static(f"GPU Plan - {Path(self._model_path).name}", classes="modal-title")
            with Horizontal(classes="plan-row"):
                yield Select(
                    [(g, g) for g in gpu_opts],
                    value=self._default_gpu if self._default_gpu in gpu_opts else "0",
                    allow_blank=False,
                    id="plan-gpu",
                )
                yield Select(
                    [(k, k) for k in kv_opts],
                    value=self._default_kv if self._default_kv in kv_opts else kv_opts[0],
                    allow_blank=False,
                    id="plan-kv",
                )
                yield Input(value=str(self._default_context), id="plan-context")
            with Horizontal(classes="modal-buttons"):
                yield Button("Run plan", id="btn-plan-run", variant="primary")
                yield Button("Use suggested values", id="btn-plan-use")
                yield Button("Close", id="btn-plan-close")
            with VerticalScroll(id="plan-result-scroll"):
                yield Static("Choose parameters and press Run plan. Dry-run only: no weights are loaded.", id="gpu-plan-result")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid in ("btn-plan-close", "btn-plan-cancel"):
            event.stop()
            self.dismiss(None)
        elif bid == "btn-plan-run":
            event.stop()
            self._start_plan()
        elif bid == "btn-plan-use":
            event.stop()
            self._use_suggested()

    def _start_plan(self) -> None:
        if self._planning:
            return
        gpu_val = self.query_one("#plan-gpu", Select).value
        gpu = "0" if gpu_val is Select.NULL else str(gpu_val)
        kv_val = self.query_one("#plan-kv", Select).value
        kv = "" if kv_val is Select.NULL else str(kv_val)
        raw_ctx = self.query_one("#plan-context", Input).value.strip()
        max_context: int | None = None
        if raw_ctx:
            try:
                max_context = int(raw_ctx)
            except ValueError:
                self.query_one("#gpu-plan-result", Static).update("max-context must be a whole number.")
                return
        self._planning = True
        self._last_result = None
        self.query_one("#btn-plan-run", Button).disabled = True
        self.query_one("#gpu-plan-result", Static).update("Planning memory layout (no weights loaded)...")
        app = self.app
        self.run_worker(
            lambda: self._plan_worker(app, gpu, kv, max_context),
            thread=True,
            group="gpu-plan-run",
        )

    def _plan_worker(self, app: Any, gpu: str, kv: str, max_context: int | None) -> None:
        try:
            res = run_gpu_plan(
                self._model_path,
                self._root,
                gpu=gpu,
                kv=kv or None,
                max_context=max_context,
            )
            if not isinstance(res, GpuPlanResult):
                res = GpuPlanResult(ok=False, verdict="error", error=f"Unexpected planner result: {type(res).__name__}")
        except Exception as exc:
            res = GpuPlanResult(ok=False, verdict="error", why=str(exc), error=f"GPU plan failed: {exc}")
        try:
            app.call_from_thread(self._apply_plan_result, res)
        except Exception:
            pass

    def _suggested_values(self) -> dict[str, Any] | None:
        res = self._last_result
        if res is None:
            return None
        largest = res.largest_context or (res.memory or {}).get("largest_context") or {}
        if not isinstance(largest, dict) or not largest:
            if res.kv and res.context:
                return {"kv": res.kv, "max-context": int(res.context)}
            return None
        chosen_kv = self.query_one("#plan-kv", Select).value
        chosen = chosen_kv if isinstance(chosen_kv, str) and chosen_kv in largest else None

        def _fits(k: str) -> int:
            vals = largest.get(k) or {}
            f = vals.get("fits") if isinstance(vals, dict) else None
            return int(f) if isinstance(f, (int, float)) and not isinstance(f, bool) else 0

        def _starts(k: str) -> int:
            vals = largest.get(k) or {}
            s = vals.get("starts") if isinstance(vals, dict) else None
            return int(s) if isinstance(s, (int, float)) and not isinstance(s, bool) else 0

        chosen_kv_key: str | None = None
        if chosen and _fits(chosen) > 0:
            chosen_kv_key = chosen
        else:
            for k in largest:
                if _fits(str(k)) > 0:
                    chosen_kv_key = str(k)
                    break
        if chosen_kv_key is None:
            if chosen:
                chosen_kv_key = chosen
            else:
                chosen_kv_key = str(next(iter(largest)))
        ctx_val = _fits(chosen_kv_key) or _starts(chosen_kv_key)
        if ctx_val <= 0:
            return None
        return {"kv": chosen_kv_key, "max-context": ctx_val}

    def _apply_plan_result(self, res: GpuPlanResult) -> None:
        self._planning = False
        if not self.is_attached:
            return
        self._last_result = res
        try:
            self.query_one("#btn-plan-run", Button).disabled = False
        except Exception:
            pass
        verdict = str(res.verdict or "error")
        lines = [
            _VERDICT_LABELS.get(verdict, "VERDICT: ERROR"),
            f"planner ok={res.ok}, verdict={verdict}, kv={res.kv or '-'}, context={res.context if res.context is not None else '-'}",
        ]
        if res.why:
            lines.append(f"Why: {res.why}")
        if res.error:
            lines.append(f"Error: {res.error}")
        memory = res.memory or {}
        cards = memory.get("cards") if isinstance(memory, dict) else None
        if isinstance(cards, list) and cards:
            lines.append("GPU memory per card:")
            for card in cards:
                if not isinstance(card, dict):
                    continue
                line = (
                    f"Card {card.get('device', '?')}: used {fmt_bytes(card.get('used'))} "
                    f"/ total {fmt_bytes(card.get('total'))}"
                )
                extras = []
                for key in ("weights", "kv", "reserve", "free"):
                    if isinstance(card.get(key), (int, float)) and not isinstance(card.get(key), bool):
                        extras.append(f"{key}={fmt_bytes(card[key])}")
                if extras:
                    line += " (" + ", ".join(extras) + ")"
                lines.append("  " + line)
        host = memory.get("host") if isinstance(memory, dict) else None
        if isinstance(host, dict) and host:
            lines.append(
                f"Host RAM: expert_bytes={fmt_bytes(host.get('expert_bytes'))}, "
                f"total={fmt_bytes(host.get('total'))}"
            )
        largest = res.largest_context or (memory.get("largest_context") if isinstance(memory, dict) else {}) or {}
        if isinstance(largest, dict) and largest:
            lines.append("Largest context per KV format:")
            for kv_fmt, vals in largest.items():
                if isinstance(vals, dict):
                    lines.append(
                        f"  {kv_fmt}: max starts={vals.get('starts')}, all-on-GPU fits={vals.get('fits')}"
                    )
        suggestion = self._suggested_values()
        if suggestion:
            lines.append(
                f"Suggested settings: kv={suggestion['kv']}, max-context={suggestion['max-context']} "
                "(click Use suggested values to apply)"
            )
        if not res.ok and verdict != "error":
            lines.append("Planner did not complete successfully.")
        self.query_one("#gpu-plan-result", Static).update("\n".join(lines))

    def _use_suggested(self) -> None:
        suggestion = self._suggested_values()
        if suggestion is None:
            self.query_one("#gpu-plan-result", Static).update(
                "No suggested values yet. Run the GPU plan first so largest_context results are available."
            )
            return
        self.dismiss(suggestion)

    def action_cancel(self) -> None:
        self.dismiss(None)


class _ModelsFormModal(FormModal):
    """FormModal with a compact inline scroll height so action buttons stay visible."""

    def on_mount(self) -> None:
        try:
            scroll = self.query_one(".form-scroll", VerticalScroll)
            scroll.styles.height = 14
            scroll.styles.max_height = 14
        except Exception:
            pass
        super().on_mount()


class ModelsView(Widget):
    """Lazygit-style two-pane models manager grouped by family, GPU, or state."""

    DEFAULT_CSS = """
    .models-view {
        height: 100%;
        layout: vertical;
    }
    .models-view .models-toolbar {
        height: auto;
        margin-bottom: 1;
    }
    .models-view #group-mode {
        width: 24;
        min-width: 20;
        margin-right: 1;
    }
    .models-view #model-filter {
        width: 1fr;
        min-width: 12;
        margin-right: 1;
    }
    .models-view .models-toolbar Button {
        width: auto;
        min-width: 0;
        padding: 0 1;
        margin-right: 1;
    }
    .models-view .models-body {
        height: 1fr;
    }
    .models-view #models-tree {
        width: 2fr;
        height: 1fr;
        border: round $boost;
        margin-right: 1;
    }
    .models-view #model-details-tabs {
        width: 3fr;
        height: 1fr;
    }
    .models-view #model-details-tabs TabPane {
        height: 1fr;
        padding: 0 1;
    }
    .models-view #model-overview, .models-view #model-overrides {
        height: 1fr;
        overflow-y: auto;
    }
    .models-view #model-guide {
        height: 1fr;
    }
    .models-view .models-actions {
        height: auto;
        margin-top: 1;
    }
    .models-view .models-actions Button {
        width: auto;
        margin-right: 1;
        min-width: 8;
    }
    """

    SCOPED_CSS = False

    BINDINGS = [
        Binding("l", "load_selected", "Load"),
        Binding("u", "unload_selected", "Unload"),
        Binding("s", "sleep_selected", "Sleep"),
        Binding("w", "wake_selected", "Wake"),
        Binding("e", "edit_entry", "Edit entry"),
        Binding("g", "gpu_plan", "GPU Plan"),
        Binding("delete", "remove_from_config", "Remove from config"),
        Binding("slash", "focus_filter", "Filter"),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("models-view")
        self._items: list[dict[str, Any]] = []
        self._discovered: list[ModelMeta] = []
        self._config_data: dict[str, Any] = {}
        self._live_rows: list[dict[str, Any]] = []
        self._server_running = False
        self._selected_key: str | None = None
        self._refreshing = False
        self._refresh_seq = 0
        self._scanning = False
        self._stop = False
        self._stop_event = threading.Event()
        self._timer: Any = None
        self._meta_cache: dict[str, ModelMeta] = {}
        self._guide_loaded_for: tuple[str, str] | None = None
        self._last_plan_suggestion: dict[str, Any] | None = None
        self._last_load_error: str = ""

    def compose(self) -> ComposeResult:
        with Horizontal(classes="models-toolbar"):
            yield Select(
                [
                    ("Group: Model family", "family"),
                    ("Group: GPU", "gpu"),
                    ("Group: State", "state"),
                ],
                value="family",
                allow_blank=False,
                id="group-mode",
            )
            yield Input(placeholder="Filter models, alias, path, family (/)", id="model-filter")
            yield Button("Scan models", id="btn-scan")
            yield Button("Add model", id="btn-add")
            yield Button("Reload cfg", id="btn-reload")
        with Horizontal(classes="models-body"):
            yield Tree("Models", id="models-tree")
            with TabbedContent(id="model-details-tabs"):
                with TabPane("Overview", id="tab-overview"):
                    yield Static("", id="model-overview")
                with TabPane("Family Guide", id="tab-guide"):
                    yield Markdown("", id="model-guide")
                with TabPane("Overrides", id="tab-overrides"):
                    yield Static("", id="model-overrides")
        with Horizontal(classes="models-actions"):
            yield Button("Load", id="btn-load")
            yield Button("Unload", id="btn-unload")
            yield Button("Sleep", id="btn-sleep")
            yield Button("Wake", id="btn-wake")
            yield Button("Edit entry", id="btn-edit-entry")
            yield Button("GPU Plan", id="btn-gpu-plan")
            yield Button("Remove from config", id="btn-remove")

    def on_mount(self) -> None:
        self.refresh_data()
        self._timer = self.set_interval(4.0, self._on_interval)

    def on_unmount(self) -> None:
        self._stop = True
        self._stop_event.set()
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def _on_interval(self) -> None:
        self.refresh_data()

    def _config_path(self) -> Path:
        try:
            inst = self.app.supervisor.get_instance(self.app.current_instance_id)
            info = getattr(inst, "info", None)
            cfg = str(getattr(info, "config_path", "") or "") if info is not None else ""
            if cfg:
                return Path(cfg)
            iroot = str(getattr(info, "root", "") or "") if info is not None else ""
            if iroot:
                candidate = Path(iroot) / "basalt_config.json"
                if candidate.is_file():
                    return candidate
        except Exception:
            pass
        return Path(self.app.root) / "basalt_config.json"

    def _basalt_root(self) -> Path:
        try:
            inst = self.app.supervisor.get_instance(self.app.current_instance_id)
            r = getattr(getattr(inst, "info", None), "root", "") or ""
            if r:
                return Path(str(r))
        except Exception:
            pass
        return Path(self.app.root)

    def _is_running_snapshot(self, inst: Any) -> bool:
        info = getattr(inst, "info", None)
        info_status = str(getattr(info, "status", "") or "").strip().lower() if info is not None else ""
        if info_status in ("stopped", "exited", "stop_failed"):
            return False
        if info_status in ("running", "loading", "idle", "ready (unloaded)", "starting"):
            return True
        snap = getattr(inst, "snapshot_obj", None) or getattr(inst, "_snapshot", None)
        mode = str(getattr(snap, "mode", "") or "") if snap is not None else ""
        phase = str(getattr(snap, "phase", "") or "") if snap is not None else ""
        return mode == "runtime" and phase not in ("stopped",)

    def refresh_data(self, force: bool = False) -> None:
        if self._stop or not self.is_attached:
            return
        if self._refreshing and not force:
            return
        self._refreshing = True
        self._refresh_seq += 1
        seq = self._refresh_seq
        app = self.app
        cfg_path = self._config_path()
        disc = list(self._discovered)
        self.run_worker(
            lambda: self._load_worker(app, seq, cfg_path, disc),
            thread=True,
            group="models-refresh",
        )

    def _load_worker(self, app: Any, seq: int, cfg_path: Path, disc: list[ModelMeta]) -> None:
        load_error = ""
        try:
            items, cfg, live_rows, running = self._collect_items(app, cfg_path, disc)
        except Exception as exc:
            items, cfg, live_rows, running = [], {}, [], False
            load_error = f"{type(exc).__name__}: {exc}"
        self._last_load_error = load_error
        try:
            app.call_from_thread(self._apply_models, items, cfg, live_rows, running, seq)
        except Exception:
            pass

    def _collect_items(
        self,
        app: Any,
        cfg_path: Path,
        disc: list[ModelMeta],
    ) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], bool]:
        cfg: dict[str, Any] = {}
        cfg_file = Path(cfg_path)
        try:
            if cfg_file.is_file():
                loaded = load_jsonc(cfg_file)
                if isinstance(loaded, dict):
                    cfg = loaded
        except Exception:
            cfg = {}

        running = False
        live_rows: list[dict[str, Any]] = []
        inst: Any = None
        try:
            inst = app.supervisor.get_instance(app.current_instance_id)
            running = self._is_running_snapshot(inst)
        except Exception:
            inst = None
            running = False
        if running:
            try:
                rows = app.current_client(timeout=3.0).models()
                if isinstance(rows, list):
                    live_rows = [r for r in rows if isinstance(r, dict)]
            except Exception:
                live_rows = []
        snap_cfg = ""
        try:
            snap = getattr(inst, "snapshot_obj", None) or getattr(inst, "_snapshot", None)
            snap_cfg = str(getattr(snap, "config_path", "") or "") if snap is not None else ""
        except Exception:
            snap_cfg = ""
        if not cfg and snap_cfg:
            alt = Path(snap_cfg)
            try:
                if alt.is_file() and _norm_path(alt) != _norm_path(cfg_file):
                    loaded = load_jsonc(alt)
                    if isinstance(loaded, dict):
                        cfg = loaded
            except Exception:
                pass

        catalog: Any = None
        try:
            catalog = app.family_catalog_for()
        except Exception:
            catalog = None

        families: list[Any] = []
        if catalog is not None and callable(getattr(catalog, "families", None)):
            try:
                families = list(catalog.families() or [])
            except Exception:
                families = []
        fam_by_id = {}
        for fam in families:
            fid = str(getattr(fam, "id", "") or "")
            if fid:
                fam_by_id[fid] = fam

        base_dir = cfg_file.parent
        raw_models = cfg.get("models") or []
        if not isinstance(raw_models, list):
            raw_models = []
        engine_cfg = cfg.get("engine") if isinstance(cfg.get("engine"), dict) else {}
        items: list[dict[str, Any]] = []
        used_keys: set[str] = set()
        configured_paths: set[str] = set()
        disc_by_path = {_norm_path(m.path): m for m in disc if getattr(m, "path", "")}

        for idx, raw_entry in enumerate(raw_models):
            if not isinstance(raw_entry, dict):
                continue
            model_str = str(raw_entry.get("model") or "")
            path = _abs_model_path(model_str, base_dir) if model_str else str(cfg_file)
            np = _norm_path(path)
            configured_paths.add(np)
            alias = str(raw_entry.get("alias") or "").strip() or Path(path).stem
            meta = self._meta_cache.get(np)
            if meta is None and np in disc_by_path:
                meta = disc_by_path[np]
            if (meta is None or (not meta.arch and not meta.family_id and meta.exists)) and catalog is not None:
                inspect_fn = getattr(catalog, "inspect_model", None)
                if callable(inspect_fn):
                    try:
                        fetched = inspect_fn(path)
                        if isinstance(fetched, ModelMeta):
                            meta = fetched
                    except Exception:
                        pass
            if meta is None:
                meta = ModelMeta(
                    path=path,
                    exists=cfg_file.exists() and Path(path).is_file(),
                    arch=str(raw_entry.get("arch") or engine_cfg.get("model-arch") or ""),
                )
            self._meta_cache[np] = meta
            key = self._unique_key(np, used_keys)
            family_id, arch = self._resolve_family_and_arch(
                meta, path, alias, fam_by_id, catalog, explicit_arch=str(raw_entry.get("arch") or "")
            )
            live = self._match_live_row(alias, path, live_rows) if running else None
            state = self._compute_state(True, live, running)
            gpu_val = raw_entry.get("gpu")
            if gpu_val in (None, "") and live is not None:
                basalt_row = live.get("basalt") if isinstance(live.get("basalt"), dict) else {}
                gpu_val = basalt_row.get("gpu")
            gpu = str(gpu_val) if gpu_val not in (None, "") else str(engine_cfg.get("gpu") or "-")
            info = self._family_info(family_id, fam_by_id)
            fam_inputs = list(getattr(info, "inputs", ()) or ()) if info is not None else []
            context_length = (
                live.get("context_length")
                if isinstance(live, dict) and live.get("context_length")
                else raw_entry.get("max-context") or meta.context_length
            )
            items.append(
                {
                    "key": key,
                    "path": path,
                    "alias": alias,
                    "family_id": family_id,
                    "family_name": str(getattr(info, "name", "") or "") if info is not None else "",
                    "category": str(getattr(info, "category", "") or "") if info is not None else "",
                    "inputs": fam_inputs,
                    "arch": arch,
                    "layers": meta.layers,
                    "experts": meta.experts,
                    "size_bytes": meta.size_bytes,
                    "context_length": context_length,
                    "in_config": True,
                    "gpu": gpu,
                    "state": state,
                    "live": live,
                    "entry": dict(raw_entry),
                    "meta": meta,
                    "cfg_index": idx,
                    "server_running": running,
                }
            )

        for m in disc:
            path = str(m.path)
            np = _norm_path(path)
            if np in configured_paths:
                continue
            configured_paths.add(np)
            self._meta_cache[np] = m
            key = self._unique_key(np, used_keys)
            alias = Path(path).stem
            family_id, arch = self._resolve_family_and_arch(m, path, alias, fam_by_id, catalog)
            info = self._family_info(family_id, fam_by_id)
            fam_inputs = list(getattr(info, "inputs", ()) or ()) if info is not None else []
            items.append(
                {
                    "key": key,
                    "path": path,
                    "alias": alias,
                    "family_id": family_id,
                    "family_name": str(getattr(info, "name", "") or "") if info is not None else "",
                    "category": str(getattr(info, "category", "") or "") if info is not None else "",
                    "inputs": fam_inputs,
                    "arch": arch,
                    "layers": m.layers,
                    "experts": m.experts,
                    "size_bytes": m.size_bytes,
                    "context_length": m.context_length,
                    "in_config": False,
                    "gpu": str(engine_cfg.get("gpu") or "-"),
                    "state": "not configured",
                    "live": None,
                    "entry": None,
                    "meta": m,
                    "cfg_index": None,
                    "server_running": running,
                }
            )
        return items, cfg, live_rows, running

    @staticmethod
    def _unique_key(base: str, used: set[str]) -> str:
        if base not in used:
            used.add(base)
            return base
        i = 2
        while f"{base}#{i}" in used:
            i += 1
        key = f"{base}#{i}"
        used.add(key)
        return key

    def _resolve_family_and_arch(
        self,
        meta: ModelMeta,
        path: str,
        alias: str,
        fam_by_id: dict[str, Any],
        catalog: Any,
        explicit_arch: str = "",
    ) -> tuple[str, str]:
        family_id = str(meta.family_id or "")
        arch = str(meta.arch or explicit_arch or "")
        if not family_id and catalog is not None and callable(getattr(catalog, "match_family", None)):
            try:
                matched = catalog.match_family(meta, filename=os.path.basename(path))
                if isinstance(matched, str):
                    family_id = matched
            except Exception:
                pass
        if not family_id and arch and arch in fam_by_id:
            matching = [f for f in fam_by_id.values() if str(getattr(f, "arch", "") or "") == arch]
            if len(matching) == 1:
                family_id = str(getattr(matching[0], "id", "") or "")
        if not family_id:
            hay = f"{alias} {os.path.basename(path)}".lower()
            compact = "".join(ch for ch in hay if ch.isalnum())
            best: tuple[int, str] | None = None
            for fid, info in fam_by_id.items():
                fid_low = fid.lower()
                fid_compact = "".join(ch for ch in fid_low if ch.isalnum())
                score = 0
                if fid_low and fid_low in hay:
                    score = 100 + len(fid_low)
                elif fid_compact and fid_compact in compact:
                    score = 90 + len(fid_compact)
                else:
                    first_token = fid_low.split("-")[0] if fid_low else ""
                    if len(first_token) >= 3 and first_token in hay:
                        score = 20 + len(first_token)
                if score and (best is None or score > best[0]):
                    best = (score, fid)
            if best is not None:
                family_id = best[1]
        if not family_id and arch:
            family_id = arch
        return family_id, arch

    @staticmethod
    def _family_info(family_id: str, fam_by_id: dict[str, Any]) -> Any | None:
        return fam_by_id.get(family_id)

    @staticmethod
    def _match_live_row(alias: str, path: str, live_rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        fname = os.path.basename(path).lower()
        np = _norm_path(path)
        alias_low = alias.lower()
        for row in live_rows:
            rid = str(row.get("id") or row.get("model") or "")
            rpath = str(row.get("path") or row.get("model_path") or "")
            if (rid and rid.lower() == alias_low) or (rpath and _norm_path(rpath) == np):
                return row
        for row in live_rows:
            rid = str(row.get("id") or row.get("model") or "")
            if rid and (rid.lower() == fname or _norm_path(rid) == np):
                return row
        return None

    @staticmethod
    def _compute_state(in_config: bool, live: dict[str, Any] | None, running: bool) -> str:
        if not in_config:
            return "not configured"
        if live is not None and running:
            if live.get("asleep") is True:
                return "asleep"
            st = live.get("status")
            if isinstance(st, dict) and st.get("value"):
                return str(st.get("value"))
            if isinstance(st, str) and st:
                return st
            return "loaded"
        if running:
            return "unloaded"
        return "configured (stopped)"

    def _apply_models(
        self,
        items: list[dict[str, Any]],
        cfg: dict[str, Any],
        live_rows: list[dict[str, Any]],
        running: bool,
        seq: int,
    ) -> None:
        if seq != self._refresh_seq:
            return
        self._refreshing = False
        if self._stop or not self.is_attached:
            return
        self._items = items
        self._config_data = cfg
        self._live_rows = live_rows
        self._server_running = running
        self._rebuild_tree()

    def _group_mode(self) -> str:
        try:
            val = self.query_one("#group-mode", Select).value
            return str(val) if val in ("family", "gpu", "state") else "family"
        except Exception:
            return "family"

    def _filter_text(self) -> str:
        try:
            return self.query_one("#model-filter", Input).value or ""
        except Exception:
            return ""

    def _rebuild_tree(self) -> None:
        if not self.is_attached:
            return
        try:
            tree = self.query_one("#models-tree", Tree)
        except Exception:
            return
        mode = self._group_mode()
        needle = self._filter_text().strip().lower()
        root_labels = {"family": "Models", "gpu": "Models by GPU", "state": "Models by State"}
        tree.clear()
        tree.root.set_label(root_labels.get(mode, "Models"))
        tree.root.data = ("root", mode)
        tree.root.expand()

        visible: list[dict[str, Any]] = []
        for item in self._items:
            if needle:
                hay = " ".join(
                    str(item.get(k) or "")
                    for k in ("alias", "path", "family_id", "arch", "state")
                ).lower()
                if needle not in hay:
                    continue
            visible.append(item)

        expand_budget = 160
        group_nodes: dict[Any, Any] = {}
        leaf_items: dict[str, Any] = {}
        for item in visible:
            parent = tree.root
            if mode == "family":
                cat = str(item.get("category") or "")
                if cat == "moe":
                    cat_label = "MoE families"
                elif cat == "dense":
                    cat_label = "Dense families"
                else:
                    cat_label = "Other / unclassified"
                cat_node = group_nodes.get(("cat", cat_label))
                if cat_node is None:
                    exp = expand_budget > 0
                    expand_budget -= 1
                    cat_node = tree.root.add(cat_label, data=("category", cat_label), expand=exp)
                    group_nodes[("cat", cat_label)] = cat_node
                parent = cat_node
                fam_label = str(item.get("family_id") or item.get("arch") or "unknown")
                key = (cat_label, fam_label)
                fam_node = group_nodes.get(key)
                if fam_node is None:
                    exp = expand_budget > 0
                    expand_budget -= 1
                    fam_node = parent.add(fam_label, data=("family", fam_label), expand=exp)
                    group_nodes[key] = fam_node
                parent = fam_node
            elif mode == "gpu":
                gval = str(item.get("gpu") or "-")
                gnode = group_nodes.get(("gpu", gval))
                if gnode is None:
                    gnode = tree.root.add(gval, data=("gpu", gval), expand=True)
                    group_nodes[("gpu", gval)] = gnode
                parent = gnode
            else:
                sval = str(item.get("state") or "-")
                snode = group_nodes.get(("state", sval))
                if snode is None:
                    snode = tree.root.add(sval, data=("state", sval), expand=True)
                    group_nodes[("state", sval)] = snode
                parent = snode
            label = f"{item['alias']} [{item['state']}]"
            leaf = parent.add_leaf(label, data=("model", item["key"]))
            leaf_items[item["key"]] = leaf

        preferred = self._selected_key if self._selected_key in leaf_items else None
        if preferred is None and visible:
            preferred = visible[0]["key"]
        if preferred is not None:
            self._selected_key = preferred
            item = next((it for it in self._items if it["key"] == preferred), None)
            if item is not None:
                self._show_details(item)
            self.call_after_refresh(self._move_cursor_to_key, preferred)
        else:
            self._selected_key = None
            self.query_one("#model-overview", Static).update(
                "No models match the current filter." if self._items else "No models configured or discovered yet. Use Scan models or Add model."
            )
            self.query_one("#model-overrides", Static).update("No model selected.")

    def _move_cursor_to_key(self, key: str) -> None:
        if not self.is_attached or key != self._selected_key:
            return
        try:
            tree = self.query_one("#models-tree", Tree)
            node = _find_leaf(tree.root, key)
            if node is not None:
                tree.move_cursor(node)
        except Exception:
            pass

    def _item_by_key(self, key: str | None) -> dict[str, Any] | None:
        if key is None:
            return None
        for it in self._items:
            if it.get("key") == key:
                return it
        return None

    def _selected_item(self) -> dict[str, Any] | None:
        item = self._item_by_key(self._selected_key)
        if item is not None:
            return item
        try:
            tree = self.query_one("#models-tree", Tree)
            node = tree.cursor_node
            if node is not None and isinstance(node.data, tuple) and len(node.data) == 2 and node.data[0] == "model":
                return self._item_by_key(node.data[1])
        except Exception:
            pass
        return None

    def select_model(self, target: str) -> bool:
        target_s = str(target or "")
        if not target_s:
            return False
        item = self._item_by_key(target_s)
        if item is None:
            item = next((it for it in self._items if it.get("alias") == target_s), None)
        if item is None:
            low = target_s.lower()
            item = next(
                (
                    it for it in self._items
                    if low in str(it.get("alias", "")).lower() or low in str(it.get("path", "")).lower()
                ),
                None,
            )
        if item is None:
            return False
        self._selected_key = item["key"]
        self._show_details(item)
        self.call_after_refresh(self._move_cursor_to_key, item["key"])
        return True

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        data = getattr(event.node, "data", None)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "model":
            item = self._item_by_key(data[1])
            if item is not None:
                changed = self._selected_key != item["key"]
                self._selected_key = item["key"]
                if changed:
                    self._show_details(item)

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        data = getattr(event.node, "data", None)
        if isinstance(data, tuple) and len(data) == 2 and data[0] == "model":
            item = self._item_by_key(data[1])
            if item is not None:
                self._selected_key = item["key"]
                self._show_details(item)

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "group-mode":
            self._rebuild_tree()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "model-filter":
            self._rebuild_tree()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        actions = {
            "btn-scan": self.scan_models,
            "btn-add": self.open_add_model,
            "btn-reload": self._reload_config,
            "btn-load": self.action_load_selected,
            "btn-unload": self.action_unload_selected,
            "btn-sleep": self.action_sleep_selected,
            "btn-wake": self.action_wake_selected,
            "btn-edit-entry": self.open_edit_entry,
            "btn-gpu-plan": self.open_gpu_plan,
            "btn-remove": self.action_remove_from_config,
        }
        fn = actions.get(bid)
        if fn is not None:
            event.stop()
            fn()

    def _reload_config(self) -> None:
        self.app.notify_info("Reloading configuration from disk...")
        self.refresh_data(force=True)

    def scan_models(self) -> None:
        if self._scanning or self._stop or not self.is_attached:
            return
        self._scanning = True
        app = self.app
        dirs: list[str] = []
        seen_dirs: set[str] = set()

        def _add_dir(p: Path | str) -> None:
            s = str(p)
            k = os.path.normcase(os.path.abspath(s))
            if k not in seen_dirs:
                seen_dirs.add(k)
                dirs.append(s)

        for it in self._items:
            if it.get("in_config") and it.get("path"):
                _add_dir(Path(str(it["path"])).parent)
        try:
            settings = app_paths.load_settings()
            for raw in settings.get("model_scan_roots") or settings.get("model_dirs") or []:
                _add_dir(str(raw))
        except Exception:
            pass
        default_models_dir = Path(self.app.root) / "models"
        if default_models_dir.is_dir():
            _add_dir(default_models_dir)
        if not dirs:
            cfg_parent = self._config_path().parent
            if cfg_parent.is_dir():
                _add_dir(cfg_parent)
        catalog = self.app.family_catalog_for()
        self.run_worker(
            lambda: self._scan_worker(app, catalog, dirs),
            thread=True,
            group="models-scan",
        )

    def _scan_worker(self, app: Any, catalog: Any, dirs: list[str]) -> None:
        results: list[ModelMeta] = []
        err = ""
        try:
            if catalog is not None and callable(getattr(catalog, "scan_model_files", None)):
                scanned = catalog.scan_model_files(dirs, max_depth=3, max_files=500)
                results = [m for m in (scanned or []) if isinstance(m, ModelMeta)]
        except Exception as exc:
            err = str(exc)
        try:
            app.call_from_thread(self._apply_scan, results, err)
        except Exception:
            pass

    def _apply_scan(self, results: list[ModelMeta], err: str) -> None:
        self._scanning = False
        if self._stop or not self.is_attached:
            return
        self._discovered = list(results)
        if err:
            self.app.notify_info(f"Model scan error: {err}")
        else:
            self.app.notify_info(f"Scan complete: found {len(results)} .basalt model files")
        self.refresh_data(force=True)

    def _catalog_defaults(self, item: dict[str, Any]) -> tuple[dict[str, Any], Any]:
        defaults: dict[str, Any] = {}
        fam: Any = None
        try:
            catalog = self.app.family_catalog_for()
            fid = str(item.get("family_id") or "")
            fam = catalog.get_family(fid) if fid and callable(getattr(catalog, "get_family", None)) else None
            if fid and callable(getattr(catalog, "default_recipe_overrides", None)):
                got = catalog.default_recipe_overrides(fid, str(item.get("arch") or ""))
                if isinstance(got, dict):
                    defaults = dict(got)
        except Exception:
            pass
        return defaults, fam

    def open_add_model(self) -> None:
        selected = self._selected_item()
        if selected is not None and not selected.get("in_config"):
            self._open_add_wizard(selected)
            return
        candidates = [it for it in self._items if not it.get("in_config")]
        if not candidates:
            self.app.notify_info("No unconfigured scanned models to add. Click Scan models first.")
            return
        options = [(it["key"], f"{it['alias']} ({it['family_id'] or '-'})") for it in candidates]
        self.app.push_screen(
            ChoiceModal("Add model to config", options),
            self._on_add_candidate_chosen,
        )

    def _on_add_candidate_chosen(self, key: Any) -> None:
        item = self._item_by_key(key if isinstance(key, str) else None)
        if item is not None and not item.get("in_config"):
            self._open_add_wizard(item)

    def _open_add_wizard(self, item: dict[str, Any]) -> None:
        defaults, fam = self._catalog_defaults(item)
        rec_kv = [str(k) for k in (getattr(fam, "recommend_kv", ()) or ())]
        default_kv = str(defaults.get("kv") or (rec_kv[0] if rec_kv else "int8"))
        kv_opts = _dedup([default_kv, *rec_kv, *_COMMON_KVS, *_KV_FORMATS])
        default_ctx = (
            defaults.get("max-context")
            or (getattr(fam, "recommend_context", 0) or 0)
            or item.get("context_length")
            or (item.get("meta").context_length if item.get("meta") is not None else None)
            or 262144
        )
        default_alias = Path(item["path"]).stem
        existing_names = self._configured_name_set()
        arch = str(item.get("arch") or "")
        flags = self.app.flag_catalog_for()

        def validate(values: dict[str, Any]) -> str | None:
            alias = str(values.get("alias") or "").strip()
            if not alias:
                return "Alias must not be empty."
            if alias.lower() in existing_names:
                return f"Alias '{alias}' is already used in the configuration."
            ov = self._collect_override_fields(values, include_gpu_running=True)
            errors = list(flags.validate_section_values("model", ov, arch=arch or None) or [])
            return "; ".join(errors) if errors else None

        fields = [
            FormField("alias", "Alias", value=default_alias, kind="text"),
            FormField("kv", "KV cache format", value=default_kv, kind="select", options=kv_opts),
            FormField("max-context", "Max context", value=default_ctx, kind="int"),
            FormField("gpu", "GPU", value="0", kind="text", help_text="GPU index like 0, or 0,1"),
            FormField("max-running", "Max running", value=1, kind="int"),
        ]
        self.app.push_screen(
            _ModelsFormModal(f"Add model - {Path(item['path']).name}", fields, submit_label="Add", validate=validate),
            lambda values, it=item: self._on_add_form_done(values, it),
        )

    def _configured_name_set(self) -> set[str]:
        names: set[str] = set()
        for it in self._items:
            if it.get("in_config"):
                if it.get("alias"):
                    names.add(str(it["alias"]).lower())
                if it.get("path"):
                    names.add(Path(str(it["path"])).stem.lower())
        return names

    @staticmethod
    def _collect_override_fields(values: dict[str, Any], include_gpu_running: bool = True) -> dict[str, Any]:
        keys = ["kv", "max-context", "gpu", "max-running"] if include_gpu_running else []
        out: dict[str, Any] = {}
        for k in keys:
            v = values.get(k)
            if _nonempty(v):
                out[k] = v
        return out

    def _on_add_form_done(self, values: dict[str, Any] | None, item: dict[str, Any]) -> None:
        if not values or self._stop:
            return
        self.call_next(self._push_add_confirm, values, item)

    def _push_add_confirm(self, values: dict[str, Any], item: dict[str, Any]) -> None:
        if not self.is_attached or self._stop:
            return
        alias = str(values.get("alias") or "").strip()
        modal = ConfirmModal(
            "Add model",
            f"Add {alias} to config now and optionally start/swap? This writes to the config file and keeps a .prev.json backup.",
            confirm_label="Add to config",
        )
        self.app.push_screen(modal, lambda ok, v=values, it=item: self._on_add_confirmed(ok, v, it))

    def _on_add_confirmed(self, ok: bool, values: dict[str, Any], item: dict[str, Any]) -> None:
        if not ok:
            return
        cfg_path = self._config_path()
        try:
            cfg = load_jsonc(cfg_path) if cfg_path.is_file() else dict(self._config_data)
        except Exception:
            cfg = dict(self._config_data)
        if not isinstance(cfg, dict):
            cfg = {}
        models = list(cfg.get("models") or [])
        alias = str(values.get("alias") or "").strip()
        overrides = self._collect_override_fields(values)
        entry: dict[str, Any] = {"model": str(Path(item["path"]).resolve())}
        if alias:
            entry["alias"] = alias
        for k, v in overrides.items():
            if _nonempty(v):
                entry[k] = v
        models.append(entry)
        cfg["models"] = models
        cfg.setdefault("version", 2)
        try:
            save_json_with_backup(cfg_path, cfg, backup=True)
        except Exception as exc:
            self.app.notify_info(f"Failed to write config: {exc}")
            return
        self.app.notify_info(f"Added {alias or entry['model']} to config.")
        self.refresh_data(force=True)

    def open_edit_entry(self) -> None:
        item = self._selected_item()
        if item is None:
            self.app.notify_info("Select a model first.")
            return
        if not item.get("in_config"):
            self._open_add_wizard(item)
            return
        entry = dict(item.get("entry") or {})
        ov = {k: v for k, v in entry.items() if k not in ("model", "alias")}
        live = item.get("live") if isinstance(item.get("live"), dict) else {}
        live_kv = live.get("kv") if isinstance(live.get("kv"), dict) else None
        if live_kv and isinstance(live_kv.get("supported"), list) and live_kv["supported"]:
            kv_list = _dedup([str(k) for k in live_kv["supported"] if k])
        else:
            kv_list = list(_COMMON_KVS)
        cur_kv = _str_or_empty(ov.get("kv"))
        kv_options = _dedup([*kv_list, cur_kv]) if cur_kv else kv_list
        kv_options = ["", *kv_options]

        reasoning = live.get("reasoning") if isinstance(live.get("reasoning"), dict) else {}
        efforts = reasoning.get("supported_efforts") if reasoning else None
        placeholder = ", ".join(str(e) for e in efforts) if efforts else "none, low, medium, high..."
        arch = str(item.get("arch") or "")
        flags = self.app.flag_catalog_for()

        edit_keys = ("kv", "max-context", "gpu", "gpu-mode", "max-running", "reasoning-effort", "vision")

        def collect_edit(values: dict[str, Any]) -> dict[str, Any]:
            out: dict[str, Any] = {}
            for k in edit_keys:
                v = values.get(k)
                if _nonempty(v):
                    out[k] = v
            return out

        def validate(values: dict[str, Any]) -> str | None:
            out = collect_edit(values)
            errors = list(flags.validate_section_values("model", out, arch=arch or None) or [])
            return "; ".join(errors) if errors else None

        fields = [
            FormField("alias", "Alias", value=str(entry.get("alias") or item.get("alias") or ""), kind="text"),
            FormField("kv", "KV cache format (blank = inherit/unset)", value=cur_kv, kind="select", options=kv_options),
            FormField("max-context", "Max context", value=ov.get("max-context"), kind="int"),
            FormField("gpu", "GPU", value=_str_or_empty(ov.get("gpu")), kind="text", help_text="GPU index like 0, or 0,1"),
            FormField(
                "gpu-mode",
                "GPU mode",
                value=_str_or_empty(ov.get("gpu-mode")),
                kind="select",
                options=["", "peer", "split", "pool", "tensor"],
            ),
            FormField("max-running", "Max running", value=ov.get("max-running"), kind="int"),
            FormField(
                "reasoning-effort",
                "Reasoning effort",
                value=_str_or_empty(ov.get("reasoning-effort")),
                kind="text",
                placeholder=placeholder,
            ),
            FormField(
                "vision",
                "Vision device",
                value=_str_or_empty(ov.get("vision")),
                kind="select",
                options=["", "dynamic", "cpu", "0"],
            ),
        ]
        self.app.push_screen(
            _ModelsFormModal(f"Entry overrides - {item['alias']}", fields, submit_label="Save", validate=validate),
            lambda values, it=item: self._on_edit_form_done(values, it),
        )

    def _profile_from_current_config(self, cfg_path: Path) -> EnvironmentProfile:
        try:
            prof = self.app.profile_store.profile_from_config("Working config", cfg_path)
            prof.name = "Working config"
            return prof
        except Exception:
            cfg = self._config_data if isinstance(self._config_data, dict) else {}
            server = dict(cfg.get("server") or {})
            port = int(server.pop("port", 8080) or 8080)
            recipes: list[ModelRecipe] = []
            for e in cfg.get("models") or []:
                if not isinstance(e, dict):
                    continue
                mpath = _abs_model_path(str(e.get("model") or ""), cfg_path.parent)
                m_ov = {k: v for k, v in e.items() if k not in ("model", "alias")}
                recipes.append(
                    ModelRecipe(
                        model=mpath,
                        alias=str(e.get("alias") or ""),
                        overrides=m_ov,
                        family_id="",
                        arch="",
                    )
                )
            return EnvironmentProfile(
                id="working-config",
                name="Working config",
                basalt_root=str(cfg_path.parent),
                port=port,
                server=server,
                engine=dict(cfg.get("engine") or {}),
                models=recipes,
                builtin=False,
            )

    def _on_edit_form_done(self, values: dict[str, Any] | None, item: dict[str, Any]) -> None:
        if values is None or self._stop:
            return
        cfg_path = self._config_path()
        prof = self._profile_from_current_config(cfg_path)
        item_by_np = {_norm_path(it["path"]): it for it in self._items if it.get("in_config")}
        for r in prof.models:
            match = item_by_np.get(_norm_path(r.model))
            if match is not None:
                r.arch = str(match.get("arch") or r.arch or "")
                r.family_id = str(match.get("family_id") or r.family_id or "")
        target: ModelRecipe | None = None
        np_item = _norm_path(item["path"])
        for r in prof.models:
            if _norm_path(r.model) == np_item:
                target = r
                break
        if target is None:
            idx = item.get("cfg_index")
            if isinstance(idx, int) and 0 <= idx < len(prof.models):
                target = prof.models[idx]
        if target is None:
            self.app.notify_info("Could not locate model entry in config.")
            return
        target.alias = str(values.get("alias") or "").strip()
        merged_ov = dict(target.overrides or {})
        for k in ("kv", "max-context", "gpu", "gpu-mode", "max-running", "reasoning-effort", "vision"):
            v = values.get(k)
            if _nonempty(v):
                merged_ov[k] = v
            else:
                merged_ov.pop(k, None)
        target.overrides = merged_ov
        target.arch = str(item.get("arch") or target.arch or "")
        target.family_id = str(item.get("family_id") or target.family_id or "")
        try:
            self.app.profile_store.save(prof)
        except Exception as exc:
            self.app.notify_info(f"Failed to save working profile: {exc}")
            return
        self.call_next(self._push_edit_confirm, prof, cfg_path)

    def _push_edit_confirm(self, prof: EnvironmentProfile, cfg_path: Path) -> None:
        if not self.is_attached or self._stop:
            return
        modal = ConfirmModal(
            "Save to basalt_config.json?",
            "Write updated model entry to config file (a .prev.json backup will be kept)?",
            confirm_label="Apply config",
        )
        self.app.push_screen(
            modal,
            lambda ok: self._on_edit_confirmed(ok, prof, cfg_path),
        )

    def _on_edit_confirmed(self, ok: bool, prof: EnvironmentProfile, cfg_path: Path) -> None:
        if not ok:
            return
        try:
            cfg_dict = build_config(prof, base_dir=cfg_path.parent)
            save_json_with_backup(cfg_path, cfg_dict, backup=True)
        except Exception as exc:
            self.app.notify_info(f"Failed to write config: {exc}")
            return
        self.app.notify_info("Model entry saved to config file.")
        self.refresh_data(force=True)

    def _run_model_control(self, method_name: str, label: str) -> None:
        item = self._selected_item()
        if item is None:
            self.app.notify_info("Select a model first.")
            return
        if not item.get("in_config"):
            self.app.notify_info("Add model to configuration first before loading")
            return
        model_arg = str(item.get("alias") or "").strip() or None
        app = self.app
        self.run_worker(
            lambda: self._control_worker(app, method_name, label, model_arg),
            thread=True,
            group="model-control",
        )

    def _control_worker(self, app: Any, method_name: str, label: str, model_arg: str | None) -> None:
        ok = False
        try:
            client = app.current_client(timeout=15.0)
            fn = getattr(client, method_name)
            fn(model_arg)
            ok = True
            msg = f"{label} request succeeded for {model_arg or 'selected model'}."
        except ApiError as exc:
            if method_name == "sleep" and (getattr(exc, "status", 0) == 501 or "not supported" in str(exc).lower()):
                msg = f"Sleep not supported here: {exc}. Consider idle-unload or Unload."
            else:
                status = getattr(exc, "status", 0)
                msg = f"{label} failed (HTTP {status}): {exc}" if status else f"{label} failed: {exc}"
        except Exception as exc:
            msg = f"{label} failed: {exc}"
        try:
            app.call_from_thread(self._after_model_control, msg)
        except Exception:
            pass

    def _after_model_control(self, msg: str) -> None:
        if not self.is_attached or self._stop:
            return
        self.app.notify_info(msg)
        self.refresh_data(force=True)
        self.set_timer(0.8, self.refresh_data)

    def action_load_selected(self) -> None:
        self._run_model_control("load_model", "Load")

    def action_unload_selected(self) -> None:
        self._run_model_control("unload_model", "Unload")

    def action_sleep_selected(self) -> None:
        self._run_model_control("sleep", "Sleep")

    def action_wake_selected(self) -> None:
        self._run_model_control("wake", "Wake")

    def action_focus_filter(self) -> None:
        try:
            self.query_one("#model-filter", Input).focus()
        except Exception:
            pass

    def open_gpu_plan(self) -> None:
        item = self._selected_item()
        if item is None:
            self.app.notify_info("Select a model first.")
            return
        defaults, fam = self._catalog_defaults(item)
        entry = item.get("entry") if isinstance(item.get("entry"), dict) else {}
        default_kv = str(entry.get("kv") or defaults.get("kv") or "int8")
        default_ctx = int(entry.get("max-context") or defaults.get("max-context") or item.get("context_length") or 262144)
        rec_kv = [str(k) for k in (getattr(fam, "recommend_kv", ()) or ())]
        modal = GpuPlanModal(
            str(item["path"]),
            self._basalt_root(),
            default_kv=default_kv,
            default_context=default_ctx,
            default_gpu=str(item.get("gpu") if item.get("gpu") not in (None, "-") else "0"),
            kv_choices=rec_kv,
        )
        self.app.push_screen(modal, self._on_plan_suggested)

    def _on_plan_suggested(self, result: dict[str, Any] | None) -> None:
        if not result or self._stop or not self.is_attached:
            return
        self._last_plan_suggestion = dict(result)
        item = self._selected_item()
        if item is None or not item.get("in_config"):
            self.app.notify_info(
                f"GPU plan suggested: kv={result.get('kv')}, max-context={result.get('max-context')}"
            )
            return
        self.call_next(self._push_plan_confirm, dict(result), item)

    def _push_plan_confirm(self, result: dict[str, Any], item: dict[str, Any]) -> None:
        if not self.is_attached or self._stop:
            return
        self.app.push_screen(
            ConfirmModal(
                "Apply GPU plan settings?",
                f"Set kv={result.get('kv')} and max-context={result.get('max-context')} for {item['alias']} in config?",
                confirm_label="Apply",
            ),
            lambda ok, res=result, it=item: self._apply_plan_suggestion_to_config(ok, res, it),
        )

    def _apply_plan_suggestion_to_config(self, ok: bool, result: dict[str, Any], item: dict[str, Any]) -> None:
        if not ok:
            return
        cfg_path = self._config_path()
        try:
            cfg = load_jsonc(cfg_path)
        except Exception as exc:
            self.app.notify_info(f"Failed to read config: {exc}")
            return
        models = list(cfg.get("models") or [])
        target_idx = None
        np_item = _norm_path(item["path"])
        for i, e in enumerate(models):
            if isinstance(e, dict) and _norm_path(_abs_model_path(str(e.get("model") or ""), cfg_path.parent)) == np_item:
                target_idx = i
                break
        if target_idx is None and isinstance(item.get("cfg_index"), int) and 0 <= item["cfg_index"] < len(models):
            target_idx = item["cfg_index"]
        if target_idx is None:
            self.app.notify_info("Model entry not found in config.")
            return
        updated = dict(models[target_idx])
        updated["kv"] = result["kv"]
        updated["max-context"] = result["max-context"]
        models[target_idx] = updated
        cfg["models"] = models
        try:
            save_json_with_backup(cfg_path, cfg, backup=True)
        except Exception as exc:
            self.app.notify_info(f"Failed to write config: {exc}")
            return
        self.app.notify_info(f"Applied kv={result['kv']}, max-context={result['max-context']} to config.")
        self.refresh_data(force=True)

    def action_remove_from_config(self) -> None:
        item = self._selected_item()
        if item is None:
            self.app.notify_info("Select a model first.")
            return
        if not item.get("in_config"):
            self.app.notify_info("Model is not in the config file.")
            return
        self.app.push_screen(
            ConfirmModal(
                "Remove from config",
                f"Remove {item['alias']} from the config file? Only the config entry is removed; the .basalt file on disk is never deleted.",
                confirm_label="Remove",
                danger=True,
            ),
            lambda ok, it=item: self._on_remove_confirmed(ok, it),
        )

    def _on_remove_confirmed(self, ok: bool, item: dict[str, Any]) -> None:
        if not ok:
            return
        cfg_path = self._config_path()
        try:
            cfg = load_jsonc(cfg_path) if cfg_path.is_file() else dict(self._config_data)
        except Exception:
            cfg = dict(self._config_data)
        models = list(cfg.get("models") or [])
        np_item = _norm_path(item["path"])
        target_idx = None
        for i, e in enumerate(models):
            if isinstance(e, dict) and _norm_path(_abs_model_path(str(e.get("model") or ""), cfg_path.parent)) == np_item:
                target_idx = i
                break
        if target_idx is None and isinstance(item.get("cfg_index"), int) and 0 <= item["cfg_index"] < len(models):
            target_idx = item["cfg_index"]
        if target_idx is None:
            self.app.notify_info("Model entry not found in config.")
            return
        remaining = models[:target_idx] + models[target_idx + 1 :]
        if not remaining:
            self.app.notify_info("Basalt requires at least one model in config")
            return
        cfg["models"] = remaining
        try:
            save_json_with_backup(cfg_path, cfg, backup=True)
        except Exception as exc:
            self.app.notify_info(f"Failed to write config: {exc}")
            return
        self.app.notify_info(f"Removed {item['alias']} from config (file on disk kept).")
        self.refresh_data(force=True)

    def _show_details(self, item: dict[str, Any]) -> None:
        overview = self._format_overview(item)
        overrides_text = self._format_overrides(item)
        self.query_one("#model-overview", Static).update(overview)
        self.query_one("#model-overrides", Static).update(overrides_text)
        family_id = str(item.get("family_id") or "")
        guide_key = (family_id or "unknown", str(self.app.root))
        if self._guide_loaded_for != guide_key:
            self._guide_loaded_for = guide_key
            app = self.app
            self.run_worker(
                lambda: self._guide_worker(app, family_id, guide_key),
                thread=True,
                group="model-guide-read",
            )

    def _guide_worker(self, app: Any, family_id: str, guide_key: tuple[str, str]) -> None:
        text: str | None = None
        try:
            catalog = app.family_catalog_for()
            gp = catalog.guide_path(family_id) if family_id and callable(getattr(catalog, "guide_path", None)) else None
            if gp is not None and Path(gp).is_file():
                text = Path(gp).read_text(encoding="utf-8", errors="replace")
        except Exception:
            text = None
        if text is None:
            text = f"No official guide found for family {family_id or 'unknown'} in this Basalt root."
        try:
            app.call_from_thread(self._apply_guide_text, text, guide_key)
        except Exception:
            pass

    def _apply_guide_text(self, text: str, guide_key: tuple[str, str]) -> None:
        if self._stop or not self.is_attached or self._guide_loaded_for != guide_key:
            return
        self.run_worker(
            self._update_guide_markdown(text),
            group="model-guide-update",
            exclusive=True,
        )

    async def _update_guide_markdown(self, text: str) -> None:
        md = self.query_one("#model-guide", Markdown)
        await md.update(text)

    def _format_overview(self, item: dict[str, Any]) -> str:
        lines: list[str] = []
        fam_name = item.get("family_name") or item.get("family_id") or "Unknown"
        fid = item.get("family_id") or "-"
        cat = item.get("category") or "unknown"
        lines.append(f"Family: {fam_name} (id: {fid})")
        lines.append(f"Category: {cat}")
        lines.append(f"Arch: {item.get('arch') or '-'}")
        layers = item.get("layers")
        experts = item.get("experts")
        if layers is not None or experts is not None:
            lines.append(f"Layers x experts: {layers if layers is not None else '?'} x {experts if experts is not None else '-'}")
        size_bytes = item.get("size_bytes")
        lines.append(f"File size: {fmt_bytes(size_bytes) if size_bytes else 'unknown'}")
        lines.append(f"Path: {item.get('path')}")
        lines.append(f"Alias: {item.get('alias')}")
        lines.append(f"In config: {'yes' if item.get('in_config') else 'no'}")
        state = item.get("state") or "-"
        lines.append(f"Live status: {state} (server {'running' if item.get('server_running') else 'stopped'})")
        live = item.get("live") if isinstance(item.get("live"), dict) else {}
        st_raw = live.get("status") if isinstance(live, dict) else None
        if state == "failed":
            err_msg = st_raw.get("error") if isinstance(st_raw, dict) else None
            lines.append(f"Failure error: {err_msg or live.get('error') or '(no error detail reported)'}")
        ov = {}
        if isinstance(item.get("entry"), dict):
            ov = {k: v for k, v in item["entry"].items() if k not in ("model", "alias")}

        ctx_live = live.get("context_length") if live else None
        meta = item.get("meta")
        ctx_val = ctx_live or ov.get("max-context") or (meta.context_length if meta is not None else None)
        lines.append(f"Context length: {ctx_val if ctx_val else '-'}")

        kv_dict = live.get("kv") if isinstance(live.get("kv"), dict) else None
        if kv_dict:
            supported = kv_dict.get("supported") or []
            default_kv = kv_dict.get("default")
            lines.append(f"KV supported: {', '.join(str(k) for k in supported) if supported else '-'}")
            lines.append(f"KV default: {default_kv if default_kv else '-'} (entry override kv={ov.get('kv', 'unset')})")
        else:
            supported_note = ov.get("kv") or "inherit/unset"
            lines.append(f"KV override: {supported_note} (live KV formats available when server is running)")

        reasoning = live.get("reasoning") if isinstance(live.get("reasoning"), dict) else None
        if reasoning and reasoning.get("supported_efforts"):
            lines.append(f"Reasoning supported tiers: {', '.join(str(e) for e in reasoning['supported_efforts'])}")
            lines.append(f"Reasoning default effort: {reasoning.get('default_effort') or '-'}")
        else:
            lines.append("Effort tiers available when server is running")
            lines.append(f"Current reasoning-effort override: {ov.get('reasoning-effort', 'unset')}")

        arch_block = live.get("architecture") if isinstance(live.get("architecture"), dict) else {}
        modalities = arch_block.get("input_modalities") if arch_block else None
        if not modalities:
            modalities = item.get("inputs") or []
        if modalities:
            lines.append(f"Input modalities: {', '.join(str(m) for m in modalities)}")

        if live and ("running" in live or "queued" in live):
            lines.append(f"Running requests: {live.get('running', 0)}, queued: {live.get('queued', 0)}")
        if os.name == "nt":
            lines.append("Note: Sleep/Wake (memory sleep) is generally not supported on Windows (HTTP 501); prefer Unload or idle-unload.")
        return "\n".join(lines)

    @staticmethod
    def _format_overrides(item: dict[str, Any]) -> str:
        entry = item.get("entry")
        if not item.get("in_config") or not isinstance(entry, dict):
            return "Not in config file\n\nPer-entry flags override `engine` settings. Unsupported per-entry flags block model startup."
        text = json.dumps(entry, indent=2, ensure_ascii=True, sort_keys=True)
        note = (
            "\n\nPer-entry flags in models[i] override the top-level `engine` block. "
            "Engine flags unsupported by this model's architecture are auto-skipped in `engine`, "
            "but unsupported per-entry flags in models[i] block model startup."
        )
        return text + note

    def run_offline_config_check(self, config_path: Path | None = None) -> Any:
        target = config_path or self._config_path()
        return run_config_check(self._basalt_root(), target)
