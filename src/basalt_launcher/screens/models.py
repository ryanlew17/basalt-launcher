"""Models Center: family-grouped model tree, live detail tabs, and config editing."""

from __future__ import annotations

import inspect
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Markdown, Select, Static, TabbedContent, TabPane, Tree
from textual.widget import Widget

from basalt_launcher import paths
from basalt_launcher.config_io import load_jsonc, save_json_with_backup
from basalt_launcher.doctor import run_config_check
from basalt_launcher.flags_catalog import validate_adapter_spec
from basalt_launcher.modals import ConfirmModal, ChoiceModal, FormField, FormModal, TextPromptModal
from basalt_launcher.planner import run_gpu_plan
from basalt_launcher.profiles import build_config, profile_family_tags
from basalt_launcher.types import ApiError, GpuPlanResult, ModelMeta, clean_error_message
from basalt_launcher.widgets import fmt_bytes

__all__ = [
    "ModelsView",
    "AddModelModal",
    "GpuPlanModal",
    "run_gpu_plan",
    "run_config_check",
    "load_jsonc",
    "save_json_with_backup",
    "build_config",
]

COMMON_KVS = ["int8", "fp16", "nvfp4", "fp8", "k8v4", "k8v5"]
GROUP_OPTIONS = [("Family", "family"), ("GPU", "gpu"), ("State", "state")]
BOTTOM_BUTTONS = [
    ("#btn-load", "Load"),
    ("#btn-unload", "Unload"),
    ("#btn-edit-entry", "Edit"),
    ("#btn-gpu-plan", "GPU Plan"),
    ("#btn-add", "Add model"),
    ("#btn-remove", "Remove"),
]

C_LABEL = "#8b98ad"
C_VALUE = "#e2e8f0"
C_ACCENT = "#2dd4bf"
C_OK = "#34d399"
C_WARN = "#fbbf24"
C_ERR = "#ff6b6b"
C_MUTED = "#94a3b8"


def _norm_key_path(path: Any) -> str:
    s = str(path or "").strip()
    if not s:
        return ""
    try:
        return os.path.normcase(os.path.abspath(s))
    except Exception:
        return os.path.normcase(s)


def _clean_model_input(raw: str) -> str:
    s = (raw or "").strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    return s


def _meta_get(meta: Any, name: str, default: Any = None) -> Any:
    if meta is None:
        return default
    if isinstance(meta, dict):
        return meta.get(name, default)
    return getattr(meta, name, default)


