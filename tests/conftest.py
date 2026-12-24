from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "launcher_data"
    monkeypatch.setenv("BASALT_LAUNCHER_DATA_DIR", str(data))
    monkeypatch.delenv("BASALT_ROOT", raising=False)
    return data


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def basalt_root() -> Path:
    return Path("E:/Text_Generation/basalt-v0.11.0-windows-x64")


@pytest.fixture(scope="session")
def qwen_model_file() -> Path:
    return Path("E:/LLM_Models/basalt/Qwen4-35B-A3B/Qwen4-35B-A3B-abliterated-NVFP4.basalt")


@pytest.fixture(scope="session")
def muse_model_file() -> Path:
    return Path("E:/LLM_Models/basalt/Muse-Glimmer-1.5-Basalt/Muse-Glimmer-1.5-30B-NVFP4.basalt")
