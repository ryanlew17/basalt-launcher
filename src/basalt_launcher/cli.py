"""Non-interactive CLI and TUI entry point. Implemented by Agent A5.

Import collaborators at module level so tests can monkeypatch them on basalt_launcher.cli:
  InstanceSupervisor (process), BasaltClient (api), ProfileStore (profiles),
  build_config, validate_profile, run_doctor, run_config_check, run_gpu_plan (planner).
Lazy-import basalt_launcher.app.BasaltLauncherApp ONLY inside _run_tui so non-interactive
commands never import Textual and start fast.
"""

from __future__ import annotations

from collections.abc import Sequence

from basalt_launcher.types import ActionResult


def build_parser():
    raise NotImplementedError


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point returning process exit code: 0 ok, 1 check/action failed, 2 usage/env error."""
    raise NotImplementedError
