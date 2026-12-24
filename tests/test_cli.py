from __future__ import annotations

import json
import sys
import types
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from basalt_launcher import __version__, cli, paths
from basalt_launcher.types import (
    ActionResult,
    ApiError,
    EnvironmentProfile,
    GpuPlanResult,
    InstanceInfo,
    ModelRecipe,
    RuntimeSnapshot,
)


class FakeManagedInstance:
    def __init__(self, client: Any = None, snapshot: RuntimeSnapshot | None = None):
        self._client = client
        self._snapshot = snapshot or RuntimeSnapshot()
        self.log_tail = ["10:00:00 local line one", "10:00:01 local err two"]

    def client(self, timeout: float | None = None) -> Any:
        return self._client

    def snapshot(self) -> RuntimeSnapshot:
        return self._snapshot

    def read_startup_log_tail(self, max_lines: int = 200) -> list[str]:
        return list(self.log_tail[-max_lines:])


class FakeSupervisor:
    def __init__(
        self,
        root: Any = None,
        api_key: str | None = None,
        *,
        snapshots: dict[str, Any] | None = None,
        infos: list[InstanceInfo] | None = None,
        instances: dict[str, FakeManagedInstance] | None = None,
    ):
        self.root = root
        self.api_key = api_key
        self.closed = False
        self.calls: list[tuple[Any, ...]] = []
        self._snapshots = snapshots or {}
        self._infos = infos or []
        self._instances = instances or {}
        self.start_result = ActionResult.success(message="started", data={"port": 8080})
        self.stop_result = ActionResult.success(message="stopped")
        self.stop_all_result: dict[str, ActionResult] = {}
        self.create_result: Any = None
        self.remove_result = ActionResult.success(message="removed")

    def close(self) -> None:
        self.closed = True

    def list_instances(self) -> list[InstanceInfo]:
        return list(self._infos)

    def snapshot(self, instance_id: str | None = None) -> Any:
        return self._snapshots.get(instance_id or "default", RuntimeSnapshot(instance_id=instance_id or "default"))

    def get_instance(self, instance_id: str | None = None) -> FakeManagedInstance:
        return self._instances.get(instance_id or "default", FakeManagedInstance())

    def create_instance(self, name: str, profile: Any = None, port: int | None = None, instance_id: str | None = None) -> Any:
        self.calls.append(("create_instance", name, profile, port, instance_id))
        if self.create_result is not None:
            return self.create_result
        return FakeManagedInstance(snapshot=RuntimeSnapshot(instance_id=instance_id or "inst-1", port=port or 8080))

    def remove_instance(self, instance_id: str) -> ActionResult:
        self.calls.append(("remove_instance", instance_id))
        return self.remove_result

    def start_instance(
        self,
        instance_id: str | None = None,
        profile: Any = None,
        port: int | None = None,
        mock: bool = False,
        detach: bool = False,
        timeout: float = 180.0,
    ) -> ActionResult:
        self.calls.append(("start_instance", instance_id, profile, port, mock, detach, timeout))
        return self.start_result

    def stop_instance(self, instance_id: str | None = None) -> ActionResult:
        self.calls.append(("stop_instance", instance_id))
        return self.stop_result

    def stop_all(self, timeout: float = 30.0) -> dict[str, ActionResult]:
        self.calls.append(("stop_all", timeout))
        return self.stop_all_result


class FakeProfileStore:
    def __init__(self, directory: Any = None, *, profiles: dict[str, EnvironmentProfile] | None = None):
        self.directory = directory
        self.profiles = dict(profiles or {})
        self.saved: list[EnvironmentProfile] = []
        self.write_calls: list[tuple[Any, Any]] = []

    def list(self, seed: bool = True) -> list[EnvironmentProfile]:
        return sorted(self.profiles.values(), key=lambda p: p.id)

    def get(self, profile_id_or_name: str) -> EnvironmentProfile | None:
        return self.profiles.get(profile_id_or_name)

    def save(self, profile: EnvironmentProfile) -> Path:
        self.saved.append(profile)
        return Path(f"/fake/{profile.id}.json")

    def profile_from_config(self, name: str, config_path: Any, profile_id: str | None = None) -> EnvironmentProfile:
        self.from_config_args = (name, config_path)
        return EnvironmentProfile(id=name.lower(), name=name, models=[ModelRecipe(model="/m.gguf")])

    def write_environment_config(self, profile: EnvironmentProfile, dest_path: Any = None) -> Path:
        p = Path(dest_path)
        self.write_calls.append((profile, p))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"version": 2}), encoding="utf-8")
        return p


