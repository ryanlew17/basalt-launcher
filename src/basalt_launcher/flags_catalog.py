"""Flag metadata from Basalt's data/flags.toml and JSON schema. Implemented by Agent A1."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from basalt_launcher.types import FlagSpec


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

    def all_specs(self) -> list[FlagSpec]:
        raise NotImplementedError

    def get(self, key: str) -> FlagSpec | None:
        raise NotImplementedError

    def server_specs(self) -> list[FlagSpec]:
        """Pure server-block options (in_server True, in_model False, cli_only False)."""
        raise NotImplementedError

    def model_options_specs(self) -> list[FlagSpec]:
        """The scope == 'entry' server options (MODEL_OPTIONS)."""
        raise NotImplementedError

    def engine_specs(self, arch: str | None = None, include_unapplicable: bool = False) -> list[FlagSpec]:
        """Specs from the [engine] table, filtered by supports_arch when requested."""
        raise NotImplementedError

    def entry_specs(self, arch: str | None = None, include_unapplicable: bool = False) -> list[FlagSpec]:
        """All flags allowed in a model entry (MODEL_OPTIONS + engine flags, excluding model/alias)."""
        raise NotImplementedError

    def supports_arch(self, key: str, arch: str | None) -> bool:
        raise NotImplementedError

    def validate_value(self, key: str, value: Any) -> str | None:
        """Return error message string or None if value is valid for the key's type/choices/min."""
        raise NotImplementedError

    def validate_section_values(self, section: str, values: dict[str, Any], arch: str | None = None) -> list[str]:
        """Validate placement and values for section in {"server", "engine", "model"}.

        "model" also checks supports_arch(key, arch) when arch is non-empty.
        """
        raise NotImplementedError

    def strip_unsupported(self, overrides: dict[str, Any], arch: str) -> tuple[dict[str, Any], list[str]]:
        """Return (filtered dict of model-entry keys valid for arch, sorted removed keys).

        Removes unknown keys, non-entry keys (server-only / model-only / cli_only) and
        engine flags whose models/except rules exclude arch. Model values themselves
        are not type-checked here beyond key applicability (type check via validate_section_values).
        """
        raise NotImplementedError
