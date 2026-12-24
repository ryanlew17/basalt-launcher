from __future__ import annotations

import os
from pathlib import Path

import pytest

from basalt_launcher import paths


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
def basalt_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Optional real Basalt install for integration checks; tests skip if absent."""
    override = os.environ.get("BASALT_TEST_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    found = paths.resolve_basalt_root(use_saved=False)
    if found is not None:
        return found
    return tmp_path_factory.mktemp("optional-basalt") / "not-installed"


@pytest.fixture(scope="session")
def qwen_model_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    override = os.environ.get("BASALT_TEST_QWEN_MODEL", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return tmp_path_factory.mktemp("optional-models") / "qwen4-not-present.basalt"


@pytest.fixture(scope="session")
def muse_model_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    override = os.environ.get("BASALT_TEST_MUSE_MODEL", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return tmp_path_factory.mktemp("optional-models") / "muse-not-present.basalt"
