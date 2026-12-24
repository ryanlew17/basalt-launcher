"""Wrappers around `basalt doctor --json` and `basalt config check --json`. Implemented by Agent A4."""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from basalt_launcher import paths
from basalt_launcher.types import ActionResult


def _tail(text: str | None, limit: int = 800) -> str:
    clean = (text or "").strip()
    return clean[-limit:]


def _run_subprocess(cmd: list[str], root: Path | str, timeout: float) -> tuple[subprocess.CompletedProcess[str] | None, ActionResult | None]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc, None
    except subprocess.TimeoutExpired:
        return None, ActionResult.failure(f"Command timed out after {timeout:g}s: {cmd[1:]}")
    except OSError as exc:
        return None, ActionResult.failure(f"Could not run {cmd[0]}: {exc}")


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
    exe = paths.basalt_executable(root)
    cmd = [str(exe), "doctor"]
    if config_path is not None:
        cmd.extend(["--config", str(Path(config_path).resolve())])
    cmd.append("--json")
    if extra_args:
        cmd.extend(str(a) for a in extra_args)

    proc, failure = _run_subprocess(cmd, root, timeout)
    if failure is not None:
        return failure
    assert proc is not None
    stdout = (proc.stdout or "").strip()
    try:
        data: Any = json.loads(stdout)
    except ValueError:
        detail = _tail(proc.stderr) or _tail(stdout) or "No JSON output."
        return ActionResult.failure(f"Doctor did not return valid JSON (exit code {proc.returncode}): {detail}")
    if isinstance(data, dict):
        return ActionResult(
            ok=True,
            data=data,
            message="" if data.get("ok") else "Doctor reported issues (see checks).",
        )
    return ActionResult.failure("Doctor returned JSON that is not an object.")


def run_config_check(
    root: Path | str,
    config_path: Path | str,
    timeout: float = 30.0,
) -> ActionResult:
    """Run [basalt_bin, "config", "check", abs_config, "--json"] with cwd=root and CREATE_NO_WINDOW.

    Return ActionResult(ok=bool(parsed.get("ok")) and proc.returncode == 0, data=parsed, message=summary).
    On timeout/OSError/bad JSON: ok=False, data=None, message describing failure.
    """
    exe = paths.basalt_executable(root)
    abs_cfg = str(Path(config_path).resolve())
    cmd = [str(exe), "config", "check", abs_cfg, "--json"]

    proc, failure = _run_subprocess(cmd, root, timeout)
    if failure is not None:
        return ActionResult(ok=False, message=failure.message, data=None)
    assert proc is not None
    stdout = (proc.stdout or "").strip()
    try:
        data: Any = json.loads(stdout)
    except ValueError:
        detail = _tail(proc.stderr) or _tail(stdout) or "No JSON output."
        return ActionResult.failure(
            f"Config check did not return valid JSON (exit code {proc.returncode}): {detail}",
            data=None,
        )
    if not isinstance(data, dict):
        return ActionResult.failure("Config check returned JSON that is not an object.", data=None)

    ok = bool(data.get("ok")) and proc.returncode == 0
    if ok:
        message = "Config is valid."
    else:
        errors = data.get("errors") or []
        count = len(errors) if isinstance(errors, list) else 0
        if count:
            message = f"{count} configuration error(s) found."
        else:
            message = _tail(proc.stderr) or f"Configuration check failed (exit code {proc.returncode})."
    return ActionResult(ok=ok, data=data, message=message)


def check_config_text(
    root: Path | str,
    text: str,
    timeout: float = 30.0,
) -> ActionResult:
    """Write text to a temp directory's basalt_config.json (cleaned up in finally) and run_config_check."""
    with tempfile.TemporaryDirectory(prefix="basalt-cfg-check-") as tmp:
        cfg_path = Path(tmp) / "basalt_config.json"
        cfg_path.write_text(text, encoding="utf-8", newline="\n")
        return run_config_check(root, cfg_path, timeout=timeout)