def _install_supervisor(monkeypatch: pytest.MonkeyPatch, sup: FakeSupervisor) -> FakeSupervisor:
    def factory(*, root: Any, api_key: str | None = None) -> FakeSupervisor:
        sup.root = root
        sup.api_key = api_key
        return sup

    monkeypatch.setattr(cli, "InstanceSupervisor", factory)
    return sup


def _install_profiles(
    monkeypatch: pytest.MonkeyPatch, store: FakeProfileStore
) -> FakeProfileStore:
    monkeypatch.setattr(cli, "ProfileStore", lambda directory=None: store)
    return store


def _install_client(monkeypatch: pytest.MonkeyPatch, client: Any) -> FakeSupervisor:
    inst = FakeManagedInstance(client=client)
    sup = FakeSupervisor(instances={"default": inst})
    _install_supervisor(monkeypatch, sup)
    return sup


class FakeClient:
    def __init__(self) -> None:
        self.closed = False
        self.model_rows: list[dict[str, Any]] = []
        self.logs_pages: list[Any] = []
        self.logs_calls: list[dict[str, Any]] = []
        self.action_result: dict[str, Any] = {"status": "ok"}

    def close(self) -> None:
        self.closed = True

    def models(self) -> list[dict[str, Any]]:
        return list(self.model_rows)

    def load_model(self, model: str | None = None) -> dict[str, Any]:
        return self.action_result

    def unload_model(self, model: str | None = None) -> dict[str, Any]:
        return self.action_result

    def sleep(self, model: str | None = None) -> dict[str, Any]:
        return self.action_result

    def wake(self, model: str | None = None) -> dict[str, Any]:
        return self.action_result

    def logs(self, after: int | None = None, limit: int = 300) -> dict[str, Any]:
        self.logs_calls.append({"after": after, "limit": limit})
        item = self.logs_pages.pop(0) if self.logs_pages else {"lines": [], "last": after}
        if isinstance(item, BaseException):
            raise item
        return item


def test_help_exits_zero_lists_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--help"])
    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    for name in ("status", "start", "stop", "restart", "profile", "instance", "models", "logs", "doctor", "config", "tui"):
        assert name in out


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--version"])
    assert exc_info.value.code == 0
    assert __version__ in capsys.readouterr().out


@pytest.mark.parametrize("root_first", [True, False])
def test_global_flags_before_and_after_subcommand(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], root_first: bool
) -> None:
    snap = RuntimeSnapshot(
        instance_id="srv1",
        status="Running",
        phase="running",
        port=8080,
        web_port=8080,
        metrics={"live": {"tok_s": 12.5, "queued": 1}},
    )
    sup = FakeSupervisor(snapshots={"srv1": snap})
    _install_supervisor(monkeypatch, sup)
    argv = (
        ["--root", str(tmp_path), "--instance", "srv1", "--port", "9999", "--json", "status"]
        if root_first
        else ["status", "--json", "--root", str(tmp_path), "--instance", "srv1", "--port", "9999"]
    )
    assert cli.main(argv) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["instance_id"] == "srv1"
    assert data["tok_s"] == 12.5
    assert data["queued"] == 1
    assert data["api_url"].endswith(":8080")
    assert data["web_url"]
    assert sup.root == tmp_path.resolve()
    assert sup.closed is True


