"""Dry-run VRAM/RAM placement via `basalt --model ... --gpu-plan`. Implemented by Agent A1."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from basalt_launcher import paths
from basalt_launcher.types import GpuPlanResult


def _tail_text(value: Any, limit: int = 500) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = str(value)
    return text.strip()[-limit:]


def parse_gpu_plan_output(stdout: str) -> dict | None:
    """Extract the first JSON object containing "memory" from stdout that may also hold log lines."""
    if not stdout:
        return None
    decoder = json.JSONDecoder()
    start = 0
    while True:
        idx = stdout.find("{", start)
        if idx < 0:
            return None
        try:
            obj, end = decoder.raw_decode(stdout, idx)
        except ValueError:
            start = idx + 1
            continue
        if isinstance(obj, dict) and isinstance(obj.get("memory"), dict):
            return obj
        start = max(idx + 1, end if isinstance(end, int) else idx + 1)


def build_gpu_plan_command(
    model_path: Path | str,
    root: Path | str,
    gpu: str | None = None,
    kv: str | None = None,
    max_context: int | None = None,
    gpu_mode: str | None = None,
    extra_args: Sequence[str] | None = None,
) -> list[str]:
    """Build [basalt_bin, "--model", abs_model, "--serve", ..., "--gpu-plan"].

    Always absolute model path; omit optional flags (including --gpu) when None/empty
    so Basalt's own defaults apply; extra_args appended before the final "--gpu-plan"
    flag (avoid duplicate "--gpu-plan" if caller passes it).
    """
    exe = str(paths.basalt_executable(root))
    abs_model = str(Path(model_path).expanduser().resolve())
    cmd = [exe, "--model", abs_model, "--serve"]
    if gpu is not None and str(gpu).strip():
        cmd += ["--gpu", str(gpu).strip()]
    if kv:
        cmd += ["--kv", str(kv)]
    if max_context is not None and max_context != "":
        cmd += ["--max-context", str(max_context)]
    if gpu_mode:
        cmd += ["--gpu-mode", str(gpu_mode)]
    for arg in extra_args or ():
        word = str(arg)
        if word == "--gpu-plan" or word.startswith("--gpu-plan="):
            continue
        cmd.append(word)
    cmd.append("--gpu-plan")
    return cmd


def run_gpu_plan(
    model_path: Path | str,
    root: Path | str,
    gpu: str | None = None,
    kv: str | None = None,
    max_context: int | None = None,
    gpu_mode: str | None = None,
    extra_args: Sequence[str] | None = None,
    timeout: float = 60.0,
) -> GpuPlanResult:
    """Run the dry-run planner with cwd=root, CREATE_NO_WINDOW on Windows, text capture.

    ok=True means the planner exited 0 and produced a valid JSON object with a dict "memory"
    section; fit is reported separately by verdict ("fits", "ram", or "no"). A verdict of "no"
    with exit code 0 is still ok=True (planner ran, start does not fit).
    Populate GpuPlanResult from memory section: verdict, why, kv, context, memory,
    largest_context (memory.get("largest_context") or raw root "largest_context" fallback).
    On timeout/OSError/non-JSON/nonzero exit: ok=False, verdict="error", error and why set to
    concise stderr/stdout tail.
    """
    cmd = build_gpu_plan_command(model_path, root, gpu=gpu, kv=kv, max_context=max_context, gpu_mode=gpu_mode, extra_args=extra_args)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - t0
        tail = _tail_text(exc.stderr) or _tail_text(exc.output)
        return GpuPlanResult(
            ok=False,
            verdict="error",
            why=tail,
            error=f"GPU planner timed out after {timeout:g} s",
            elapsed_s=elapsed,
        )
    except OSError as exc:
        elapsed = time.monotonic() - t0
        return GpuPlanResult(
            ok=False,
            verdict="error",
            why=_tail_text(str(exc)),
            error=f"Could not run GPU planner: {exc.strerror or exc}",
            elapsed_s=elapsed,
        )
    elapsed = time.monotonic() - t0

    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    parsed = parse_gpu_plan_output(stdout)
    out_tail = _tail_text(stderr) or _tail_text(stdout)

    if proc.returncode == 0 and parsed is not None:
        mem = parsed["memory"]
        verdict = str(mem.get("verdict") or "")
        why = str(mem.get("why") or "")
        kv_val = str(mem.get("kv") or "")
        ctx_raw = mem.get("context")
        context = ctx_raw if isinstance(ctx_raw, int) and not isinstance(ctx_raw, bool) else None
        largest = mem.get("largest_context") or parsed.get("largest_context") or {}
        if not isinstance(largest, dict):
            largest = {}
        return GpuPlanResult(
            ok=True,
            verdict=verdict,
            why=why,
            kv=kv_val,
            context=context,
            memory=mem,
            largest_context=largest,
            raw=parsed,
            error="",
            elapsed_s=elapsed,
        )

    if proc.returncode != 0:
        error = f"GPU planner exited with code {proc.returncode}"
    else:
        error = "GPU planner output did not contain a valid memory plan JSON"
        reason = parsed.get("memory_reason") if isinstance(parsed, dict) else None
        if isinstance(reason, str) and reason:
            error = f"{error}: {reason[:200]}"
    return GpuPlanResult(
        ok=False,
        verdict="error",
        why=out_tail,
        raw=parsed if isinstance(parsed, dict) else {},
        error=error,
        elapsed_s=elapsed,
    )
