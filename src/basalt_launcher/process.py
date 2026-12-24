"""Multi-instance process supervision and discovery. Implemented by Agent A4.

Safety invariants (ported and generalized from Basalt's basalt_console.py):
- Never signal the controller's own PID or any ancestor PID.
- Verify PID identity via psutil.Process.create_time() to guard against PID reuse.
- Only send CTRL_BREAK_EVENT to processes started by us with CREATE_NEW_PROCESS_GROUP.
- Stop escalation: CTRL_BREAK (owned only, up to 5s) -> terminate (5s) -> kill (2s), then
  confirm Basalt health endpoint stops responding (up to 5s).
- Only stop/attach processes verified to be Basalt (name == basalt.exe OR cmdline contains
  serve.server / serve/server.py) AND whose /health JSON reports service == "basalt".
- Instances run independently: stopping instance A never touches instance B's process tree.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psutil

from basalt_launcher.types import ActionResult, EnvironmentProfile, InstanceInfo, RuntimeSnapshot


def probe_port(host: str, port: int) -> tuple[bool, str]:
    """Bind-test TCP port using SO_EXCLUSIVEADDRUSE on Windows (port free -> (True, ...))."""
    raise NotImplementedError


def is_basalt_process(process: psutil.Process) -> bool:
    raise NotImplementedError


def find_basalt_listener(host: str, port: int) -> tuple[psutil.Process | None, str | None]:
    """Return (verified Basalt process or None, error message or None)."""
    raise NotImplementedError


def parse_cmdline_options(cmdline: list[str] | tuple[str, ...]) -> dict[str, str]:
    """Extract '--flag value' and '--flag=value' options into a dict (last occurrence wins).

    Flags without following value (or next token starts with '--') map to "".
    """
    raise NotImplementedError


def health_phase(health: dict[str, Any]) -> str | None:
    """Map /health JSON to phase in {"loading", "starting", "running", "idle"} or None if not Basalt."""
    raise NotImplementedError


class ManagedInstance:
    """One supervised Basalt instance. Obtained via InstanceSupervisor methods."""

    def snapshot(self) -> RuntimeSnapshot:
        raise NotImplementedError

    def refresh(self) -> RuntimeSnapshot:
        """Poll /health, /v1/models (when reachable), and /metrics (JSON) or cached state to update status."""
        raise NotImplementedError

    def start(
        self,
        profile: EnvironmentProfile | None = None,
        mock: bool = False,
        detach: bool = False,
        timeout: float = 180.0,
    ) -> ActionResult:
        """Start basalt serve hidden with stdout/stderr appended to a timestamped log file.

        Windows creationflags: CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP with
        STARTUPINFO(dwFlags=STARTF_USESHOWWINDOW, wShowWindow=0) so the console window is
        hidden (keeps CTRL_BREAK_EVENT working). cwd=info.root. Writes runtime.json.
        When profile is given, write profile config to instance config file and use its port
        (unless port overridden). mock=True appends "--mock-engine" via profile or extra flag.
        When detach=False, wait until health identifies Basalt as running/idle/loading (or
        timeout / early exit -> ActionResult(ok=False) including last lines of startup log).
        """
        raise NotImplementedError

    def stop(self, timeout: float = 30.0) -> ActionResult:
        raise NotImplementedError

    def restart(
        self,
        profile: EnvironmentProfile | None = None,
        mock: bool = False,
        timeout: float = 180.0,
    ) -> ActionResult:
        raise NotImplementedError

    def client(self, timeout: float | None = None):
        """Return a BasaltClient for this instance (caller closes or cached client reused)."""
        raise NotImplementedError

    def read_startup_log_tail(self, max_lines: int = 200) -> list[str]:
        raise NotImplementedError


class InstanceSupervisor:
    """Registry and lifecycle manager for multiple named Basalt server instances."""

    def __init__(
        self,
        root: Path | str,
        data_dir: Path | str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.root = Path(root)
        self.api_key = api_key

    def close(self) -> None:
        """Close cached HTTP clients and release resources. Never stops running servers."""
        raise NotImplementedError

    def set_root(self, root: Path | str) -> None:
        raise NotImplementedError

    def list_instances(self) -> list[InstanceInfo]:
        """Return registered instances reconciled with live process/port state."""
        raise NotImplementedError

    def get_instance(self, instance_id: str | None = None) -> ManagedInstance:
        """Return instance by id, or the first/default instance (creating a default entry from
        root/basalt_config.json port or 8080 when registry is empty)."""
        raise NotImplementedError

    def create_instance(
        self,
        name: str,
        profile: EnvironmentProfile | None = None,
        port: int | None = None,
        instance_id: str | None = None,
        config_path: Path | str | None = None,
    ) -> ManagedInstance:
        raise NotImplementedError

    def remove_instance(self, instance_id: str) -> ActionResult:
        raise NotImplementedError

    def start_instance(
        self,
        instance_id: str | None = None,
        profile: EnvironmentProfile | None = None,
        port: int | None = None,
        mock: bool = False,
        detach: bool = False,
        timeout: float = 180.0,
    ) -> ActionResult:
        raise NotImplementedError

    def stop_instance(self, instance_id: str | None = None, timeout: float = 30.0) -> ActionResult:
        raise NotImplementedError

    def stop_all(self, timeout: float = 30.0) -> dict[str, ActionResult]:
        raise NotImplementedError

    def snapshot(self, instance_id: str | None = None) -> RuntimeSnapshot:
        raise NotImplementedError

    def discover_external(self) -> list[InstanceInfo]:
        """Probe configured/default Basalt ports for already-running Basalt servers not yet in
        the registry and register them as attached (owned=False) instances."""
        raise NotImplementedError

    def attach_existing(self, instance_id: str | None = None) -> bool:
        raise NotImplementedError