def test_status_plain_reports_stopped_as_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install_supervisor(monkeypatch, FakeSupervisor())
    assert cli.main(["status", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Stopped" in out
    assert "API:" in out and "Web:" in out


def test_status_all_instances_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    infos = [
        InstanceInfo(instance_id="a", name="A", root=str(tmp_path), port=8081),
        InstanceInfo(instance_id="b", name="B", root=str(tmp_path), port=8082),
    ]
    sup = FakeSupervisor(infos=infos)
    _install_supervisor(monkeypatch, sup)
    assert cli.main(["status", "--all-instances", "--json", "--root", str(tmp_path)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["instances"]) == 2
    assert sup.closed is True


def test_status_missing_root_json_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(paths, "resolve_basalt_root", lambda *a, **k: None)
    assert cli.main(["status", "--json"]) == 2
    out = capsys.readouterr().out
    assert json.loads(out)["ok"] is False


def test_tui_runs_with_fake_app_module(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = paths.basalt_executable(tmp_path)
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"MZ")
    ran: list[bool] = []
    seen_kwargs: list[dict[str, Any]] = []

    class FakeApp:
        def __init__(self, **kwargs: Any) -> None:
            seen_kwargs.append(kwargs)

        def run(self) -> None:
            ran.append(True)

    fake_mod = types.ModuleType("basalt_launcher.app")
    fake_mod.BasaltLauncherApp = FakeApp  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "basalt_launcher.app", fake_mod)
    assert cli.main(["--root", str(tmp_path), "--instance", "x1", "tui"]) == 0
    assert ran == [True]
    assert seen_kwargs[0]["root"] == tmp_path
    assert seen_kwargs[0]["instance_id"] == "x1"
    assert "api_key" in seen_kwargs[0]


def test_tui_missing_binary_never_imports_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = object()
    monkeypatch.setitem(sys.modules, "basalt_launcher.app", marker)  # type: ignore[arg-type]
    rc = cli.main(["tui", "--root", str(tmp_path / "missing_bin_dir")])
    assert rc == 2
    assert sys.modules["basalt_launcher.app"] is marker
    assert "Basalt executable not found" in capsys.readouterr().err


def test_start_with_profile_success_failure_and_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prof = EnvironmentProfile(id="fast", name="Fast", models=[ModelRecipe(model="/m.gguf")])
    store = FakeProfileStore(profiles={"fast": prof})
    _install_profiles(monkeypatch, store)
    sup = FakeSupervisor()
    _install_supervisor(monkeypatch, sup)

    assert cli.main(["start", "--profile", "fast", "--root", str(tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert sup.calls[0][2] is prof

    sup.start_result = ActionResult.failure("boom", data={"log_file": str(tmp_path / "run.log")})
    assert cli.main(["start", "--profile", "fast", "--root", str(tmp_path), "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False and payload["message"] == "boom"

    assert cli.main(["start", "--profile", "nope", "--root", str(tmp_path), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_stop_and_stop_all_and_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sup = FakeSupervisor()
    _install_supervisor(monkeypatch, sup)
    assert cli.main(["stop", "--root", str(tmp_path)]) == 0
    assert sup.calls[-1] == ("stop_instance", None)
    capsys.readouterr()

    sup.stop_result = ActionResult.failure("busy")
    assert cli.main(["stop", "--root", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    sup.stop_all_result = {"a": ActionResult.success(), "b": ActionResult.failure("stuck")}
    assert cli.main(["stop", "--all", "--root", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    sup.stop_all_result = {"a": ActionResult.success(), "b": ActionResult.success()}
    assert cli.main(["stop", "--all", "--root", str(tmp_path)]) == 0
    capsys.readouterr()

    sup.stop_result = ActionResult.success()
    sup.start_result = ActionResult.success(message="restarted")
    assert cli.main(["restart", "--root", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["message"] == "restarted"


def _sample_profiles() -> dict[str, EnvironmentProfile]:
    return {
        "demo": EnvironmentProfile(
            id="demo",
            name="Demo",
            port=8080,
            models=[ModelRecipe(model="/m.gguf")],
        )
    }


def test_profile_list_show_create_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = FakeProfileStore(profiles=_sample_profiles())
    _install_profiles(monkeypatch, store)

    assert cli.main(["profile", "list", "--json"]) == 0
    items = json.loads(capsys.readouterr().out)
    assert items[0]["id"] == "demo"

    assert cli.main(["profile", "list"]) == 0
    assert "demo" in capsys.readouterr().out

    assert cli.main(["profile", "show", "demo"]) == 0
    assert json.loads(capsys.readouterr().out)["name"] == "Demo"

    assert cli.main(["profile", "show", "missing", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    cfg_file = tmp_path / "basalt_config.json"
    cfg_file.write_text("{}", encoding="utf-8")
    assert cli.main(["profile", "create", "Imported", "--from-config", str(cfg_file), "--json"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["ok"] is True and store.saved
    assert store.saved[0].id == "imported"

    target = tmp_path / "out_config.json"
    monkeypatch.setattr(cli, "build_config", lambda prof: {"version": 2, "port": prof.port})
    calls: list[tuple[Any, Any]] = []

    def fake_save(path: Any, data: Any) -> Path:
        calls.append((path, data))
        return Path(str(path).replace(".json", ".prev.json"))

    monkeypatch.setattr(cli, "save_json_with_backup", fake_save)
    assert cli.main(["profile", "apply", "demo", "--config", str(target), "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["path"] == str(target)
    assert ".prev.json" in res["backup"]
    assert calls[0][0] == target

    assert cli.main(["profile", "apply", "demo", "--root", str(tmp_path), "--json"]) == 0
    assert calls[-1][0] == tmp_path / "basalt_config.json"


def test_profile_validate_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = FakeProfileStore(profiles=_sample_profiles())
    _install_profiles(monkeypatch, store)
    monkeypatch.setattr(cli, "FlagCatalog", lambda root: object())
    monkeypatch.setattr(cli, "validate_profile", lambda prof, flags: [])

    monkeypatch.setattr(cli, "run_config_check", lambda root, cfg: ActionResult.success(data={"ok": True, "errors": []}))
    assert cli.main(["profile", "validate", "demo", "--root", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    monkeypatch.setattr(cli, "validate_profile", lambda prof, flags: ["bad gpu flag"])
    monkeypatch.setattr(
        cli,
        "run_config_check",
        lambda root, cfg: ActionResult.failure("invalid", data={"ok": False, "errors": [{"path": "engine.kv", "message": "bad"}]}),
    )
    assert cli.main(["profile", "validate", "demo", "--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "bad gpu flag" in out and "engine.kv" in out

    monkeypatch.setattr(cli, "run_config_check", lambda root, cfg: ActionResult.failure("tool broken", data=None))
    assert cli.main(["profile", "validate", "demo", "--root", str(tmp_path), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False

    assert cli.main(["profile", "validate", "missing", "--root", str(tmp_path), "--json"]) == 2
    capsys.readouterr()


def test_instance_subcommands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    infos = [InstanceInfo(instance_id="i1", name="One", root=str(tmp_path), port=8081, pid=123)]
    sup = FakeSupervisor(infos=infos)
    _install_supervisor(monkeypatch, sup)
    _install_profiles(monkeypatch, FakeProfileStore())

    assert cli.main(["instance", "list", "--root", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["instances"][0]["instance_id"] == "i1"

    assert cli.main(["instance", "create", "Two", "--port", "8085", "--id", "two", "--root", str(tmp_path), "--json"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["instance_id"] == "two" and created["port"] == 8085

    assert cli.main(["instance", "start", "--instance", "two", "--root", str(tmp_path), "--json"]) == 0
    capsys.readouterr()
    assert cli.main(["instance", "stop", "two", "--root", str(tmp_path)]) == 0
    assert ("stop_instance", "two") in sup.calls
    capsys.readouterr()
    assert cli.main(["instance", "remove", "two", "--root", str(tmp_path), "--json"]) == 0
    assert ("remove_instance", "two") in sup.calls
    capsys.readouterr()


def test_models_ls_and_actions_and_api_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = FakeClient()
    client.model_rows = [
        {"id": "qwen", "status": {"value": "loaded"}, "context_length": 32768, "kv": {"type": "q8_0"}},
        {"id": "muse", "status": {"value": "sleeping"}, "meta": {"n_ctx": 8192}, "asleep": True},
    ]
    sup = _install_client(monkeypatch, client)

    assert cli.main(["models", "ls", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "qwen" in out and "muse" in out and "asleep" in out

    assert cli.main(["models", "ls", "--root", str(tmp_path), "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["id"] == "qwen"

    assert cli.main(["models", "load", "qwen", "--root", str(tmp_path)]) == 0
    assert "ok" in capsys.readouterr().out
    assert cli.main(["models", "unload", "qwen", "--root", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert cli.main(["models", "sleep", "--root", str(tmp_path)]) == 0
    assert cli.main(["models", "wake", "qwen", "--root", str(tmp_path)]) == 0
    capsys.readouterr()
    assert client.closed and sup.closed

    class DownClient(FakeClient):
        def models(self) -> list[dict[str, Any]]:
            raise ApiError("connection refused", status=0)

    _install_client(monkeypatch, DownClient())
    assert cli.main(["models", "ls", "--root", str(tmp_path)]) == 1
    cap = capsys.readouterr()
    assert "connection refused" in cap.err and "Traceback" not in cap.err
    assert cli.main(["models", "ls", "--root", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    class UnsupportedClient(FakeClient):
        def sleep(self, model: str | None = None) -> dict[str, Any]:
            raise ApiError("sleep not supported on Windows", status=501)

    _install_client(monkeypatch, UnsupportedClient())
    assert cli.main(["models", "sleep", "qwen", "--root", str(tmp_path)]) == 1
    assert "sleep not supported on Windows" in capsys.readouterr().err


def test_models_plan_exit_codes_and_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    res = GpuPlanResult(
        ok=True,
        verdict="fits",
        why="Fits in VRAM",
        memory={"cards": [{"name": "RTX", "used_mib": 1000, "total_mib": 24000}]},
        largest_context={"q8_0": {"starts": 32768, "fits": 32768}},
    )
    seen: list[dict[str, Any]] = []

    def fake_plan(model_path: Any, root: Any, **kwargs: Any) -> GpuPlanResult:
        seen.append({"model_path": model_path, "root": root, **kwargs})
        return res

    monkeypatch.setattr(cli, "run_gpu_plan", fake_plan)
    assert cli.main(["models", "plan", "/m.gguf", "--root", str(tmp_path), "--gpu", "0,1", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["verdict"] == "fits" and data["why"] == "Fits in VRAM"
    assert seen[0]["gpu"] == "0,1" and seen[0]["root"] == tmp_path.resolve()

    assert cli.main(["models", "plan", "/m.gguf", "--root", str(tmp_path)]) == 0
    plain = capsys.readouterr().out
    assert "fits" in plain and "RTX" in plain and "q8_0" in plain

    res.verdict = "no"
    assert cli.main(["models", "plan", "/m.gguf", "--root", str(tmp_path)]) == 1
    capsys.readouterr()
    res.verdict = "ram"
    assert cli.main(["models", "plan", "/m.gguf", "--root", str(tmp_path)]) == 0
    capsys.readouterr()
    res.ok = False
    res.verdict = "error"
    assert cli.main(["models", "plan", "/m.gguf", "--root", str(tmp_path)]) == 1
    capsys.readouterr()


def test_logs_filtering_fallback_and_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = FakeClient()
    client.logs_pages = [
        {
            "last": 3,
            "lines": [
                {"id": 1, "t": 1700000000.0, "src": "eng", "lvl": "ERR", "msg": "cuda oom"},
                {"id": 2, "t": 1700000001.0, "src": "srv", "lvl": "err", "msg": "http 500"},
                {"id": 3, "t": 0, "src": "eng", "lvl": "warn", "msg": "low vram"},
                {"id": 4, "t": 0, "src": "eng", "lvl": "info", "msg": "ready"},
            ],
        }
    ]
    _install_client(monkeypatch, client)
    assert cli.main(["logs", "--level", "error", "--src", "eng", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and "cuda oom" in out[0] and "ERROR [eng]" in out[0]

    client.logs_pages = [
        {
            "last": 3,
            "lines": [
                {"id": 1, "t": 0, "src": "eng", "lvl": "ERR", "msg": "e1"},
                {"id": 2, "t": 0, "src": "eng", "lvl": "info", "msg": "i1"},
            ],
        }
    ]
    assert cli.main(["logs", "--level", "error", "--root", str(tmp_path), "--json"]) == 0
    items = json.loads(capsys.readouterr().out)
    assert len(items) == 1 and items[0]["msg"] == "e1" and items[0]["lvl"] == "error"

    class NoServerClient(FakeClient):
        def logs(self, after: int | None = None, limit: int = 300) -> dict[str, Any]:
            raise ApiError("connection refused", status=0)

    _install_client(monkeypatch, NoServerClient())
    assert cli.main(["logs", "--lines", "5", "--root", str(tmp_path)]) == 0
    assert "local line one" in capsys.readouterr().out


def test_logs_follow_clean_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = FakeClient()
    client.logs_pages = [
        {"last": 5, "lines": [{"id": 5, "t": 0, "src": "srv", "lvl": "info", "msg": "boot"}]},
        KeyboardInterrupt(),
    ]
    _install_client(monkeypatch, client)
    monkeypatch.setattr("basalt_launcher.cli.time.sleep", lambda s: None)
    assert cli.main(["logs", "-f", "--root", str(tmp_path)]) == 0
    assert "boot" in capsys.readouterr().out
    assert client.logs_calls[1]["after"] == 5

    client2 = FakeClient()
    client2.logs_pages = [{"last": 1, "lines": []}]
    _install_client(monkeypatch, client2)
    sleeps: list[float] = []

    def fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        if len(sleeps) >= 2:
            raise KeyboardInterrupt()

    monkeypatch.setattr("basalt_launcher.cli.time.sleep", fake_sleep)
    assert cli.main(["logs", "--follow", "--root", str(tmp_path)]) == 0
    assert sleeps[0] == 1.0


def test_doctor_exit_codes_and_json_purity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results = [
        ActionResult.success(data={"ok": True, "hardware": {"gpus": [{"index": 0, "name": "GPU0", "vram_mib": 24000}]}, "checks": [{"name": "cuda", "status": "ok", "message": "found"}]}),
        ActionResult.failure("check failed", data={"ok": False, "checks": [{"name": "cuda", "status": "fail", "message": "missing"}]}),
        ActionResult.failure("doctor timed out", data=None),
    ]

    def fake_doctor(root: Any, config_path: Any = None, timeout: float = 60.0) -> ActionResult:
        return results.pop(0)

    monkeypatch.setattr(cli, "run_doctor", fake_doctor)
    assert cli.main(["doctor", "--root", str(tmp_path)]) == 0
    assert "[OK]" in capsys.readouterr().out
    assert cli.main(["doctor", "--root", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert cli.main(["doctor", "--root", str(tmp_path), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_config_check_exit_codes_and_json_purity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results = [
        ActionResult.success(data={"ok": True, "errors": []}),
        ActionResult.failure("invalid", data={"ok": False, "errors": [{"path": "server.port", "message": "bad port"}]}),
        ActionResult.failure("missing basalt", data=None),
    ]

    def fake_check(root: Any, cfg: Any) -> ActionResult:
        return results.pop(0)

    monkeypatch.setattr(cli, "run_config_check", fake_check)
    assert cli.main(["config", "check", "--root", str(tmp_path)]) == 0
    assert "OK" in capsys.readouterr().out
    assert cli.main(["config", "check", "--root", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert cli.main(["config", "check", str(tmp_path / "other.json"), "--root", str(tmp_path)]) == 2
    capsys.readouterr()


def test_json_error_paths_never_leak_non_json_stdout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = [
        ["status", "--json"],
        ["start", "--json", "--profile", "missing"],
        ["stop", "--all", "--json"],
        ["profile", "show", "missing", "--json"],
        ["profile", "create", "X", "--json"],
        ["instance", "list", "--json"],
        ["models", "ls", "--json"],
        ["logs", "--json"],
        ["doctor", "--json"],
        ["config", "check", "--json"],
    ]
    monkeypatch.setattr(cli, "ProfileStore", lambda directory=None: FakeProfileStore())
    monkeypatch.setattr(paths, "resolve_basalt_root", lambda *a, **k: None)
    for argv in cases:
        rc = cli.main(argv)
        assert rc in (1, 2)
        cap = capsys.readouterr()
        obj = json.loads(cap.out)
        assert obj["ok"] is False
        assert cap.err == ""


def test_jsonable_handles_dataclasses_and_fallbacks(tmp_path: Path) -> None:
    d = cli._jsonable(ActionResult.success(data={"p": tmp_path}))
    assert d["data"]["p"] == str(tmp_path)
    assert cli._lvl_norm("ERR") == "error"
    assert cli._lvl_norm("Warning") == "warn"
    assert cli._lvl_norm("INFO") == "info"
    assert asdict(RuntimeSnapshot())["instance_id"] == "default"
