"""Wrappers around `basalt doctor --json` and `basalt config check --json`. Implemented by Agent A4."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from basalt_launcher.types import ActionResult


def run_doctor(
    root: Path | str,
    config_path: Path | str | None = None,
    extra_args: Sequence[str] | None = None,
    timeout: float = 60.0,
) -> ActionResult:
    """Run [root/bin/basalt(.exe), "doctor", ("--config", cfg)?, "--json", extra_args?] with cwd=root.

    Windows: creationflags=CREATE_NO_WINDOW, capture_output=True, text=True.
    Returns ActionResult(ok=True, data=parsed_json, message="") when valid JSON dict is produced,
    EVEN IF exit code is 1 (doctor uses exit 1 for failed checks; data["ok"] and data["checks"]
    carry pass/fail). On OSError/TimeoutExpired/JSON error return ActionResult(ok=False, message=...).
    """
    raise NotImplementedError


def run_config_check(
    root: Path | str,
    config_path: Path | str,
    timeout: float = 30.0,
) -> ActionResult:
    """Run [basalt_bin, "config", "check", abs_config, "--json"] with cwd=root and CREATE_NO_WINDOW.

    Return ActionResult(ok=bool(parsed.get("ok")) and proc.returncode == 0, data=parsed, message=summary).
    On timeout/OSError/bad JSON: ok=False, data=None, message describing failure.
    """
    raise NotImplementedError


def check_config_text(
    root: Path | str,
    text: str,
    timeout: float = 30.0,
) -> ActionResult:
    """Write text to a temp directory's basalt_config.json (cleaned up in finally) and run_config_check."""
    raise NotImplementedError
