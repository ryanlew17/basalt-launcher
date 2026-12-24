"""Flag metadata from Basalt's data/flags.toml and JSON schema. Implemented by Agent A1."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from basalt_launcher.types import FlagSpec


def _norm_key(key: Any) -> str:
    return str(key).strip().lower().replace("_", "-").removeprefix("--")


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
      scope == "entry" -> 30 MODEL_OPTIONS: in_engine=True and in_model=True (not in server).
      no scope in [server] (and not cli_only) -> in_server=True only (in_engine=False, in_model=False).
      scope == "command-line" -> engine-bin, config, api-key, api-key-file: cli_only=True, all in_* False.
      [engine] entries -> in_engine=True and in_model=True, in_server=False.
    """

    def __init__(self, basalt_root: Path | str) -> None:
        self.root = Path(basalt_root)
        self._server_raw: dict[str, dict[str, Any]] = {}
        self._engine_raw: dict[str, dict[str, Any]] = {}
        self._server: dict[str, FlagSpec] = {}
        self._engine: dict[str, FlagSpec] = {}
        self._model_option_keys: set[str] = set()
        self._custom_keys: set[str] = set()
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

            spec = self._make_spec(
                key, f, entry, value_type, choices, action, False, True, True, False, "engine", self._engine_raw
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
        """Specs from the [engine] table, filtered by supports_arch when requested."""
        specs = list(self._engine.values())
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
        if nkey in self._custom_keys:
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
