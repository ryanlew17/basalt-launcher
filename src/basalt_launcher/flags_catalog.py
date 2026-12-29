"""Flag metadata from Basalt's data/flags.toml and JSON schema. Implemented by Agent A1."""

from __future__ import annotations

import json
import math
import os
import re
import tomllib
from pathlib import Path
from typing import Any

from basalt_launcher.types import FlagSpec

ADAPTER_SPEC_KEYS = frozenset({"file", "scale", "layers", "mode", "decode-only"})
ADAPTER_MODES = ("add", "project")
_ADAPTER_OPT_FRAGMENT_RE = re.compile(r",(name|scale|layers|mode|decode-only)=")
_PENALTY_WINDOW_MAX = 4096
# key -> (is_int, predicate, expected text) mirroring Basalt serve/config.py SAMPLING_KEYS
_SAMPLING_RULES: dict[str, tuple[bool, Any, str]] = {
    "temperature": (False, lambda v: v >= 0, "a number >= 0"),
    "top-p": (False, lambda v: 0 < v <= 1, "0 < top-p <= 1"),
    "min-p": (False, lambda v: 0 <= v <= 1, "0 <= min-p <= 1"),
    "top-k": (True, lambda v: v >= -1, "an integer >= -1"),
    "presence-penalty": (False, lambda v: True, "a number"),
    "frequency-penalty": (False, lambda v: True, "a number"),
    "repetition-penalty": (False, lambda v: v > 0, "a number > 0"),
    "penalty-last-n": (True, lambda v: 0 <= v <= _PENALTY_WINDOW_MAX, f"an integer 0..{_PENALTY_WINDOW_MAX}"),
    "seed": (True, lambda v: -2 ** 63 <= v < 2 ** 64, "an integer"),
    "thinking-temperature": (False, lambda v: v >= 0, "a number >= 0"),
}


def _norm_key(key: Any) -> str:
    return str(key).strip().lower().replace("_", "-").removeprefix("--")


def _abs_file_str(path_str: str, base_dir: Path | str) -> str:
    raw = str(path_str)
    if raw.startswith(("http://", "https://", "hf:")):
        return raw
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = Path(base_dir) / p
    return os.path.normpath(os.path.abspath(str(p)))


def normalize_adapter_paths(value: Any, base_dir: Path | str) -> Any:
    """Resolve relative adapter file paths against base_dir, preserving str/dict/list shape."""
    if isinstance(value, str):
        if not value.strip() or _ADAPTER_OPT_FRAGMENT_RE.search(value):
            return value
        return _abs_file_str(value, base_dir)
    if isinstance(value, dict):
        out = dict(value)
        fval = out.get("file")
        if isinstance(fval, str) and fval.strip() and not _ADAPTER_OPT_FRAGMENT_RE.search(fval):
            out["file"] = _abs_file_str(fval, base_dir)
        return out
    if isinstance(value, list):
        return [normalize_adapter_paths(v, base_dir) for v in value]
    return value


def validate_adapter_spec(value: Any, label: str = "adapter") -> str | None:
    """Validate a JSON config 'adapter' value (file path, {file, ...} object, or list).

    Mirrors Basalt's serve/adapters.py read() checks. Returns error string or None.
    """
    items = value if isinstance(value, list) else [value]
    if not items:
        return f"{label}: an empty list names no adapter file"
    decode_only_seen: bool | None = None
    for item in items:
        spec = {"file": item} if isinstance(item, str) else item
        if not isinstance(spec, dict):
            return f'{label}: expected a file path, a {{"file": ...}} object, or a list of these'
        unknown = [k for k in spec if k not in ADAPTER_SPEC_KEYS]
        if unknown:
            return f"{label}: {unknown[0]!r} is not an adapter setting (file, scale, layers, mode, decode-only)"
        fval = spec.get("file")
        if not isinstance(fval, str) or not fval.strip() or any(c in fval for c in "\0\r\n"):
            return f'{label}: "file" must be a non-empty path without line breaks'
        if _ADAPTER_OPT_FRAGMENT_RE.search(fval):
            return f"{label}: file path must not contain ,name= ,scale= ,layers= ,mode= or ,decode-only= fragments"
        if "scale" in spec:
            scale = spec["scale"]
            if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale == 0:
                return f"{label}: scale must be a number other than 0, not {scale!r}"
        if "layers" in spec:
            layers = spec["layers"]
            if not (
                isinstance(layers, list)
                and len(layers) == 2
                and all(type(x) is int for x in layers)
                and 0 <= layers[0] <= layers[1]
            ):
                return f"{label}: layers must be [first, last] with 0 <= first <= last, not {layers!r}"
        if "mode" in spec and spec["mode"] not in ADAPTER_MODES:
            return f"{label}: mode must be add or project, not {spec['mode']!r}"
        item_decode_only = False
        if "decode-only" in spec:
            do = spec["decode-only"]
            if not isinstance(do, bool):
                return f"{label}: decode-only must be true or false, not {do!r}"
            item_decode_only = do
        if decode_only_seen is None:
            decode_only_seen = item_decode_only
        elif decode_only_seen != item_decode_only:
            return f"{label}: decode-only must match across every file of the same adapter"
    return None


