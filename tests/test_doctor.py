from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

from basalt_launcher import doctor, paths
from basalt_launcher.doctor import check_config_text, run_config_check, run_doctor

def _ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _real_root_or_skip() -> Path:
    import os

    override = os.environ.get("BASALT_TEST_ROOT", "").strip()
    if override:
        root = Path(override).expanduser().resolve()
    else:
        root = paths.resolve_basalt_root(use_saved=False) or Path("__missing_basalt_root__")
    if not paths.basalt_executable(root).is_file():
        pytest.skip("Real Basalt installation binary is not present.")
    return root


def test_run_config_check_valid_and_invalid(tmp_path: Path) -> None:
    root = _real_root_or_skip()
    cfg = {
        "version": 2,
        "server": {"port": _ephemeral_port()},
        "models": [{"model": "C:/nonexistent-test-model.basalt", "alias": "m"}],
    }
    cfg_path = tmp_path / "basalt_config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    ok_res = run_config_check(root, cfg_path)
    assert ok_res.ok is True, ok_res.message
    assert ok_res.data is not None and ok_res.data.get("ok") is True

    bad_cfg = dict(cfg)
    bad_cfg["server"] = {"port": _ephemeral_port(), "bogus-key": 1}
    bad_path = tmp_path / "bad_config.json"
    bad_path.write_text(json.dumps(bad_cfg), encoding="utf-8")

    bad_res = run_config_check(root, bad_path)
    assert bad_res.ok is False
    assert bad_res.data is not None
    assert isinstance(bad_res.data.get("errors"), list) and bad_res.data["errors"]
    entry = bad_res.data["errors"][0]
    assert "path" in entry and "message" in entry
    assert "configuration error(s) found" in bad_res.message


def test_run_config_check_malformed_json_file(tmp_path: Path) -> None:
    root = _real_root_or_skip()
    cfg_path = tmp_path / "broken.json"
    cfg_path.write_text('{"version": 2, "server": ', encoding="utf-8")
    res = run_config_check(root, cfg_path)
    assert res.ok is False
    assert isinstance(res.message, str) and res.message


def test_run_doctor_real_binary(tmp_path: Path) -> None:
    root = _real_root_or_skip()
    cfg = {
        "version": 2,
        "server": {"port": _ephemeral_port()},
        "models": [{"model": "C:/nonexistent-test-model.basalt", "alias": "m"}],
    }
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    res = run_doctor(root, config_path=cfg_path)
    assert res.ok is True, res.message
    assert isinstance(res.data, dict)
    assert "ok" in res.data and "checks" in res.data


def test_check_config_text_cleans_temp_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _real_root_or_skip()
    seen_dirs: list[Path] = []
    real_check = doctor.run_config_check

    def tracking_check(r: Path | str, cfg: Path | str, timeout: float = 30.0):
        seen_dirs.append(Path(cfg).parent)
        return real_check(r, cfg, timeout=timeout)

    monkeypatch.setattr(doctor, "run_config_check", tracking_check)
    res = check_config_text(
        root,
        json.dumps({
            "version": 2,
            "server": {"port": _ephemeral_port()},
            "models": [{"model": "C:/nonexistent-test-model.basalt", "alias": "m"}],
        }),
    )
    assert res.ok is True, res.message
    assert len(seen_dirs) == 1
    assert not seen_dirs[0].exists(), "Temp config directory was not cleaned up"

    # Also cleaned up when check raises unexpectedly.
    def raising_check(r: Path | str, cfg: Path | str, **kwargs: Any) -> Any:
        seen_dirs.append(Path(cfg).parent)
        raise RuntimeError("boom")

    monkeypatch.setattr(doctor, "run_config_check", raising_check)
    with pytest.raises(RuntimeError):
        check_config_text(root, "{}")
    assert len(seen_dirs) == 2
    assert not seen_dirs[1].exists()


def test_doctor_timeout_and_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    def raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=args[0] if args else ["x"], timeout=1)

    monkeypatch.setattr(doctor.subprocess, "run", raise_timeout)
    r1 = run_config_check("/nonexistent-root", "/nonexistent/cfg.json")
    assert r1.ok is False and r1.data is None and "timed out" in r1.message.lower()
    r2 = run_doctor("/nonexistent-root")
    assert r2.ok is False and "timed out" in r2.message.lower()

    def raise_missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("missing exe")

    monkeypatch.setattr(doctor.subprocess, "run", raise_missing)
    r3 = run_config_check("/nonexistent-root", "/nonexistent/cfg.json")
    assert r3.ok is False and r3.data is None and r3.message
    r4 = run_doctor("/nonexistent-root")
    assert r4.ok is False and "missing exe" in r4.message


def test_run_config_check_non_dict_or_bad_json(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeCompleted:
        returncode = 1
        stdout = "not json"
        stderr = "parse failed badly"

    monkeypatch.setattr(doctor.subprocess, "run", lambda *a, **k: FakeCompleted())
    res = run_config_check("/root", "/root/basalt_config.json")
    assert res.ok is False and res.data is None
    assert "parse failed badly" in res.message
