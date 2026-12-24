"""In-memory fakes and a lightweight host App for Pilot tests of views.

Usage in tests:
    from basalt_launcher.testing import FakeAppContext, HostApp
    ctx = FakeAppContext()
    view = MyView()
    async with HostApp(view, context=ctx).run_test(size=(120, 35)) as pilot:
        await pilot.pause()

FakeClient instances share a per-instance state bus, so calls made on private clients
obtained via new_client() are also visible through ctx.current_client().called(...).
"""

from __future__ import annotations

import json
import shutil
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

BUS_FIELDS = {
    "fail_with",
    "health_data",
    "status_data",
    "v1_status_data",
    "models_data",
    "metrics_data",
    "monitor_data",
    "monitor_details",
    "logs_lines",
    "config_text",
    "config_revision",
    "config_problems",
    "config_file_path",
    "stream_state_frames",
    "stream_log_frames",
}


def sample_models() -> list[dict[str, Any]]:
    return [
        {
            "id": "claude-haiku-5.5",
            "object": "model",
            "owned_by": "basalt",
            "status": {"value": "loaded"},
            "asleep": False,
            "context_length": 8192,
            "meta": {"n_ctx": 8192},
            "kv": {"supported": ["fp16", "int8", "nvfp4", "k8v4", "k8v5"], "default": "fp16", "experimental": []},
            "reasoning": {"supported_efforts": ["xhigh", "high", "low", "none"], "default_effort": "high"},
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "running": 0,
            "queued": 0,
        },
        {
            "id": "claude-haiku-5.5-abliterated",
            "object": "model",
            "owned_by": "basalt",
            "status": {"value": "unloaded"},
            "asleep": False,
            "context_length": 8192,
            "meta": {"n_ctx": 8192},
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
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "running": 0,
            "queued": 0,
        },
    ]


def sample_metrics() -> dict[str, Any]:
    gib = 1024 ** 3
    return {
        "engine": {
            "model": "claude-haiku-5.5",
            "max_context": 8192,
            "ram_experts_mib": 9216,
            "spill": {"vram": 0.85, "ram": 0.15, "ssd": 0.0},
            "kv_format": "int8",
        },
        "live": {
            "state": "idle",
            "tok_s": None,
            "prompt_tokens": None,
            "generated": None,
            "elapsed_s": None,
            "queued": 0,
            "slots": {"total": 1, "active": 0, "queue_depth": 0},
            "kv": {"used_tokens": 0, "capacity_tokens": 8192},
            "load": None,
            "preempted": 0,
        },
        "requests": [
            {
                "id": "r_0003",
                "model": "claude-haiku-5.5",
                "decode_tok_s": 279.0,
                "ttft_s": 0.3,
                "prompt_tokens": 56,
                "reused": 0,
                "output_tokens": 4096,
                "hit_rate": 0.92,
                "pcie_share": 0.18,
                "drafts_offered": 3000,
                "drafts_accepted": 1800,
            }
        ],
        "best": {"decode": {"tok_s": 395.2, "time": time.time(), "output_tokens": 4096}},
        "started": int(time.time()) - 600,
        "totals": {
            "since": int(time.time()) - 600,
            "requests": 4,
            "prompt": 200,
            "reused": 60,
            "written": 7577,
            "prompt_ms": 500.0,
            "decode_ms": 12000.0,
            "cost_input_per_million": 0,
            "cost_output_per_million": 0,
            "cost_usd": 0.0,
        },
        "hardware": {
            "gpus": [
                {
                    "index": 0,
                    "util": 2,
                    "mem_used": int(14.8 * gib),
                    "mem_total": int(15.9 * gib),
                    "temp": 41,
                    "power": 41.9,
                    "vram_parts": {"experts": int(10.0 * gib), "kv": int(0.05 * gib), "other": int(4.75 * gib)},
                }
            ],
            "ram_used": int(18 * gib),
            "ram_total": int(31 * gib),
        },
        "hardware_static": {
            "gpus": [{"index": 0, "name": "NVIDIA GeForce RTX 5080", "bus": "0000:01:00.0"}],
            "driver": "621.47",
            "cuda": "13.5",
            "cpu_name": "AMD Ryzen 7",
        },
        "history": {"tok_s": [210.0, 250.0, 230.0, 270.0, 290.0, 279.0]},
    }