def _dedup(seq: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in seq or ():
        s = str(item or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _suggest_alias(path: str) -> str:
    stem = Path(path).stem or "model"
    slug = re.sub(r"[^a-z0-9._-]+", "-", stem.lower()).strip("-.")
    return slug or "model"


def _live_state_info(row: dict[str, Any]) -> tuple[str, int]:
    st_obj = row.get("status")
    st_val = str(st_obj.get("value") or "unknown") if isinstance(st_obj, dict) else str(st_obj or "unknown")
    parked = row.get("parked_mib")
    parked_mib = int(parked) if isinstance(parked, (int, float)) and not isinstance(parked, bool) else 0
    if row.get("asleep") is True:
        st_val = "asleep"
    return st_val, parked_mib


def _guess_family_id(filename: str, families: list[Any]) -> str:
    low = filename.lower()
    best = ""
    best_len = 0
    for fam in families or ():
        fid = str(getattr(fam, "id", "") or "")
        candidates = [fid] + [str(p) for p in (getattr(fam, "packs", ()) or ())]
        for cand in candidates:
            stem = cand[:-7] if cand.lower().endswith(".basalt") else cand
            if stem and stem.lower() in low and len(stem) > best_len:
                best = fid
                best_len = len(stem)
    return best


class AddModelModal(ModalScreen[dict[str, Any] | None]):
    """Add Model wizard with fixed header/footer and scrollable fields."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    #wiz-dialog {
        height: 88%;
        width: 80;
        max-width: 96%;
    }
    #wiz-scroll {
        height: 1fr;
        width: 100%;
    }
    .wiz-label {
        height: 1;
        color: $text-muted;
        text-style: bold;
        margin-top: 1;
    }
    #wiz-known-row, #wiz-model-row, #wiz-gpu-row {
        height: 3;
        width: 100%;
    }
    #wiz-known {
        width: 1fr;
        height: 3;
    }
    #wiz-scan-folder {
        width: 21;
        min-width: 21;
        height: 3;
        margin-left: 1;
    }
    #wiz-model {
        width: 1fr;
        height: 3;
    }
    #wiz-inspect {
        width: 12;
        min-width: 12;
        height: 3;
        margin-left: 1;
    }
    #wiz-alias, #wiz-context {
        width: 100%;
        height: 3;
    }
    #wiz-kv {
        width: 100%;
        height: 3;
    }
    #wiz-gpu {
        width: 14;
        height: 3;
    }
    #wiz-vision {
        width: 1fr;
        height: 3;
        margin-left: 1;
    }
    #wiz-info {
        height: auto;
        min-height: 1;
        color: $secondary;
        margin-top: 1;
    }
    #wiz-error {
        height: auto;
        min-height: 1;
        max-height: 3;
        color: #ff6b6b;
        margin-top: 1;
    }
    #wiz-target {
        height: auto;
        max-height: 3;
        color: $text-muted;
    }
    #wiz-buttons Button {
        min-width: 12;
        margin-left: 2;
    }
    """

    def __init__(
        self,
        config_path: str | Path | None = None,
        known_models: Any = None,
        existing_aliases: Any = None,
        *,
        default_scan_dir: str = "",
        catalog: Any = None,
        flag_catalog: Any = None,
        initial_model: str = "",
        default_values: dict[str, Any] | None = None,
        on_scan_dir: Any = None,
        validate_flags: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.styles.align_horizontal = "center"
        self.styles.align_vertical = "middle"
        self._config_path = Path(config_path) if config_path else Path("basalt_config.json")
        self._known_items: list[dict[str, str]] = []
        for entry in known_models or []:
            p = str(_meta_get(entry, "path", "") or (entry.get("path") if isinstance(entry, dict) else "") or "")
            if not p:
                continue
            label = f"{Path(p).name} - {p}"
            self._known_items.append({"path": p, "label": label})
        self._existing_aliases = [str(a) for a in (existing_aliases or [])]
        self._default_scan_dir = str(default_scan_dir or "")
        self._catalog = catalog
        self._flag_catalog = flag_catalog
        self._initial_model = str(initial_model or "")
        self._default_values = dict(default_values or {})
        self._on_scan_cb = on_scan_dir
        self._validate_flags_cb = validate_flags

        self._closed = False
        self._alias_manually_edited = False
        self._setting_alias = False
        self._setting_model = False
        self._debounce_timer: Any = None
        self._inspect_seq = 0
        self._inspected_for = ""
        self._last_meta: Any = None
        self._detected_family_id = ""
        self._detected_arch = ""
        self._kv_values: list[str] = list(COMMON_KVS)
        initial_kv = str(self._default_values.get("kv") or "")
        if initial_kv and initial_kv not in self._kv_values:
            self._kv_values.insert(0, initial_kv)

    def _effective_config_path(self) -> Path:
        if str(self._config_path) != "basalt_config.json":
            return self._config_path
        try:
            sup = self.app.supervisor
            iid = getattr(self.app, "current_instance_id", None)
            inst = sup.get_instance(iid)
            cp = str(getattr(inst.info, "config_path", "") or "")
            if cp:
                return Path(cp)
        except Exception:
            pass
        try:
            return Path(self.app.root) / "basalt_config.json"
        except Exception:
            return self._config_path

    def _get_catalog(self) -> Any:
        if self._catalog is not None:
            return self._catalog
        try:
            self._catalog = self.app.family_catalog_for(self.app.root)
        except Exception:
            try:
                self._catalog = self.app.family_catalog_for()
            except Exception:
                self._catalog = None
        return self._catalog

    def _get_flag_catalog(self) -> Any:
        if self._flag_catalog is not None:
            return self._flag_catalog
        try:
            self._flag_catalog = self.app.flag_catalog_for(self.app.root)
        except Exception:
            self._flag_catalog = None
        return self._flag_catalog

    def compose(self) -> ComposeResult:
        cfg_path = self._effective_config_path()
        known_opts: list[tuple[str, str]] = [(k["label"], k["path"]) for k in self._known_items]
        kv_opts = [(k, k) for k in self._kv_values]
        init_model = self._initial_model
        init_alias = str(self._default_values.get("alias") or "")
        init_ctx = self._default_values.get("max-context")
        init_ctx_str = "" if init_ctx in (None, "") else str(init_ctx)
        init_kv = str(self._default_values.get("kv") or "") or Select.NULL
        init_gpu = str(self._default_values.get("gpu") or "")
        vision_val = str(self._default_values.get("vision") or "") or Select.NULL

        with Vertical(classes="modal-dialog tall-dialog", id="wiz-dialog"):
            yield Static("Add model to configuration", classes="modal-title", markup=False)
            with VerticalScroll(id="wiz-scroll"):
                yield Static("Discovered scanned file (or type path below)", classes="wiz-label", markup=False)
                with Horizontal(id="wiz-known-row"):
                    yield Select(
                        known_opts,
                        allow_blank=True,
                        prompt="Pick scanned / type path below",
                        id="wiz-known",
                    )
                    yield Button("Scan folder...", id="wiz-scan-folder")
                yield Static("Model path (.basalt file, required)", classes="wiz-label", markup=False)
                with Horizontal(id="wiz-model-row"):
                    yield Input(value=init_model, placeholder="Path to .basalt pack file", id="wiz-model")
                    yield Button("Inspect", id="wiz-inspect")
                yield Static(
                    "Detected: (pick a scanned file or press Inspect after entering a path)",
                    id="wiz-info",
                    markup=False,
                )
                yield Static("Alias (required, unique)", classes="wiz-label", markup=False)
                yield Input(value=init_alias, placeholder="Unique model alias", id="wiz-alias")
                yield Static("KV format (leave blank for pack default)", classes="wiz-label", markup=False)
                yield Select(
                    kv_opts,
                    value=init_kv,
                    allow_blank=True,
                    prompt="(pack default)",
                    id="wiz-kv",
                )
                yield Static("Max context (whole number or blank for pack default)", classes="wiz-label", markup=False)
                yield Input(value=init_ctx_str, placeholder="Pack default", id="wiz-context")
                yield Static("GPU (optional, blank = Basalt default) and optional vision override", classes="wiz-label", markup=False)
                with Horizontal(id="wiz-gpu-row"):
                    yield Input(value=init_gpu, id="wiz-gpu", placeholder="default")
                    yield Select(
                        [("dynamic", "dynamic"), ("cpu", "cpu")],
                        value=vision_val,
                        allow_blank=True,
                        prompt="Vision: pack/default",
                        id="wiz-vision",
                    )
            yield Static("", id="wiz-error", markup=False)
            yield Static(f"Writes to: {cfg_path}", id="wiz-target", markup=False)
            with Horizontal(classes="modal-buttons", id="wiz-buttons"):
                yield Button("Cancel", id="wiz-cancel")
                yield Button("Add model", id="wiz-submit", variant="primary")

    def on_mount(self) -> None:
        for btn in self.query(Button):
            btn.active_effect_duration = 0.05
        self.call_after_refresh(self._wizard_initial_focus)

    def _wizard_initial_focus(self) -> None:
        if self._closed:
            return
        try:
            if self._initial_model:
                self._inspect_async(self._initial_model)
                self.query_one("#wiz-alias", Input).focus()
            else:
                self.query_one("#wiz-model", Input).focus()
        except Exception:
            pass

    def on_unmount(self) -> None:
        self._closed = True
        if self._debounce_timer is not None:
            try:
                self._debounce_timer.stop()
            except Exception:
                pass
            self._debounce_timer = None

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _show_error(self, msg: str) -> None:
        self.query_one("#wiz-error", Static).update(msg)

    def merge_scanned(self, metas: Any) -> None:
        if self._closed:
            return
        for m in metas or []:
            p = str(_meta_get(m, "path", "") or "")
            if not p:
                continue
            key = _norm_key_path(p)
            if not any(_norm_key_path(k["path"]) == key for k in self._known_items):
                self._known_items.append({"path": p, "label": f"{Path(p).name} - {p}"})
        sel = self.query_one("#wiz-known", Select)
        cur = sel.value
        opts = [(k["label"], k["path"]) for k in self._known_items]
        try:
            sel.set_options(opts)
            if isinstance(cur, str) and any(v == cur for _, v in opts):
                sel.value = cur
        except Exception:
            pass
        self._show_error(f"Ready: {len(self._known_items)} discovered model file(s) available in picker.")

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "wiz-known":
            val = event.value
            if isinstance(val, str) and val.strip():
                inp = self.query_one("#wiz-model", Input)
                self._setting_model = True
                inp.value = val
                self._setting_model = False
                self._inspect_async(val)
            event.stop()
        elif event.select.id in ("wiz-kv", "wiz-vision"):
            event.stop()

    def on_input_changed(self, event: Input.Changed) -> None:
        iid = event.input.id
        if iid == "wiz-alias":
            if not self._setting_alias and event.input.value.strip():
                self._alias_manually_edited = True
            event.stop()
        elif iid == "wiz-model":
            if self._setting_model:
                event.stop()
                return
            self._schedule_debounce(event.input.value)
            event.stop()

    def _schedule_debounce(self, value: str) -> None:
        if self._debounce_timer is not None:
            try:
                self._debounce_timer.stop()
            except Exception:
                pass
        path_str = _clean_model_input(value)
        if path_str:
            self._debounce_timer = self.set_timer(0.25, lambda: self._inspect_async(path_str))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._try_submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        bid = event.button.id
        if bid == "wiz-cancel":
            self.dismiss(None)
        elif bid == "wiz-submit":
            self._try_submit()
        elif bid == "wiz-inspect":
            raw = self.query_one("#wiz-model", Input).value
            if raw.strip():
                self._inspect_async(raw, force=True)
            else:
                self._show_error("Enter a .basalt model path first.")
        elif bid == "wiz-scan-folder":
            self._open_scan_prompt()

    def _open_scan_prompt(self) -> None:
        initial = self._default_scan_dir or str(Path.home())

        def _on_dir(value: str | None) -> None:
            if value is None or not value.strip():
                return
            clean_dir = _clean_model_input(value)
            if self._on_scan_cb is not None:
                self._on_scan_cb(clean_dir, self)
            else:
                self._run_standalone_scan(clean_dir)

        self.app.push_screen(
            TextPromptModal(
                "Scan folder for .basalt models",
                label="Directory path (searches up to 3 levels deep)",
                initial=initial,
                placeholder="Directory path",
                validate=lambda v: None if v.strip() else "Enter a directory path.",
                confirm_label="Scan",
            ),
            _on_dir,
        )

    def _run_standalone_scan(self, directory: str) -> None:
        cat = self._get_catalog()

        def _work() -> None:
            try:
                metas = cat.scan_model_files([directory], max_depth=3) if cat is not None else []
            except Exception as exc:
                metas = []
                err = clean_error_message(exc)
                self.app.call_from_thread(self._show_error, f"Scan error: {err}")
                return
            self._persist_root(directory)
            self.app.call_from_thread(self.merge_scanned, metas)

        self.run_worker(_work, thread=True)

    def _persist_root(self, directory: str) -> None:
        try:
            abs_dir = str(Path(directory).expanduser().resolve())
            if not abs_dir.isascii():
                return
            settings = paths.load_settings() or {}
            roots = [str(r) for r in (settings.get("scan_roots") or [])]
            if abs_dir.lower() not in {r.lower() for r in roots}:
                roots.append(abs_dir)
                settings["scan_roots"] = roots
                paths.save_settings(settings)
        except Exception:
            pass

    def _compute_inspect(self, path_str: str) -> tuple[Any, dict[str, Any]]:
        cat = self._get_catalog()
        meta: Any = None
        if cat is not None:
            try:
                meta = cat.inspect_model(path_str)
            except Exception:
                meta = None
        if meta is None:
            p = Path(path_str)
            meta = ModelMeta(path=path_str, exists=p.is_file())
        return meta, {}

    def _inspect_async(self, raw_path: str, force: bool = False) -> None:
        path_str = _clean_model_input(raw_path)
        if not path_str:
            return
        self._inspect_seq += 1
        seq = self._inspect_seq
        if not force and self._inspected_for == _norm_key_path(path_str):
            return

        def _work() -> None:
            meta, defaults = self._compute_inspect(path_str)
            try:
                self.app.call_from_thread(self._apply_inspect, meta, defaults, path_str, seq)
            except Exception:
                pass

        self.run_worker(_work, thread=True)

    def _ensure_kv_options(self, extra: Any = ()) -> None:
        self._kv_values = _dedup(list(extra or ()) + list(self._kv_values) + COMMON_KVS)
        sel = self.query_one("#wiz-kv", Select)
        cur = sel.value
        try:
            sel.set_options([(k, k) for k in self._kv_values])
            if isinstance(cur, str) and cur in self._kv_values:
                sel.value = cur
        except Exception:
            pass

    def _apply_inspect(self, meta: Any, defaults: dict[str, Any], path_str: str, seq: int | None) -> None:
        if self._closed:
            return
        if seq is not None and seq != self._inspect_seq:
            return
        self._apply_inspect_payload(meta, defaults, path_str)

    def _apply_inspect_payload(self, meta: Any, defaults: dict[str, Any], path_str: str) -> None:
        self._inspected_for = _norm_key_path(path_str)
        self._last_meta = meta
        fid = str(getattr(meta, "family_id", "") or "")
        arch = str(getattr(meta, "arch", "") or "")
        self._detected_family_id = fid
        self._detected_arch = arch
        rec_kvs: list[str] = []
        cat = self._get_catalog()
        if fid and cat is not None:
            try:
                fam = cat.get_family(fid)
                if fam is not None:
                    rec_kvs = [str(k) for k in (getattr(fam, "recommend_kv", ()) or ())]
            except Exception:
                rec_kvs = []
        self._ensure_kv_options(rec_kvs)

        if not self._alias_manually_edited:
            base = _suggest_alias(path_str)
            cand = base
            n = 2
            existing_low = {a.lower() for a in self._existing_aliases}
            while cand.lower() in existing_low:
                cand = f"{base}-{n}"
                n += 1
            self._setting_alias = True
            self.query_one("#wiz-alias", Input).value = cand
            self._setting_alias = False

        layers = getattr(meta, "layers", None)
        experts = getattr(meta, "experts", None)
        ctx_len = getattr(meta, "context_length", None) or "-"
        if layers and experts:
            shape = f"{layers}x{experts}"
        elif layers:
            shape = f"{layers} layers"
        else:
            shape = "-"
        info = f"Family: {fid or '-'} | arch: {arch or '-'} | {shape} | context {ctx_len}"
        size_b = getattr(meta, "size_bytes", None)
        if isinstance(size_b, (int, float)) and size_b > 0:
            info += f" | {fmt_bytes(size_b)}"
        self.query_one("#wiz-info", Static).update(info)
        self._show_error("")

    def _validate_flags(self, overrides: dict[str, Any]) -> list[str]:
        if self._validate_flags_cb is not None:
            return list(self._validate_flags_cb(overrides, self._detected_arch) or [])
        fc = self._get_flag_catalog()
        if fc is not None and hasattr(fc, "validate_section_values"):
            try:
                return list(fc.validate_section_values("model", overrides, arch=self._detected_arch or None) or [])
            except Exception as exc:
                return [clean_error_message(exc)]
        return []

    def _try_submit(self) -> None:
        if self._debounce_timer is not None:
            try:
                self._debounce_timer.stop()
            except Exception:
                pass
            self._debounce_timer = None
        self._inspect_seq += 1
        raw_model = self.query_one("#wiz-model", Input).value
        model_str = _clean_model_input(raw_model)
        if not model_str:
            self._show_error("Model path is required.")
            return
        p = Path(model_str).expanduser()
        if not p.is_file():
            self._show_error(f"Model file does not exist: {model_str[:90]}")
            return

        if self._inspected_for != _norm_key_path(model_str):
            meta, defaults = self._compute_inspect(model_str)
            self._apply_inspect_payload(meta, defaults, model_str)

        alias = self.query_one("#wiz-alias", Input).value.strip()
        if not alias:
            self._show_error("Alias is required.")
            return
        if alias in self._existing_aliases:
            self._show_error(f"Alias already exists in config: {alias}")
            return

        ctx_raw = self.query_one("#wiz-context", Input).value.strip()
        ctx_val: int | None = None
        if ctx_raw:
            try:
                ctx_val = int(ctx_raw)
            except ValueError:
                self._show_error("Max context must be a whole number or blank.")
                return
            if ctx_val <= 0:
                self._show_error("Max context must be greater than zero (or blank).")
                return

        overrides: dict[str, Any] = {}
        kv_val = self.query_one("#wiz-kv", Select).value
        if kv_val is not Select.NULL and str(kv_val or "").strip():
            overrides["kv"] = str(kv_val).strip()
        if ctx_val is not None:
            overrides["max-context"] = ctx_val
        gpu_val = self.query_one("#wiz-gpu", Input).value.strip()
        if gpu_val:
            overrides["gpu"] = gpu_val
        vision_val = self.query_one("#wiz-vision", Select).value
        if vision_val is not Select.NULL and str(vision_val or "").strip():
            overrides["vision"] = str(vision_val).strip()

        errs = self._validate_flags(overrides)
        if errs:
            self._show_error("; ".join(str(e) for e in errs)[:230])
            return

        abs_model = str(p.resolve())
        self.dismiss(
            {
                "model": abs_model,
                "alias": alias,
                "overrides": overrides,
                "family_id": self._detected_family_id,
                "arch": self._detected_arch,
            }
        )


class GpuPlanModal(ModalScreen[dict[str, Any] | None]):
    """Dry-run VRAM/RAM planner modal with run guard and suggested values."""

    BINDINGS = [Binding("escape", "close", "Close")]

    DEFAULT_CSS = """
    #plan-dialog {
        height: 86%;
        width: 84;
        max-width: 96%;
    }
    #plan-controls {
        height: 3;
        width: 100%;
        margin-top: 1;
    }
    #plan-gpu {
        width: 10;
        height: 3;
    }
    #plan-kv {
        width: 14;
        height: 3;
        margin-left: 1;
    }
    #plan-context {
        width: 16;
        height: 3;
        margin-left: 1;
    }
    #gpu-plan-notice {
        height: auto;
        max-height: 4;
        margin-top: 1;
        color: $text-muted;
    }
    #gpu-plan-scroll {
        height: 1fr;
        width: 100%;
        margin-top: 1;
        border: solid #26334a;
        padding: 0 1;
    }
    #gpu-plan-result {
        height: auto;
        width: 100%;
    }
    #plan-buttons Button {
        min-width: 10;
        margin-left: 1;
    }
    """

    def __init__(
        self,
        model_path: str | Path = "",
        root: str | Path = "",
        default_kv: str = "",
        default_context: int | None = None,
        *,
        gpu: str = "",
        gpu_mode: str = "",
        loaded_hint: bool = False,
        kv_options: Any = (),
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.styles.align_horizontal = "center"
        self.styles.align_vertical = "middle"
        self.model_path = str(model_path or "")
        self.root = str(root or "")
        self.default_kv = str(default_kv or "")
        self.default_context = default_context
        self.gpu_default = str(gpu or "")
        self.gpu_mode = str(gpu_mode or "")
        self.loaded_hint = bool(loaded_hint)
        self.kv_choices = _dedup([x for x in ([self.default_kv] + list(kv_options or ()) + COMMON_KVS) if x])
        self.result_text = ""
        self._planning = False
        self._closed = False
        self._last_result: GpuPlanResult | None = None

    def compose(self) -> ComposeResult:
        notice_lines = ["Dry run (no weights loaded). Note: running engines reduce free VRAM."]
        if self.loaded_hint:
            notice_lines.append("A model is currently loaded; measured free VRAM is reduced.")
        ctx_init = "" if self.default_context is None else str(self.default_context)
        with Vertical(classes="modal-dialog tall-dialog", id="plan-dialog"):
            yield Static(f"GPU Plan - {Path(self.model_path).name or 'model'}", classes="modal-title", markup=False)
            with Horizontal(id="plan-controls"):
                yield Input(value=self.gpu_default, placeholder="GPU (default)", id="plan-gpu")
                yield Select(
                    [(k, k) for k in self.kv_choices],
                    value=self.default_kv if self.default_kv in self.kv_choices else Select.NULL,
                    allow_blank=True,
                    prompt="KV format (default)",
                    id="plan-kv",
                )
                yield Input(value=ctx_init, placeholder="Max context", id="plan-context")
            notice_text = Text()
            notice_text.append(notice_lines[0], style=C_MUTED)
            if self.loaded_hint:
                notice_text.append("\n" + notice_lines[1], style=C_WARN)
            yield Static(notice_text, id="gpu-plan-notice", markup=False)
            with VerticalScroll(id="gpu-plan-scroll"):
                yield Static("Configure options and press Run plan to check memory placement.", id="gpu-plan-result", markup=False)
            with Horizontal(classes="modal-buttons", id="plan-buttons"):
                yield Button("Run plan", id="btn-plan-run", variant="primary")
                yield Button("Use suggested values", id="btn-plan-use", disabled=True)
                yield Button("Close", id="btn-plan-close")

    def on_mount(self) -> None:
        for btn in self.query(Button):
            btn.active_effect_duration = 0.05
        self.query_one("#btn-plan-use", Button).disabled = True

    def on_unmount(self) -> None:
        self._closed = True

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        bid = event.button.id
        if bid == "btn-plan-run":
            self.run_plan()
        elif bid == "btn-plan-use":
            self.use_suggested()
        elif bid == "btn-plan-close":
            self.dismiss(None)

    def run_plan(self) -> None:
        if self._planning:
            return
        gpu = self.query_one("#plan-gpu", Input).value.strip()
        kv_sel = self.query_one("#plan-kv", Select).value
        kv = "" if kv_sel is Select.NULL else str(kv_sel or "").strip()
        ctx_raw = self.query_one("#plan-context", Input).value.strip()
        max_ctx: int | None = None
        if ctx_raw:
            try:
                max_ctx = int(ctx_raw)
            except ValueError:
                self.result_text = "Max context must be a whole number."
                self.query_one("#gpu-plan-result", Static).update(self.result_text)
                return
        self._planning = True
        self.query_one("#btn-plan-run", Button).disabled = True
        self.query_one("#btn-plan-use", Button).disabled = True
        self.result_text = "Running GPU plan..."
        self.query_one("#gpu-plan-result", Static).update(self.result_text)
        model_path = self.model_path
        root = self.root
        gpu_mode = self.gpu_mode

        def _work() -> None:
            try:
                res = run_gpu_plan(
                    model_path,
                    root,
                    gpu=gpu or None,
                    kv=kv or None,
                    max_context=max_ctx,
                    gpu_mode=gpu_mode or None,
                    timeout=60.0,
                )
            except Exception as exc:
                res = GpuPlanResult(ok=False, verdict="error", error=clean_error_message(exc), why=clean_error_message(exc))
            try:
                self.app.call_from_thread(self._apply_plan_result, res)
            except Exception:
                self._planning = False

        self.run_worker(_work, thread=True)

    def _apply_plan_result(self, res: GpuPlanResult) -> None:
        self._planning = False
        self._last_result = res
        if self._closed:
            return
        try:
            self.query_one("#btn-plan-run", Button).disabled = False
            self.query_one("#btn-plan-use", Button).disabled = not bool(res.ok)
        except Exception:
            return
        plain, rendered = self._format_result(res)
        self.result_text = plain
        self.query_one("#gpu-plan-result", Static).update(rendered)

    def _format_result(self, res: GpuPlanResult) -> tuple[str, Text]:
        verdict_map = {
            "fits": ("VERDICT: FITS ALL IN VRAM", C_OK),
            "ram": ("VERDICT: SPILLS EXPERTS TO RAM", C_WARN),
            "no": ("VERDICT: CANNOT START", C_ERR),
        }
        v_line, v_color = verdict_map.get(str(res.verdict or "").lower(), ("VERDICT: PLANNER ERROR", C_ERR))
        lines: list[tuple[str, str]] = [(v_line, v_color)]
        if res.error:
            lines.append((f"Error: {res.error}", C_ERR))
        if res.why:
            lines.append((f"Why: {res.why}", C_VALUE))
        if res.kv or res.context is not None:
            lines.append((f"Planned with: kv={res.kv or '-'}, max-context={res.context if res.context is not None else '-'}", C_MUTED))

        mem = res.memory if isinstance(res.memory, dict) else {}
        cards = mem.get("cards")
        if isinstance(cards, list):
            for idx, card in enumerate(cards):
                if not isinstance(card, dict):
                    continue
                dev = card.get("device", card.get("index", idx))
                used = card.get("used", card.get("used_bytes", card.get("mem_used")))
                total = card.get("total", card.get("total_bytes", card.get("mem_total")))
                lines.append((f"card {dev}: used {fmt_bytes(used)} / total {fmt_bytes(total)}", C_VALUE))
        host = mem.get("host")
        if isinstance(host, dict):
            hb = host.get("expert_bytes", host.get("experts_bytes"))
            if isinstance(hb, (int, float)):
                extra = f" (host RAM total {fmt_bytes(host.get('total'))})" if isinstance(host.get("total"), (int, float)) else ""
                lines.append((f"Host RAM experts: {fmt_bytes(hb)}{extra}", C_VALUE))

        largest = res.largest_context if isinstance(res.largest_context, dict) and res.largest_context else mem.get("largest_context")
        fits_zero = False
        if isinstance(largest, dict) and largest:
            lines.append(("Largest context by KV format:", C_ACCENT))
            for kfmt, info in largest.items():
                if not isinstance(info, dict):
                    continue
                starts = info.get("starts")
                fits = info.get("fits")
                starts_s = str(starts) if starts is not None else "-"
                fits_s = str(fits) if fits is not None else "0"
                if not fits:
                    fits_zero = True
                lines.append((f"{kfmt}: max starts={starts_s}, fits-in-VRAM={fits_s}", C_VALUE))
        if fits_zero:
            lines.append(("Note: fits=0 means no context keeps all experts in VRAM - experts stream from RAM.", C_WARN))

        plain = "\n".join(t for t, _ in lines)
        rt = Text()
        for i, (txt, col) in enumerate(lines):
            if i:
                rt.append("\n")
            rt.append(txt, style=col)
        return plain, rt

    def use_suggested(self) -> None:
        res = self._last_result
        if res is None or not res.ok:
            return
        kv_sel = self.query_one("#plan-kv", Select).value
        modal_kv = self.default_kv if kv_sel is Select.NULL else str(kv_sel or self.default_kv)
        largest = res.largest_context if isinstance(res.largest_context, dict) and res.largest_context else (res.memory or {}).get("largest_context")
        chosen_kv = modal_kv
        chosen_ctx: int | None = res.context if isinstance(res.context, int) else self.default_context
        if isinstance(largest, dict) and largest:
            for kfmt, info in largest.items():
                if isinstance(info, dict) and isinstance(info.get("fits"), (int, float)) and info.get("fits") > 0:
                    chosen_kv = str(kfmt)
                    chosen_ctx = int(info["fits"])
                    break
            else:
                first = next(iter(largest.values()))
                if isinstance(first, dict) and isinstance(first.get("starts"), (int, float)):
                    chosen_ctx = int(first["starts"])
        if chosen_ctx is None:
            chosen_ctx = 0
        self.dismiss({"kv": chosen_kv, "max-context": int(chosen_ctx)})


class ModelsView(Widget):
    """Model-family manager with live status, config editing, and GPU planning."""

    DEFAULT_CSS = """
    #models-toolbar {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    #group-mode {
        width: 22;
        height: 3;
    }
    #model-filter {
        width: 1fr;
        height: 3;
        margin: 0 1;
    }
    #models-toolbar Button {
        height: 3;
        margin-left: 0;
    }
    #btn-scan {
        width: 12;
        min-width: 12;
    }
    #btn-reload {
        width: 13;
        min-width: 13;
        margin-left: 1;
    }
    #btn-scan-folder {
        width: 14;
        min-width: 14;
        margin-left: 1;
    }
    #model-action-status {
        height: 1;
        width: 100%;
        color: $text-muted;
        padding: 0 1;
    }
    #models-body {
        height: 1fr;
        width: 100%;
        layout: horizontal;
    }
    #models-tree {
        width: 2fr;
        height: 1fr;
        border: solid #26334a;
        background: $surface;
    }
    #detail-pane {
        width: 3fr;
        height: 1fr;
        margin-left: 1;
        border: solid #26334a;
        background: $surface;
    }
    #model-tabs {
        height: 1fr;
        width: 100%;
    }
    #model-tabs TabPane {
        height: 1fr;
        padding: 0 1;
    }
    #overview-scroll, #guide-scroll, #overrides-scroll {
        height: 1fr;
        width: 100%;
    }
    #model-overview, #model-overrides {
        height: auto;
        width: 100%;
    }
    #model-guide {
        height: auto;
        width: 100%;
        padding: 0 1;
    }
    #model-actions {
        height: 3;
        width: 100%;
        layout: horizontal;
    }
    #model-actions Button {
        height: 3;
        width: auto;
        min-width: 10;
        margin: 0 1 0 0;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.styles.width = "1fr"
        self.styles.height = "1fr"
        self.styles.layout = "vertical"

        self._active = True
        self._unmounted = False
        self._stop_event = threading.Event()
        self._timer: Any = None
        self._in_flight = False
        self._pending_refresh = False
        self._refresh_seq = 0
        self._applied_seq = 0
        self._action_busy = False

        self._items: list[dict[str, Any]] = []
        self._discovered: list[Any] = []
        self._selected_key: str | None = None
        self._selected_alias: str | None = None
        self._group_mode = "family"
        self._filter_text = ""
        self._family_info_map: dict[str, Any] = {}
        self._live_ok = False
        self._guide_loaded_family: str | None = None
        self._guide_token = 0
        self._building_tree = False
        self._pending_select_after_write: str | None = None
        self._pending_select_target: str | None = None
        self._last_scanned_metas: list[Any] = []
        self._family_profiles_summary: dict[str, list[str]] = {}

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        with Horizontal(id="models-toolbar"):
            yield Select(GROUP_OPTIONS, value="family", allow_blank=False, id="group-mode")
            yield Input(placeholder="Filter models, alias, path, family", id="model-filter")
            yield Button("Scan", id="btn-scan")
            yield Button("Reload", id="btn-reload")
            yield Button("Scan dir", id="btn-scan-folder")
        yield Static("Ready", id="model-action-status", markup=False)
        with Horizontal(id="models-body"):
            tree: Tree[str] = Tree("Models by Family", id="models-tree")
            tree.border_title = "Models"
            yield tree
            with Vertical(id="detail-pane"):
                with TabbedContent(id="model-tabs"):
                    with TabPane("Overview", id="tab-overview"):
                        with VerticalScroll(id="overview-scroll"):
                            yield Static("", id="model-overview", markup=False)
                    with TabPane("Family Guide", id="tab-guide"):
                        with VerticalScroll(id="guide-scroll"):
                            yield Markdown("", id="model-guide")
                    with TabPane("Overrides", id="tab-overrides"):
                        with VerticalScroll(id="overrides-scroll"):
                            yield Static("", id="model-overrides", markup=False)
        with Horizontal(id="model-actions"):
            for selector, label in BOTTOM_BUTTONS:
                bid = selector.lstrip("#")
                variant = "primary" if bid == "btn-load" else ("error" if bid == "btn-remove" else "default")
                yield Button(label, id=bid, variant=variant)

    def on_mount(self) -> None:
        self._unmounted = False
        self._stop_event.clear()
        for btn in self.query(Button):
            btn.active_effect_duration = 0.05
        self._start_timer()
        self.refresh_data(force=True)

    def on_unmount(self) -> None:
        self._unmounted = True
        self._stop_event.set()
        self._stop_timer()

    def _start_timer(self) -> None:
        if self._timer is None and not self._unmounted:
            self._timer = self.set_interval(3.0, self._on_timer)

    def _stop_timer(self) -> None:
        if self._timer is not None:
            try:
                self._timer.stop()
            except Exception:
                pass
            self._timer = None

    def _on_timer(self) -> None:
        if self._active and not self._unmounted:
            self.refresh_data()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if self._active:
            self._start_timer()
            self.refresh_data(force=True)
        else:
            self._stop_timer()

    def focus_default(self) -> None:
        try:
            self.query_one("#models-tree", Tree).focus()
        except Exception:
            self.focus()

    def key_hints(self) -> list[tuple[str, str]]:
        return [
            ("l", "Load"),
            ("u", "Unload"),
            ("s", "Sleep"),
            ("w", "Wake"),
            ("e", "Edit"),
            ("a", "Add"),
            ("g", "Plan"),
        ]

    def handle_shortcut(self, key: str) -> bool:
        mapping = {
            "l": self.open_load,
            "u": self.open_unload,
            "s": self.open_sleep,
            "w": self.open_wake,
            "e": self.open_edit_entry,
            "a": self.open_add_model,
            "g": self.open_gpu_plan,
            "m": self.open_model_actions,
            "p": self.open_family_profiles,
            "P": self.open_family_profiles,
            "n": self.open_add_adapter,
            "x": self.open_remove,
            "r": lambda: self.refresh_data(force=True),
            "c": self.open_config_check,
            "/": self.focus_filter,
            "f": self.focus_filter,
        }
        fn = mapping.get(key)
        if fn is None:
            return False
        fn()
        return True

    def focus_filter(self) -> None:
        try:
            self.query_one("#model-filter", Input).focus()
        except Exception:
            pass

    # ------------------------------------------------------------ service refs

    def _family_catalog(self) -> Any:
        try:
            return self.app.family_catalog_for(self.app.root)
        except Exception:
            try:
                return self.app.family_catalog_for()
            except Exception:
                return None

    def _flag_catalog(self) -> Any:
        try:
            return self.app.flag_catalog_for(self.app.root)
        except Exception:
            return None

    def _instance_info_and_obj(self) -> tuple[str | None, Any, Any]:
        iid = getattr(self.app, "current_instance_id", None)
        sup = getattr(self.app, "supervisor", None)
        inst = None
        info = None
        if sup is not None and hasattr(sup, "get_instance"):
            try:
                inst = sup.get_instance(iid)
                info = getattr(inst, "info", None)
                if info is not None:
                    iid = getattr(info, "instance_id", iid)
            except Exception:
                inst = None
                info = None
        return iid, info, inst

    def _config_path(self) -> Path:
        _iid, info, inst = self._instance_info_and_obj()
        cp = str(getattr(info, "config_path", "") or "").strip()
        if cp:
            return Path(cp)
        cp2 = str(getattr(inst, "config_path", "") or "").strip() if inst is not None else ""
        if cp2:
            return Path(cp2)
        try:
            return Path(self.app.root) / "basalt_config.json"
        except Exception:
            return Path("basalt_config.json")

    def _instance_root(self) -> Path:
        _iid, info, _inst = self._instance_info_and_obj()
        r = str(getattr(info, "root", "") or "").strip()
        if r:
            return Path(r)
        return Path(getattr(self.app, "root", Path.cwd()))

    def _server_stopped(self) -> bool:
        _iid, info, inst = self._instance_info_and_obj()
        if info is not None:
            st = str(getattr(info, "status", "") or "").strip().lower()
            if st in ("stopped", "exited"):
                return True
            if getattr(info, "mode", None) == "stopped":
                return True
            snap = getattr(inst, "snapshot_obj", None) if inst is not None else None
            if snap is not None and getattr(snap, "mode", None) == "stopped" and st not in ("running", "ready (unloaded)", "loading"):
                return True
            if st:
                return False
        snap = getattr(inst, "snapshot_obj", None) if inst is not None else None
        if snap is not None and getattr(snap, "mode", None) == "stopped":
            return True
        return False

    def _profile_for_instance(self) -> Any:
        _iid, info, _inst = self._instance_info_and_obj()
        pid = str(getattr(info, "profile_id", "") or "").strip()
        if not pid:
            return None
        try:
            store = getattr(self.app, "profile_store", None)
            if store is not None:
                return store.get(pid)
        except Exception:
            return None
        return None

    def _notify(self, message: str) -> None:
        short = " ".join(str(message or "").encode("ascii", "ignore").decode("ascii").split())[:155]
        try:
            self.app.notify_info(short)
        except Exception:
            try:
                self.notify(short, markup=False)
            except Exception:
                pass

    def _post_ui(self, callback: Any, *args: Any) -> None:
        if self._unmounted or self._stop_event.is_set():
            return
        try:
            self.app.call_from_thread(callback, *args)
        except Exception:
            pass

    def _set_status_text(self, text: str) -> None:
        try:
            self.query_one("#model-action-status", Static).update(str(text)[:200])
        except Exception:
            pass

    def _status_worker(self, text: str) -> None:
        self._post_ui(self._set_status_text, text)

    # ---------------------------------------------------------- data & refresh

    def refresh_data(self, force: bool = False) -> None:
        if self._unmounted or self._stop_event.is_set():
            return
        if not self._active and not force:
            return
        if self._in_flight:
            if force:
                self._pending_refresh = True
            return
        self._in_flight = True
        self._refresh_seq += 1
        seq = self._refresh_seq

        cfg_path = self._config_path()
        iid, _info, _inst = self._instance_info_and_obj()
        cat = self._family_catalog()
        discovered = list(self._discovered)
        server_stopped = self._server_stopped()

        def _work() -> None:
            try:
                cfg: dict[str, Any] = {}
                cfg_err = ""
                try:
                    loaded = load_jsonc(cfg_path)
                    if isinstance(loaded, dict):
                        cfg = loaded
                except Exception as exc:
                    cfg_err = clean_error_message(exc)

                entries = [dict(e) for e in (cfg.get("models") or []) if isinstance(e, dict)]
                live_rows: list[dict[str, Any]] = []
                live_ok = False
                c = None
                try:
                    c = self.app.new_client(instance_id=iid, timeout=6.0)
                    raw = c.models(timeout=5.0)
                    if isinstance(raw, list):
                        live_rows = [dict(r) for r in raw if isinstance(r, dict)]
                    live_ok = True
                except Exception:
                    live_rows = []
                    live_ok = False
                finally:
                    if c is not None:
                        try:
                            c.close()
                        except Exception:
                            pass

                families: list[Any] = []
                if cat is not None:
                    try:
                        families = list(cat.families())
                    except Exception:
                        families = []
                fmap = {str(getattr(f, "id", "")): f for f in families if getattr(f, "id", "")}

                used_live: set[int] = set()
                items: list[dict[str, Any]] = []

                def match_live(alias: str, model: str) -> int | None:
                    mkey = _norm_key_path(model)
                    for li, row in enumerate(live_rows):
                        if li in used_live:
                            continue
                        rid = str(row.get("id") or row.get("alias") or "")
                        rmeta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
                        rpath = str(row.get("path") or row.get("model") or rmeta.get("path") or "")
                        if alias and rid == alias:
                            used_live.add(li)
                            return li
                        if mkey and rpath and _norm_key_path(rpath) == mkey:
                            used_live.add(li)
                            return li
                    return None

                def meta_for(path: str) -> Any:
                    if not path or cat is None:
                        return None
                    try:
                        return cat.inspect_model(path)
                    except Exception:
                        return None

                model_entries_by_alias: dict[str, dict[str, Any]] = {}
                for e in entries:
                    if isinstance(e, dict) and "base" not in e and e.get("alias"):
                        model_entries_by_alias.setdefault(str(e.get("alias")), e)

                for idx, entry in enumerate(entries):
                    if "base" in entry:
                        base_alias = str(entry.get("base") or "")
                        b_entry = model_entries_by_alias.get(base_alias) or {}
                        b_raw_m = str(b_entry.get("model") or "")
                        if b_raw_m:
                            bmp = Path(b_raw_m)
                            model = str(bmp if bmp.is_absolute() else (cfg_path.parent / bmp))
                        else:
                            model = ""
                        alias = str(entry.get("alias") or f"adapter-{idx}")
                        meta = meta_for(model) if model else None
                        fid = str(getattr(meta, "family_id", "") or "") or (
                            _guess_family_id(Path(model).name, families) if model else ""
                        )
                        arch = str(getattr(meta, "arch", "") or "")
                        li = match_live(alias, "")
                        row = live_rows[li] if li is not None else {}
                        items.append(
                            self._make_item(
                                key=f"adapter:{alias}",
                                model=model,
                                alias=alias,
                                in_config=True,
                                config_index=idx,
                                entry=entry,
                                meta=meta,
                                family_id=fid,
                                arch=arch,
                                row=row,
                                live_found=li is not None,
                                server_stopped=server_stopped,
                                live_ok=live_ok,
                                fmap=fmap,
                                is_adapter=True,
                                base_alias=base_alias,
                                adapter_spec=entry.get("adapter"),
                            )
                        )
                        continue
                    raw_m = str(entry.get("model") or "")
                    mp = Path(raw_m)
                    model = str(mp if mp.is_absolute() else (cfg_path.parent / mp))
                    alias = str(entry.get("alias") or Path(model).stem or f"model-{idx}")
                    meta = meta_for(model)
                    fid = str(getattr(meta, "family_id", "") or "") or _guess_family_id(Path(model).name, families)
                    arch = str(getattr(meta, "arch", "") or "")
                    li = match_live(alias, model)
                    row = live_rows[li] if li is not None else {}
                    items.append(
                        self._make_item(
                            key=_norm_key_path(model) or f"cfg:{idx}",
                            model=model,
                            alias=alias,
                            in_config=True,
                            config_index=idx,
                            entry=entry,
                            meta=meta,
                            family_id=fid,
                            arch=arch,
                            row=row,
                            live_found=li is not None,
                            server_stopped=server_stopped,
                            live_ok=live_ok,
                            fmap=fmap,
                        )
                    )

                seen_models = {_norm_key_path(it["model"]) for it in items if it["model"]}
                for m in discovered:
                    mpath = str(_meta_get(m, "path", "") or "")
                    if not mpath:
                        continue
                    mkey = _norm_key_path(mpath)
                    if mkey in seen_models:
                        continue
                    seen_models.add(mkey)
                    fid = str(_meta_get(m, "family_id", "") or "") or _guess_family_id(Path(mpath).name, families)
                    arch = str(_meta_get(m, "arch", "") or "")
                    alias = Path(mpath).stem or mpath
                    li = match_live(alias, mpath)
                    row = live_rows[li] if li is not None else {}
                    items.append(
                        self._make_item(
                            key=mkey or f"disc:{len(items)}",
                            model=mpath,
                            alias=alias,
                            in_config=False,
                            config_index=None,
                            entry={},
                            meta=m,
                            family_id=fid,
                            arch=arch,
                            row=row,
                            live_found=li is not None,
                            server_stopped=server_stopped,
                            live_ok=live_ok,
                            fmap=fmap,
                        )
                    )

                fam_profiles_summary: dict[str, list[str]] = {}
                try:
                    for prof in self.app.profile_store.list(seed=False):
                        for tag in profile_family_tags(prof):
                            fam_profiles_summary.setdefault(tag, []).append(prof.name)
                    for k in list(fam_profiles_summary):
                        fam_profiles_summary[k] = sorted(fam_profiles_summary[k])
                except Exception:
                    fam_profiles_summary = {}

                for li, row in enumerate(live_rows):
                    if li in used_live:
                        continue
                    alias = str(row.get("id") or row.get("alias") or f"live-{li}")
                    is_live_adapter = bool(row.get("parent"))
                    model = "" if is_live_adapter else str(row.get("path") or row.get("model") or "")
                    mkey = f"live:{alias}" if (is_live_adapter or not model) else _norm_key_path(model)
                    if any(it["key"] == mkey for it in items):
                        continue
                    items.append(
                        self._make_item(
                            key=mkey,
                            model=model,
                            alias=alias,
                            in_config=False,
                            config_index=None,
                            entry={},
                            meta=None,
                            family_id="",
                            arch="",
                            row=row,
                            live_found=True,
                            server_stopped=server_stopped,
                            live_ok=live_ok,
                            fmap=fmap,
                            is_adapter=is_live_adapter,
                            base_alias=str(row.get("parent") or ""),
                        )
                    )

                self._post_ui(self._apply_refresh, items, fmap, live_ok, cfg_err, seq, fam_profiles_summary)
            except Exception as exc:
                self._post_ui(self._apply_refresh_error, clean_error_message(exc))
            finally:
                self._in_flight = False

        try:
            self.run_worker(_work, thread=True)
        except Exception:
            self._in_flight = False

    def _make_item(
        self,
        *,
        key: str,
        model: str,
        alias: str,
        in_config: bool,
        config_index: int | None,
        entry: dict[str, Any],
        meta: Any,
        family_id: str,
        arch: str,
        row: dict[str, Any],
        live_found: bool,
        server_stopped: bool,
        live_ok: bool,
        fmap: dict[str, Any] | None = None,
        is_adapter: bool = False,
        base_alias: str = "",
        adapter_spec: Any = None,
    ) -> dict[str, Any]:
        fam = (fmap or {}).get(family_id)
        if fam is None:
            fam = self._family_info_map.get(family_id)
        fam_name = str(getattr(fam, "name", "") or "") if fam is not None else ""
        fam_cat = str(getattr(fam, "category", "") or "") if fam is not None else ""
        if row:
            state, parked = _live_state_info(row)
        elif server_stopped or not live_ok:
            state, parked = "server stopped", 0
        else:
            state, parked = "not running", 0
        state_label = f"{state} (parked)" if parked > 0 else state
        size_b = getattr(meta, "size_bytes", None) if meta is not None else None
        if not isinstance(size_b, (int, float)) or size_b < 0:
            size_b = _meta_get(meta, "size_bytes", 0) or 0
        ctx_len = 0
        if row:
            rmeta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
            ctx_len = row.get("context_length") or rmeta.get("n_ctx")
        if not ctx_len:
            ctx_len = entry.get("max-context") or _meta_get(meta, "context_length", None)
        gpu_val = entry.get("gpu")
        if gpu_val in (None, "") and row:
            basalt = row.get("basalt") if isinstance(row.get("basalt"), dict) else {}
            gpu_val = row.get("gpu") or basalt.get("gpu")
            if gpu_val in (None, "") and isinstance(basalt.get("gpu_ids"), list) and basalt["gpu_ids"]:
                gpu_val = ",".join(str(x) for x in basalt["gpu_ids"])
        gpu_str = str(gpu_val) if gpu_val not in (None, "") else "default"
        if not fam_name:
            fam_name = str(_meta_get(meta, "meta_name", "") or "")
        return {
            "key": key,
            "model": model,
            "alias": alias,
            "in_config": in_config,
            "config_index": config_index,
            "entry": dict(entry),
            "overrides": (
                {k: v for k, v in entry.items() if k not in ("model", "base", "alias", "adapter")}
                if is_adapter
                else {k: v for k, v in entry.items() if k not in ("model", "alias")}
            ),
            "is_adapter": bool(is_adapter),
            "base_alias": base_alias,
            "adapter_spec": adapter_spec,
            "meta": meta,
            "family_id": family_id,
            "family_name": fam_name,
            "family_category": fam_cat,
            "arch": arch or str(row.get("architecture") if isinstance(row.get("architecture"), str) else ""),
            "size_bytes": size_b,
            "layers": _meta_get(meta, "layers", None),
            "experts": _meta_get(meta, "experts", None),
            "context_length": ctx_len,
            "gpu": gpu_str,
            "live": dict(row) if row else {},
            "live_found": live_found,
            "state": state,
            "parked_mib": parked,
            "state_label": state_label,
        }

    def _apply_refresh(
        self,
        items: list[dict[str, Any]],
        fmap: dict[str, Any],
        live_ok: bool,
        cfg_err: str,
        seq: int,
        fam_profiles_summary: dict[str, list[str]] | None = None,
    ) -> None:
        if self._unmounted or seq < self._applied_seq:
            return
        if fam_profiles_summary is not None:
            self._family_profiles_summary = fam_profiles_summary
        self._applied_seq = seq
        self._family_info_map.update(fmap)
        self._live_ok = live_ok
        self._items = list(items)

        keys = {it["key"] for it in self._items}
        if self._pending_select_target:
            target_s = str(self._pending_select_target)
            target_n = _norm_key_path(target_s)
            for it in self._items:
                if it["key"] == target_s or it["alias"] == target_s or (target_n and _norm_key_path(it.get("model")) == target_n):
                    self._selected_key = it["key"]
                    self._selected_alias = it["alias"]
                    self._pending_select_target = None
                    break
        if self._selected_key not in keys:
            found_key = None
            if self._selected_alias:
                for it in self._items:
                    if it["alias"] == self._selected_alias:
                        found_key = it["key"]
                        break
            if found_key is None and self._items:
                found_key = self._items[0]["key"]
            self._selected_key = found_key
        for it in self._items:
            if it["key"] == self._selected_key:
                self._selected_alias = it["alias"]
                break
        else:
            self._selected_alias = None

        self._rebuild_tree()
        self._update_details()
        if not self._action_busy:
            n_cfg = sum(1 for it in self._items if it["in_config"])
            text = f"{len(self._items)} models ({n_cfg} in config)"
            n_ad = sum(1 for it in self._items if it.get("is_adapter") and it["in_config"])
            if n_ad:
                text += f" | {n_ad} adapter(s)"
            if cfg_err:
                text += f" | config error: {cfg_err}"
            elif not live_ok:
                text += " | server unreachable (offline)"
            self._set_status_text(text)
        if self._pending_refresh and self._active:
            self._pending_refresh = False
            self.refresh_data(force=True)

    def _apply_refresh_error(self, message: str) -> None:
        self._in_flight = False
        self._set_status_text(f"Refresh error: {message}")

    # ------------------------------------------------------------------ tree UI

    def _matches_filter(self, it: dict[str, Any], query: str) -> bool:
        q = (query or "").strip().lower()
        if not q:
            return True
        hay = " ".join(
            str(it.get(k) or "") for k in ("alias", "model", "base_alias", "family_id", "family_name", "gpu", "state_label")
        ).lower()
        return q in hay

    def _rebuild_tree(self) -> None:
        try:
            tree = self.query_one("#models-tree", Tree)
        except Exception:
            return
        self._building_tree = True
        try:
            tree.root.remove_children()
            visible = [it for it in self._items if self._matches_filter(it, self._filter_text)]
            mode = self._group_mode
            if mode == "gpu":
                tree.root.label = "Models by GPU"
            elif mode == "state":
                tree.root.label = "Models by State"
            else:
                tree.root.label = "Models by Family"

            nodes_by_key: dict[str, Any] = {}

            def add_leaf(parent: Any, it: dict[str, Any]) -> None:
                label = f"{it['alias']} (adapter)" if it.get("is_adapter") else str(it["alias"])
                node = parent.add_leaf(label, data=it["key"])
                nodes_by_key[it["key"]] = node

            if mode == "family":
                cat_groups: dict[str, dict[str, list[dict[str, Any]]]] = {}
                for it in visible:
                    cat = it.get("family_category") or "other"
                    fid = it.get("family_id") or "Unknown family"
                    cat_groups.setdefault(cat, {}).setdefault(fid, []).append(it)
                cat_order = ["moe", "dense"] + sorted(c for c in cat_groups if c not in ("moe", "dense"))
                cat_labels = {"moe": "MoE families", "dense": "Dense families"}
                for cat in cat_order:
                    fams = cat_groups.get(cat) or {}
                    if not fams:
                        continue
                    cat_node = tree.root.add(cat_labels.get(cat, f"{cat} families"), data=f"cat:{cat}", expand=True)
                    for fid in sorted(fams.keys()):
                        fam_node = cat_node.add(str(fid), data=f"fam:{fid}", expand=True)
                    for it in fams[fid]:
                            add_leaf(fam_node, it)
            elif mode == "gpu":
                groups: dict[str, list[dict[str, Any]]] = {}
                for it in visible:
                    groups.setdefault(str(it.get("gpu") or "default"), []).append(it)
                for g in sorted(groups.keys(), key=lambda s: (0, int(s)) if s.isdigit() else (1, s)):
                    gnode = tree.root.add(g, data=f"gpu:{g}", expand=True)
                    for it in groups[g]:
                        add_leaf(gnode, it)
            else:
                groups2: dict[str, list[dict[str, Any]]] = {}
                for it in visible:
                    st_group = "not configured" if not it["in_config"] else it["state"]
                    groups2.setdefault(st_group, []).append(it)
                prio = ["loaded", "asleep", "loading", "starting", "failed", "unloaded", "server stopped", "not running", "not configured"]
                ordered = sorted(groups2.keys(), key=lambda s: (prio.index(s) if s in prio else 99, s))
                for st in ordered:
                    snode = tree.root.add(st, data=f"state:{st}", expand=True)
                    for it in groups2[st]:
                        add_leaf(snode, it)

            tree.root.expand_all()
            target = nodes_by_key.get(self._selected_key or "")
            if target is not None:
                tree.move_cursor(target)
        finally:
            self._building_tree = False

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted) -> None:
        if self._building_tree:
            return
        data = event.node.data
        if isinstance(data, str) and any(it["key"] == data for it in self._items):
            self._selected_key = data
            item = self._selected_item()
            self._selected_alias = item["alias"] if item else None
            self._update_details()

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        data = event.node.data
        if isinstance(data, str) and any(it["key"] == data for it in self._items):
            event.stop()
            self._selected_key = data
            item = self._selected_item()
            self._selected_alias = item["alias"] if item else None
            self._update_details()
            self.open_model_actions()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "model-filter":
            self._filter_text = event.value
            self._rebuild_tree()
            visible_keys = [
                it["key"] for it in self._items if self._matches_filter(it, self._filter_text)
            ]
            if visible_keys and self._selected_key not in visible_keys:
                self._selected_key = visible_keys[0]
                for it in self._items:
                    if it["key"] == self._selected_key:
                        self._selected_alias = it["alias"]
                        break
                self._update_details()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "group-mode":
            val = str(event.select.value)
            if val in ("family", "gpu", "state") and val != self._group_mode:
                self._group_mode = val
                self._rebuild_tree()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        handlers = {
            "btn-load": self.open_load,
            "btn-unload": self.open_unload,
            "btn-edit-entry": self.open_edit_entry,
            "btn-gpu-plan": self.open_gpu_plan,
            "btn-add": self.open_add_model,
            "btn-remove": self.open_remove,
            "btn-scan": self.scan_nearby_models,
            "btn-scan-folder": self.prompt_scan_folder,
        }
        bid = event.button.id or ""
        if bid == "btn-reload":
            event.stop()
            self._set_status_text("Reloading model list...")
            self.refresh_data(force=True)
        elif bid in handlers:
            event.stop()
            handlers[bid]()

    # ------------------------------------------------------------- selection

    def _selected_item(self) -> dict[str, Any] | None:
        if self._selected_key is not None:
            for it in self._items:
                if it["key"] == self._selected_key:
                    return it
        return None

    def select_model(self, target: str) -> bool:
        t = str(target or "").strip()
        if not t:
            return False
        nt = _norm_key_path(t)
        for it in self._items:
            if it.get("is_adapter"):
                if t in (it["key"], it["alias"]):
                    return self._focus_item(it["key"])
                continue
            if t in (it["key"], it["alias"], it["model"]):
                return self._focus_item(it["key"])
            if nt and it["model"] and _norm_key_path(it["model"]) == nt:
                return self._focus_item(it["key"])
        return False

    def _focus_item(self, key: str) -> bool:
        it = next((x for x in self._items if x["key"] == key), None)
        if it is None:
            return False
        self._selected_key = it["key"]
        self._selected_alias = it["alias"]
        try:
            tree = self.query_one("#models-tree", Tree)
            self._building_tree = True
            try:
                stack = [tree.root]
                while stack:
                    node = stack.pop()
                    if node.data == key:
                        tree.move_cursor(node)
                        break
                    stack.extend(list(node.children))
            finally:
                self._building_tree = False
        except Exception:
            pass
        self._update_details()
        return True

    # --------------------------------------------------------------- details

    def _update_details(self) -> None:
        it = self._selected_item()
        try:
            ov = self.query_one("#model-overview", Static)
            ovr = self.query_one("#model-overrides", Static)
        except Exception:
            return
        if it is None:
            ov.update(Text("No models found. Press Scan dir or Add model to get started.", style=C_MUTED))
            ovr.update("Not in config file\n\nNo model selected.")
            self._update_guide_for("", force=False)
            return
        ov.update(self._overview_text(it))
        ovr.update(self._overrides_text(it))
        self._update_guide_for(str(it.get("family_id") or ""), force=False)

    def _overview_text(self, it: dict[str, Any]) -> Text:
        fid = str(it.get("family_id") or "")
        fam = self._family_info_map.get(fid)
        fam_name = it.get("family_name") or (str(getattr(fam, "name", "") or "") if fam is not None else "")
        fam_cat = it.get("family_category") or (str(getattr(fam, "category", "") or "") if fam is not None else "")
        arch = str(it.get("arch") or "-")
        layers = it.get("layers")
        experts = it.get("experts")
        if layers and experts:
            layout_s = f"{layers} x {experts} (layers x experts)"
        elif layers:
            layout_s = f"{layers} layers"
        else:
            layout_s = "layout unknown"

        live = it.get("live") or {}
        row_kv = live.get("kv") if isinstance(live.get("kv"), dict) else {}
        pack_kv = str(row_kv.get("default") or "") or "-"
        supported_kv = row_kv.get("supported") if isinstance(row_kv.get("supported"), list) else []
        entry = it.get("entry") or {}
        cfg_kv = entry.get("kv")
        cfg_kv_s = str(cfg_kv) if cfg_kv not in (None, "") else "(unset)"

        reason = live.get("reasoning") if isinstance(live.get("reasoning"), dict) else {}
        efforts = reason.get("supported_efforts") if isinstance(reason.get("supported_efforts"), list) else []
        efforts_s = ", ".join(str(e) for e in efforts) if efforts else "-"
        def_effort = reason.get("default_effort")
        cfg_effort = entry.get("reasoning-effort")
        cfg_effort_s = str(cfg_effort) if cfg_effort not in (None, "") else "(follow default)"

        arch_obj = live.get("architecture")
        modalities = arch_obj.get("input_modalities") if isinstance(arch_obj, dict) else None
        if not modalities and fam is not None:
            modalities = list(getattr(fam, "inputs", ()) or ())
        inputs_s = ", ".join(str(m) for m in modalities) if modalities else "text"

        ctx_len = it.get("context_length") or "-"
        st_line = str(it.get("state_label") or "unknown")
        status_col = {
            "loaded": C_OK,
            "unloaded": C_MUTED,
            "asleep": C_WARN,
            "loading": C_WARN,
            "starting": C_WARN,
            "failed": C_ERR,
        }.get(str(it.get("state")), C_VALUE)

        lines: list[tuple[str, str, str]] = []
        lines.append(("Alias", str(it["alias"]), C_ACCENT))
        if it.get("is_adapter"):
            lines.append(("Entry type", "Adapter entry (shares base engine)", C_ACCENT))
            lines.append(("Base model alias", str(it.get("base_alias") or "-"), C_VALUE))
            ad_s = json.dumps(it.get("adapter_spec"), ensure_ascii=True)
            if len(ad_s) > 56:
                ad_s = ad_s[:26] + "..." + ad_s[-26:]
            lines.append(("Adapter spec", ad_s, C_VALUE))
        lines.append(("In config", "yes" if it["in_config"] else "no (discovered on disk)", C_VALUE if it["in_config"] else C_WARN))
        fam_label = fid or "-"
        fam_extra = f" - {fam_name}" if fam_name and fam_name != fid else ""
        fam_tail = f" ({fam_cat})" if fam_cat else ""
        lines.append(("Family", f"{fam_label}{fam_extra}{fam_tail}", C_VALUE))
        fp_names = self._family_profiles_summary.get(fid or "", [])
        fp_txt = (f"{len(fp_names)}: " + ", ".join(fp_names[:2]) + ("..." if len(fp_names) > 2 else "")) if fp_names else "none yet (p create)"
        lines.append(("Family presets", fp_txt, C_VALUE if fp_names else C_MUTED))
        lines.append(("Arch / layout", f"{arch} | {layout_s}", C_VALUE))
        size_b = it.get("size_bytes")
        size_s = fmt_bytes(size_b) if isinstance(size_b, (int, float)) and size_b > 0 else "unknown"
        lines.append(("File size", size_s, C_VALUE))
        lines.append(("Path", str(it.get("model") or "-"), C_VALUE))
        lines.append(("Live status", st_line, status_col))
        st_obj = live.get("status") if isinstance(live.get("status"), dict) else {}
        err_val = st_obj.get("error")
        if it["state"] == "failed" and err_val:
            err_s = err_val if isinstance(err_val, str) else json.dumps(err_val, ensure_ascii=True)
            lines.append(("Failure reason", str(err_s), C_ERR))
        lines.append(("Context length", str(ctx_len), C_VALUE))
        basalt_live = live.get("basalt") if isinstance(live.get("basalt"), dict) else {}
        if basalt_live.get("kv"):
            lines.append(("Active KV (live)", str(basalt_live["kv"]), C_OK))
        if it.get("is_adapter"):
            b_it = next(
                (x for x in self._items if not x.get("is_adapter") and str(x.get("alias") or "") == str(it.get("base_alias") or "")),
                None,
            )
            b_entry = b_it.get("entry") if b_it and isinstance(b_it.get("entry"), dict) else {}
            b_kv = b_entry.get("kv")
            b_live_kv = (b_it.get("live") or {}).get("kv") if b_it and isinstance(b_it.get("live"), dict) else {}
            b_pack_kv = b_live_kv.get("default") if isinstance(b_live_kv, dict) else None
            kv_from_base = str(b_kv or b_pack_kv or "-") + (" (from base)" if b_kv else " (pack default)")
            lines.append(("KV (from base)", kv_from_base, C_VALUE))
        else:
            lines.append(("Pack default KV", pack_kv, C_VALUE))
            lines.append(("Configured KV override", cfg_kv_s, C_VALUE))
        if supported_kv:
            lines.append(("Supported KV formats", ", ".join(str(k) for k in supported_kv), C_MUTED))
        reas_s = f"{efforts_s}" + (f" (default: {def_effort})" if def_effort else "")
        lines.append(("Reasoning tiers", reas_s, C_VALUE))
        lines.append(("Reasoning override", cfg_effort_s, C_VALUE))
        lines.append(("Input modalities", inputs_s, C_VALUE))
        run_c = live.get("running") if isinstance(live.get("running"), int) else 0
        que_c = live.get("queued") if isinstance(live.get("queued"), int) else 0
        lines.append(("Running / queued", f"{run_c} / {que_c}", C_VALUE))
        if it.get("is_adapter"):
            hint = f"Adapter shares base engine (actions target {it.get('base_alias')}) | e edit | n new adapter | m menu"
        elif it["state"] == "asleep":
            hint = "Model is asleep: press w (or Wake in m menu) to wake, u to unload."
        else:
            hint = "Keys: l load | u unload | p family profiles | m menu"
        lines.append(("Hint", hint, C_MUTED))

        out = Text()
        for idx, (label, value, col) in enumerate(lines):
            if idx:
                out.append("\n")
            val_str = str(value)
            if label == "Path" and len(val_str) > 48:
                val_str = val_str[:16] + "..." + val_str[-28:]
            out.append(f"{label + ':':<25}", style=C_LABEL)
            out.append(val_str, style=col)
        return out

    def _overrides_text(self, it: dict[str, Any]) -> str:
        if not it.get("in_config"):
            info: dict[str, Any] = {"model": it.get("model"), "alias_suggestion": it.get("alias")}
            if it.get("family_id"):
                info["family_id"] = it["family_id"]
            return "Not in config file\n\nDiscovered file info:\n" + json.dumps(info, indent=2, ensure_ascii=True)
        return json.dumps(it.get("entry") or {}, indent=2, ensure_ascii=True)

    def _update_guide_for(self, family_id: str, force: bool = False) -> None:
        if not force and self._guide_loaded_family == family_id:
            return
        self._guide_loaded_family = family_id
        self._guide_token += 1
        token = self._guide_token
        cat = self._family_catalog()

        def _work() -> None:
            text = ""
            if family_id and cat is not None:
                try:
                    gp = cat.guide_path(family_id)
                    if gp is not None and Path(gp).is_file():
                        text = Path(gp).read_text(encoding="utf-8", errors="replace")
                except Exception as exc:
                    text = f"Could not load guide for family {family_id}: {clean_error_message(exc)}"
            if not text:
                label = family_id or "(unknown)"
                text = f"No official guide found for family {label}\n\nSelect a model from a supported Basalt family to view its bundled guide, or check Basalt docs/models."
            self._post_ui(self._apply_guide_text, family_id, text, token)

        self.run_worker(_work, thread=True)

    def _apply_guide_text(self, family_id: str, text: str, token: int) -> None:
        if self._unmounted or token != self._guide_token:
            return
        try:
            self.query_one("#model-guide", Markdown)
        except Exception:
            return
        self.run_worker(self._set_markdown_source(text))

    async def _set_markdown_source(self, text: str) -> None:
        if self._unmounted:
            return
        try:
            md = self.query_one("#model-guide", Markdown)
            res = md.update(text)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    # ------------------------------------------------------ model live actions

    def open_load(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        if not it["in_config"]:
            self._notify("Add model to config before loading")
            self.open_add_model(initial_model=str(it["model"]))
            return
        if self._action_busy:
            self._notify("Another model action is in progress")
            return
        if self._server_stopped():
            alias = str(it["alias"])
            ikey = str(it["key"])
            self.app.push_screen(
                ConfirmModal(
                    "Start server and load model?",
                    f"Server is stopped. Start Basalt and load {alias}?",
                    confirm_label="Start & Load",
                ),
                lambda ok: self._confirm_start_and_load(ok, ikey),
            )
            return
        self._launch_client_action("load", it)

    def _confirm_start_and_load(self, ok: bool | None, item_key: str) -> None:
        if not ok:
            return
        it = next((x for x in self._items if x["key"] == item_key), None)
        if it is None:
            self._notify("Selected model is no longer available")
            return
        if self._action_busy:
            self._notify("Another model action is in progress")
            return
        self._action_busy = True
        alias = self._engine_target_alias(it)
        self._set_status_text("Starting server...")
        iid, _info, _inst = self._instance_info_and_obj()

        def _work() -> None:
            inst = None
            try:
                iid_now, _i, inst = self._instance_info_and_obj()
                sup = self.app.supervisor
                prof = self._profile_for_instance()
                if inst is not None and hasattr(inst, "start"):
                    res = inst.start(profile=prof, mock=False, detach=False)
                else:
                    res = sup.start_instance(instance_id=iid_now or iid, profile=prof, mock=False, detach=False)
                if res is not None and not bool(getattr(res, "ok", True)):
                    rmsg = clean_error_message(getattr(res, "message", "") or "Server failed to start")
                    self._post_ui(self._finish_client_action, "load", alias, False, f"Start server failed: {rmsg}", None)
                    return
            except Exception as exc:
                self._post_ui(self._finish_client_action, "load", alias, False, f"Start server failed: {clean_error_message(exc)}", None)
                return
            self._status_worker(f"Loading {alias}...")
            ok2, msg2, rows2 = self._run_client_call("load", alias, iid)
            self._post_ui(self._finish_client_action, "load", alias, ok2, msg2, rows2)

        try:
            self.run_worker(_work, thread=True)
        except Exception as exc:
            self._action_busy = False
            self._notify(f"Load failed: {clean_error_message(exc)}")

    def open_unload(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        if self._action_busy:
            self._notify("Another model action is in progress")
            return
        if self._server_stopped():
            self._notify("Server is stopped; model is not running")
            return
        self._launch_client_action("unload", it)

    def open_sleep(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        if self._action_busy:
            self._notify("Another model action is in progress")
            return
        self._launch_client_action("sleep", it)

    def open_wake(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        if self._action_busy:
            self._notify("Another model action is in progress")
            return
        self._launch_client_action("wake", it)

    def open_family_profiles(self) -> None:
        """Jump to Launch & Profiles scoped to the selected model's family."""
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        fid = str(it.get("family_id") or "").strip()
        if not fid:
            self._notify("Model family is unknown; inspect or scan the model first")
            return
        fn = getattr(self.app, "open_family_profiles", None)
        if callable(fn):
            fn(fid)
            return
        sw = getattr(self.app, "switch_tab", None)
        if callable(sw):
            sw("launch")
        try:
            lv = self.app.query_one("#view-launch")
            lv_fn = getattr(lv, "open_for_family", None)
            if callable(lv_fn):
                lv_fn(fid)
        except Exception:
            self._notify(f"Profiles linkage requires the full launcher app (family: {fid})")

    def show_family(self, family_id: str) -> None:
        """Filter/group Models view to a model family (called from Launch & Profiles)."""
        fid = str(family_id or "").strip()
        if not fid:
            return
        self._group_mode = "family"
        self._filter_text = fid
        try:
            sel = self.query_one("#group-mode", Select)
            sel.value = "family"
            inp = self.query_one("#model-filter", Input)
            inp.value = fid
        except Exception:
            pass
        self._rebuild_tree()
        for it in self._items:
            if str(it.get("family_id") or "") == fid:
                self.select_model(str(it["alias"]))
                break

    @staticmethod
    def _engine_target_alias(it: dict[str, Any]) -> str:
        if it.get("is_adapter") and it.get("base_alias"):
            return str(it["base_alias"])
        return str(it["alias"])

    def _launch_client_action(self, action: str, it: dict[str, Any]) -> None:
        self._action_busy = True
        alias = self._engine_target_alias(it)
        iid, _info, _inst = self._instance_info_and_obj()
        verb = {"load": "Loading", "unload": "Unloading", "sleep": "Sleeping", "wake": "Waking"}[action]
        note = f" (base of adapter {it['alias']})" if it.get("is_adapter") and alias != str(it["alias"]) else ""
        self._set_status_text(f"{verb} {alias}{note}...")

        def _work() -> None:
            ok, msg, rows = self._run_client_call(action, alias, iid)
            self._post_ui(self._finish_client_action, action, alias, ok, msg, rows)

        try:
            self.run_worker(_work, thread=True)
        except Exception as exc:
            self._action_busy = False
            self._notify(f"{action.capitalize()} failed: {clean_error_message(exc)}")

    def _verify_live_state(self, alias: str, action: str, iid: str | None) -> bool:
        c = None
        try:
            c = self.app.new_client(instance_id=iid, timeout=8.0)
            rows = c.models(timeout=5.0)
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict) and str(row.get("id") or "") == alias:
                        st, _p = _live_state_info(row)
                        if action == "load":
                            return st == "loaded"
                        if action == "unload":
                            return st == "unloaded"
                        return True
        except Exception:
            return False
        finally:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass
        return False

    def _run_client_call(self, action: str, alias: str, iid: str | None) -> tuple[bool, str, list[dict[str, Any]] | None]:
        timeout = {"load": 300.0, "unload": 120.0, "sleep": 120.0, "wake": 120.0}[action]
        success_msg = {
            "load": f"Loaded {alias}",
            "unload": f"Unloaded {alias}",
            "sleep": f"Sleeping {alias}",
            "wake": f"Woke {alias}",
        }[action]
        ok = False
        msg = ""
        c = None
        try:
            c = self.app.new_client(instance_id=iid, timeout=timeout)
            if action == "load":
                c.load_model(alias, timeout=timeout)
            elif action == "unload":
                c.unload_model(alias, timeout=timeout)
            elif action == "sleep":
                c.sleep(alias, timeout=timeout)
            else:
                c.wake(alias, timeout=timeout)
            ok = True
            msg = success_msg
        except ApiError as exc:
            status_code = getattr(exc, "status", 0)
            err_l = str(exc or "").lower()
            if action == "sleep" and (status_code == 501 or "not supported" in err_l or "unsupported" in err_l):
                ok = False
                msg = f"Sleep unsupported: {clean_error_message(exc, max_len=80)}. Use Unload instead."
            elif status_code == 0 and action in ("load", "unload") and self._verify_live_state(alias, action, iid):
                ok = True
                msg = success_msg
            elif status_code == 0:
                ok = False
                msg = f"{action.capitalize()} failed: {clean_error_message(exc)}"
            else:
                ok = False
                msg = f"{action.capitalize()}: {clean_error_message(exc)}"
        except Exception as exc:
            ok = False
            msg = f"{action.capitalize()} failed: {clean_error_message(exc)}"
        finally:
            if c is not None:
                try:
                    c.close()
                except Exception:
                    pass

        rows_out: list[dict[str, Any]] | None = None
        c2 = None
        try:
            c2 = self.app.new_client(instance_id=iid, timeout=10.0)
            raw = c2.models(timeout=8.0)
            if isinstance(raw, list):
                rows_out = [dict(r) for r in raw if isinstance(r, dict)]
        except Exception:
            rows_out = None
        finally:
            if c2 is not None:
                try:
                    c2.close()
                except Exception:
                    pass
        return ok, msg, rows_out

    def _finish_client_action(
        self,
        action: str,
        alias: str,
        ok: bool,
        msg: str,
        rows: list[dict[str, Any]] | None,
    ) -> None:
        self._action_busy = False
        if rows is not None:
            self._merge_live_rows(rows)
            self._rebuild_tree()
            self._update_details()
        self._set_status_text(msg)
        self._notify(msg)
        if self._active:
            self.refresh_data(force=True)

    def _merge_live_rows(self, rows: list[dict[str, Any]]) -> None:
        by_alias = {str(r.get("id") or ""): r for r in rows if r.get("id")}
        for it in self._items:
            row = by_alias.get(str(it["alias"]))
            if row is not None:
                it["live"] = dict(row)
                st, parked = _live_state_info(row)
                it["state"] = st
                it["parked_mib"] = parked
                it["state_label"] = f"{st} (parked)" if parked > 0 else st
                rmeta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
                ctx_l = row.get("context_length") or rmeta.get("n_ctx")
                if ctx_l:
                    it["context_length"] = ctx_l

    def open_model_actions(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        alias = str(it["alias"])
        opts: list[tuple[str, str]] = [
            ("load", f"Load {alias}" + (" (base engine)" if it.get("is_adapter") else "")),
            ("unload", f"Unload {alias}" + (" (base engine)" if it.get("is_adapter") else "")),
            ("sleep", f"Sleep {alias}" + (" (base engine)" if it.get("is_adapter") else "")),
            ("wake", f"Wake {alias}" + (" (base engine)" if it.get("is_adapter") else "")),
            ("plan", "GPU Plan (dry run)"),
            ("edit", "Edit entry..." if it["in_config"] else "Add to config..."),
            ("add_adapter", "Add adapter entry..."),
            ("family_profiles", "Family config profiles..." if str(it.get("family_id") or "") else "Family profiles (unknown family)"),
        ]
        if it["in_config"]:
            opts.append(("remove", "Remove from config..."))
        key = str(it["key"])

        def _on_choice(choice: Any) -> None:
            if not choice:
                return
            cur = next((x for x in self._items if x["key"] == key), None)
            if cur is not None:
                self._selected_key = cur["key"]
                self._selected_alias = cur["alias"]
                self._update_details()
            dispatch = {
                "load": self.open_load,
                "unload": self.open_unload,
                "sleep": self.open_sleep,
                "wake": self.open_wake,
                "plan": self.open_gpu_plan,
                "edit": self.open_edit_entry if (cur is None or cur["in_config"]) else self.open_add_model,
                "add_adapter": self.open_add_adapter,
                "family_profiles": self.open_family_profiles,
                "remove": self.open_remove,
            }
            fn = dispatch.get(str(choice))
            if fn is not None:
                fn()

        self.app.push_screen(ChoiceModal(f"Model actions: {alias}", opts), _on_choice)

    # ---------------------------------------------------------- config helpers

    def _validate_model_overrides(self, overrides: dict[str, Any], arch: str = "") -> list[str]:
        fc = self._flag_catalog()
        if fc is not None and hasattr(fc, "validate_section_values"):
            try:
                return list(fc.validate_section_values("model", overrides, arch=arch or None) or [])
            except Exception as exc:
                return [clean_error_message(exc)]
        return []

    def _config_entry_model_path(self, entry: dict[str, Any], cfg_path: Path) -> str:
        raw = str(entry.get("model") or "")
        if not raw:
            return ""
        p = Path(raw)
        return str(p if p.is_absolute() else (cfg_path.parent / p))

    def _find_fresh_entry_index(self, models_list: list[Any], entry: dict[str, Any], model_path: str, cfg_path: Path, fallback_idx: int | None) -> int | None:
        if "base" in entry:
            old_alias = str(entry.get("alias") or "")
            for i, e in enumerate(models_list):
                if isinstance(e, dict) and "base" in e and old_alias and str(e.get("alias") or "") == old_alias:
                    return i
            if fallback_idx is not None and 0 <= fallback_idx < len(models_list):
                cand = models_list[fallback_idx]
                if isinstance(cand, dict) and "base" in cand:
                    return fallback_idx
            return None
        target_np = _norm_key_path(model_path)
        if target_np:
            for i, e in enumerate(models_list):
                if isinstance(e, dict) and _norm_key_path(self._config_entry_model_path(e, cfg_path)) == target_np:
                    return i
        old_alias = str(entry.get("alias") or "")
        if old_alias:
            for i, e in enumerate(models_list):
                if isinstance(e, dict) and str(e.get("alias") or "") == old_alias:
                    return i
        if fallback_idx is not None and 0 <= fallback_idx < len(models_list):
            return fallback_idx
        return None

    def _ensure_server_port(self, cfg: dict[str, Any]) -> None:
        srv = cfg.get("server")
        if not isinstance(srv, dict):
            srv = {}
            cfg["server"] = srv
        if srv.get("port") is None:
            _iid, info, _inst = self._instance_info_and_obj()
            port = getattr(info, "port", None) if info is not None else None
            srv["port"] = int(port) if isinstance(port, int) and port > 0 else 8080

    def open_add_model(self, initial_model: str = "") -> AddModelModal:
        cfg_path = self._config_path()
        known: list[Any] = []
        seen_k: set[str] = set()
        for it in self._items:
            if not it["in_config"] and it.get("model"):
                k = _norm_key_path(it["model"])
                if k not in seen_k:
                    seen_k.add(k)
                    known.append({"path": it["model"]})
        for m in self._discovered:
            p = str(_meta_get(m, "path", "") or "")
            if p and _norm_key_path(p) not in seen_k:
                seen_k.add(_norm_key_path(p))
                known.append(m)
        aliases = [
            str(it["entry"].get("alias") or it["alias"])
            for it in self._items
            if it["in_config"]
        ]
        cat = self._family_catalog()
        fc = self._flag_catalog()
        modal = AddModelModal(
            cfg_path,
            known,
            aliases,
            default_scan_dir=self._default_scan_dir(),
            catalog=cat,
            flag_catalog=fc,
            initial_model=initial_model,
            on_scan_dir=lambda directory, m: self._run_scan_dirs([directory], modal=m),
            validate_flags=lambda ov, arch: self._validate_model_overrides(ov, arch),
        )
        self.app.push_screen(modal, self._on_add_model_done)
        return modal

    def _on_add_model_done(self, values: dict[str, Any] | None) -> None:
        if not values or not isinstance(values, dict):
            return
        model = str(values.get("model") or "").strip()
        alias = str(values.get("alias") or "").strip()
        if not model or not alias:
            self._notify("Add model cancelled: model and alias required")
            return
        if isinstance(values.get("overrides"), dict):
            overrides = dict(values["overrides"])
        else:
            overrides = {
                k: v for k, v in values.items()
                if k not in ("model", "alias", "family_id", "arch", "overrides") and v is not None
            }
        new_entry: dict[str, Any] = {"model": model, "alias": alias}
        new_entry.update(overrides)
        cfg_path = self._config_path()
        iid, info, _inst = self._instance_info_and_obj()
        port = getattr(info, "port", None) if info is not None else None
        arch = str(values.get("arch") or "")
        fid = str(values.get("family_id") or "")
        ikey = _norm_key_path(model)

        def _work() -> None:
            try:
                cfg = load_jsonc(cfg_path)
                models_list = [dict(e) for e in (cfg.get("models") or []) if isinstance(e, dict)]
                if any(str(e.get("alias") or "") == alias for e in models_list):
                    raise ValueError(f"Alias already exists in config: {alias}")
                errs = self._validate_model_overrides(overrides, arch)
                if errs:
                    raise ValueError("; ".join(str(e) for e in errs)[:150])
                models_list.append(dict(new_entry))
                cfg["models"] = models_list
                srv = cfg.get("server")
                if not isinstance(srv, dict):
                    srv = {}
                    cfg["server"] = srv
                if srv.get("port") is None:
                    srv["port"] = int(port) if isinstance(port, int) and port > 0 else 8080
                save_json_with_backup(cfg_path, cfg, backup=True)
                self._post_ui(self._after_add_saved, cfg, model, alias, fid, arch)
            except Exception as exc:
                self._post_ui(self._config_write_failed, clean_error_message(exc))

        self.run_worker(_work, thread=True)

    def _after_add_saved(self, cfg: dict[str, Any], model: str, alias: str, fid: str, arch: str) -> None:
        label = f"Added {alias} to {Path(self._config_path()).name}"
        self._pending_select_target = model
        existing = next((it for it in self._items if _norm_key_path(it.get("model")) == _norm_key_path(model)), None)
        if existing is None:
            item = self._make_item(
                key=_norm_key_path(model) or f"cfg-new:{alias}",
                model=model,
                alias=alias,
                in_config=True,
                config_index=len(self._items),
                entry=dict(self._entry_for_cfg(cfg, model) or {"model": model, "alias": alias}),
                meta=None,
                family_id=fid,
                arch=arch,
                row={},
                live_found=False,
                server_stopped=self._server_stopped(),
                live_ok=self._live_ok,
            )
            self._items.append(item)
        self._selected_key = (_norm_key_path(model) or f"cfg-new:{alias}")
        for it in self._items:
            if _norm_key_path(it.get("model")) == _norm_key_path(model):
                self._selected_key = it["key"]
                break
        self._selected_alias = alias
        self._rebuild_tree()
        self._update_details()
        self._set_status_text(label)
        self._notify(label)
        if self._active:
            self.refresh_data(force=True)

    def _entry_for_cfg(self, cfg: dict[str, Any], model: str) -> dict[str, Any] | None:
        cfg_path = self._config_path()
        for e in cfg.get("models") or []:
            if isinstance(e, dict) and _norm_key_path(self._config_entry_model_path(e, cfg_path)) == _norm_key_path(model):
                return e
        return None

    def _config_write_failed(self, message: str) -> None:
        self._set_status_text(f"Config write failed: {message}")
        self._notify(f"Config write failed: {message}")

    def open_edit_entry(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        if it.get("is_adapter"):
            if not it["in_config"]:
                self._notify("This adapter entry is not in the selected config file")
                return
            self.open_edit_adapter(it)
            return
        in_cfg = bool(it["in_config"])
        entry = dict(it.get("entry") or {})
        base_ov = {k: v for k, v in entry.items() if k not in ("model", "alias")}
        fid = str(it.get("family_id") or "")
        arch = str(it.get("arch") or "")
        cat = self._family_catalog()
        rec_kvs: list[str] = []
        if cat is not None and fid:
            try:
                fam = cat.get_family(fid)
                if fam is not None:
                    rec_kvs = [str(k) for k in (getattr(fam, "recommend_kv", ()) or ())]
            except Exception:
                pass
        live = it.get("live") or {}
        live_kv = live.get("kv") if isinstance(live.get("kv"), dict) else {}
        sup_kvs = live_kv.get("supported") if isinstance(live_kv.get("supported"), list) else []
        kv_opts = _dedup(rec_kvs + list(sup_kvs) + [str(base_ov.get("kv") or "")] + COMMON_KVS)
        ov_src = base_ov
        mr_val = ov_src.get("max-running") if "max-running" in ov_src else None
        reason_info = live.get("reasoning") if isinstance(live.get("reasoning"), dict) else {}
        sup_eff = reason_info.get("supported_efforts") if isinstance(reason_info.get("supported_efforts"), list) else []
        eff_placeholder = f"Supported: {', '.join(str(e) for e in sup_eff)}" if sup_eff else "e.g. none, low, medium, high, xhigh"

        init_alias = str(entry.get("alias") or (it["alias"] if in_cfg else _suggest_alias(str(it["model"]))))
        fields = [
            FormField("alias", "Alias", value=init_alias, kind="text"),
            FormField("kv", "KV format (unset = pack default)", value=str(ov_src.get("kv") or ""), kind="select", options=[("(pack default)", "")] + [(k, k) for k in kv_opts]),
            FormField("max-context", "Max context (int, blank = unset)", value=ov_src.get("max-context"), kind="int"),
            FormField("gpu", "GPU (e.g. 0 or 0,1; blank = Basalt default)", value=str(ov_src.get("gpu") or ""), kind="text"),
            FormField("gpu-mode", "GPU mode (blank = unset)", value=str(ov_src.get("gpu-mode") or ""), kind="select", options=[("(unset)", "")] + [(m, m) for m in ("peer", "split", "pool", "tensor")]),
            FormField("max-running", "Max running (int, blank = unset)", value=mr_val, kind="int"),
            FormField("reasoning-effort", "Reasoning effort (blank = default)", value=str(ov_src.get("reasoning-effort") or ""), kind="text", placeholder=eff_placeholder),
            FormField("vision", "Vision (blank = unset)", value=str(ov_src.get("vision") or ""), kind="select", options=[("(unset)", "")] + [(v, v) for v in ("dynamic", "cpu", "off")]),
        ]

        managed = {"kv", "max-context", "gpu", "gpu-mode", "max-running", "reasoning-effort", "vision"}
        other_overrides = {k: v for k, v in base_ov.items() if k not in managed}
        model_path = str(it["model"])
        ikey = str(it["key"])
        cfg_index = it.get("config_index")
        validated: dict[str, Any] = {}

        def _validate(values: dict[str, Any]) -> str | None:
            new_alias = str(values.get("alias") or "").strip()
            if not new_alias:
                return "Alias is required and cannot be blank."
            for other in self._items:
                if other["in_config"] and other["key"] != ikey and str(other["entry"].get("alias") or "") == new_alias:
                    return f"Alias already used by another model: {new_alias}"

            ov_out = dict(other_overrides)
            kv_v = values.get("kv")
            if kv_v is not None and str(kv_v) != "":
                ov_out["kv"] = str(kv_v)
            if values.get("max-context") is not None:
                ov_out["max-context"] = int(values["max-context"])
            gpu_s = str(values.get("gpu") or "").strip()
            if gpu_s:
                ov_out["gpu"] = gpu_s
            gm_v = values.get("gpu-mode")
            if gm_v is not None and str(gm_v) != "":
                gm_s = str(gm_v)
                if gpu_s.isdigit() and gm_s:
                    return f"gpu-mode '{gm_s}' requires two or more GPUs (gpu '{gpu_s}' is a single card)."
                ov_out["gpu-mode"] = gm_s
            if values.get("max-running") is not None:
                ov_out["max-running"] = int(values["max-running"])
            re_s = str(values.get("reasoning-effort") or "").strip()
            if re_s:
                ov_out["reasoning-effort"] = re_s
            vis_v = values.get("vision")
            if vis_v is not None and str(vis_v) != "":
                ov_out["vision"] = str(vis_v)

            errs = self._validate_model_overrides(ov_out, arch)
            if errs:
                return "; ".join(str(e) for e in errs)[:230]
            built: dict[str, Any] = {"model": entry.get("model", model_path), "alias": new_alias}
            built.update(ov_out)
            validated["entry"] = built
            validated["values"] = dict(values)
            return None

        modal = FormModal("Edit model entry" if in_cfg else "Add model entry (from discovered file)", fields, submit_label="Save", validate=_validate)
        model_orig = str(entry.get("model") or model_path)

        def _on_done(result: dict[str, Any] | None) -> None:
            if result is None or "entry" not in validated:
                return
            new_entry = dict(validated["entry"])
            new_entry["model"] = entry.get("model", model_orig)
            cfg_path = self._config_path()
            action_word = "Update" if in_cfg else "Add"

            def _confirm(ok: bool | None) -> None:
                if not ok:
                    return

                def _work() -> None:
                    try:
                        cfg = load_jsonc(cfg_path)
                        models_list = [dict(e) for e in (cfg.get("models") or []) if isinstance(e, dict)]
                        new_alias2 = str(new_entry.get("alias") or "")
                        if in_cfg:
                            idx = self._find_fresh_entry_index(models_list, entry, model_path, cfg_path, cfg_index)
                            if idx is None:
                                raise ValueError("Model entry no longer found in config")
                            for j, e in enumerate(models_list):
                                if j != idx and str(e.get("alias") or "") == new_alias2:
                                    raise ValueError(f"Alias already exists in config: {new_alias2}")
                            models_list[idx] = dict(new_entry)
                        else:
                            if any(str(e.get("alias") or "") == new_alias2 for e in models_list):
                                raise ValueError(f"Alias already exists in config: {new_alias2}")
                            models_list.append(dict(new_entry))
                        cfg["models"] = models_list
                        self._ensure_server_port_in_cfg(cfg)
                        save_json_with_backup(cfg_path, cfg, backup=True)
                        saved_entry = dict(new_entry)
                        self._post_ui(self._after_entry_write_saved, ikey, model_path, saved_entry, in_cfg)
                    except Exception as exc:
                        self._post_ui(self._config_write_failed, clean_error_message(exc))

                self.run_worker(_work, thread=True)

            self.app.push_screen(
                ConfirmModal(
                    f"{action_word} model config?",
                    f"Apply changes to {cfg_path}? (.prev.json backup kept)",
                    confirm_label="Apply",
                ),
                _confirm,
            )

        self.app.push_screen(modal, _on_done)

    def _ensure_server_port_in_cfg(self, cfg: dict[str, Any]) -> None:
        srv = cfg.get("server")
        if not isinstance(srv, dict):
            srv = {}
            cfg["server"] = srv
        if srv.get("port") is None:
            _iid, info, _inst = self._instance_info_and_obj()
            port = getattr(info, "port", None) if info is not None else None
            srv["port"] = int(port) if isinstance(port, int) and port > 0 else 8080

    # ---------------------------------------------------------- adapter entries

    @staticmethod
    def _parse_adapter_input(raw: Any) -> tuple[Any, str | None]:
        if isinstance(raw, (dict, list)):
            err = validate_adapter_spec(raw, "adapter")
            return (raw, None) if err is None else (None, err)
        s = str(raw or "").strip()
        if not s:
            return None, "Adapter spec is required (file path, JSON object, or JSON list)."
        if s.startswith("{") or s.startswith("["):
            try:
                parsed = json.loads(s)
            except ValueError as exc:
                return None, f"Invalid JSON in adapter spec: {exc}"
            err = validate_adapter_spec(parsed, "adapter")
            return (parsed, None) if err is None else (None, err)
        err = validate_adapter_spec(s, "adapter")
        return (s, None) if err is None else (None, err)

    def open_add_adapter(self) -> FormModal | None:
        return self._open_adapter_form(None)

    def open_edit_adapter(self, it: dict[str, Any] | None = None) -> FormModal | None:
        if it is None:
            it = self._selected_item()
            if it is None or not it.get("is_adapter"):
                self._notify("Select an adapter entry first")
                return None
        return self._open_adapter_form(it)

    def _base_aliases_in_items(self, exclude_item: dict[str, Any] | None = None) -> list[str]:
        opts: list[str] = []
        for x in self._items:
            if x["in_config"] and not x.get("is_adapter") and x.get("alias"):
                a = str(x["alias"])
                if exclude_item is not None and x["key"] == exclude_item["key"]:
                    continue
                if a not in opts:
                    opts.append(a)
        return opts

    def _open_adapter_form(self, it: dict[str, Any] | None = None) -> FormModal | None:
        base_opts = self._base_aliases_in_items()
        if not base_opts:
            self._notify("Config needs at least one base model entry before adding an adapter")
            return None
        entry = dict(it.get("entry") or {}) if it is not None else {}
        ikey = str(it["key"]) if it is not None else None
        cfg_index = it.get("config_index") if it is not None else None
        model_path = str(it.get("model") or "") if it is not None else ""

        base_opts_for_select = list(base_opts)
        init_base = str(entry.get("base") or (it.get("base_alias") if it is not None else "") or base_opts[0])
        if init_base and init_base not in base_opts_for_select:
            base_opts_for_select.append(init_base)

        ad_spec = entry.get("adapter")
        init_adapter = (
            ad_spec
            if isinstance(ad_spec, str)
            else (json.dumps(ad_spec, ensure_ascii=True) if ad_spec is not None else "")
        )
        ov_init = {k: v for k, v in entry.items() if k not in ("model", "base", "alias", "adapter")}
        fields = [
            FormField("alias", "Adapter alias (request model name)", value=entry.get("alias") or "", kind="text", placeholder="qwen4-steered"),
            FormField("base", "Base model alias", value=init_base, kind="select", options=[(b, b) for b in base_opts_for_select]),
            FormField(
                "adapter",
                "Adapter spec (file, JSON object, or JSON list)",
                value=init_adapter,
                kind="text",
                placeholder='file.gguf or {"file": "v.gguf", "mode": "project"}',
            ),
            FormField("temperature", "Temperature override (blank = engine)", value=ov_init.get("temperature"), kind="float"),
            FormField("top-p", "Top-p override (blank = engine)", value=ov_init.get("top-p"), kind="float"),
            FormField("top-k", "Top-k override (blank = engine)", value=ov_init.get("top-k"), kind="int"),
            FormField("reasoning-effort", "Reasoning effort (blank = engine)", value=ov_init.get("reasoning-effort") or "", kind="text"),
        ]
        validated: dict[str, Any] = {}

        def _validate(values: dict[str, Any]) -> str | None:
            new_alias = str(values.get("alias") or "").strip()
            if not new_alias:
                return "Alias is required: requests ask for an adapter by its alias."
            for other in self._items:
                if other["in_config"] and other["key"] != ikey and str(other.get("alias") or "") == new_alias:
                    return f"Alias already used by another model or adapter: {new_alias}"
            base_val = str(values.get("base") or "").strip()
            if not base_val:
                return "Base model alias is required."
            if base_val == new_alias:
                return "Base alias must differ from the adapter's own alias."
            if base_val not in base_opts_for_select:
                return f"Base must name a model entry alias ({', '.join(base_opts)})"
            parsed, perr = self._parse_adapter_input(values.get("adapter"))
            if perr:
                return perr
            ov_out: dict[str, Any] = {}
            if values.get("temperature") is not None:
                ov_out["temperature"] = values["temperature"]
            if values.get("top-p") is not None:
                ov_out["top-p"] = values["top-p"]
            if values.get("top-k") is not None:
                ov_out["top-k"] = values["top-k"]
            re_s = str(values.get("reasoning-effort") or "").strip()
            if re_s:
                ov_out["reasoning-effort"] = re_s
            errs = self._validate_model_overrides(ov_out, "")
            if errs:
                return "; ".join(str(e) for e in errs)[:230]
            built: dict[str, Any] = {"alias": new_alias, "base": base_val, "adapter": parsed}
            built.update(ov_out)
            validated["entry"] = built
            return None

        title = "Edit adapter entry" if it is not None else "Add adapter entry"
        modal = FormModal(title, fields, submit_label="Save", validate=_validate)
        cfg_path = self._config_path()

        def _on_done(result: dict[str, Any] | None) -> None:
            if result is None or "entry" not in validated:
                return
            new_entry = dict(validated["entry"])
            new_alias = str(new_entry.get("alias") or "")
            base_val = str(new_entry.get("base") or "")

            def _confirm(ok: bool | None) -> None:
                if not ok:
                    return

                def _work() -> None:
                    try:
                        cfg = load_jsonc(cfg_path)
                        models_list = [dict(e) for e in (cfg.get("models") or []) if isinstance(e, dict)]
                        if not any("base" not in e and str(e.get("alias") or "") == base_val for e in models_list):
                            raise ValueError(f"Base '{base_val}' is not a model entry alias in {cfg_path.name}")
                        if it is not None:
                            idx = self._find_fresh_entry_index(models_list, entry, model_path, cfg_path, cfg_index)
                            if idx is None:
                                raise ValueError("Adapter entry no longer found in config")
                            for j, e in enumerate(models_list):
                                if j != idx and str(e.get("alias") or "") == new_alias:
                                    raise ValueError(f"Alias already exists in config: {new_alias}")
                            models_list[idx] = dict(new_entry)
                        else:
                            if any(str(e.get("alias") or "") == new_alias for e in models_list):
                                raise ValueError(f"Alias already exists in config: {new_alias}")
                            models_list.append(dict(new_entry))
                        cfg["models"] = models_list
                        self._ensure_server_port_in_cfg(cfg)
                        save_json_with_backup(cfg_path, cfg, backup=True)
                        base_path = model_path
                        for e in models_list:
                            if "base" not in e and str(e.get("alias") or "") == base_val:
                                base_path = self._config_entry_model_path(e, cfg_path)
                                break
                        b_item = next((x for x in self._items if not x.get("is_adapter") and str(x.get("alias") or "") == base_val), None)
                        bfid = str(b_item.get("family_id") or "") if b_item else ""
                        barch = str(b_item.get("arch") or "") if b_item else ""
                        self._post_ui(
                            self._after_adapter_saved,
                            ikey,
                            dict(new_entry),
                            base_path,
                            base_val,
                            bfid,
                            barch,
                        )
                    except Exception as exc:
                        self._post_ui(self._config_write_failed, clean_error_message(exc))

                self.run_worker(_work, thread=True)

            self.app.push_screen(
                ConfirmModal(
                    "Update adapter entry?" if it is not None else "Add adapter entry?",
                    f"Write adapter '{new_alias}' (base '{base_val}') to {cfg_path}? (.prev.json backup kept). Restart server to apply.",
                    confirm_label="Save",
                ),
                _confirm,
            )

        self.app.push_screen(modal, _on_done)
        return modal

    def _after_adapter_saved(
        self,
        item_key: str | None,
        saved_entry: dict[str, Any],
        model_path: str,
        base_alias: str,
        family_id: str,
        arch: str,
    ) -> None:
        alias = str(saved_entry.get("alias") or "")
        key = f"adapter:{alias}"
        existing = next(
            (
                x for x in self._items
                if x.get("is_adapter") and ((item_key is not None and x["key"] == item_key) or x["alias"] == alias)
            ),
            None,
        )
        cfg_index = existing.get("config_index") if existing is not None else len(self._items)
        meta = existing.get("meta") if existing is not None else None
        item = self._make_item(
            key=key,
            model=model_path,
            alias=alias,
            in_config=True,
            config_index=cfg_index,
            entry=saved_entry,
            meta=meta,
            family_id=family_id or (str(existing.get("family_id") or "") if existing else ""),
            arch=arch or (str(existing.get("arch") or "") if existing else ""),
            row=dict(existing.get("live") or {}) if existing else {},
            live_found=bool(existing.get("live")) if existing else False,
            server_stopped=self._server_stopped(),
            live_ok=self._live_ok,
            fmap=self._family_info_map,
            is_adapter=True,
            base_alias=base_alias,
            adapter_spec=saved_entry.get("adapter"),
        )
        if existing is not None:
            self._items = [item if x["key"] == existing["key"] else x for x in self._items]
        else:
            self._items.append(item)
        self._selected_key = key
        self._selected_alias = alias
        self._rebuild_tree()
        self._update_details()
        label = f"Saved adapter {alias} (restart server to apply)"
        self._set_status_text(label)
        self._notify(label)
        if self._active:
            self.refresh_data(force=True)

    def _after_entry_write_saved(self, item_key: str, model_path: str, saved_entry: dict[str, Any], was_in_config: bool) -> None:
        it = next((x for x in self._items if x["key"] == item_key), None)
        if it is None and not was_in_config:
            it = next((x for x in self._items if _norm_key_path(x.get("model")) == _norm_key_path(model_path)), None)
        if it is not None:
            it["in_config"] = True
            it["entry"] = dict(saved_entry)
            it["overrides"] = {k: v for k, v in saved_entry.items() if k not in ("model", "alias")}
            if saved_entry.get("alias"):
                it["alias"] = str(saved_entry["alias"])
            it["gpu"] = str(saved_entry.get("gpu") or it.get("gpu") or "default")
            self._selected_key = it["key"]
            self._selected_alias = it["alias"]
        alias = str(saved_entry.get("alias") or "model")
        label = f"Updated {alias}" if was_in_config else f"Added {alias} to {Path(self._config_path()).name}"
        self._pending_select_target = model_path
        self._rebuild_tree()
        self._update_details()
        self._set_status_text(label)
        self._notify(label)
        if self._active:
            self.refresh_data(force=True)

    def open_remove(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        if not it["in_config"]:
            self._notify("Model is not in config file")
            return
        is_adapter_item = bool(it.get("is_adapter"))
        if is_adapter_item:
            dependents: list[str] = []
            n_base_models = sum(1 for x in self._items if x["in_config"] and not x.get("is_adapter"))
        else:
            dependents = [
                str(x["alias"])
                for x in self._items
                if x["in_config"] and x.get("is_adapter") and str(x.get("base_alias") or "") == str(it["alias"])
            ]
            n_base_models = sum(1 for x in self._items if x["in_config"] and not x.get("is_adapter"))
        if dependents:
            shown = ", ".join(dependents[:4]) + ("..." if len(dependents) > 4 else "")
            self._notify(f"Remove adapter entries based on this model first: {shown}")
            self._set_status_text(f"Cannot remove base '{it['alias']}': used by adapters {shown}")
            return
        if not is_adapter_item and n_base_models <= 1:
            self._notify("Basalt requires at least one model in config")
            return
        cfg_path = self._config_path()
        entry = dict(it["entry"])
        model_path = str(it["model"])
        alias = str(it["alias"])
        ikey = str(it["key"])
        cfg_index = it.get("config_index")

        def _confirm(ok: bool | None) -> None:
            if not ok:
                return

            def _work() -> None:
                try:
                    cfg = load_jsonc(cfg_path)
                    models_list = [dict(e) for e in (cfg.get("models") or []) if isinstance(e, dict)]
                    idx = self._find_fresh_entry_index(models_list, entry, model_path, cfg_path, cfg_index)
                    if idx is None:
                        raise ValueError("Model entry no longer found in config")
                    if "base" not in entry:
                        other_bases = [e for j, e in enumerate(models_list) if j != idx and "base" not in e]
                        if not other_bases:
                            raise ValueError("Basalt requires at least one model in config")
                        dangling = [
                            str(e.get("alias") or "") for e in models_list
                            if isinstance(e, dict) and "base" in e and str(e.get("base") or "") == str(entry.get("alias") or "")
                        ]
                        if dangling:
                            raise ValueError(f"Adapter entries still reference this base: {', '.join(dangling[:4])}")
                    models_list.pop(idx)
                    cfg["models"] = models_list
                    save_json_with_backup(cfg_path, cfg, backup=True)
                    self._post_ui(self._after_remove_saved, ikey, alias)
                except Exception as exc:
                    msg = clean_error_message(exc)
                    self._post_ui(self._config_write_failed, msg)

            self.run_worker(_work, thread=True)

        self.app.push_screen(
            ConfirmModal(
                "Remove model from config?",
                f"Remove {alias} from {cfg_path}? The .basalt file on disk is never deleted.",
                confirm_label="Remove",
                danger=True,
            ),
            _confirm,
        )

    def _after_remove_saved(self, item_key: str, alias: str) -> None:
        remaining = [x for x in self._items if x["key"] != item_key or not x["in_config"]]
        if not any(x["key"] == self._selected_key for x in remaining):
            self._selected_key = remaining[0]["key"] if remaining else None
            self._selected_alias = remaining[0]["alias"] if remaining else None
        self._items = remaining
        self._rebuild_tree()
        self._update_details()
        label = f"Removed {alias} from config"
        self._set_status_text(label)
        self._notify(label)
        if self._active:
            self.refresh_data(force=True)

    # --------------------------------------------------------------- GPU plan

    def open_gpu_plan(self) -> None:
        it = self._selected_item()
        if it is None:
            self._notify("Select a model first")
            return
        entry = dict(it.get("entry") or {})
        fid = str(it.get("family_id") or "")
        rec_kvs: list[str] = []
        cat = self._family_catalog()
        if cat is not None and fid:
            try:
                fam = cat.get_family(fid)
                if fam is not None:
                    rec_kvs = [str(k) for k in (getattr(fam, "recommend_kv", ()) or ()) if k]
            except Exception:
                pass
        default_kv = str(entry.get("kv") or "")
        raw_ctx = entry.get("max-context")
        try:
            default_ctx = int(raw_ctx) if raw_ctx not in (None, "") else None
        except (TypeError, ValueError):
            default_ctx = None
        loaded_hint = any(x.get("state") == "loaded" for x in self._items)
        modal = GpuPlanModal(
            str(it["model"]),
            self.app.root,
            default_kv=default_kv,
            default_context=default_ctx,
            gpu=str(entry.get("gpu") or ""),
            loaded_hint=loaded_hint,
            kv_options=rec_kvs,
        )
        ikey = str(it["key"])
        self.app.push_screen(modal, lambda vals: self._on_gpu_plan_done(vals, ikey))

    def _on_gpu_plan_done(self, vals: dict[str, Any] | None, item_key: str) -> None:
        if not vals or not isinstance(vals, dict):
            return
        it = next((x for x in self._items if x["key"] == item_key), None)
        if it is None:
            return
        if it.get("is_adapter"):
            base_it = next(
                (
                    x for x in self._items
                    if x["in_config"] and not x.get("is_adapter") and str(x["alias"]) == str(it.get("base_alias") or "")
                ),
                None,
            )
            if base_it is None:
                self._notify("Base model entry for this adapter was not found in config")
                return
            it = base_it
        if not it["in_config"]:
            self._notify("Add model to config before applying plan values")
            return
        kv_v = str(vals.get("kv") or "").strip()
        ctx_v = vals.get("max-context")
        patch: dict[str, Any] = {}
        if kv_v:
            patch["kv"] = kv_v
        if ctx_v is not None and ctx_v != "":
            try:
                patch["max-context"] = int(ctx_v)
            except (TypeError, ValueError):
                self._notify("Invalid max-context from GPU plan")
                return
        if not patch:
            return
        merged_ov = {**it.get("overrides", {}), **patch}
        errs = self._validate_model_overrides(merged_ov, str(it.get("arch") or ""))
        if errs:
            self._notify(f"Plan values invalid: {'; '.join(errs)[:90]}")
            return
        cfg_path = self._config_path()
        entry = dict(it["entry"])
        model_path = str(it["model"])
        alias = str(it["alias"])
        cfg_index = it.get("config_index")
        kv_disp = patch.get("kv", "")
        ctx_disp = patch.get("max-context", "")

        def _confirm(ok: bool | None) -> None:
            if not ok:
                return

            def _work() -> None:
                try:
                    cfg = load_jsonc(cfg_path)
                    models_list = [dict(e) for e in (cfg.get("models") or []) if isinstance(e, dict)]
                    idx = self._find_fresh_entry_index(models_list, entry, model_path, cfg_path, cfg_index)
                    if idx is None:
                        raise ValueError("Model entry no longer found in config")
                    updated = dict(models_list[idx])
                    updated.update(patch)
                    models_list[idx] = updated
                    cfg["models"] = models_list
                    save_json_with_backup(cfg_path, cfg, backup=True)
                    self._post_ui(self._after_entry_write_saved, str(it["key"]), model_path, updated, True)
                except Exception as exc:
                    self._post_ui(self._config_write_failed, clean_error_message(exc))

            self.run_worker(_work, thread=True)

        self.app.push_screen(
            ConfirmModal(
                "Apply GPU plan values?",
                f"Apply kv={kv_disp}, max-context={ctx_disp} to {alias} in {cfg_path}? (.prev.json backup kept)",
                confirm_label="Apply",
            ),
            _confirm,
        )

    def open_config_check(self) -> None:
        cfg_path = self._config_path()
        root = self.app.root
        self._set_status_text("Running Basalt config check...")

        def _work() -> None:
            try:
                res = run_config_check(root, cfg_path)
                msg = res.message or ("Config is valid." if res.ok else "Config check failed.")
            except Exception as exc:
                msg = f"Config check error: {clean_error_message(exc)}"
            self._post_ui(self._set_status_text, f"Config check: {msg}")
            self._post_ui(self._notify, msg)

        self.run_worker(_work, thread=True)

    # ---------------------------------------------------------------- scanning

    def _default_scan_dir(self) -> str:
        dirs = []
        for it in self._items:
            if it["in_config"] and it.get("model"):
                try:
                    dirs.append(str(Path(it["model"]).parent))
                except Exception:
                    pass
        if dirs:
            try:
                return str(Path(os.path.commonpath(dirs)))
            except ValueError:
                return dirs[0]
        try:
            roots = (paths.load_settings() or {}).get("scan_roots") or []
            if roots:
                return str(roots[0])
        except Exception:
            pass
        app_root = getattr(self.app, "root", None)
        return str(app_root) if app_root else str(Path.home())

    def _persist_scan_roots(self, directories: list[str]) -> None:
        try:
            settings = paths.load_settings() or {}
            roots = [str(r) for r in (settings.get("scan_roots") or [])]
            changed = False
            for d in directories:
                abs_d = str(Path(d).expanduser().resolve())
                if abs_d.isascii() and abs_d.lower() not in {r.lower() for r in roots}:
                    roots.append(abs_d)
                    changed = True
            if changed:
                settings["scan_roots"] = roots
                paths.save_settings(settings)
        except Exception:
            pass

    def prompt_scan_folder(self) -> None:
        def _cb(value: str | None) -> None:
            if value is None or not value.strip():
                return
            d = _clean_model_input(value)
            self._run_scan_dirs([d])

        self.app.push_screen(
            TextPromptModal(
                "Scan folder for .basalt models",
                label="Directory path (searches up to 3 levels deep)",
                initial=self._default_scan_dir(),
                confirm_label="Scan",
                validate=lambda v: None if v.strip() else "Enter a directory path.",
            ),
            _cb,
        )

    def scan_nearby_models(self) -> None:
        dirs: list[str] = []
        try:
            for r in (paths.load_settings() or {}).get("scan_roots") or []:
                s = str(r).strip()
                if s and s.lower() not in {d.lower() for d in dirs}:
                    dirs.append(s)
        except Exception:
            pass
        for it in self._items:
            if it["in_config"] and it.get("model"):
                d = str(Path(it["model"]).parent)
                if d.lower() not in {x.lower() for x in dirs}:
                    dirs.append(d)
        if not dirs:
            dirs = [self._default_scan_dir()]
        self._run_scan_dirs(dirs[:8])

    def _run_scan_dirs(self, directories: list[str], modal: AddModelModal | None = None) -> None:
        dirs_clean = [str(d).strip() for d in directories if str(d or "").strip()]
        if not dirs_clean:
            return
        cat = self._family_catalog()
        self._set_status_text(f"Scanning {len(dirs_clean)} folder(s) for .basalt files...")

        def _work() -> None:
            if cat is None:
                self._post_ui(self._scan_failed, "Family catalog unavailable")
                return
            try:
                metas = list(cat.scan_model_files(dirs_clean, max_depth=3) or [])
            except TypeError:
                try:
                    metas = list(cat.scan_model_files(dirs_clean) or [])
                except Exception as exc:
                    self._post_ui(self._scan_failed, clean_error_message(exc))
                    return
            except Exception as exc:
                self._post_ui(self._scan_failed, clean_error_message(exc))
                return
            self._persist_scan_roots(dirs_clean)
            self._post_ui(self._apply_scanned_metas, metas)
            if modal is not None:
                self._post_ui(modal.merge_scanned, metas)

        self.run_worker(_work, thread=True)

    def _scan_failed(self, message: str) -> None:
        self._set_status_text(f"Scan error: {message}")
        self._notify(f"Scan error: {message}")

    def _apply_scanned_metas(self, metas: list[Any]) -> None:
        self._last_scanned_metas = list(metas)
        existing_disc = {_norm_key_path(_meta_get(m, "path", "")) for m in self._discovered}
        for m in metas:
            p = str(_meta_get(m, "path", "") or "")
            if p and _norm_key_path(p) not in existing_disc:
                existing_disc.add(_norm_key_path(p))
                self._discovered.append(m)

        cat = self._family_catalog()
        if cat is not None:
            try:
                for fam in cat.families():
                    self._family_info_map[str(fam.id)] = fam
            except Exception:
                pass

        item_keys = {it["key"] for it in self._items}
        added = 0
        server_stopped = self._server_stopped()
        for m in metas:
            p = str(_meta_get(m, "path", "") or "")
            if not p:
                continue
            k = _norm_key_path(p)
            if k in item_keys:
                continue
            fid = str(_meta_get(m, "family_id", "") or "")
            item = self._make_item(
                key=k or f"scan:{len(self._items)}",
                model=p,
                alias=Path(p).stem,
                in_config=False,
                config_index=None,
                entry={},
                meta=m,
                family_id=fid,
                arch=str(_meta_get(m, "arch", "") or ""),
                row={},
                live_found=False,
                server_stopped=server_stopped,
                live_ok=self._live_ok,
            )
            self._items.append(item)
            item_keys.add(item["key"])
            added += 1
        self._rebuild_tree()
        self._update_details()
        self._set_status_text(f"Scan complete: {len(metas)} file(s), {added} new model(s) in list")
        self._notify(f"Scan found {len(metas)} .basalt file(s)")
        if self._active:
            self.refresh_data(force=True)
