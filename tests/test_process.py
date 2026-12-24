from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import psutil
import pytest

from basalt_launcher import paths
from basalt_launcher import process as proc_mod
from basalt_launcher.api import BasaltClient
from basalt_launcher.process import (
    InstanceSupervisor,
    find_basalt_listener,
    health_phase,
    is_basalt_process,
    parse_cmdline_options,
    probe_port,
)
from basalt_launcher.types import ApiError, EnvironmentProfile, InstanceInfo


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _create_no_window_flags() -> int:
    return int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


@pytest.fixture
def fake_root(tmp_path: Path) -> Path:
    root = tmp_path / "fake-basalt-root"
    (root / "bin").mkdir(parents=True)
    exe = root / "bin" / ("basalt.exe" if os.name == "nt" else "basalt")
    exe.write_bytes(b"fake binary placeholder\n")
    cfg = {"version": 2, "server": {"port": free_port(), "host": "127.0.0.1"}, "models": []}
    (root / "basalt_config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return root


class _FakeProc:
    def __init__(self, name: str, cmdline: list[str], raises: bool = False) -> None:
        self._name = name
        self._cmdline = cmdline
        self._raises = raises

    def name(self) -> str:
        if self._raises:
            raise psutil.AccessDenied(pid=1)
        return self._name

    def cmdline(self) -> list[str]:
        if self._raises:
            raise psutil.NoSuchProcess(pid=1)
        return self._cmdline


class _FakeHealthServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        state: dict[str, Any] = {"health": {
            "service": "basalt",
            "status": "ok",
            "loaded": True,
            "loading": False,
            "loaded_models": ["model-a"],
        }}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    body = json.dumps(state["health"]).encode("utf-8")
                    code = 200 if state["health"].get("status") == "ok" else 503
                elif self.path == "/v1/models":
                    body = json.dumps({
                        "object": "list",
                        "data": [{"id": "model-a", "status": "loaded"}],
                    }).encode("utf-8")
                    code = 200
                elif self.path == "/metrics":
                    body = json.dumps({"live": {"tok_s": 42.5, "queued": 2}}).encode("utf-8")
                    code = 200
                else:
                    body = b"{}"
                    code = 404
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                return

        self.httpd = http.server.ThreadingHTTPServer((host, port), Handler)
        self.state = state
        self.port = int(self.httpd.server_address[1])
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def safe_basalt_client(monkeypatch: pytest.MonkeyPatch):
    real_client = BasaltClient

    def factory(*args: Any, **kwargs: Any) -> BasaltClient:
        port = kwargs.get("port")
        if port is None and args and len(args) >= 2:
            port = args[1]
        if port == 8080:
            raise ApiError("Port 8080 is blocked in tests.", status=0)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(proc_mod, "BasaltClient", factory)
    return factory


def test_parse_cmdline_options() -> None:
    cmd = [
        "basalt.exe",
        "serve",
        "--config",
        "my.json",
        "--port=9000",
        "--lazy",
        "--config=other.json",
        "--foo",
        "-1",
        "--flag",
        "--next",
        "--empty",
    ]
    opts = parse_cmdline_options(cmd)
    assert opts["config"] == "other.json"
    assert opts["port"] == "9000"
    assert opts["lazy"] == ""
    assert opts["foo"] == "-1"
    assert opts["flag"] == ""
    assert opts["next"] == ""
    assert opts["empty"] == ""
    assert "basalt.exe" not in opts


def test_health_phase_mapping() -> None:
    assert health_phase({"service": "other", "status": "ok"}) is None
    assert health_phase({}) is None
    assert health_phase({"service": "basalt", "loading": True, "status": "ok"}) == "loading"
    assert health_phase({"service": "basalt", "status": "loading"}) == "loading"
    assert health_phase({"service": "basalt", "status": "starting"}) == "starting"
    assert health_phase({"service": "basalt", "status": "ok", "loaded": True}) == "running"
    assert health_phase({"service": "basalt", "status": "ok", "loaded": False}) == "idle"
    assert health_phase({"service": "basalt", "status": "ok"}) == "idle"
    assert health_phase({"service": "basalt", "status": "weird"}) == "starting"


def test_is_basalt_process_variants() -> None:
    assert is_basalt_process(_FakeProc("basalt.exe", []))
    assert is_basalt_process(_FakeProc("BASALT", []))
    assert is_basalt_process(_FakeProc("python.exe", ["python", r"E:\root\serve\server.py", "--port", "1"]))
    assert is_basalt_process(_FakeProc("python.exe", ["python", "-m", "serve.server"]))
    assert is_basalt_process(_FakeProc("python", ["/opt/basalt/bin/basalt", "serve"]))
    assert not is_basalt_process(_FakeProc("python.exe", ["python", "server.py", "basalt-helper"]))
    assert not is_basalt_process(_FakeProc("chrome.exe", ["chrome"]))
    assert not is_basalt_process(_FakeProc("x.exe", [], raises=True))


def test_probe_port_free_and_occupied() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = int(sock.getsockname()[1])
    try:
        free, msg = probe_port("127.0.0.1", port)
        assert free is False
        assert str(port) in msg
    finally:
        sock.close()
    deadline = time.monotonic() + 3.0
    free = False
    msg = ""
    while time.monotonic() < deadline:
        free, msg = probe_port("127.0.0.1", port)
        if free:
            break
        time.sleep(0.05)
    assert free is True
    assert "is free" in msg


def test_find_basalt_listener_non_basalt_and_empty() -> None:
    free_port_unused = free_port()
    proc, err = find_basalt_listener("127.0.0.1", free_port_unused)
    assert proc is None
    assert err is not None and "no listener" in err.lower()

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = int(sock.getsockname()[1])
    try:
        proc, err = find_basalt_listener("127.0.0.1", port)
        assert proc is None
        assert err is not None
        assert "non-Basalt" in err
        assert str(os.getpid()) in err
    finally:
        sock.close()


def test_supervisor_isolated_data_dir(fake_root: Path, tmp_path: Path, safe_basalt_client: Any) -> None:
    default_data = paths.data_dir()
    before = sorted(p.name for p in default_data.iterdir()) if default_data.exists() else []

    custom_data = tmp_path / "isolated-data"
    sup = InstanceSupervisor(root=fake_root, data_dir=custom_data, api_key=None)
    try:
        inst = sup.get_instance(None)
        assert inst.info.instance_id == "default"
        assert Path(inst.info.config_path).name == "basalt_config.json"

        a = sup.create_instance("My Cool Profile!", port=free_port())
        b = sup.create_instance("My Cool Profile!", port=free_port())
        assert a.info.instance_id != b.info.instance_id
        assert a.info.instance_id.startswith("my-cool-profile")

        assert Path(inst.info.config_path).resolve() == (fake_root / "basalt_config.json").resolve()
        for candidate in (a, b):
            assert str(custom_data.resolve()) in str(Path(candidate.info.config_path).resolve())
        assert (custom_data / "instances" / "default" / "runtime.json").is_file()

        log_dir = custom_data / "instances" / a.info.instance_id / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "server-20260101-000000.log"
        log_file.write_text("\n".join(f"line {i}" for i in range(250)) + "\n", encoding="utf-8")
        a.info.log_file = str(log_file)
        tail = a.read_startup_log_tail(20)
        assert len(tail) == 20
        assert tail[-1] == "line 249"
        assert a.read_startup_log_tail(0) == []

        assert sup.remove_instance(b.info.instance_id).ok
        assert not (custom_data / "instances" / b.info.instance_id / "runtime.json").exists()
    finally:
        sup.close()

    after = sorted(p.name for p in default_data.iterdir()) if default_data.exists() else []
    assert before == after


def test_registry_corrupt_file_tolerated(fake_root: Path, tmp_path: Path) -> None:
    data_dir = tmp_path / "corrupt-data"
    idir = data_dir / "instances"
    idir.mkdir(parents=True)
    (idir / "registry.json").write_text("{not valid json", encoding="utf-8")
    sup = InstanceSupervisor(root=fake_root, data_dir=data_dir)
    try:
        inst = sup.get_instance(None)
        assert inst.info.instance_id == "default"
        assert json.loads(sup.registry_path.read_text(encoding="utf-8"))["instances"]
    finally:
        sup.close()


def test_attach_existing_and_refresh_runtime(
    fake_root: Path,
    tmp_path: Path,
    safe_basalt_client: Any,
) -> None:
    server = _FakeHealthServer(port=free_port())
    try:
        sup = InstanceSupervisor(root=fake_root, data_dir=tmp_path / "data")
        inst = sup.create_instance("Attach Me", port=server.port)
        assert sup.attach_existing(inst.info.instance_id) is True
        assert inst.info.owned is False

        snap = inst.refresh()
        assert snap.mode == "runtime"
        assert snap.phase == "running"
        assert snap.status == "Running"
        assert snap.paused is False
        assert snap.models and snap.models[0]["id"] == "model-a"
        assert snap.loaded_models == ["model-a"]
        assert snap.tok_s == 42.5
        assert snap.queued == 2
        assert snap.web_port == server.port

            # Repeated client calls reuse cached client.
        c1 = inst.client()
        c2 = inst.client()
        assert c1 is c2

        # Pause reported in /health
        server.state["health"] = {"service": "basalt", "status": "ok", "loaded": True, "paused": True}
        snap2 = inst.refresh()
        assert snap2.paused is True
        assert snap2.phase == "paused"
        assert snap2.status == "Paused"
        sup.close()
    finally:
        server.stop()


def test_discover_external(fake_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeHealthServer(port=free_port())

    class GuardedClient(BasaltClient):
        def health(self) -> dict[str, Any]:
            if self.port == 8080:
                raise ApiError("Blocked port 8080", status=0)
            return super().health()

    monkeypatch.setattr(proc_mod, "BasaltClient", GuardedClient)

    cfg = json.loads((fake_root / "basalt_config.json").read_text(encoding="utf-8"))
    cfg["server"]["port"] = server.port
    (fake_root / "basalt_config.json").write_text(json.dumps(cfg), encoding="utf-8")

    sup = InstanceSupervisor(root=fake_root, data_dir=tmp_path / "discover-data")
    try:
        found = sup.discover_external()
        assert len(found) == 1
        assert found[0].port == server.port
        assert found[0].owned is False
        assert found[0].instance_id == f"external-{server.port}"
        # Second run finds nothing new for the same port.
        assert sup.discover_external() == []
    finally:
        sup.close()
        server.stop()


def test_stop_refuses_controller_pid(fake_root: Path, tmp_path: Path, safe_basalt_client: Any) -> None:
    sup = InstanceSupervisor(root=fake_root, data_dir=tmp_path / "data")
    inst = sup.create_instance("Self Test", port=free_port())
    inst.info.pid = os.getpid()
    inst.info.create_time = psutil.Process(os.getpid()).create_time()
    inst.info.owned = True
    try:
        res = inst.stop(timeout=5)
        assert res.ok is False
        assert "Refusing" in res.message
        assert psutil.pid_exists(os.getpid())
        # Also refuse when passed as root of process tree helper.
        ok, errs = inst._stop_process_tree(psutil.Process(os.getpid()), owned=True, timeout=1)
        assert ok is False
        assert errs and "Refusing" in errs[0]
    finally:
        sup.close()


def test_process_tree_stop_real_sleepers(fake_root: Path, tmp_path: Path) -> None:
    child_code = "import time; time.sleep(60)"
    parent_code = (
        "import subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
        "time.sleep(60)"
    )
    popen = subprocess.Popen(
        [sys.executable, "-c", parent_code],
        creationflags=_create_no_window_flags(),
    )
    child_pids: list[int] = []
    try:
        proc = psutil.Process(popen.pid)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            kids = proc.children(recursive=True)
            if kids:
                child_pids = [k.pid for k in kids]
                break
            time.sleep(0.1)
        assert child_pids, "Parent sleeper did not spawn its child sleeper in time"
        assert os.getpid() not in child_pids

        sup = InstanceSupervisor(root=fake_root, data_dir=tmp_path / "data")
        inst = sup.create_instance("Tree Test", port=free_port())
        ok, errors = inst._stop_process_tree(proc, owned=False, timeout=10)
        assert ok is True, f"Tree stop failed: {errors}"
        popen.wait(timeout=5)
        for child_pid in child_pids:
            assert not psutil.pid_exists(child_pid) or not _is_running(child_pid)
        sup.close()
    finally:
        for pid in [popen.pid, *child_pids]:
            try:
                p = psutil.Process(pid)
                if p.is_running():
                    p.kill()
            except psutil.Error:
                pass
        try:
            popen.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _is_running(pid: int) -> bool:
    try:
        p = psutil.Process(pid)
        return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def test_start_refresh_and_cross_process_stop(
    fake_root: Path,
    tmp_path: Path,
    safe_basalt_client: Any,
) -> None:
    data_dir = tmp_path / "shared-data"
    port = free_port()
    spawned: list[subprocess.Popen] = []
    server_holder: dict[str, _FakeHealthServer] = {}

    sup = InstanceSupervisor(root=fake_root, data_dir=data_dir)
    inst = sup.create_instance("Sleeper", port=port)

    def fake_spawn(cmd: list[str], info: InstanceInfo) -> subprocess.Popen:
        server = _FakeHealthServer(port=port)
        server_holder["srv"] = server
        log_dir = Path(data_dir) / "instances" / info.instance_id / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "server-test.log"
        log_file.write_text("booting fake server\nready\n", encoding="utf-8")
        info.log_file = str(log_file)
        p = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            cwd=str(info.root),
            creationflags=_create_no_window_flags(),
        )
        spawned.append(p)
        return p

    inst._spawn_process = fake_spawn  # type: ignore[method-assign]
    try:
        res = inst.start(mock=True, timeout=15)
        assert res.ok is True, res.message
        assert "running" in res.message
        assert inst.info.owned is True
        assert inst.info.pid == spawned[0].pid
        assert (Path(data_dir) / "instances" / inst.info.instance_id / "runtime.json").is_file()
        # Runtime config port and snapshot agree.
        inst_cfg = json.loads(Path(inst.info.config_path).read_text(encoding="utf-8"))
        assert inst_cfg["server"]["port"] == port
        assert res.data is not None and res.data.mode == "runtime"
        assert res.data.tok_s == 42.5

        # Fresh supervisor instance simulates a second CLI process.
        sup2 = InstanceSupervisor(root=fake_root, data_dir=data_dir)
        infos = sup2.list_instances()
        match = next(i for i in infos if i.instance_id == inst.info.instance_id)
        assert match.pid == spawned[0].pid
        assert match.owned is True
        sup2.close()

        # Shut down fake HTTP API before stopping the process so health probe sees it go away.
        server_holder["srv"].stop()
        stop_res = inst.stop(timeout=15)
        assert stop_res.ok is True, stop_res.message
        spawned[0].wait(timeout=5)
        assert inst.info.pid is None
        assert inst.info.owned is False
        assert inst.info.status == "stopped"

        rt = json.loads((Path(data_dir) / "instances" / inst.info.instance_id / "runtime.json").read_text(encoding="utf-8"))
        assert rt["status"] == "stopped"
        assert rt["pid"] is None
    finally:
        if "srv" in server_holder:
            try:
                server_holder["srv"].stop()
            except Exception:
                pass
        for p in spawned:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
        sup.close()


def test_start_missing_binary_and_busy_port_and_early_exit(
    fake_root: Path,
    tmp_path: Path,
    safe_basalt_client: Any,
) -> None:
    sup = InstanceSupervisor(root=fake_root, data_dir=tmp_path / "data")

    # Missing binary path
    inst = sup.create_instance("MissingBin", port=free_port())
    inst.info.root = str(tmp_path / "does-not-exist")
    res = inst.start(timeout=1)
    assert res.ok is False
    assert "executable not found" in res.message.lower()

    # Port occupied by non-Basalt socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    busy_port = int(sock.getsockname()[1])
    inst2 = sup.create_instance("BusyPort", port=busy_port)
    try:
        res2 = inst2.start(timeout=2)
        assert res2.ok is False
        assert "already in use" in res2.message
        assert sock.fileno() >= 0  # socket untouched, not killed
    finally:
        sock.close()

    # Early exit of spawned process
    inst3 = sup.create_instance("EarlyExit", port=free_port())

    def exit_spawn(cmd: list[str], info: InstanceInfo) -> subprocess.Popen:
        log_dir = Path(tmp_path) / "early-logs"
        log_dir.mkdir(exist_ok=True)
        log_file = log_dir / "server-early.log"
        with open(log_file, "ab") as fh:
            p = subprocess.Popen(
                [sys.executable, "-c", "import sys; print('fatal boom'); sys.exit(7)"],
                stdout=fh,
                stderr=subprocess.STDOUT,
            )
        info.log_file = str(log_file)
        p.wait(timeout=10)
        return p

    inst3._spawn_process = exit_spawn  # type: ignore[method-assign]
    res3 = inst3.start(timeout=5)
    assert res3.ok is False
    assert "exit code 7" in res3.message
    assert inst3.info.status == "exited"
    sup.close()


def test_start_with_profile_monkeypatched(
    fake_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    safe_basalt_client: Any,
) -> None:
    from basalt_launcher.types import ModelRecipe

    monkeypatch.setattr(
        proc_mod.profiles,
        "build_config",
        lambda profile, base_dir=None: {
            "version": 2,
            "server": {"port": profile.port, "host": "127.0.0.1"},
            "models": [{"model": "rel/model.basalt", "alias": "m"}],
        },
    )
    monkeypatch.setattr(
        proc_mod.profiles,
        "build_launch_command",
        lambda profile, cfg, root, port=None, api_key=None: [
            str(Path(root) / "bin" / "basalt.exe"),
            "serve",
            "--config",
            str(cfg),
            "--port",
            str(port or profile.port),
        ],
    )

    sup = InstanceSupervisor(root=fake_root, data_dir=tmp_path / "data", api_key="secret-key")
    profile = EnvironmentProfile(
        id="prof1",
        name="Profile One",
        basalt_root=str(fake_root),
        port=free_port(),
        models=[ModelRecipe(model="rel/model.basalt")],
    )
    inst = sup.create_instance("Profiled", profile=profile)
    inst_cfg = json.loads(Path(inst.info.config_path).read_text(encoding="utf-8"))
    assert os.path.isabs(inst_cfg["models"][0]["model"])

    port = free_port()
    profile.port = port
    spawned: list[subprocess.Popen] = []
    server = _FakeHealthServer(port=port)

    def fake_spawn(cmd: list[str], info: InstanceInfo) -> subprocess.Popen:
        assert "--mock-engine" in cmd
        log_dir = Path(tmp_path) / "profile-logs"
        log_dir.mkdir(exist_ok=True)
        log_file = log_dir / "server-p.log"
        log_file.write_text("ok\n", encoding="utf-8")
        info.log_file = str(log_file)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        spawned.append(p)
        return p

    inst._spawn_process = fake_spawn  # type: ignore[method-assign]
    try:
        res = inst.start(profile=profile, mock=True, timeout=15)
        assert res.ok is True, res.message
        assert inst.info.profile_id == "prof1"
        assert inst.info.port == port
        saved_cfg = json.loads(Path(inst.info.config_path).read_text(encoding="utf-8"))
        assert saved_cfg["server"]["port"] == port
    finally:
        server.stop()
        for p in spawned:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
        sup.close()