def sample_monitor() -> dict[str, Any]:
    now = time.time()
    reqs = [
        {
            "id": "req-001",
            "path": "/v1/chat/completions",
            "model": "claude-haiku-5.5",
            "started_at": now - 2.0,
            "finished_at": None,
            "state": "generating",
            "stream": True,
            "http_status": None,
            "error": None,
            "usage": {"prompt_tokens": 512, "completion_tokens": 180},
            "timings": {"predicted_per_second": 240.6, "prompt_ms": 420.0, "prompt_per_second": 500.0, "decode_ms": 750.0, "predicted_n": 180, "cache_n": 100, "prompt_n": 412, "draft_n": 200, "draft_n_accepted": 130},
            "wallclock_s": None,
            "first_token_s": 0.45,
        },
        {
            "id": "req-002",
            "path": "/v1/messages",
            "model": "claude-haiku-5.5",
            "started_at": now - 60.0,
            "finished_at": now - 54.0,
            "state": "completed",
            "stream": False,
            "http_status": 200,
            "error": None,
            "usage": {"prompt_tokens": 1024, "completion_tokens": 256},
            "timings": {"predicted_per_second": 252.1, "prompt_ms": 610.0, "prompt_per_second": 600.0, "decode_ms": 1015.0, "generated": 256, "predicted_n": 256, "cache_n": 512, "prompt_n": 512, "draft_n": 280, "draft_n_accepted": 190},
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
    body = {
        "model": "claude-haiku-5.5",
        "messages": [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Explain KV cache quantization in simple terms."},
        ],
        "max_tokens": 512,
        "reasoning_effort": "high",
    }
    return {
        "id": rid,
        "path": "/v1/chat/completions",
        "model": "claude-haiku-5.5",
        "state": "completed",
        "started_at": time.time() - 30,
        "finished_at": time.time() - 28,
        "input": json.dumps(body, indent=2),
        "output": "KV cache quantization stores past keys and values in fewer bits to save GPU memory.",
        "reasoning": "Keep the explanation simple and concrete.",
        "response": '{"id": "chatcmpl-1", "choices": [{"message": {"role": "assistant", "content": "..."}}]}',
        "tool_calls": [{"id": "call_1", "name": "get_docs", "arguments": '{"q": "kv"}'}],
        "tools": [{"type": "function", "function": {"name": "get_docs", "description": "Search docs"}}],
        "usage": {"prompt_tokens": 512, "completion_tokens": 64, "completion_tokens_details": {"reasoning_tokens": 20}},
        "timings": {"predicted_per_second": 250.2, "prompt_ms": 380.0, "prompt_per_second": 1100.0, "decode_ms": 260.0, "predicted_n": 64, "cache_n": 100, "draft_n": 70, "draft_n_accepted": 45},
        "wallclock_s": 1.6,
        "first_token_s": 0.42,
        "http_status": 200,
        "error": None,
        "input_truncated": False,
    }


def sample_logs() -> list[dict[str, Any]]:
    now = time.time()
    return [
        {"id": 1, "t": now - 30, "src": "srv", "lvl": "info", "msg": "legend   pp=prompt read  tg=generation  c=cached"},
        {"id": 2, "t": now - 28, "src": "srv", "lvl": "info", "msg": "ready    http://127.0.0.1:8080/v1  openai+anthropic"},
        {"id": 3, "t": now - 20, "src": "eng", "lvl": "info", "msg": "12-24 basalt load: weights 16041586352 22797491536"},
        {"id": 4, "t": now - 20, "src": "eng", "lvl": "info", "msg": "12-24 basalt load: weights 16041586352 22797491536"},
        {"id": 5, "t": now - 10, "src": "srv", "lvl": "warn", "msg": "GPU 0 VRAM close to reserve"},
        {"id": 6, "t": now - 5, "src": "srv", "lvl": "err", "msg": "queue full refused request"},
    ]


class _FakeBus:
    def __init__(self, config_file: str) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.fail_with: Exception | None = None
        self.health_data: dict[str, Any] = {
            "service": "basalt",
            "status": "ok",
            "model": "claude-haiku-5.5",
            "max_context": 8192,
            "loaded": True,
            "loading": False,
            "percent": None,
            "images": False,
            "api_key": False,
            "swap": None,
        }
        self.status_data: dict[str, Any] = {"busy": False, "phase": None, "tokens_per_s": None, "generated": 0}
        self.v1_status_data: dict[str, Any] = {"paused": False}
        self.models_data: list[dict[str, Any]] = sample_models()
        self.metrics_data: dict[str, Any] = sample_metrics()
        self.monitor_data: dict[str, Any] = sample_monitor()
        self.monitor_details: dict[str, dict[str, Any]] = {}
        self.logs_lines: list[dict[str, Any]] = sample_logs()
        self.config_text: str = '{"version": 2, "server": {"port": 8080}, "models": [{"model": "C:/m/qwen.basalt", "alias": "claude-haiku-5.5", "kv": "int8"}]}'
        self.config_revision: str = "rev-1"
        self.config_problems: list[dict[str, Any]] = []
        self.config_file_path: str = config_file
        self.stream_state_frames: list[dict[str, Any]] = [self.metrics_data]
        self.stream_log_frames: list[dict[str, Any]] = [
            {"lines": self.logs_lines, "next": 6, "last": 6, "instance_id": "fake", "reset": False, "dropped": False}
        ]


class FakeClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 8080, bus: _FakeBus | None = None, config_file: str = "") -> None:
        object.__setattr__(self, "_bus", bus or _FakeBus(config_file))
        object.__setattr__(self, "_closed", False)
        self.host = host
        self.port = port
        self.base_url = f"http://{host}:{port}"
        self.web_base_url = self.base_url
        self.client_timeout = 2.0

    def __getattr__(self, name: str) -> Any:
        if name in BUS_FIELDS:
            return getattr(self.__dict__["_bus"], name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in BUS_FIELDS and "_bus" in self.__dict__:
            setattr(self.__dict__["_bus"], name, value)
        else:
            object.__setattr__(self, name, value)

    @property
    def closed(self) -> bool:
        return self.__dict__["_closed"]

    @property
    def calls(self) -> list[tuple[str, tuple[Any, ...], dict[str, Any]]]:
        return self._bus.calls

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        if self._closed:
            # Only private closed clients may not be reused; shared poller client is never closed by others.
            pass
        self._bus.calls.append((name, args, kwargs))
        if self._bus.fail_with is not None:
            raise self._bus.fail_with

    def called(self, name: str) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
        return [(a, k) for n, a, k in self._bus.calls if n == name]

    def close(self) -> None:
        object.__setattr__(self, "_closed", True)

    def health(self, timeout: float | None = None) -> dict[str, Any]:
        self._record("health", timeout=timeout)
        return self._bus.health_data

    def status(self, timeout: float | None = None) -> dict[str, Any]:
        self._record("status", timeout=timeout)
        return self._bus.status_data

    def v1_status(self, timeout: float | None = None) -> dict[str, Any]:
        self._record("v1_status", timeout=timeout)
        return self._bus.v1_status_data

    def models(self, timeout: float | None = None) -> list[dict[str, Any]]:
        self._record("models", timeout=timeout)
        return self._bus.models_data

    def props(self, timeout: float | None = None) -> dict[str, Any]:
        self._record("props", timeout=timeout)
        return {"default_generation_settings": {"temperature": 1.0, "top_p": 0.95, "top_k": 20}, "total_slots": 1}

    def slots(self, timeout: float | None = None) -> list[Any]:
        self._record("slots", timeout=timeout)
        return []

    def metrics(self, model: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        self._record("metrics", model, timeout=timeout)
        return self._bus.metrics_data

    def monitor(self, request_id: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        self._record("monitor", request_id, timeout=timeout)
        if request_id is not None:
            return self._bus.monitor_details.get(request_id) or sample_monitor_detail(request_id)
        return self._bus.monitor_data

    def logs(self, after: int | None = None, limit: int = 300, timeout: float | None = None) -> dict[str, Any]:
        self._record("logs", after, limit, timeout=timeout)
        lines = [x for x in self._bus.logs_lines if after is None or int(x.get("id", 0)) > int(after)]
        return {"lines": lines[-limit:], "last": self._bus.logs_lines[-1]["id"] if self._bus.logs_lines else 0}

    def config_read(self, revision: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        self._record("config_read", revision, timeout=timeout)
        return {"revision": self._bus.config_revision, "restart": False, "text": self._bus.config_text, "why": "", "file": self._bus.config_file_path}

    def config_check(self, text: str) -> dict[str, Any]:
        self._record("config_check", text)
        return {"problems": list(self._bus.config_problems)}

    def config_save(self, text: str, revision: str | None = None) -> dict[str, Any]:
        self._record("config_save", text, revision)
        if revision is not None and revision != self._bus.config_revision:
            raise ApiError("The config file changed since it was read", status=409, payload={"error": {"message": "conflict"}})
        self._bus.config_text = text
        self._bus.config_revision = f"rev-{len(self._bus.config_text)}"
        return {"revision": self._bus.config_revision, "restart": True}

    def load_model(self, model: str | None = None, timeout: float = 300.0) -> dict[str, Any]:
        self._record("load_model", model, timeout=timeout)
        self._bus.health_data["loaded"] = True
        self._bus.health_data["loading"] = False
        for m in self._bus.models_data:
            m["status"] = {"value": "loaded" if model is None or m["id"] == model else m.get("status", {}).get("value", "unloaded")}
        return {"status": "loaded"}

    def unload_model(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        self._record("unload_model", model, timeout=timeout)
        for m in self._bus.models_data:
            if model is None or m["id"] == model:
                m["status"] = {"value": "unloaded"}
        self._bus.health_data["loaded"] = False
        return {"status": "unloaded"}

    def sleep(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        self._record("sleep", model, timeout=timeout)
        raise ApiError("sleep is not supported on this platform", status=501, payload={"error": {"message": "unsupported"}})

    def wake(self, model: str | None = None, timeout: float = 120.0) -> dict[str, Any]:
        self._record("wake", model, timeout=timeout)
        return {"status": "awake"}

    def pause(self, unload: bool = False) -> dict[str, Any]:
        self._record("pause", unload)
        self._bus.health_data["paused"] = True
        return {"status": "paused"}

    def resume(self) -> dict[str, Any]:
        self._record("resume")
        self._bus.health_data["paused"] = False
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
        return {"object": "answer_now", "request_id": "chatcmpl-fake", "state": "thinking"}

    def clear_monitor(self) -> dict[str, Any]:
        self._record("clear_monitor")
        remaining = len([r for r in self._bus.monitor_data["requests"] if not r.get("finished_at")])
        self._bus.monitor_data["requests"] = [r for r in self._bus.monitor_data["requests"] if not r.get("finished_at")]
        return {"remaining": remaining}

    def iter_state_stream(self, stop_event=None, read_timeout: float = 20.0):
        self._record("iter_state_stream")
        for frame in self._bus.stream_state_frames:
            if stop_event is not None and stop_event.is_set():
                break
            yield frame

    def iter_log_stream(self, after: int | None = None, limit: int = 300, stop_event=None, read_timeout: float = 20.0):
        self._record("iter_log_stream", after, limit)
        for frame in self._bus.stream_log_frames:
            if stop_event is not None and stop_event.is_set():
                break
            yield frame


class FakeManagedInstance:
    def __init__(self, supervisor: FakeSupervisor, info: InstanceInfo) -> None:
        self.supervisor = supervisor
        self.info = info
        cfg_file = str(Path(supervisor._tmp_root) / f"{info.instance_id}-config.json")
        Path(cfg_file).write_text(
            json.dumps({
                "version": 2,
                "server": {"port": info.port, "host": info.host},
                "engine": {},
                "models": [
                    {"model": "C:/models/Qwen4-35B-A3B/Qwen4-35B-A3B-NVFP4.basalt", "alias": "claude-haiku-5.5", "kv": "int8", "gpu": "0"},
                    {"model": "C:/models/Qwen4-35B-A3B/Qwen4-35B-A3B-abliterated-NVFP4.basalt", "alias": "claude-haiku-5.5-abliterated", "kv": "int8", "gpu": "0"},
                ],
            }, indent=2),
            encoding="utf-8",
        )
        info.config_path = cfg_file
        self._client = FakeClient(info.connect_host, info.port, config_file=cfg_file)
        running = info.status != "stopped"
        self.snapshot_obj = RuntimeSnapshot(
            instance_id=info.instance_id,
            mode="runtime" if running else "stopped",
            status="Running" if running else "Stopped",
            phase="running" if running else "stopped",
            port_state="Basalt" if running else "Free",
            pid=info.pid if running else None,
            owned=info.owned if running else False,
            host=info.host,
            port=info.port,
            web_port=info.web_port or info.port,
            health=self._client.health_data if running else {},
            models=self._client.models_data,
            metrics=self._client.metrics_data if running else {},
            config_path=cfg_file,
            profile_name=info.profile_id,
        )

    def client(self, timeout: float | None = None) -> FakeClient:
        return self._client

    def new_client(self, timeout: float | None = None) -> FakeClient:
        c = FakeClient(self.info.connect_host, self.info.port, bus=self._client._bus, config_file=self.info.config_path)
        c.client_timeout = timeout or 5.0
        return c

    def refresh(self) -> RuntimeSnapshot:
        running = self.info.status not in ("stopped", "exited")
        self.snapshot_obj.status = "Running" if running else "Stopped"
        self.snapshot_obj.mode = "runtime" if running else "stopped"
        self.snapshot_obj.phase = "running" if running else "stopped"
        self.snapshot_obj.port_state = "Basalt" if running else "Free"
        self.snapshot_obj.pid = self.info.pid if running else None
        self.snapshot_obj.models = self._client.models_data if running else self.snapshot_obj.models
        self.snapshot_obj.metrics = self._client.metrics_data if running else self.snapshot_obj.metrics
        return self.snapshot_obj

    def snapshot(self) -> RuntimeSnapshot:
        return self.snapshot_obj

    def start(self, profile: EnvironmentProfile | None = None, mock: bool = False, detach: bool = False, timeout: float = 180.0) -> ActionResult:
        self.info.status = "running"
        self.info.pid = self.info.pid or 43210
        self.info.create_time = self.info.create_time or time.time()
        self._client.health_data["loaded"] = not (profile.lazy if profile and profile.lazy is not None else False)
        self._client.health_data["status"] = "ok"
        return ActionResult.success(message="Started (fake).")

    def stop(self, timeout: float = 30.0) -> ActionResult:
        self.info.status = "stopped"
        self.info.pid = None
        self._client.health_data["loaded"] = False
        return ActionResult.success(message="Stopped (fake).")

    def restart(self, profile: EnvironmentProfile | None = None, mock: bool = False, timeout: float = 180.0) -> ActionResult:
        self.stop()
        return self.start(profile=profile, mock=mock, timeout=timeout)

    def read_startup_log_tail(self, max_lines: int = 200) -> list[str]:
        return ["[server] ready    http://127.0.0.1:8080/v1  openai+anthropic", "[server] weights  loaded fake model"][-max_lines:]


class FakeSupervisor:
    def __init__(self, root: Path | str, data_dir: Path | str | None = None, api_key: str | None = None) -> None:
        self.root = Path(root)
        self.api_key = api_key
        self._tmp_root = Path(data_dir) if data_dir is not None else Path(tempfile.mkdtemp(prefix="fake-sup-"))
        self._tmp_root.mkdir(parents=True, exist_ok=True)
        self._owns_tmp = data_dir is None
        default = InstanceInfo(
            instance_id="default",
            name="Default",
            root=str(self.root),
            port=8080,
            pid=43210,
            owned=True,
            status="running",
            config_path="",
        )
        self._items: dict[str, FakeManagedInstance] = {"default": FakeManagedInstance(self, default)}
        self.list_calls = 0

    def close(self) -> None:
        if self._owns_tmp:
            shutil.rmtree(self._tmp_root, ignore_errors=True)

    def set_root(self, root: Path | str) -> None:
        self.root = Path(root)

    def list_instances(self) -> list[InstanceInfo]:
        self.list_calls += 1
        return [m.info for m in self._items.values()]

    def get_instance(self, instance_id: str | None = None) -> FakeManagedInstance:
        key = instance_id or "default"
        if key not in self._items:
            info = InstanceInfo(instance_id=key, name=key, root=str(self.root), port=8081, status="stopped")
            self._items[key] = FakeManagedInstance(self, info)
        return self._items[key]

    def create_instance(self, name: str, profile: EnvironmentProfile | None = None, port: int | None = None, instance_id: str | None = None, config_path: Path | str | None = None) -> FakeManagedInstance:
        iid = instance_id or name.lower().replace(" ", "-")
        info = InstanceInfo(instance_id=iid, name=name, root=str(self.root), port=port or (profile.port if profile else 8081), profile_id=profile.id if profile else "", config_path=str(config_path or ""), status="stopped")
        inst = FakeManagedInstance(self, info)
        self._items[iid] = inst
        return inst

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

    def new_client(self, instance_id: str | None = None, timeout: float | None = None) -> FakeClient:
        return self.get_instance(instance_id).new_client(timeout=timeout)

    def client_for(self, instance_id: str, timeout: float | None = None) -> FakeClient:
        return self.get_instance(instance_id).client(timeout=timeout)

    def discover_external(self) -> list[InstanceInfo]:
        return []

    def attach_existing(self, instance_id: str | None = None) -> bool:
        return True


class FakeAppContext:
    def __init__(self, root: Path | str | None = None) -> None:
        from basalt_launcher import paths as launcher_paths

        default_root = launcher_paths.resolve_basalt_root(use_saved=False) or Path.cwd()
        self.root = Path(root) if root is not None else default_root
        self.api_key: str | None = None
        self._tmp = Path(tempfile.mkdtemp(prefix="basalt-launcher-testctx-"))
        self.supervisor = FakeSupervisor(self.root, data_dir=self._tmp / "sup")
        self.current_instance_id: str | None = "default"
        self.profile_store = ProfileStore(directory=self._tmp / "profiles")
        self.notifications: list[str] = []
        self.copied_texts: list[str] = []
        self.opened_urls: list[str] = []
        self.instance_switches: list[str | None] = []
        self.root_switches: list[Path] = []
        self.prompt_lab_calls: int = 0
        self.benchmark_calls: int = 0
        self._families: dict[str, Any] = {}
        self._flags: dict[str, Any] = {}

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    def __del__(self) -> None:
        try:
            shutil.rmtree(self._tmp, ignore_errors=True)
        except Exception:
            pass

    def current_client(self, timeout: float | None = None) -> FakeClient:
        return self.supervisor.get_instance(self.current_instance_id).client(timeout=timeout)

    def client_for(self, instance_id: str, timeout: float | None = None) -> FakeClient:
        return self.supervisor.get_instance(instance_id).client(timeout=timeout)

    def new_client(self, instance_id: str | None = None, timeout: float | None = None) -> FakeClient:
        return self.supervisor.new_client(instance_id, timeout=timeout)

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
        self.notifications.append(str(message))

    def open_url(self, url: str) -> None:
        self.opened_urls.append(url)

    def open_prompt_lab(self) -> None:
        self.prompt_lab_calls += 1

    def open_benchmark(self) -> None:
        self.benchmark_calls += 1


class HostApp(App):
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

    def on_shutdown(self) -> None:
        try:
            self.context.close()
        except Exception:
            pass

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

    def new_client(self, instance_id: str | None = None, timeout: float | None = None):
        return self.context.new_client(instance_id, timeout)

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

    def open_url(self, url: str) -> None:
        self.context.open_url(url)

    def open_prompt_lab(self) -> None:
        self.context.open_prompt_lab()

    def open_benchmark(self) -> None:
        self.context.open_benchmark()
