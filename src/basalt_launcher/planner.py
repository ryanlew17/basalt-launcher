"""Dry-run VRAM/RAM placement via `basalt --model ... --gpu-plan`. Implemented by Agent A1."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from basalt_launcher.types import GpuPlanResult


def parse_gpu_plan_output(stdout: str) -> dict | None:
    """Extract the first JSON object containing "memory" from stdout that may also hold log lines."""
    raise NotImplementedError


def build_gpu_plan_command(
    model_path: Path | str,
    root: Path | str,
    gpu: str = "0",
    kv: str | None = None,
    max_context: int | None = None,
    gpu_mode: str | None = None,
    extra_args: Sequence[str] | None = None,
) -> list[str]:
    """Build [basalt_bin, "--model", abs_model, "--serve", "--gpu", gpu, ... , "--gpu-plan"].

    Always absolute model path; omit optional flags when None/empty; extra_args appended
    before the final "--gpu-plan" flag (avoid duplicate "--gpu-plan" if caller passes it).
    """
    raise NotImplementedError


def run_gpu_plan(
    model_path: Path | str,
    root: Path | str,
    gpu: str = "0",
    kv: str | None = None,
    max_context: int | None = None,
    gpu_mode: str | None = None,
    extra_args: Sequence[str] | None = None,
    timeout: float = 60.0,
) -> GpuPlanResult:
    """Run the dry-run planner with cwd=root, CREATE_NO_WINDOW on Windows, text capture.

    Populate GpuPlanResult from memory section: verdict, why, kv, context, memory,
    largest_context (memory.get("largest_context") or raw root "largest_context" fallback).
    On timeout/OSError/non-JSON/nonzero exit without memory: ok=False, verdict="error",
    error and why set to concise stderr/stdout tail.
    """
    raise NotImplementedError