def _schema_types(prop: Any) -> set[str]:
    if not isinstance(prop, dict):
        return set()
    out: set[str] = set()
    t = prop.get("type")
    if isinstance(t, str):
        out.add(t)
    elif isinstance(t, list):
        out.update(str(x) for x in t)
    for combiner in ("anyOf", "oneOf"):
        subs = prop.get(combiner)
        if isinstance(subs, list):
            for sub in subs:
                out |= _schema_types(sub)
    return out


def _clean_help(entry: dict[str, Any], table: dict[str, dict[str, Any]]) -> str:
    cur = entry
    help_val: Any = None
    for _ in range(10):
        help_val = cur.get("help")
        if help_val:
            break
        nxt = cur.get("help_in")
        if not isinstance(nxt, str) or not nxt:
            help_val = None
            break
        nxt_entry = table.get(nxt)
        if not isinstance(nxt_entry, dict):
            help_val = None
            break
        cur = nxt_entry

    if isinstance(help_val, str):
        return help_val
    if isinstance(help_val, list):
        parts: list[str] = []
        for block in help_val:
            if isinstance(block, dict):
                text = str(block.get("text") or "").strip()
                if text:
                    parts.append(text)
            elif isinstance(block, str) and block.strip():
                parts.append(block.strip())
        return "\n".join(parts)
    return ""


