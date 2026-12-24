"""Filesystem locations and Basalt installation root resolution.

Pure helpers only; never import Basalt's own packages.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

LAUNCHER_ROOT = Path(__file__).resolve().parents[2]


def _safe_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", (value or "").strip()).strip(".-")
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid identifier for path: {value!r}")
    return cleaned


def data_dir() -> Path:
    override = os.environ.get("BASALT_LAUNCHER_DATA_DIR", "").strip()
    root = Path(override).expanduser().resolve() if override else LAUNCHER_ROOT / "data"
    root.mkdir(parents=True, exist_ok=True)
    return root


def settings_path() -> Path:
    return data_dir() / "settings.json"


def model_cache_path() -> Path:
    return data_dir() / "model_meta_cache.json"


def profiles_dir() -> Path:
    p = data_dir() / "profiles"
    p.mkdir(parents=True, exist_ok=True)
    return p


def environments_dir() -> Path:
    p = data_dir() / "environments"
    p.mkdir(parents=True, exist_ok=True)
    return p


def instances_root_dir() -> Path:
    p = data_dir() / "instances"
    p.mkdir(parents=True, exist_ok=True)
    return p


def registry_path() -> Path:
    return instances_root_dir() / "registry.json"


def instance_dir(instance_id: str) -> Path:
    p = instances_root_dir() / _safe_component(instance_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def binary_name() -> str:
    return "basalt.exe" if os.name == "nt" else "basalt"


def basalt_executable(root: Path | str) -> Path:
    return Path(root) / "bin" / binary_name()


def _has_basalt_binary(path: Path) -> bool:
    return basalt_executable(path).is_file()


def _version_key(path: Path) -> tuple[int, ...]:
    m = re.search(r"(\d+(?:\.\d+)*)", path.name)
    if not m:
        return (0,)
    return tuple(int(x) for x in m.group(1).split("."))


def load_settings() -> dict:
    try:
        return json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(data: dict) -> None:
    p = settings_path()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, p)


def resolve_basalt_root(
    cli_root: Path | str | None = None,
    config_path: Path | str | None = None,
    use_saved: bool = True,
) -> Path | None:
    """Resolve the Basalt installation directory.

    Priority: explicit cli_root > BASALT_ROOT env > config_path parent (if it has bin/)
    > saved settings root > sibling basalt* directories next to LAUNCHER_ROOT or cwd.
    Explicit paths are returned resolved even if bin/basalt is missing so callers can
    report a precise error. Auto-discovered paths must contain bin/basalt.
    """
    if cli_root is not None and str(cli_root).strip():
        return Path(cli_root).expanduser().resolve()
    env_root = os.environ.get("BASALT_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    if config_path is not None and str(config_path).strip():
        parent = Path(config_path).expanduser().resolve().parent
        if _has_basalt_binary(parent):
            return parent
    if use_saved:
        saved = load_settings().get("root")
        if saved and _has_basalt_binary(Path(saved)):
            return Path(saved).resolve()
    candidates: list[Path] = []
    search_parents = [LAUNCHER_ROOT.parent, Path.cwd()]
    seen: set[str] = set()
    for base in search_parents:
        try:
            children = sorted(base.iterdir(), key=_version_key, reverse=True)
        except OSError:
            continue
        for child in children:
            key = str(child).lower()
            if key in seen or not child.is_dir() or child == LAUNCHER_ROOT:
                continue
            if not child.name.lower().startswith("basalt"):
                continue
            if _has_basalt_binary(child):
                seen.add(key)
                candidates.append(child)
    if candidates:
        candidates.sort(key=_version_key, reverse=True)
        return candidates[0].resolve()
    return None
