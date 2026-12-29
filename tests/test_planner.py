from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from basalt_launcher import paths
from basalt_launcher.planner import build_gpu_plan_command, parse_gpu_plan_output, run_gpu_plan


def test_build_gpu_plan_command_order_and_dedup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "basalt"
    root.mkdir()
    monkeypatch.chdir(tmp_path)
    rel_model = Path("packs") / "my model.basalt"
    cmd = build_gpu_plan_command(
        rel_model,
        root,
        gpu="1",
        kv="int8",
        max_context=32768,
        gpu_mode="split",
        extra_args=["--foo", "bar", "--gpu-plan", "--gpu-plan"],
    )
    expected_prefix = [
        str(paths.basalt_executable(root)),
        "--model",
        str((tmp_path / rel_model).resolve()),
        "--serve",
        "--gpu",
        "1",
        "--kv",
        "int8",
        "--max-context",
        "32768",
        "--gpu-mode",
        "split",
        "--foo",
        "bar",
        "--gpu-plan",
    ]
    assert cmd == expected_prefix
    assert cmd.count("--gpu-plan") == 1
    assert Path(cmd[2]).is_absolute()

    minimal = build_gpu_plan_command(rel_model, root)
    assert minimal == [
        str(paths.basalt_executable(root)),
        "--model",
        str((tmp_path / rel_model).resolve()),
        "--serve",
        "--gpu-plan",
    ]
    explicit_zero = build_gpu_plan_command(rel_model, root, gpu="0")
    assert explicit_zero[:4] == minimal[:4] and explicit_zero[4:6] == ["--gpu", "0"] and explicit_zero[6:] == ["--gpu-plan"]
    assert build_gpu_plan_command(rel_model, root, gpu="") == minimal


def test_parse_gpu_plan_output_with_noisy_logs() -> None:
    plan = {
        "memory": {
            "kv": "int8",
            "context": 262144,
            "verdict": "ram",
            "why": "",
            "cards": [{"device": 0, "note": "curly { brace } in string"}],
            "largest_context": {"int8": {"starts": 300000, "fits": 280000}},
        }
    }
    pretty = json.dumps(plan, indent=2)
    stdout = (
        "[info] starting planner with config {\"step\": 1} {broken\n"
        '{"memory": null, "memory_reason": "unsupported"}\n'
        '{"memory": "not-a-dict"}\n'
        + pretty
        + "\n[info] done {trailing}\n"
    )
    parsed = parse_gpu_plan_output(stdout)
    assert parsed is not None
    assert parsed["memory"]["verdict"] == "ram"
    assert parse_gpu_plan_output("no json here {nope}") is None
    assert parse_gpu_plan_output("") is None
    assert parse_gpu_plan_output('{"other": 1}') is None


def test_run_gpu_plan_success_fits_and_ram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "basalt"
    root.mkdir()
    model = tmp_path / "m.basalt"
    model.write_bytes(b"fake")
    payload = {
        "memory": {
            "kv": "int8",
            "context": 8192,
            "verdict": "fits",
            "why": "",
            "largest_context": {"int8": {"starts": 16384, "fits": 16384}},
        }
    }
    captured: dict = {}

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout="log line\n" + json.dumps(payload) + "\n", stderr="")

    monkeypatch.setattr("basalt_launcher.planner.subprocess.run", fake_run)
    res = run_gpu_plan(model, root, gpu="0", kv="int8", max_context=8192, timeout=12.0)
    assert res.ok is True
    assert res.verdict == "fits" and res.error == ""
    assert res.kv == "int8" and res.context == 8192
    assert res.memory == payload["memory"]
    assert res.largest_context == payload["memory"]["largest_context"]
    assert res.raw == payload
    assert res.elapsed_s >= 0.0
    assert captured["cmd"][-1] == "--gpu-plan"
    assert captured["kwargs"]["cwd"] == str(root)
    assert captured["kwargs"]["timeout"] == 12.0
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
    assert captured["kwargs"]["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_run_gpu_plan_verdict_no_is_valid_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "basalt"
    root.mkdir()
    payload = {
        "memory": {
            "kv": "fp16",
            "context": 524288,
            "verdict": "no",
            "why": "context too large for VRAM",
            "largest_context": {"fp16": {"starts": 65536, "fits": 32768}},
        }
    }

    def fake_run(cmd, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr("basalt_launcher.planner.subprocess.run", fake_run)
    res = run_gpu_plan(tmp_path / "m.basalt", root)
    assert res.ok is True
    assert res.verdict == "no"
    assert res.why == "context too large for VRAM"
    assert res.error == ""


def test_run_gpu_plan_timeout_oserror_nonzero_and_bad_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "basalt"
    root.mkdir()
    model = tmp_path / "m.basalt"

    def fake_timeout(cmd, **kwargs):  # type: ignore[no-untyped-def]
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 1.0), output="partial out", stderr="boom timeout stderr")

    monkeypatch.setattr("basalt_launcher.planner.subprocess.run", fake_timeout)
    t = run_gpu_plan(model, root, timeout=0.5)
    assert t.ok is False and t.verdict == "error"
    assert "timed out" in t.error
    assert "boom timeout stderr" in t.why

    def fake_oserror(cmd, **kwargs):  # type: ignore[no-untyped-def]
        raise FileNotFoundError("no such binary")

    monkeypatch.setattr("basalt_launcher.planner.subprocess.run", fake_oserror)
    o = run_gpu_plan(model, root)
    assert o.ok is False and o.verdict == "error" and o.error

    def fake_nonzero(cmd, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="fatal error at startup\n" + "x" * 700)

    monkeypatch.setattr("basalt_launcher.planner.subprocess.run", fake_nonzero)
    n = run_gpu_plan(model, root)
    assert n.ok is False and n.verdict == "error"
    assert "code 2" in n.error
    assert 0 < len(n.why) <= 500

    def fake_bad_json(cmd, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(cmd, 0, stdout="planner said hello without json", stderr="")

    monkeypatch.setattr("basalt_launcher.planner.subprocess.run", fake_bad_json)
    b = run_gpu_plan(model, root)
    assert b.ok is False and b.verdict == "error" and b.error