class FlagCatalog:
    """Parses <root>/data/flags.toml via tomllib and cross-checks JSON schema when present.

    Verified scope mapping (serve/config.py):
      scope == "model-entry" -> keys "model", "alias": in_model only (excluded from entry_specs).
      scope == "entry" -> MODEL_OPTIONS (31 in Basalt 0.12.0, 30 in 0.11): in_engine=True and in_model=True (not in server).
      no scope in [server] (and not cli_only) -> in_server=True only (in_engine=False, in_model=False).
      scope == "command-line" -> engine-bin, config, api-key, api-key-file: cli_only=True, all in_* False.
      [engine] entries -> in_engine=True and in_model=True, in_server=False, except
      entries marked doc.where == "entry only" (e.g. adapter in Basalt 0.12.0+), which are in_model=True only.
    """

    def __init__(self, basalt_root: Path | str) -> None:
        self.root = Path(basalt_root)
        self._server_raw: dict[str, dict[str, Any]] = {}
        self._engine_raw: dict[str, dict[str, Any]] = {}
        self._server: dict[str, FlagSpec] = {}
        self._engine: dict[str, FlagSpec] = {}
        self._model_option_keys: set[str] = set()
        self._custom_keys: set[str] = set()
        self._server_types: dict[str, str] = {}
        self._entry_lookup: dict[str, FlagSpec] = {}

        try:
            with open(self.root / "data" / "flags.toml", "rb") as fh:
                doc = tomllib.load(fh)
        except (OSError, ValueError, tomllib.TOMLDecodeError):
            doc = {}
        if isinstance(doc, dict):
            if isinstance(doc.get("server"), dict):
                self._server_raw = doc["server"]
            if isinstance(doc.get("engine"), dict):
                self._engine_raw = doc["engine"]

        schema: dict[str, Any] = {}
        try:
            loaded = json.loads(
                (self.root / "docs" / "configuration" / "basalt_config.schema.json").read_text(encoding="utf-8")
            )
            if isinstance(loaded, dict):
                schema = loaded
        except (OSError, ValueError):
            schema = {}

        defs = schema.get("$defs") if isinstance(schema.get("$defs"), dict) else {}
        ms_def = defs.get("modelSettings") if isinstance(defs.get("modelSettings"), dict) else {}
        ef_def = defs.get("engineFlags") if isinstance(defs.get("engineFlags"), dict) else {}
        srv_schema = ((schema.get("properties") or {}).get("server") or {}).get("properties") or {}
        if not isinstance(srv_schema, dict):
            srv_schema = {}
        ms_props = ms_def.get("properties") if isinstance(ms_def.get("properties"), dict) else {}
        ef_props = ef_def.get("properties") if isinstance(ef_def.get("properties"), dict) else {}

        for key, entry in self._server_raw.items():
            if not isinstance(entry, dict):
                continue
            f = entry.get("flag")
            if not isinstance(f, dict):
                f = {}
            scope = f.get("scope")
            action = str(f.get("action") or "")
            in_server = in_engine = in_model = cli_only = False
            if scope == "model-entry":
                in_model = True
            elif scope == "entry":
                in_engine = True
                in_model = True
                self._model_option_keys.add(key)
            elif scope == "command-line":
                cli_only = True
            else:
                in_server = True

            s_types = _schema_types(srv_schema.get(key))
            schema_boolean = bool(s_types) and s_types <= {"boolean", "null"} and "boolean" in s_types
            choices = tuple(f.get("choices") or ())
            t = str(f.get("type") or "")
            self._server_types[key] = t
            if action in ("switch", "on-off") or schema_boolean:
                value_type = "boolean"
            elif choices:
                value_type = "choice"
            elif t == "int" or t == "running-count":
                value_type = "int"
            elif t in ("float", "f64", "double"):
                value_type = "float"
            elif t == "choice":
                value_type = "choice"
            else:
                value_type = "string"

            spec = self._make_spec(
                key, f, entry, value_type, choices, action, in_server, in_engine, in_model, cli_only, "server", self._server_raw
            )
            self._server[key] = spec

        for key, entry in self._engine_raw.items():
            if not isinstance(entry, dict):
                continue
            f = entry.get("flag")
            if not isinstance(f, dict):
                f = {}
            action = str(f.get("action") or "")
            has_value = "value" in f
            s_types = _schema_types(ef_props.get(key))
            schema_boolean = bool(s_types) and s_types <= {"boolean", "null"} and "boolean" in s_types
            choices = tuple(f.get("choices") or ())
            t = str(f.get("type") or "")

            if not has_value and (not action or action == "switch"):
                value_type = "boolean"
                if not action:
                    action = "switch"
            elif action in ("switch", "on-off"):
                value_type = "boolean"
            elif t in ("int", "i64", "count"):
                value_type = "int"
            elif t in ("f64", "double", "float"):
                value_type = "float"
            elif t == "choice" or choices:
                value_type = "choice"
            elif schema_boolean and not has_value:
                value_type = "boolean"
            else:
                value_type = "string"
                if t == "custom":
                    self._custom_keys.add(key)

            doc = entry.get("doc") if isinstance(entry.get("doc"), dict) else {}
            in_engine = doc.get("where") != "entry only"
            spec = self._make_spec(
                key, f, entry, value_type, choices, action, False, in_engine, True, False, "engine", self._engine_raw
            )
            self._engine[key] = spec

        for key, spec in self._server.items():
            if key in self._model_option_keys:
                self._entry_lookup[key] = spec
        for key, spec in self._engine.items():
            if key not in self._entry_lookup and key not in ("model", "alias"):
                self._entry_lookup[key] = spec

    @staticmethod
    def _make_spec(
        key: str,
        f: dict[str, Any],
        entry: dict[str, Any],
        value_type: str,
        choices: tuple[Any, ...],
        action: str,
        in_server: bool,
        in_engine: bool,
        in_model: bool,
        cli_only: bool,
        source: str,
        table: dict[str, dict[str, Any]],
    ) -> FlagSpec:
        default = f.get("default")
        help_text = _clean_help(entry, table) or ""
        if default is not None:
            help_text = help_text.replace("{default}", str(default))

        models_raw = f.get("models")
        models = tuple(str(m) for m in models_raw) if isinstance(models_raw, (list, tuple)) and models_raw else None
        except_raw = f.get("except")
        except_models = (
            tuple(str(m) for m in except_raw)
            if isinstance(except_raw, (list, tuple)) and except_raw
            else None
        )
        min_raw = f.get("min")
        min_value = float(min_raw) if isinstance(min_raw, (int, float)) and not isinstance(min_raw, bool) else None

        return FlagSpec(
            key=key,
            in_server=in_server,
            in_engine=in_engine,
            in_model=in_model,
            cli_only=cli_only,
            models=models,
            except_models=except_models,
            value_type=value_type,
            choices=choices,
            default=default,
            min_value=min_value,
            help_text=help_text,
            action=action,
            by_hand=bool(f.get("by_hand", False)),
            source=source,
        )

    def all_specs(self) -> list[FlagSpec]:
        specs = list(self._server.values())
        specs.extend(s for k, s in self._engine.items() if k not in self._server)
        return specs

    def get(self, key: str) -> FlagSpec | None:
        nkey = _norm_key(key)
        return self._server.get(nkey) or self._engine.get(nkey)

    def server_specs(self) -> list[FlagSpec]:
        """Pure server-block options (in_server True, in_model False, cli_only False)."""
        return [s for s in self._server.values() if s.in_server and not s.in_model and not s.cli_only]

    def model_options_specs(self) -> list[FlagSpec]:
        """The scope == 'entry' server options (MODEL_OPTIONS)."""
        return [s for k, s in self._server.items() if k in self._model_option_keys]

    def engine_specs(self, arch: str | None = None, include_unapplicable: bool = False) -> list[FlagSpec]:
        """Specs from the [engine] table allowed in the engine block, filtered by arch when requested."""
        specs = [s for s in self._engine.values() if s.in_engine]
        if not include_unapplicable:
            specs = [s for s in specs if s.supports_arch(arch)]
        return specs

    def entry_specs(self, arch: str | None = None, include_unapplicable: bool = False) -> list[FlagSpec]:
        """All flags allowed in a model entry (MODEL_OPTIONS + engine flags, excluding model/alias)."""
        specs = list(self._entry_lookup.values())
        if not include_unapplicable:
            specs = [s for s in specs if s.supports_arch(arch)]
        return specs

    def supports_arch(self, key: str, arch: str | None) -> bool:
        nkey = _norm_key(key)
        spec = self._entry_lookup.get(nkey) or self.get(nkey)
        if spec is None:
            return False
        return spec.supports_arch(arch)

    def validate_value(self, key: str, value: Any) -> str | None:
        """Return error message string or None if value is valid for the key's type/choices/min."""
        label = str(key)
        nkey = _norm_key(key)
        spec = self._entry_lookup.get(nkey) or self.get(nkey)
        if spec is None:
            return f"Unknown setting: {label}"
        if value is None:
            return f"{label}: null is not a valid value"
        if nkey == "adapter":
            return validate_adapter_spec(value, label)
        if nkey == "kv-resident":
            if isinstance(value, bool):
                return f"{label}: expected a non-negative cell count or host/auto, got boolean"
            if isinstance(value, int):
                return None if value >= 0 else f"{label}: must be at least 0"
            if isinstance(value, str):
                s = value.strip()
                if s in ("host", "auto") or (s.isascii() and s.isdigit()):
                    return None
            return f'{label}: expected 0, a non-negative cell count, "host", or "auto", got {value!r}'
        st = self._server_types.get(nkey, "") if spec.source == "server" else ""
        if st == "sampling":
            return self._validate_sampling_value(label, nkey, value)
        if st == "budget":
            iv = self._parse_whole_number(value)
            if iv is None or iv < 0:
                return f"{label}: expected a whole number >= 0, got {value!r}"
            return None
        if st == "answer-room":
            if value == "auto":
                return None
            iv = self._parse_whole_number(value)
            if iv is None or iv < 0:
                return f"{label}: expected auto or a whole number of tokens >= 0, got {value!r}"
            return None
        if st == "video-tokens":
            iv = self._parse_whole_number(value)
            if iv is None or not (64 <= iv <= 262144):
                return f"{label}: expected a whole number from 64 to 262144, got {value!r}"
            return None
        if nkey == "kv-pool":
            if value is True or isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
                return None
            return f"{label}: expected true, full, or a token count, got {value!r}"

        vt = spec.value_type
        if vt == "boolean":
            if not isinstance(value, bool):
                return f"{label}: expected a boolean (true or false), got {type(value).__name__}"
            return None
        if vt == "int":
            if not isinstance(value, int) or isinstance(value, bool):
                return f"{label}: expected an integer, got {type(value).__name__}"
            if spec.min_value is not None and value < spec.min_value:
                return f"{label}: must be at least {spec.min_value:g}"
            return None
        if vt == "float":
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return f"{label}: expected a number, got {type(value).__name__}"
            if spec.min_value is not None and value < spec.min_value:
                return f"{label}: must be at least {spec.min_value:g}"
            return None
        if vt == "choice":
            if spec.choices and value not in spec.choices:
                opts = ", ".join(str(c) for c in spec.choices)
                return f"{label}: must be one of ({opts}), got {value!r}"
            if not spec.choices and not isinstance(value, str):
                return f"{label}: expected a string choice, got {type(value).__name__}"
            return None
        if spec.source == "engine" and nkey in self._custom_keys:
            if isinstance(value, (str, int, float, bool)):
                return None
            return f"{label}: expected a string, number, or boolean, got {type(value).__name__}"
        if nkey in ("model", "alias"):
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                return None
            return f"{label}: expected a string or number, got {type(value).__name__}"
        if not isinstance(value, str):
            return f"{label}: expected a string, got {type(value).__name__}"
        return None

    @staticmethod
    def _parse_whole_number(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, str):
            s = value.strip()
            if re.fullmatch(r"[+-]?\d+", s):
                return int(s)
        return None

    @staticmethod
    def _validate_sampling_value(label: str, nkey: str, value: Any) -> str | None:
        is_int, ok, expected = _SAMPLING_RULES.get(
            nkey, (False, lambda v: True, "a number")
        )
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return f"{label}: expected a string or number, not {value!r}"
        text = str(value).strip()
        try:
            if is_int:
                if not re.fullmatch(r"[+-]?\d+", text):
                    raise ValueError(text)
                num: int | float = int(text)
            else:
                num = float(text)
                if not math.isfinite(num):
                    raise ValueError(text)
        except ValueError:
            return f"{label}: expected {expected}, not {value!r}"
        if not ok(num):
            return f"{label}: expected {expected}, not {value!r}"
        return None

    def _validate_key_placement(self, section: str, orig_key: str, nkey: str, arch: str | None) -> tuple[FlagSpec | None, str | None]:
        if nkey in ("api-key", "api-key-file"):
            return None, f"{orig_key}: {nkey} is CLI-only and cannot be set in a config file"
        if section == "server":
            spec = self._server.get(nkey)
            if spec is None:
                return None, f"Unknown setting: {orig_key}"
            if not spec.in_server or spec.cli_only:
                return None, f"{orig_key}: not a server-block setting (wrong section or CLI-only)"
            return spec, None
        if section == "engine":
            spec = self._entry_lookup.get(nkey)
            if spec is None:
                if self._server.get(nkey) is not None:
                    return None, f"{orig_key}: pure server option is not allowed in engine section"
                return None, f"Unknown setting: {orig_key}"
            if spec.cli_only or not spec.in_engine:
                return None, f"{orig_key}: not allowed in engine section"
            return spec, None
        if section == "model":
            if nkey in ("model", "alias"):
                return None, f"{orig_key}: reserved key (set model/alias directly on the model entry, not overrides)"
            spec = self._entry_lookup.get(nkey)
            if spec is None:
                if self._server.get(nkey) is not None:
                    return None, f"{orig_key}: server-only or CLI-only setting is not allowed in a model entry"
                return None, f"Unknown setting: {orig_key}"
            if not spec.in_model or spec.cli_only:
                return None, f"{orig_key}: not allowed in a model entry"
            if arch and not spec.supports_arch(arch):
                return None, f"{orig_key}: not supported for architecture {arch}"
            return spec, None
        return None, f"Unknown section {section!r}: expected 'server', 'engine', or 'model'"

    def validate_section_values(self, section: str, values: dict[str, Any], arch: str | None = None) -> list[str]:
        """Validate placement and values for section in {"server", "engine", "model"}.

        "model" also checks supports_arch(key, arch) when arch is non-empty.
        """
        errors: list[str] = []
        if section not in ("server", "engine", "model"):
            return [f"Unknown section {section!r}: expected 'server', 'engine', or 'model'"]
        for orig_key, value in (values or {}).items():
            nkey = _norm_key(orig_key)
            _spec, placement_err = self._validate_key_placement(section, str(orig_key), nkey, arch)
            if placement_err is not None:
                errors.append(placement_err)
                continue
            err = self.validate_value(nkey, value)
            if err is not None:
                if not err.startswith(f"{orig_key}:"):
                    err = f"{orig_key}: {err.split(': ', 1)[-1]}"
                errors.append(err)
        return errors

    def strip_unsupported(self, overrides: dict[str, Any], arch: str) -> tuple[dict[str, Any], list[str]]:
        """Return (filtered dict of model-entry keys valid for arch, sorted removed keys).

        Removes unknown keys, non-entry keys (server-only / model-only / cli_only) and
        engine flags whose models/except rules exclude arch. Model values themselves
        are not type-checked here beyond key applicability (type check via validate_section_values).
        """
        allowed = {s.key for s in self.entry_specs(arch)}
        kept: dict[str, Any] = {}
        removed: list[str] = []
        for k, v in (overrides or {}).items():
            orig = str(k)
            if _norm_key(orig) in allowed and _norm_key(orig) not in ("model", "alias"):
                kept[orig] = v
            else:
                removed.append(orig)
        removed.sort()
        return kept, removed
