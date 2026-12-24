"""Environment profiles, layered v2 config assembly, and launch command building.

Implemented by Agent A2. IMPORTANT Basalt rules (serve/config.py:300-365):
- lazy and mock-engine have action="switch" -> store_true on CLI, NO --no-lazy flag.
  Therefore profile.lazy / profile.mock_engine are written into config["server"]
  ("lazy" and "mock-engine") when set, never emitted as --no-lazy.
- api-key must NEVER appear in a config file (pass --api-key on CLI only).
- config key mapping: config["server"]["port"] is always profile.port.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from basalt_launcher.types import EnvironmentProfile, ModelRecipe

if TYPE_CHECKING:
    from basalt_launcher.flags_catalog import FlagCatalog


def slugify(text: str) -> str:
    """Lowercase ASCII slug: non-alphanumeric runs -> single '-', stripped of '-' at ends."""
    raise NotImplementedError


def build_config(profile: EnvironmentProfile, base_dir: Path | str | None = None) -> dict[str, Any]:
    """Assemble a v2 config dict {"version": 2, "server": {...}, "engine": {...}, "models": [...]}.

    - Pure dict output; never mutates profile.
    - server: profile.server entries filtered to pure server keys (keep host etc. when
      caller passes unknown keys through untouched so FlagCatalog validation can report them;
      exclude "model", "alias", api-key-like keys, and the 30 MODEL_OPTIONS keys if moved to engine).
      Always set server["port"] = int(profile.port).
      If profile.lazy is not None set server["lazy"] = profile.lazy; if profile.mock_engine
      set server["mock-engine"] = True.
    - engine: profile.engine (exclude model/alias).
    - models[i]: {"model": abs_normalized_path} (resolved against base_dir or profile.basalt_root
      or cwd for relative paths), plus "alias" if recipe.alias non-empty, plus recipe.overrides
      (excluding model/alias keys). Never inject default overrides not present in recipe.
    """
    raise NotImplementedError


def build_launch_command(
    profile: EnvironmentProfile,
    config_path: Path | str,
    basalt_root: Path | str,
    port: int | None = None,
    api_key: str | None = None,
) -> list[str]:
    """Build minimal process-level CLI: [basalt.exe, "serve", "--config", abs_cfg, "--port", str(p)].

    Add "--python", python_exe only when python_exe resolves to an existing file
    (profile.python_exe or <root>/.venv/Scripts/python.exe). Add "--api-key", key only when
    (api_key or profile.api_key) non-empty. Append list(profile.extra_cli) last.
    Never add model/engine tuning flags on CLI (they would apply to every model).
    """
    raise NotImplementedError


def validate_profile(
    profile: EnvironmentProfile,
    flags: FlagCatalog,
    platform_name: str | None = None,
) -> list[str]:
    """Return list of human-readable English error strings (empty list = valid).

    platform_name defaults to sys.platform ("win32" on Windows). Checks:
    - models non-empty; unique non-empty aliases when set (and non-empty effective names);
      model paths non-empty.
    - 1 <= profile.port <= 65535.
    - placement + value validation via flags.validate_section_values for server, engine,
      and each recipe.overrides ("model" with recipe.arch). Also flag api-key in any block.
    - gpu != "auto"; comma-separated multi-gpu string without gpu-mode (entry override
      falling back to profile.engine) -> error. gpu-mode given with single numeric gpu -> error
      only when obvious (leave single-card peer/split judgment to config check; document choice).
    - max-loaded-models (profile.server.get("max-loaded-models", 1)): when > 1 verify that
      at least max-loaded-models recipes have pairwise disjoint card sets (card set from
      gpu override or profile.engine.get("gpu", "0"); "all" expands to visible cards unknown
      -> treat "all" as colliding with any other multi-loaded model set). Error message names
      overlapping GPUs/models and suggests max-loaded-models=1 swap mode.
    - model-cache-mib truthy: error on platform_name == "win32"; also error if len(models) < 2.
    - disk/KV streaming rules when entry sets "kv-disk" or effective kv-resident > 0:
      effective kv (entry override -> engine -> "int8" check) must be int8 for kv-disk/kv-resident
      disk KV rules (only enforce INT8 for kv-disk; kv-resident needs INT8 for disk path when
      kv-disk is set), effective max-running must be 1, kv-disk must support recipe arch via
      flags.supports_arch("kv-disk", arch), and kv-resident >= max(20480, spec * 2056) using
      integer spec (entry override -> engine -> 0; use max(spec, 10) window factor when spec < 10
      per min(10*2056)=20480 rule -> minimum max(20480, max(spec,0)*2056)).
    """
    raise NotImplementedError


class ProfileStore:
    """Stores EnvironmentProfile JSON files in a directory (default paths.profiles_dir())."""

    def __init__(self, directory: Path | str | None = None) -> None:
        from basalt_launcher import paths

        self.directory = Path(directory) if directory is not None else paths.profiles_dir()

    def list(self, seed: bool = True) -> list[EnvironmentProfile]:
        """Return profiles sorted by (not builtin, name.lower()). If seed and directory has
        no files yet and seed=True, create builtin starter profiles from current config if available."""
        raise NotImplementedError

    def get(self, profile_id_or_name: str) -> EnvironmentProfile | None:
        """Find by exact id, slugified name, or case-insensitive name."""
        raise NotImplementedError

    def save(self, profile: EnvironmentProfile) -> Path:
        """Persist profile to <directory>/<profile.id>.json (assign slug id from name if empty)."""
        raise NotImplementedError

    def delete(self, profile_id: str) -> bool:
        raise NotImplementedError

    def duplicate(self, profile_id: str, new_name: str) -> EnvironmentProfile:
        raise NotImplementedError

    def import_file(self, path: Path | str) -> EnvironmentProfile:
        raise NotImplementedError

    def export_file(self, profile_id: str, path: Path | str) -> Path:
        raise NotImplementedError

    def profile_from_config(self, name: str, config_path: Path | str, profile_id: str | None = None) -> EnvironmentProfile:
        """Import an existing v2 JSONC config into an EnvironmentProfile (config_io.load_jsonc).
        relative model paths in config resolve against config_path.parent to absolute paths.
        Port taken from server.port (default 8080), server dict omits port. basalt_root = config parent if bin/ there."""
        raise NotImplementedError

    def write_environment_config(
        self, profile: EnvironmentProfile, dest_path: Path | str | None = None
    ) -> Path:
        """Write build_config(profile) JSON (indent=2, UTF-8) atomically and return path.
        Default destination: paths.environments_dir() / f"{profile.id}.json"."""
        raise NotImplementedError
