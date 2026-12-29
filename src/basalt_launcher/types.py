"""Shared data types, exceptions, and UI context protocol for Basalt Launcher.

All modules in this project import domain types from here so that parallel
implementations stay compatible. Do not change public fields without updating
docs/contracts.md and all call sites.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol


class LauncherError(Exception):
    """Base exception for launcher errors."""


class ConfigError(LauncherError):
    """Raised when a configuration file cannot be read or is invalid."""


class ApiError(LauncherError):
    """Raised by BasaltClient high-level methods on HTTP errors or transport failures.

    status is the HTTP status code (0 for transport/connection errors) and payload
    holds the parsed error body when available.
    """

    def __init__(self, message: str, status: int = 0, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.payload = payload


@dataclass
class ActionResult:
    ok: bool
    message: str = ""
    data: Any = None

    @classmethod
    def success(cls, data: Any = None, message: str = "") -> ActionResult:
        return cls(True, message, data)

    @classmethod
    def failure(cls, message: str, data: Any = None) -> ActionResult:
        return cls(False, message, data)


@dataclass(frozen=True)
class FamilyInfo:
    id: str
    name: str
    category: str  # "moe" or "dense"
    arch: str
    max_context: int
    inputs: tuple[str, ...] = ("text",)
    max_gpus: int = 1
    experts_in_ram: bool = False
    packs: tuple[str, ...] = ()
    pack_url: str = ""
    guide: str = ""
    recommend_kv: tuple[str, ...] = ()
    recommend_context: int = 0
    successor: str | None = None


@dataclass(frozen=True)
class ModelMeta:
    path: str
    exists: bool = False
    size_bytes: int = 0
    arch: str = ""
    layers: int | None = None
    experts: int | None = None
    context_length: int | None = None
    meta_name: str = ""
    family_id: str = ""
    pack_id: str = ""
    error: str = ""


@dataclass(frozen=True)
class FlagSpec:
    key: str
    in_server: bool = False
    in_engine: bool = False
    in_model: bool = False
    cli_only: bool = False
    models: tuple[str, ...] | None = None
    except_models: tuple[str, ...] | None = None
    value_type: str = "string"  # boolean, int, float, string, choice, switch
    choices: tuple[Any, ...] = ()
    default: Any = None
    min_value: float | None = None
    help_text: str = ""
    action: str = ""
    by_hand: bool = False
    source: str = "engine"  # "engine" or "server" table in flags.toml

    def supports_arch(self, arch: str | None) -> bool:
        if not arch:
            return True
        if self.models is not None and arch not in self.models:
            return False
        if self.except_models is not None and arch in self.except_models:
            return False
        return True


@dataclass
class ModelRecipe:
    model: str = ""
    alias: str = ""
    overrides: dict[str, Any] = field(default_factory=dict)
    family_id: str = ""
    arch: str = ""
    base: str = ""
    adapter: Any = None

    @property
    def is_adapter(self) -> bool:
        return bool(self.base.strip())

    def entry_dict(self) -> dict[str, Any]:
        if self.is_adapter:
            out: dict[str, Any] = {"base": self.base.strip()}
            if self.adapter is not None:
                out["adapter"] = self.adapter
        else:
            out = {"model": self.model}
        if self.alias:
            out["alias"] = self.alias
        for k, v in (self.overrides or {}).items():
            if k not in ("model", "base", "alias"):
                out[k] = v
        return out

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        if not self.base:
            d.pop("base", None)
        if self.adapter is None:
            d.pop("adapter", None)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ModelRecipe:
        overrides = dict(data.get("overrides") or {})
        base = str(data.get("base") or overrides.pop("base", "") or "")
        adapter = data.get("adapter")
        if base:
            if adapter is None:
                adapter = overrides.pop("adapter", None)
            else:
                overrides.pop("adapter", None)
        else:
            adapter = None
        return cls(
            model=str(data.get("model", "")),
            alias=str(data.get("alias") or ""),
            overrides=overrides,
            family_id=str(data.get("family_id") or ""),
            arch=str(data.get("arch") or ""),
            base=base,
            adapter=adapter,
        )


@dataclass
class EnvironmentProfile:
    id: str
    name: str
    description: str = ""
    tags: list[str] = field(default_factory=list)
    builtin: bool = False
    basalt_root: str = ""
    port: int = 8080
    server: dict[str, Any] = field(default_factory=dict)
    engine: dict[str, Any] = field(default_factory=dict)
    models: list[ModelRecipe] = field(default_factory=list)
    lazy: bool | None = None
    mock_engine: bool = False
    python_exe: str = ""
    api_key: str = ""
    extra_cli: list[str] = field(default_factory=list)
    family_id: str = ""
    only_changed: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["models"] = [m.to_dict() for m in self.models]
        if not self.family_id:
            d.pop("family_id", None)
        if not self.only_changed:
            d.pop("only_changed", None)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EnvironmentProfile:
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or data.get("id") or "Unnamed"),
            description=str(data.get("description") or ""),
            tags=list(data.get("tags") or []),
            builtin=bool(data.get("builtin", False)),
            basalt_root=str(data.get("basalt_root") or ""),
            port=int(data.get("port", 8080)),
            server=dict(data.get("server") or {}),
            engine=dict(data.get("engine") or {}),
            models=[ModelRecipe.from_dict(m) for m in data.get("models") or []],
            lazy=data.get("lazy") if data.get("lazy") in (True, False, None) else None,
            mock_engine=bool(data.get("mock_engine", False)),
            python_exe=str(data.get("python_exe") or ""),
            api_key=str(data.get("api_key") or ""),
            extra_cli=list(data.get("extra_cli") or []),
            family_id=str(data.get("family_id") or ""),
            only_changed=bool(data.get("only_changed", False)),
        )


@dataclass
class InstanceInfo:
    instance_id: str
    name: str
    root: str
    host: str = "127.0.0.1"
    port: int = 8080
    web_port: int | None = None
    profile_id: str = ""
    config_path: str = ""
    pid: int | None = None
    create_time: float | None = None
    owned: bool = False
    cmdline: list[str] = field(default_factory=list)
    log_file: str = ""
    started_at: float | None = None
    status: str = "stopped"
    message: str = ""

    @property
    def connect_host(self) -> str:
        h = (self.host or "127.0.0.1").strip()
        return "127.0.0.1" if h in ("0.0.0.0", "::", "*", "") else h.strip("[]")

    @property
    def base_url(self) -> str:
        return f"http://{self.connect_host}:{self.port}"

    @property
    def web_url(self) -> str:
        return f"http://{self.connect_host}:{self.web_port or self.port}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InstanceInfo:
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class RuntimeSnapshot:
    instance_id: str = "default"
    mode: str = "stopped"  # "stopped" or "runtime"
    status: str = "Stopped"
    phase: str = "stopped"  # stopped, starting, loading, running, idle, paused
    port_state: str = "Free"
    pid: int | None = None
    owned: bool = False
    host: str = "127.0.0.1"
    port: int = 8080
    web_port: int = 8080
    message: str = ""
    busy: bool = False
    health: dict[str, Any] = field(default_factory=dict)
    models: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    loaded_models: list[str] = field(default_factory=list)
    paused: bool = False
    started_at: float | None = None
    config_path: str = ""
    profile_name: str = ""

    @property
    def api_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def web_url(self) -> str:
        return f"http://{self.host}:{self.web_port or self.port}"

    @property
    def tok_s(self) -> float | None:
        live = self.metrics.get("live") if isinstance(self.metrics, dict) else None
        if isinstance(live, dict) and isinstance(live.get("tok_s"), (int, float)):
            return float(live["tok_s"])
        return None

    @property
    def queued(self) -> int:
        live = self.metrics.get("live") if isinstance(self.metrics, dict) else None
        if isinstance(live, dict) and isinstance(live.get("queued"), int):
            return int(live["queued"])
        return 0


@dataclass
class LogLine:
    id: int
    t: float = 0.0
    src: str = "srv"  # srv, eng, local
    lvl: str = "info"  # info, warn, error (lowercase)
    msg: str = ""


@dataclass
class GpuPlanResult:
    ok: bool
    verdict: str = "error"  # fits, ram, no, error
    why: str = ""
    kv: str = ""
    context: int | None = None
    memory: dict[str, Any] = field(default_factory=dict)
    largest_context: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    elapsed_s: float = 0.0


class AppContext(Protocol):
    """Interface that management screens may rely on from their host application.

    During Phase 2 subagent tests, tests.host.TestHostApp supplies a fake context
    implementing this protocol; Phase 3 BasaltLauncherApp implements it for real.
    """

    supervisor: Any
    current_instance_id: str | None
    root: Path
    api_key: str | None

    def current_client(self, timeout: float | None = None) -> Any: ...
    def client_for(self, instance_id: str, timeout: float | None = None) -> Any: ...
    def new_client(self, instance_id: str | None = None, timeout: float | None = None) -> Any: ...
    def family_catalog_for(self, root: Path | str | None = None) -> Any: ...
    def flag_catalog_for(self, root: Path | str | None = None) -> Any: ...
    @property
    def profile_store(self) -> Any: ...
    def switch_instance(self, instance_id: str | None) -> None: ...
    def switch_root(self, root: Path | str) -> None: ...
    def copy_text(self, text: str) -> None: ...
    def notify_info(self, message: str) -> None: ...
    def open_url(self, url: str) -> None: ...
    def open_prompt_lab(self) -> None: ...
    def open_benchmark(self) -> None: ...


def clean_error_message(exc: Any, max_len: int = 110) -> str:
    """Turn an exception or text into one short pure-ASCII line suitable for a toast."""
    raw = str(exc or "").replace("\r", " ").replace("\n", " ")
    ascii_only = raw.encode("ascii", "ignore").decode("ascii")
    compact = " ".join(ascii_only.split())
    if not compact:
        compact = type(exc).__name__ if isinstance(exc, Exception) else "Error"
    if len(compact) > max_len:
        compact = compact[: max(0, max_len - 3)].rstrip() + "..."
    return compact
