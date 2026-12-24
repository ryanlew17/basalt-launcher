"""In-memory fakes and a lightweight host App for Pilot tests of views.

Subagent view tests can instantiate:
    from basalt_launcher.testing import FakeAppContext, HostApp
    ctx = FakeAppContext()
    async with HostApp(MyView(), context=ctx).run_test(size=(120, 35)) as pilot:
        await pilot.pause()
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from textual.app import App, ComposeResult
from textual.widget import Widget

from basalt_launcher.profiles import ProfileStore
from basalt_launcher.theme import load_global_css, register_themes
from basalt_launcher.types import ActionResult, ApiError, EnvironmentProfile, InstanceInfo, RuntimeSnapshot


def sample_models() -> list[dict[str, Any]]:
    return [
        {
            "id": "claude-haiku-5.5",
            "object": "model",
            "owned_by": "basalt",
            "status": {"value": "loaded"},
            "asleep": False,
            "context_length": 262144,
            "meta": {"n_ctx": 262144},
            "kv": {"supported": ["fp16", "int8", "nvfp4"], "default": "fp16", "experimental": []},
            "reasoning": {"supported_efforts": ["xhigh", "high", "low", "none"], "default_effort": "high"},
            "architecture": {"input_modalities": ["text", "image", "video"], "output_modalities": ["text"]},
            "basalt": {"gpu": "0"},
            "running": 1,
            "queued": 1,
        },
        {
            "id": "claude-haiku-5.5-abliterated",
            "object": "model",
            "owned_by": "basalt",
            "status": {"value": "unloaded"},
            "asleep": False,
            "context_length": 262144,
            "meta": {"n_ctx": 262144},
            "reasoning": {"supported_efforts": ["xhigh", "high", "low", "none"], "default_effort": "high"},
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "running": 0,
            "queued": 0,
        },
        {
            "id": "muse-glimmer",
            "object": "model",
            "owned_by": "basalt",
            "status": {"value": "unloaded"},
            "asleep": False,
            "context_length": 262144,
            "meta": {"n_ctx": 262144},
            "kv": {"supported": ["fp16", "int8", "fp8", "nvfp4"], "default": "fp16", "experimental": []},
            "reasoning": {"supported_efforts": ["xhigh", "high", "medium", "low", "none"], "default_effort": "high"},
            "architecture": {"input_modalities": ["text", "image", "video"], "output_modalities": ["text"]},
            "running": 0,
            "queued": 0,
        },
    ]


def sample_metrics() -> dict[str, Any]:
    gib = 1024 ** 3
    return {
        "engine": {
            "model": "claude-haiku-5.5",
            "max_context": 262144,
            "ram_experts_mib": 8192,
            "spill": {"vram": 0.82, "ram": 0.15, "ssd": 0.03},
        },
        "live": {
            "state": "generating",
            "tok_s": 48.6,
            "prompt_tokens": 2048,
            "generated": 512,
            "elapsed_s": 10.5,
            "queued": 1,
            "slots": {"total": 4, "active": 1, "queue_depth": 1},
            "kv": {"used_tokens": 8192, "capacity_tokens": 262144},
            "load": None,
            "preempted": 0,
            "models": [{"model": "claude-haiku-5.5", "state": "generating", "tok_s": 48.6, "generated": 512, "elapsed_s": 10.5}],
        },
        "requests": [],
        "best": {"tok_s": 62.3},
        "started": int(time.time()) - 600,
        "totals": {"since": int(time.time()) - 600, "requests": 128, "prompt": 250000, "reused": 180000, "written": 200000, "prompt_ms": 50000.0, "decode_ms": 120000.0},
        "hardware": {
            "gpus": [
                {
                    "index": 0,
                    "name": "NVIDIA GeForce RTX 5090",
                    "mem_used": int(21.4 * gib),
                    "mem_total": int(32.6 * gib),
                    "util": 92,
                    "temp": 64,
                    "power": 410,
                    "vram_parts": {"experts": int(12 * gib), "kv": int(4 * gib), "other": int(5.4 * gib)},
                }
            ],
            "ram_used": int(64 * gib),
            "ram_total": int(128 * gib),
        },
        "history": {"tok_s": [41.0, 42.5, 45.0, 44.0, 47.2, 48.6]},
    }


def sample_monitor() -> dict[str, Any]:
    now = time.time()
    reqs = [
        {
            "id": "req-001",
            "path": "/v1/chat/completions",
            "model": "claude-haiku-5.5",
            "started_at": now - 12.0,
            "finished_at": None,
            "state": "answering",
            "stream": True,
            "http_status": None,
            "error": None,
            "usage": {"prompt_tokens": 512, "completion_tokens": 180},
            "timings": {"predicted_per_second": 48.6, "prompt_ms": 420.0, "decode_ms": 3700.0, "generated": 180},
            "wallclock_s": None,
            "first_token_s": 0.45,
        },
        {
            "id": "req-002",
            "path": "/v1/messages",
            "model": "claude-haiku-5.5",
            "started_at": now - 60.0,
            "finished_at": now - 54.0,
            "state": "finished",
            "stream": False,
            "http_status": 200,
            "error": None,
            "usage": {"prompt_tokens": 1024, "completion_tokens": 256},
            "timings": {"predicted_per_second": 52.1, "prompt_ms": 610.0, "decode_ms": 4915.0, "generated": 256},
            "wallclock_s": 6.0,
            "first_token_s": 0.62,
        },
        {
            "id": "req-003",
            "path": "/v1/chat/completions",
            "model": "muse-glimmer",
            "started_at": now - 120.0,
            "finished_at": now - 119.5,
            "state": "error",
            "stream": False,
            "http_status": 400,
            "error": {"message": "Invalid max_tokens", "type": "invalid_request_error"},
            "usage": {},
            "timings": {},
            "wallclock_s": 0.5,
            "first_token_s": None,
        },
    ]
    return {"requests": reqs, "in_flight": 1, "capacity": 200}


def sample_monitor_detail(rid: str) -> dict[str, Any]:
    return {
        "id": rid,
        "path": "/v1/chat/completions",
        "model": "claude-haiku-5.5",
        "state": "finished",
        "started_at": time.time() - 30,
        "finished_at": time.time() - 24,
        "input": "Explain KV cache quantization in simple terms.",
        "output": "KV cache quantization stores past keys and values in fewer bits, such as INT8 or FP8, to save GPU memory.",
        "reasoning": "The user wants a simple explanation without heavy math.",
        "response": '{"id": "chatcmpl-1", "choices": [{"message": {"role": "assistant", "content": "..."}}]}',
        "tool_calls": [{"id": "call_1", "name": "get_docs", "arguments": '{"q": "kv"}'}],
        "tools": [],
        "usage": {"prompt_tokens": 512, "completion_tokens": 64},
        "timings": {"predicted_per_second": 50.2, "prompt_ms": 380.0, "decode_ms": 1274.0, "generated": 64},
        "wallclock_s": 2.0,
        "first_token_s": 0.42,
        "http_status": 200,
        "error": None,
    }


def sample_logs() -> list[dict[str, Any]]:
    now = time.time()
    return [
        {"id": 1, "t": now - 30, "src": "srv", "lvl": "info", "msg": "[server] listening on http://127.0.0.1:8080"},
        {"id": 2, "t": now - 20, "src": "eng", "lvl": "info", "msg": "INFO loaded experts 40x256 in 1800 ms"},
        {"id": 3, "t": now - 10, "src": "srv", "lvl": "warn", "msg": "warning: GPU 0 VRAM close to reserve"},
        {"id": 4, "t": now - 5, "src": "srv", "lvl": "err", "msg": "ERROR queue full refused request"},
    ]


class FakeClient:
    """Scriptable stand-in for BasaltClient recording calls."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8080) -> None:
        self.host = host
        self.port = port
        self.base_url = f"http://{host}:{port}"
        self.web_base_url = self.base_url
        self.fail_with: Exception | None = None
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.health_data: dict[str, Any] = {
            "service": "basalt",
            "status": "ok",
            "model": "claude-haiku-5.5",
            "max_context": 262144,
            "loaded": True,
            "loading": False,
            "percent": None,
            "images": True,
            "api_key": False,
        }
        self.status_data: dict[str, Any] = {"busy": True, "phase": "answering", "tokens_per_s": 48.6, "generated": 512}
        self.v1_status_data: dict[str, Any] = {"paused": False}
        self.models_data: list[dict[str, Any]] = sample_models()
        self.metrics_data: dict[str, Any] = sample_metrics()
        self.monitor_data: dict[str, Any] = sample_monitor()
        self.monitor_details: dict[str, dict[str, Any]] = {}
        self.logs_lines: list[dict[str, Any]] = sample_logs()
        self.config_text: str = '{"version": 2, "models": []}'
        self.config_revision: str = "rev-1"
        self.config_problems: list[dict[str, Any]] = []
        self.stream_state_frames: list[dict[str, Any]] = [self.metrics_data]
        self.stream_log_frames: list[dict[str, Any]] = [{"lines": self.logs_lines, "next": 4, "last": 4, "instance_id": "fake", "reset": False, "dropped": False}]
        self.closed = False

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))
        if self.fail_with is not None:
            raise self.fail_with

    def called(self, name: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        return [(a, k) for n, a, k in self.calls if n == name]

    def close(self) -> None:
        self.closed = True

    def health(self) -> dict[str, Any]:
        self._record("health")
        return self.health_data

    def status(self) -> dict[str, Any]:
        self._record("status")
        return self.status_data

    def v1_status(self) -> dict[str, Any]:
        self._record("v1_status")
        return self.v1_status_data

    def models(self) -> list[dict[str, Any]]:
        self._record("models")
        return self.models_data

    def props(self) -> dict[str, Any]:
        self._record("props")
        return {"default_generation_settings": {}}

    def slots(self) -> list[Any]:
        self._record("slots")
        return []

    def metrics(self, model: str | None = None) -> dict[str, Any]:
        self._record("metrics", model)
        return self.metrics_data

    def monitor(self, request_id: str | None = None) -> dict[str, Any]:
        self._record("monitor", request_id)
        if request_id is not None:
            return self.monitor_details.get(request_id) or sample_monitor_detail(request_id)
        return self.monitor_data

    def logs(self, after: int | None = None, limit: int = 300) -> dict[str, Any]:
        self._record("logs", after, limit)
        lines = [x for x in self.logs_lines if after is None or int(x.get("id", 0)) > int(after)]
        return {"lines": lines[-limit:], "last": self.logs_lines[-1]["id"] if self.logs_lines else 0}

    def config_read(self, revision: str | None = None) -> dict[str, Any]:
        self._record("config_read", revision)
        return {"revision": self.config_revision, "restart": False, "text": self.config_text, "why": ""}

    def config_check(self, text: str) -> dict[str, Any]:
        self._record("config_check", text)
        return {"problems": list(self.config_problems)}

    def config_save(self, text: str, revision: str | None = None) -> dict[str, Any]:
        self._record("config_save", text, revision)
        if revision is not None and revision != self.config_revision:
            raise ApiError("The config file changed since it was read", status=409, payload={"error": {"message": "conflict"}})
        self.config_text = text
        self.config_revision = f"rev-{len(self.config_text)}-{time.time():.0f}"
        return {"revision": self.config_revision, "restart": True}

    def load_model(self, model: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
        self._record("load_model", model, timeout=timeout)
        for m in self.models_data:
            m["status"] = {"value": "loaded" if model is None or m["id"] == model else "unloaded"}
        return {"status": "loaded", "model": model}

    def unload_model(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        self._record("unload_model", model, timeout=timeout)
        for m in self.models_data:
            if model is None or m["id"] == model:
                m["status"] = {"value": "unloaded"}
        return {"status": "unloaded"}

    def sleep(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        self._record("sleep", model, timeout=timeout)
        raise ApiError("sleep is not supported on Windows", status=501, payload={"error": {"message": "unsupported"}})

    def wake(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        self._record("wake", model, timeout=timeout)
        return {"status": "awake"}

    def pause(self, unload: bool = False) -> dict[str, Any]:
        self._record("pause", unload)
        return {"status": "paused"}

    def resume(self) -> dict[str, Any]:
        self._record("resume")
        return {"status": "awake"}

    def clear_cache(self, timeout: float = 15.0) -> dict[str, Any]:
        self._record("clear_cache", timeout=timeout)
        return {"status": "ok"}

    def set_vram_reserve(self, reserve_mib: int | None) -> dict[str, Any]:
        self._record("set_vram_reserve", reserve_mib)
        return {"status": "ok", "reserve_mib": reserve_mib}

    def trace(self) -> dict[str, Any]:
        self._record("trace")
        return {"status": "ok"}

    def answer_now(self, request_id: str | None = None, session_id: str | None = None) -> dict[str, Any]:
        self._record("answer_now", request_id, session_id)
        return {"object": "answer_now", "request_id": request_id, "state": "thinking"}

    def clear_monitor(self) -> dict[str, Any]:
        self._record("clear_monitor")
        remaining = len([r for r in self.monitor_data["requests"] if not r.get("finished_at")])
        self.monitor_data["requests"] = [r for r in self.monitor_data["requests"] if not r.get("finished_at")]
        return {"remaining": remaining}

    def iter_state_stream(self, stop_event=None, read_timeout: float = 20.0):
        self._record("iter_state_stream")
        for frame in self.stream_state_frames:
            if stop_event is not None and stop_event.is_set():
                break
            yield frame

    def iter_log_stream(self, after: int | None = None, limit: int = 300, stop_event=None, read_timeout: float = 20.0):
        self._record("iter_log_stream", after, limit)
        for frame in self.stream_log_frames:
            if stop_event is not None and stop_event.is_set():
                break
            yield frame


class FakeManagedInstance:
    def __init__(self, supervisor: FakeSupervisor, info: InstanceInfo) -> None:
        self.supervisor = supervisor
        self.info = info
        self._client = FakeClient(info.connect_host, info.port)
        self.snapshot_obj = RuntimeSnapshot(
            instance_id=info.instance_id,
            mode="runtime" if info.status != "stopped" else "stopped",
            status="Running" if info.status == "running" else "Stopped",
            phase="running" if info.status == "running" else "stopped",
            pid=info.pid,
            owned=info.owned,
            host=info.host,
            port=info.port,
            web_port=info.web_port or info.port,
            health=self._client.health_data if info.status != "stopped" else {},
            models=self._client.models_data,
            metrics=self._client.metrics_data if info.status != "stopped" else {},
            config_path=info.config_path or str(supervisor.root / "basalt_config.json"),
        )

    def client(self, timeout: float | None = None) -> FakeClient:
        return self._client

    def refresh(self) -> RuntimeSnapshot:
        running = self.info.status not in ("stopped", "exited")
        self.snapshot_obj.status = "Running" if running else "Stopped"
        self.snapshot_obj.mode = "runtime" if running else "stopped"
        self.snapshot_obj.phase = "running" if running else "stopped"
        self.snapshot_obj.pid = self.info.pid
        self.snapshot_obj.models = self._client.models_data if running else self.snapshot_obj.models
        self.snapshot_obj.metrics = self._client.metrics_data if running else self.snapshot_obj.metrics
        return self.snapshot_obj

    def snapshot(self) -> RuntimeSnapshot:
        return self.snapshot_obj

    def start(self, profile: EnvironmentProfile | None = None, mock: bool = False, detach: bool = False, timeout: float = 180.0) -> ActionResult:
        self.info.status = "running"
        self.info.pid = self.info.pid or 43210
        self.info.create_time = self.info.create_time or time.time()
        return ActionResult.success(message="Started (fake).")

    def stop(self, timeout: float = 30.0) -> ActionResult:
        self.info.status = "stopped"
        self.info.pid = None
        return ActionResult.success(message="Stopped (fake).")

    def restart(self, profile: EnvironmentProfile | None = None, mock: bool = False, timeout: float = 180.0) -> ActionResult:
        self.stop()
        return self.start(profile=profile, mock=mock, timeout=timeout)

    def read_startup_log_tail(self, max_lines: int = 200) -> list[str]:
        return ["[fake launcher log] basalt serve started", "mock engine ready"][-max_lines:]


class FakeSupervisor:
    def __init__(self, root: Path | str, data_dir: Path | str | None = None, api_key: str | None = None) -> None:
        self.root = Path(root)
        self.api_key = api_key
        default = InstanceInfo(
            instance_id="default",
            name="Default",
            root=str(self.root),
            port=8080,
            pid=43210,
            owned=True,
            status="running",
            config_path=str(self.root / "basalt_config.json"),
            profile_id="imported-current-config",
        )
        self._items: dict[str, FakeManagedInstance] = {"default": FakeManagedInstance(self, default)}
        self.list_calls = 0

    def close(self) -> None:
        pass

    def set_root(self, root: Path | str) -> None:
        self.root = Path(root)

    def list_instances(self) -> list[InstanceInfo]:
        self.list_calls += 1
        return [m.info for m in self._items.values()]

    def get_instance(self, instance_id: str | None = None) -> FakeManagedInstance:
        key = instance_id or next(iter(self._items))
        if key not in self._items:
            info = InstanceInfo(instance_id=key, name=key, root=str(self.root), port=8081)
            self._items[key] = FakeManagedInstance(self, info)
        return self._items[key]

    def create_instance(self, name: str, profile: EnvironmentProfile | None = None, port: int | None = None, instance_id: str | None = None, config_path: Path | str | None = None) -> FakeManagedInstance:
        iid = instance_id or name.lower().replace(" ", "-")
        info = InstanceInfo(instance_id=iid, name=name, root=str(self.root), port=port or (profile.port if profile else 8081), profile_id=profile.id if profile else "", config_path=str(config_path or ""))
        self._items[iid] = FakeManagedInstance(self, info)
        return self._items[iid]

    def remove_instance(self, instance_id: str) -> ActionResult:
        self._items.pop(instance_id, None)
        return ActionResult.success()

    def start_instance(self, instance_id: str | None = None, profile: EnvironmentProfile | None = None, port: int | None = None, mock: bool = False, detach: bool = False, timeout: float = 180.0) -> ActionResult:
        inst = self.get_instance(instance_id)
        if port is not None:
            inst.info.port = port
        return inst.start(profile=profile, mock=mock, detach=detach, timeout=timeout)

    def stop_instance(self, instance_id: str | None = None, timeout: float = 30.0) -> ActionResult:
        return self.get_instance(instance_id).stop(timeout=timeout)

    def stop_all(self, timeout: float = 30.0) -> dict[str, ActionResult]:
        return {k: m.stop() for k, m in self._items.items()}

    def snapshot(self, instance_id: str | None = None) -> RuntimeSnapshot:
        return self.get_instance(instance_id).refresh()

    def discover_external(self) -> list[InstanceInfo]:
        return []

    def attach_existing(self, instance_id: str | None = None) -> bool:
        return True

    def client_for(self, instance_id: str, timeout: float | None = None) -> FakeClient:
        return self.get_instance(instance_id).client(timeout=timeout)


class FakeAppContext:
    """In-memory AppContext with real catalogs and a temp-dir ProfileStore."""

    def __init__(self, root: Path | str | None = None) -> None:
        default_root = Path("E:/Text_Generation/basalt-v0.11.0-windows-x64")
        self.root = Path(root) if root is not None else (default_root if default_root.is_dir() else Path.cwd())
        self.api_key: str | None = None
        self.supervisor = FakeSupervisor(self.root)
        self.current_instance_id: str | None = "default"
        self._tmp = Path(tempfile.mkdtemp(prefix="basalt-launcher-testctx-"))
        self.profile_store = ProfileStore(directory=self._tmp / "profiles")
        self.notifications: list[str] = []
        self.copied_texts: list[str] = []
        self.opened_urls: list[str] = []
        self.instance_switches: list[str | None] = []
        self.root_switches: list[Path] = []
        self._families: dict[str, Any] = {}
        self._flags: dict[str, Any] = {}

    def current_client(self, timeout: float | None = None) -> FakeClient:
        return self.supervisor.get_instance(self.current_instance_id).client(timeout=timeout)

    def client_for(self, instance_id: str, timeout: float | None = None) -> FakeClient:
        return self.supervisor.get_instance(instance_id).client(timeout=timeout)

    def family_catalog_for(self, root: Path | str | None = None):
        from basalt_launcher.model_family import ModelFamilyCatalog

        key = str(root or self.root)
        if key not in self._families:
            self._families[key] = ModelFamilyCatalog(key)
        return self._families[key]

    def flag_catalog_for(self, root: Path | str | None = None):
        from basalt_launcher.flags_catalog import FlagCatalog

        key = str(root or self.root)
        if key not in self._flags:
            self._flags[key] = FlagCatalog(key)
        return self._flags[key]

    def switch_instance(self, instance_id: str | None) -> None:
        self.current_instance_id = instance_id
        self.instance_switches.append(instance_id)

    def switch_root(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root_switches.append(self.root)

    def copy_text(self, text: str) -> None:
        self.copied_texts.append(text)

    def notify_info(self, message: str) -> None:
        self.notifications.append(message)

    def open_url(self, url: str) -> None:
        self.opened_urls.append(url)


class HostApp(App):
    """Minimal App hosting one view widget with FakeAppContext delegation."""

    CSS = load_global_css()

    def __init__(self, view: Widget | Callable[[], Widget], context: FakeAppContext | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._view_factory = view if callable(view) and not isinstance(view, Widget) else None
        self._view_instance = None if self._view_factory is not None else view  # type: ignore[assignment]
        self.context = context or FakeAppContext()
        self.animation_level = "none"
        register_themes(self)

    def compose(self) -> ComposeResult:
        view = self._view_factory() if self._view_factory is not None else self._view_instance
        yield view

    @property
    def supervisor(self) -> Any:
        return self.context.supervisor

    @supervisor.setter
    def supervisor(self, value: Any) -> None:
        self.context.supervisor = value

    @property
    def current_instance_id(self) -> str | None:
        return self.context.current_instance_id

    @current_instance_id.setter
    def current_instance_id(self, value: str | None) -> None:
        self.context.current_instance_id = value

    @property
    def root(self) -> Path:  # type: ignore[override]
        return self.context.root

    @root.setter
    def root(self, value: Path | str) -> None:
        self.context.root = Path(value)

    @property
    def api_key(self) -> str | None:
        return self.context.api_key

    @api_key.setter
    def api_key(self, value: str | None) -> None:
        self.context.api_key = value

    @property
    def profile_store(self) -> ProfileStore:
        return self.context.profile_store

    def current_client(self, timeout: float | None = None):
        return self.context.current_client(timeout)

    def client_for(self, instance_id: str, timeout: float | None = None):
        return self.context.client_for(instance_id, timeout)

    def family_catalog_for(self, root: Path | str | None = None):
        return self.context.family_catalog_for(root)

    def flag_catalog_for(self, root: Path | str | None = None):
        return self.context.flag_catalog_for(root)

    def switch_instance(self, instance_id: str | None) -> None:
        self.context.switch_instance(instance_id)

    def switch_root(self, root: Path | str) -> None:
        self.context.switch_root(root)

    def copy_text(self, text: str) -> None:
        self.context.copy_text(text)

    def notify_info(self, message: str) -> None:
        self.context.notify_info(message)
        try:
            self.notify(message, timeout=2)
        except Exception:
            pass

    def open_url(self, url: str) -> None:
        self.context.open_url(url)
