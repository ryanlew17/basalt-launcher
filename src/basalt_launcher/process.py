"""Multi-instance process supervision and discovery. Implemented by Agent A4.

Safety invariants (ported and generalized from Basalt's basalt_console.py):
- Never signal the controller's own PID or any ancestor PID.
- Verify PID identity via psutil.Process.create_time() to guard against PID reuse.
- Only send CTRL_BREAK_EVENT to processes started by us with CREATE_NEW_PROCESS_GROUP.
- Stop escalation: CTRL_BREAK (owned only, up to 5s) -> terminate (5s) -> kill (2s), then
  confirm Basalt health endpoint stops responding (up to 5s).
- Only stop/attach processes verified to be Basalt (name == basalt.exe OR cmdline contains
  serve.server / serve/server.py) AND whose /health JSON reports service == "basalt".
- Instances run independently: stopping instance A never touches instance B's process tree.
"""

from __future__ import annotations

import copy
import errno
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import psutil

from basalt_launcher import config_io, paths, profiles
from basalt_launcher.api import BasaltClient
from basalt_launcher.flags_catalog import normalize_adapter_paths
from basalt_launcher.types import (
    ActionResult,
    ApiError,
    ConfigError,
    EnvironmentProfile,
    InstanceInfo,
    RuntimeSnapshot,
)

_PHASE_STATUS_LABELS = {
    "running": "Running",
    "idle": "Ready (unloaded)",
    "loading": "Loading",
    "starting": "Starting",
}


def probe_port(host: str, port: int) -> tuple[bool, str]:
    """Bind-test TCP port using SO_EXCLUSIVEADDRUSE on Windows (port free -> (True, ...))."""
    bind_host = (host or "").strip()
    if bind_host in ("", "*"):
        bind_host = "0.0.0.0"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((bind_host, int(port)))
        except OSError as exc:
            if exc.errno in {errno.EADDRINUSE, 10048}:
                return False, f"Port {port} is occupied."
            return False, f"Cannot inspect port {port}: {exc}"
    return True, f"Port {port} is free."


def is_basalt_process(process: psutil.Process) -> bool:
    try:
        name = (process.name() or "").lower()
        if name in ("basalt.exe", "basalt"):
            return True
        words = [str(word).replace("\\", "/").lower() for word in process.cmdline()]
    except (psutil.Error, OSError):
        return False
    return any(
        word == "serve.server"
        or word == "serve/server.py"
        or word.endswith("/serve/server.py")
        or word.endswith("/bin/basalt")
        or word.endswith("/bin/basalt.exe")
        for word in words
    )


def _cmdline_words(process: psutil.Process) -> list[str]:
    try:
        return [str(w).replace("\\", "/").lower() for w in process.cmdline()]
    except (psutil.Error, OSError):
        return []


def find_basalt_listener(host: str, port: int) -> tuple[psutil.Process | None, str | None]:
    """Return (verified Basalt process or None, error message or None)."""
    try:
        connections = psutil.net_connections(kind="tcp")
    except (psutil.Error, OSError) as exc:
        return None, f"Cannot identify the listener process: {exc}"

    h = (host or "").strip().strip("[]")
    wildcards = {"0.0.0.0", "::", "*", ""}
    matches: list[psutil.Process] = []
    for connection in connections:
        listening = connection.status == psutil.CONN_LISTEN or (
            os.name == "nt" and connection.status == psutil.CONN_NONE and not connection.raddr
        )
        laddr = connection.laddr
        if not listening or not laddr:
            continue
        lport = getattr(laddr, "port", laddr[1] if len(laddr) > 1 else None)
        lip = str(getattr(laddr, "ip", laddr[0]))
        if lport != int(port) or not connection.pid:
            continue
        if not (
            h in wildcards
            or lip in {"0.0.0.0", "::"}
            or (h == "localhost" and lip in {"127.0.0.1", "::1"})
            or lip == h
        ):
            continue
        try:
            proc = psutil.Process(connection.pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if is_basalt_process(proc):
            return proc, None
        words = _cmdline_words(proc)
        if any(w == "serve.server" or w.endswith("serve/server.py") for w in words):
            return proc, None
        matches.append(proc)

    if matches:
        first = matches[0]
        try:
            pname = first.name()
        except (psutil.Error, OSError):
            pname = "unknown"
        return None, f"Port {port} is occupied by a non-Basalt process (PID {first.pid}, {pname})."
    return None, f"Port {port} has no listener."


def parse_cmdline_options(cmdline: list[str] | tuple[str, ...]) -> dict[str, str]:
    """Extract '--flag value' and '--flag=value' options into a dict (last occurrence wins).

    Flags without following value (or next token starts with '--') map to "".
    """
    out: dict[str, str] = {}
    tokens = list(cmdline)
    i = 0
    while i < len(tokens):
        tok = str(tokens[i])
        if tok.startswith("--"):
            body = tok[2:]
            if "=" in body:
                key, value = body.split("=", 1)
                out[key] = value
            else:
                if i + 1 < len(tokens) and not str(tokens[i + 1]).startswith("--"):
                    out[body] = str(tokens[i + 1])
                    i += 1
                else:
                    out[body] = ""
        i += 1
    return out


def health_phase(health: dict[str, Any]) -> str | None:
    """Map /health JSON to phase in {"loading", "starting", "running", "idle"} or None if not Basalt."""
    if not isinstance(health, dict) or health.get("service") != "basalt":
        return None
    if health.get("loading") or health.get("status") == "loading":
        return "loading"
    if health.get("status") == "starting":
        return "starting"
    if health.get("status") == "ok":
        return "running" if health.get("loaded") is True else "idle"
    return "starting"


def _strip_json_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    quote = ""
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                in_str = False
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = True
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] not in "\r\n":
                out.append(" ")
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.extend("  ")
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                out.append("\n" if text[i] == "\n" else " ")
                i += 1
            if i + 1 < n:
                out.extend("  ")
                i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _read_jsonc_dict(path: Path) -> dict[str, Any]:
    try:
        return config_io.load_jsonc(path)
    except (ConfigError, OSError, ValueError):
        pass
    except NotImplementedError:
        pass
    try:
        data = json.loads(_strip_json_comments(path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")
        last_exc: OSError | None = None
        for _ in range(4):
            try:
                os.replace(tmp, path)
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                time.sleep(0.05)
        if last_exc is not None:
            raise last_exc
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _safe_component(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "-", (value or "").strip()).strip(".-")
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"Invalid identifier for path: {value!r}")
    return cleaned[:80]


def _normalize_config_paths(cfg: dict[str, Any], base_dir: Path) -> None:
    """Resolve config-relative paths (model, adapter files, image-dir, tokenizer) against base_dir.

    Required because instances run with a copied config under data/instances/<id>/ while
    Basalt resolves these keys relative to the config file's own directory.
    """
    for section in ("server",):
        blk = cfg.get(section)
        if isinstance(blk, dict):
            for pkey in ("image-dir", "tokenizer"):
                pv = blk.get(pkey)
                if isinstance(pv, str) and pv.strip():
                    p = Path(os.path.expanduser(pv.strip()))
                    if not p.is_absolute():
                        blk[pkey] = str((base_dir / p).resolve())
    models = cfg.get("models")
    if not isinstance(models, list):
        return
    for entry in models:
        if not isinstance(entry, dict):
            continue
        model = entry.get("model")
        if isinstance(model, str) and model.strip() and not model.startswith(("http://", "https://", "hf:")):
            raw_m = model.strip()
            p = Path(os.path.expanduser(raw_m))
            if not p.is_absolute():
                entry["model"] = str((base_dir / p).resolve())
            elif str(p) != raw_m:
                entry["model"] = str(p)
        if "adapter" in entry and entry["adapter"] is not None:
            entry["adapter"] = normalize_adapter_paths(entry["adapter"], base_dir)
        for pkey in ("image-dir", "tokenizer"):
            pv = entry.get(pkey)
            if isinstance(pv, str) and pv.strip():
                p = Path(os.path.expanduser(pv.strip()))
                if not p.is_absolute():
                    entry[pkey] = str((base_dir / p).resolve())


_normalize_model_paths = _normalize_config_paths


def _protected_pids() -> set[int]:
    protected = {os.getpid()}
    try:
        protected.update(p.pid for p in psutil.Process().parents())
    except psutil.Error:
        pass
    return protected


def _signal_processes(processes: list[psutil.Process], action: str) -> list[str]:
    errors: list[str] = []
    for proc in processes:
        try:
            getattr(proc, action)()
        except psutil.NoSuchProcess:
            pass
        except (psutil.Error, OSError) as exc:
            errors.append(f"Cannot {action} PID {proc.pid}: {exc}")
    return errors


def _process_matches(proc: psutil.Process, create_time: float | None) -> bool:
    try:
        if not proc.is_running():
            return False
        if psutil.pid_exists(proc.pid) and proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if create_time is None:
            return True
        return abs(proc.create_time() - create_time) < 0.05
    except psutil.NoSuchProcess:
        return False
    except psutil.AccessDenied:
        return True
    except psutil.Error:
        return False


class ManagedInstance:
    """One supervised Basalt instance. Obtained via InstanceSupervisor methods."""

    def __init__(self, supervisor: InstanceSupervisor, info: InstanceInfo) -> None:
        self.supervisor = supervisor
        self.info = info
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._busy = False
        self._popen: subprocess.Popen | None = None
        self._last_stop_failed = False
        self._profile_name_cache = ""
        self._port_override: int | None = None
        self._snapshot = RuntimeSnapshot(
            instance_id=info.instance_id,
            host=info.connect_host,
            port=info.port,
            web_port=info.web_port or info.port,
            config_path=info.config_path,
        )

    @property
    def _instance_dir(self) -> Path:
        return self.supervisor.instances_dir / _safe_component(self.info.instance_id)

    def _save_state(self) -> None:
        self.supervisor._persist_instance(self.info)

    def snapshot(self) -> RuntimeSnapshot:
        return self.refresh()

    def _live_process(self) -> psutil.Process | None:
        if not self.info.pid:
            return None
        try:
            proc = psutil.Process(int(self.info.pid))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return None
        if _process_matches(proc, self.info.create_time):
            return proc
        return None

    def _profile_name(self) -> str:
        if self._profile_name_cache:
            return self._profile_name_cache
        return self.info.profile_id or ""

    def refresh(self) -> RuntimeSnapshot:
        """Poll /health, /v1/models (when reachable), and /metrics (JSON) or cached state to update status."""
        if not self._refresh_lock.acquire(blocking=False):
            return self._snapshot
        try:
            info = self.info
            old_status = info.status
            snap = self._snapshot
            snap.instance_id = info.instance_id
            snap.host = info.connect_host
            snap.port = info.port
            snap.web_port = info.web_port or info.port
            snap.config_path = info.config_path
            snap.started_at = info.started_at
            snap.profile_name = self._profile_name()
            snap.busy = self._busy

            proc = self._live_process()
            health: dict[str, Any] = {}
            client = self.client(timeout=0.8)
            try:
                h = client.health()
                if isinstance(h, dict):
                    health = h
            except ApiError as exc:
                if isinstance(exc.payload, dict) and exc.payload.get("service") == "basalt":
                    health = exc.payload
            except Exception:
                health = {}

            dirty = False
            if health.get("service") == "basalt":
                phase = health_phase(health) or "starting"
                paused = health.get("paused") is True
                if paused:
                    phase = "paused"
                snap.mode = "runtime"
                snap.phase = phase
                snap.paused = paused
                snap.status = "Paused" if paused else _PHASE_STATUS_LABELS.get(phase, "Starting")
                snap.port_state = "Basalt"
                snap.health = health
                if proc is not None:
                    new_pid: int | None = proc.pid
                else:
                    lproc, _ = find_basalt_listener(info.connect_host, info.port)
                    new_pid = lproc.pid if lproc is not None else info.pid
                if snap.pid != new_pid or info.pid != new_pid:
                    snap.pid = new_pid
                    if info.pid != new_pid:
                        info.pid = new_pid
                        dirty = True
                    if new_pid is not None and info.create_time is None:
                        try:
                            info.create_time = psutil.Process(new_pid).create_time()
                        except psutil.Error:
                            pass
                        dirty = True
                owned_now = bool(info.owned and proc is not None and snap.pid == proc.pid)
                if snap.owned != owned_now:
                    snap.owned = owned_now
                if info.owned and not owned_now and proc is None:
                    info.owned = False
                    dirty = True
                try:
                    models_raw = client.models()
                    if isinstance(models_raw, dict):
                        models = models_raw.get("data") or models_raw.get("models") or []
                    else:
                        models = models_raw or []
                    snap.models = [m for m in models if isinstance(m, dict)] if isinstance(models, list) else []
                except Exception:
                    snap.models = []
                try:
                    metrics = client.metrics()
                    snap.metrics = metrics if isinstance(metrics, dict) else {}
                except Exception:
                    snap.metrics = {}
                h_loaded = health.get("loaded_models")
                if isinstance(h_loaded, list) and h_loaded:
                    snap.loaded_models = [
                        str(x.get("id") or x.get("name") or x.get("model")) if isinstance(x, dict) else str(x)
                        for x in h_loaded
                    ]
                else:
                    loaded: list[str] = []
                    for m in snap.models:
                        st = m.get("status")
                        is_loaded = st == "loaded" or (isinstance(st, dict) and st.get("value") == "loaded")
                        if is_loaded:
                            name = m.get("id") or m.get("alias") or m.get("name") or m.get("model")
                            if name:
                                loaded.append(str(name))
                    snap.loaded_models = loaded
                info.status = snap.status
                info.message = ""
                snap.message = ""
            elif proc is not None:
                snap.mode = "runtime"
                snap.phase = "starting"
                snap.status = "Starting"
                snap.port_state = "Starting"
                snap.pid = proc.pid
                snap.owned = bool(info.owned)
                snap.paused = False
                snap.message = "Process is running; waiting for HTTP health..."
                info.status = "starting"
                dirty = True
            else:
                had_pid = info.pid is not None or info.owned
                if had_pid:
                    info.pid = None
                    info.create_time = None
                    info.owned = False
                    dirty = True
                if info.status != "exited" and not self._last_stop_failed:
                    if info.status != "stopped":
                        info.status = "stopped"
                        dirty = True
                snap.mode = "stopped"
                snap.phase = "stopped"
                snap.status = "Stop failed" if self._last_stop_failed else "Stopped"
                snap.port_state = "Free" if probe_port(info.connect_host, info.port)[0] else "Occupied"
                snap.pid = None
                snap.owned = False
                snap.paused = False
                snap.health = {}
                snap.models = []
                snap.metrics = {}
                snap.loaded_models = []
            if dirty or info.status != old_status:
                try:
                    self._save_state()
                except OSError:
                    pass
            return snap
        finally:
            self._refresh_lock.release()

    def start(
        self,
        profile: EnvironmentProfile | None = None,
        mock: bool = False,
        detach: bool = False,
        timeout: float = 180.0,
    ) -> ActionResult:
        """Start basalt serve hidden with stdout/stderr appended to a timestamped log file.

        Windows creationflags: CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP with
        STARTUPINFO(dwFlags=STARTF_USESHOWWINDOW, wShowWindow=0) so the console window is
        hidden (keeps CTRL_BREAK_EVENT working). cwd=info.root. Writes runtime.json.
        When profile is given, write profile config to instance config file and use its port
        (unless port overridden). mock=True appends "--mock-engine" via profile or extra flag.
        When detach=False, wait until health identifies Basalt as running/idle/loading (or
        timeout / early exit -> ActionResult(ok=False) including last lines of startup log).
        """
        if not self._lock.acquire(blocking=False):
            return ActionResult.failure("An action is already in progress for this instance.")
        self._busy = True
        try:
            return self._start_locked(profile=profile, mock=mock, detach=detach, timeout=timeout)
        finally:
            self._busy = False
            self._lock.release()

    def _start_locked(
        self,
        profile: EnvironmentProfile | None,
        mock: bool,
        detach: bool,
        timeout: float,
    ) -> ActionResult:
        info = self.info
        self._last_stop_failed = False
        info.status = "Starting"
        info.message = "Checking port and configuration..."
        self._save_state()

        port_override = self._port_override
        self._port_override = None
        if port_override is not None:
            info.port = int(port_override)

        try:
            if profile is not None:
                if profile.basalt_root and Path(profile.basalt_root).is_dir():
                    info.root = str(profile.basalt_root)
                elif not Path(info.root).is_dir() and Path(self.root).is_dir():
                    info.root = str(self.root)
                info.profile_id = profile.id
                self._profile_name_cache = profile.name
                if port_override is None:
                    info.port = int(profile.port)
                if profile.server.get("host"):
                    info.host = str(profile.server["host"])
                if profile.server.get("web-port"):
                    info.web_port = int(profile.server["web-port"])
                try:
                    if (profile.family_id or "").strip():
                        cfg = profiles.build_profile_launch_config(profile, info.root)
                    else:
                        cfg = profiles.build_config(profile, base_dir=info.root)
                except TypeError:
                    cfg = profiles.build_config(profile)
                if not isinstance(cfg, dict):
                    raise ConfigError("Profile config builder returned non-dict output.")
                cfg = copy.deepcopy(cfg)
                cfg.setdefault("server", {})["port"] = int(info.port)
                _normalize_model_paths(cfg, Path(info.root))
                cfg_path = self._instance_dir / "basalt_config.json"
                _atomic_write_json(cfg_path, cfg)
                info.config_path = str(cfg_path)
                api_key = self.supervisor.api_key or profile.api_key or None
                cmd = list(
                    profiles.build_launch_command(
                        profile,
                        info.config_path,
                        info.root,
                        port=info.port,
                        api_key=api_key,
                    )
                )
                if mock and "--mock-engine" not in cmd:
                    cmd.append("--mock-engine")
            else:
                src_cfg = (
                    Path(info.config_path)
                    if info.config_path
                    else Path(info.root) / "basalt_config.json"
                )
                if not src_cfg.is_file():
                    fallback_cfg = Path(info.root) / "basalt_config.json"
                    if fallback_cfg.is_file():
                        src_cfg = fallback_cfg
                raw_cfg = _read_jsonc_dict(src_cfg) if src_cfg.is_file() else {}
                cfg = copy.deepcopy(raw_cfg) if raw_cfg else {"version": 2, "models": []}
                server = cfg.setdefault("server", {})
                if isinstance(server, dict):
                    server["port"] = int(info.port)
                    info.host = str(server.get("host") or info.host or "127.0.0.1")
                    if server.get("web-port") and not info.web_port:
                        info.web_port = int(server["web-port"])
                src_dir = src_cfg.resolve().parent if info.config_path else Path(info.root)
                _normalize_model_paths(cfg, src_dir)
                inst_cfg = self._instance_dir / "basalt_config.json"
                _atomic_write_json(inst_cfg, cfg)
                info.config_path = str(inst_cfg)
                abs_cfg = str(inst_cfg.resolve())
                exe = str(paths.basalt_executable(info.root))
                cmd = [exe, "serve", "--config", abs_cfg, "--port", str(int(info.port))]
                py_exe = Path(info.root) / ".venv" / "Scripts" / ("python.exe" if os.name == "nt" else "python")
                if py_exe.is_file():
                    cmd.extend(["--python", str(py_exe)])
                if self.supervisor.api_key:
                    cmd.extend(["--api-key", self.supervisor.api_key])
                if mock:
                    cmd.append("--mock-engine")
        except (OSError, ConfigError, ValueError) as exc:
            info.status = "stopped"
            info.message = f"Configuration error: {exc}"
            self._save_state()
            return ActionResult.failure(f"Failed to prepare instance configuration: {exc}")

        exe_path = paths.basalt_executable(info.root)
        if not exe_path.is_file():
            info.status = "stopped"
            info.message = f"Basalt executable not found: {exe_path}"
            self._save_state()
            return ActionResult.failure(f"Basalt executable not found: {exe_path}")

        free, detail = probe_port(info.connect_host, info.port)
        if not free:
            h: dict[str, Any] = {}
            try:
                cand = self.client(timeout=1.0).health()
                if isinstance(cand, dict):
                    h = cand
            except Exception:
                h = {}
            if h.get("service") == "basalt":
                proc, _ = find_basalt_listener(info.connect_host, info.port)
                prev_pid = info.pid
                if proc is not None:
                    info.pid = proc.pid
                    try:
                        info.create_time = proc.create_time()
                    except psutil.Error:
                        pass
                    info.owned = bool(prev_pid == proc.pid and self.info.owned)
                info.status = health_phase(h) or "running"
                info.message = "Attached to an existing Basalt server on this port."
                self._save_state()
                return ActionResult.success(
                    data=self.refresh(),
                    message="Attached to an existing Basalt server on this port.",
                )
            info.status = "stopped"
            info.message = f"Port {info.port} is already in use: {detail}"
            self._save_state()
            return ActionResult.failure(f"Port {info.port} is already in use: {detail}")

        try:
            popen = self._spawn_process(cmd, info)
        except (OSError, subprocess.SubprocessError) as exc:
            info.status = "stopped"
            info.message = f"Failed to spawn Basalt: {exc}"
            self._save_state()
            return ActionResult.failure(f"Failed to spawn Basalt: {exc}")
        self._popen = popen

        try:
            p = psutil.Process(popen.pid)
            create_time = p.create_time()
        except psutil.Error:
            create_time = time.time()
        info.pid = popen.pid
        info.create_time = create_time
        info.owned = True
        info.cmdline = list(cmd)
        info.started_at = time.time()
        info.status = "starting"
        info.message = "Process spawned; waiting for HTTP health."
        self._save_state()

        if detach:
            snap = RuntimeSnapshot(
                instance_id=info.instance_id,
                mode="runtime",
                status="Starting",
                phase="starting",
                port_state="Starting",
                pid=info.pid,
                owned=True,
                host=info.connect_host,
                port=info.port,
                web_port=info.web_port or info.port,
                config_path=info.config_path,
                started_at=info.started_at,
            )
            return ActionResult.success(data=snap, message="Basalt process spawned (detached).")

        deadline = time.monotonic() + max(0.0, float(timeout))
        client = self.client(timeout=1.0)
        while time.monotonic() < deadline:
            rc = popen.poll()
            if rc is not None:
                tail = self.read_startup_log_tail(30)
                info.status = "exited"
                info.message = f"Basalt exited during startup (exit code {rc})."
                self._save_state()
                text = "\n".join(tail)
                return ActionResult.failure(
                    f"Basalt exited during startup (exit code {rc}). Last log lines:\n{text}",
                    data={"log_file": info.log_file, "returncode": rc},
                )
            h = {}
            try:
                cand = client.health()
                if isinstance(cand, dict):
                    h = cand
            except ApiError as exc:
                if isinstance(exc.payload, dict):
                    h = exc.payload
            except Exception:
                h = {}
            if h.get("service") == "basalt":
                phase = health_phase(h)
                label = _PHASE_STATUS_LABELS.get(phase or "starting", "Starting")
                if info.status != label:
                    info.status = label
                    try:
                        self._save_state()
                    except OSError:
                        pass
                if phase in ("running", "idle", "loading"):
                    info.message = f"Basalt server is up (phase: {phase})"
                    self._save_state()
                    return ActionResult.success(
                        data=self.refresh(),
                        message=f"Basalt server is up (phase: {phase})",
                    )
            time.sleep(0.4)

        tail = self.read_startup_log_tail(30)
        tail_text = "\n".join(tail)
        info.message = f"Timed out after {timeout:g}s waiting for Basalt health on port {info.port}."
        self._save_state()
        return ActionResult.failure(
            f"{info.message} Last log lines:\n{tail_text}",
            data={"log_file": info.log_file, "tail": tail},
        )

    def _spawn_process(self, cmd: list[str], info: InstanceInfo) -> subprocess.Popen:
        log_dir = self._instance_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        log_path = log_dir / f"server-{stamp}.log"
        seq = 1
        while log_path.exists():
            log_path = log_dir / f"server-{stamp}-{seq}.log"
            seq += 1
        kwargs: dict[str, Any] = {
            "cwd": str(info.root),
            "stdin": subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            kwargs["startupinfo"] = startupinfo
            kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["creationflags"] = 0
        with open(log_path, "ab") as log_f:
            kwargs["stdout"] = log_f
            popen = subprocess.Popen(cmd, **kwargs)
        info.log_file = str(log_path)
        return popen

    def _find_target_process(self) -> psutil.Process | None:
        proc = self._live_process()
        if proc is not None:
            return proc
        found, _ = find_basalt_listener(self.info.connect_host, self.info.port)
        if found is not None:
            return found
        return None

    def _stop_process_tree(
        self,
        proc: psutil.Process,
        owned: bool,
        timeout: float = 30.0,
    ) -> tuple[bool, list[str]]:
        protected = _protected_pids()
        if proc.pid in protected:
            return False, ["Refusing to stop the controller or its ancestors."]
        try:
            children = proc.children(recursive=True)
        except psutil.NoSuchProcess:
            children = []
        except (psutil.Error, OSError) as exc:
            return False, [f"Cannot enumerate the Basalt process tree: {exc}"]
        seen: set[int] = set()
        alive: list[psutil.Process] = []
        for p in [*children, proc]:
            if p.pid not in protected and p.pid not in seen:
                seen.add(p.pid)
                alive.append(p)

        ctrl_break = getattr(signal, "CTRL_BREAK_EVENT", None)
        if owned and os.name == "nt" and ctrl_break is not None and alive:
            try:
                proc.send_signal(ctrl_break)
            except (OSError, ValueError, psutil.Error, subprocess.SubprocessError):
                pass
            _, alive = psutil.wait_procs(alive, timeout=5)

        errors: list[str] = []
        for action, wait_s in (("terminate", 5), ("kill", 2)):
            if not alive:
                break
            errors.extend(_signal_processes(alive, action))
            _, alive = psutil.wait_procs(alive, timeout=wait_s)
        if self._popen is not None:
            try:
                self._popen.wait(timeout=1)
            except (subprocess.TimeoutExpired, OSError):
                pass
            self._popen = None
        return (not alive and not errors), errors

    def stop(self, timeout: float = 30.0) -> ActionResult:
        if not self._lock.acquire(blocking=False):
            return ActionResult.failure("An action is already in progress for this instance.")
        self._busy = True
        try:
            info = self.info
            info.message = "Stopping Basalt..."
            proc = self._find_target_process()
            if proc is None:
                self._last_stop_failed = False
                info.status = "stopped"
                info.pid = None
                info.create_time = None
                info.owned = False
                info.message = "Basalt instance is not running."
                self._save_state()
                return ActionResult.success(message="Basalt instance is not running.")

            owned = bool(info.owned and proc.pid == info.pid)
            tree_ok, errors = self._stop_process_tree(proc, owned=owned, timeout=timeout)
            if not tree_ok and any("Refusing to stop" in e for e in errors):
                info.message = "Refusing to stop the controller or its ancestors."
                self._save_state()
                return ActionResult.failure("Refusing to stop the controller or its ancestors.")

            deadline = time.monotonic() + 5.0
            while True:
                still_basalt = False
                try:
                    h = self.client(timeout=0.5).health()
                    if isinstance(h, dict) and h.get("service") == "basalt":
                        still_basalt = True
                except Exception:
                    still_basalt = False
                if not still_basalt or time.monotonic() >= deadline:
                    break
                time.sleep(0.2)

            if still_basalt:
                self._last_stop_failed = True
                info.status = "stop_failed"
                info.message = "Basalt API is still responding after stop attempt."
                self._save_state()
                return ActionResult.failure(
                    "Basalt API is still responding after stop attempt.",
                    data={"errors": errors},
                )

            self._last_stop_failed = bool(errors)
            info.status = "stopped"
            info.pid = None
            info.create_time = None
            info.owned = False
            info.message = "Basalt stopped."
            self._save_state()
            if errors and not tree_ok:
                return ActionResult.failure("; ".join(errors), data={"errors": errors})
            return ActionResult.success(message="Basalt stopped.")
        finally:
            self._busy = False
            self._lock.release()

    def restart(
        self,
        profile: EnvironmentProfile | None = None,
        mock: bool = False,
        timeout: float = 180.0,
    ) -> ActionResult:
        res = self.stop()
        if not res.ok:
            return res
        return self.start(profile=profile, mock=mock, detach=False, timeout=timeout)

    def client(self, timeout: float | None = None):
        """Return the supervisor's shared poller client for this instance. Do not close it."""
        return self.supervisor.client_for(self.info.instance_id, timeout=timeout)

    def new_client(self, timeout: float | None = None):
        """Return a private BasaltClient for this instance; caller owns and must close() it."""
        return self.supervisor.new_client(self.info.instance_id, timeout=timeout)

    def read_startup_log_tail(self, max_lines: int = 200) -> list[str]:
        path: Path | None = None
        if self.info.log_file:
            cand = Path(self.info.log_file)
            if cand.is_file():
                path = cand
        if path is None:
            log_dir = self._instance_dir / "logs"
            try:
                candidates = sorted(
                    log_dir.glob("server-*.log"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
            except OSError:
                candidates = []
            path = candidates[0] if candidates else None
        if path is None or not path.is_file():
            return []
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 65536))
                raw = fh.read()
            lines = raw.decode("utf-8", errors="replace").splitlines()
        except OSError:
            return []
        return lines[-max(0, int(max_lines)) :] if max_lines > 0 else []


class InstanceSupervisor:
    """Registry and lifecycle manager for multiple named Basalt server instances."""

    def __init__(
        self,
        root: Path | str,
        data_dir: Path | str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.root = Path(root)
        self.data_dir = Path(data_dir) if data_dir is not None else paths.data_dir()
        self.instances_dir = self.data_dir / "instances"
        self.instances_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path = self.instances_dir / "registry.json"
        self.api_key = api_key
        self._lock = threading.RLock()
        self._clients: dict[tuple[Any, ...], Any] = {}
        self._instances: dict[str, ManagedInstance] = {}
        with self._lock:
            self._load_registry_locked()

    def _load_registry_locked(self) -> list[dict[str, Any]]:
        raw_entries: list[dict[str, Any]] = []
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("instances"), list):
                raw_entries = [e for e in raw["instances"] if isinstance(e, dict)]
            elif isinstance(raw, list):
                raw_entries = [e for e in raw if isinstance(e, dict)]
        except (OSError, ValueError):
            raw_entries = []

        merged: dict[str, dict[str, Any]] = {}
        for entry in raw_entries:
            iid = str(entry.get("instance_id") or "").strip()
            if not iid or iid in {".", ".."}:
                continue
            try:
                iid = _safe_component(iid)
            except ValueError:
                continue
            clean = dict(entry)
            clean["instance_id"] = iid
            merged[iid] = clean

        try:
            subdirs = sorted(self.instances_dir.iterdir())
        except OSError:
            subdirs = []
        for sub in subdirs:
            if not sub.is_dir():
                continue
            rt_path = sub / "runtime.json"
            if not rt_path.is_file():
                continue
            try:
                rt = json.loads(rt_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(rt, dict) or not rt.get("instance_id"):
                continue
            try:
                iid = _safe_component(str(rt["instance_id"]))
            except ValueError:
                continue
            base = merged.get(iid, {})
            combined = {**base, **rt, "instance_id": iid}
            merged[iid] = combined

        for iid, entry in merged.items():
            try:
                info = InstanceInfo.from_dict(entry)
            except (TypeError, ValueError):
                continue
            self._sync_managed_locked(info)
        return list(merged.values())

    def _sync_managed_locked(self, info: InstanceInfo) -> ManagedInstance:
        cached = self._instances.get(info.instance_id)
        if cached is None:
            cached = ManagedInstance(self, info)
            self._instances[info.instance_id] = cached
        else:
            if cached._busy:
                return cached
            for key, value in info.to_dict().items():
                setattr(cached.info, key, value)
        return cached

    def _persist_instance(self, info: InstanceInfo) -> None:
        with self._lock:
            self._instances[info.instance_id] = self._instances.get(info.instance_id) or ManagedInstance(self, info)
            inst_dir = self.instances_dir / _safe_component(info.instance_id)
            _atomic_write_json(inst_dir / "runtime.json", info.to_dict())
            self._save_registry_locked()

    def _save_registry_locked(self) -> None:
        entries = self._load_registry_entries_for_write()
        for iid, inst in self._instances.items():
            entries[iid] = inst.info.to_dict()
        ordered = list(entries.values())
        _atomic_write_json(self.registry_path, {"instances": ordered})

    def _load_registry_entries_for_write(self) -> dict[str, dict[str, Any]]:
        raw: dict[str, dict[str, Any]] = {}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            items = data.get("instances", []) if isinstance(data, dict) else []
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict) and item.get("instance_id"):
                        raw[str(item["instance_id"])] = item
        except (OSError, ValueError):
            pass
        return raw

    def client_for(self, instance_id: str, timeout: float | None = None) -> BasaltClient:
        """Return the shared poller client for an instance. Never closes in-use clients on timeout change.

        Callers must NOT close the returned shared client. For foreground control actions or
        longer timeouts use new_client() and close that private client yourself.
        """
        inst = self.get_instance(instance_id)
        info = inst.info
        key = (info.instance_id, info.connect_host, info.port, info.web_port, info.host, self.api_key)
        with self._lock:
            if key not in self._clients:
                self._clients[key] = BasaltClient(
                    host=info.connect_host,
                    port=info.port,
                    web_port=info.web_port,
                    web_host=info.host,
                    api_key=self.api_key,
                    timeout=2.0,
                )
            return self._clients[key]

    def new_client(self, instance_id: str | None = None, timeout: float | None = None) -> BasaltClient:
        """Create a brand-new private BasaltClient for one caller/action. Caller must close() it.

        Isolating foreground control calls from the shared background polling client prevents
        background refreshes from closing sockets in the middle of user actions.
        """
        inst = self.get_instance(instance_id)
        info = inst.info
        return BasaltClient(
            host=info.connect_host,
            port=info.port,
            web_port=info.web_port,
            web_host=info.host,
            api_key=self.api_key,
            timeout=float(timeout) if timeout is not None else 5.0,
        )

    def close(self) -> None:
        """Close cached HTTP clients and release resources. Never stops running servers."""
        with self._lock:
            for client in self._clients.values():
                try:
                    client.close()
                except Exception:
                    pass
            self._clients.clear()

    def set_root(self, root: Path | str) -> None:
        with self._lock:
            self.root = Path(root)

    def list_instances(self) -> list[InstanceInfo]:
        """Return registered instances reconciled with live process/port state."""
        with self._lock:
            self._load_registry_locked()
            infos: list[InstanceInfo] = []
            for inst in list(self._instances.values()):
                if not inst._busy:
                    info = inst.info
                    if info.pid:
                        try:
                            p = psutil.Process(int(info.pid))
                            alive = _process_matches(p, info.create_time)
                        except psutil.Error:
                            alive = False
                        if not alive:
                            info.pid = None
                            info.create_time = None
                            info.owned = False
                            if info.status not in ("exited", "stop_failed"):
                                info.status = "stopped"
                        elif info.status == "stopped":
                            info.status = "running"
                    infos.append(InstanceInfo.from_dict(info.to_dict()))
            infos.sort(key=lambda i: i.instance_id)
            return infos

    def get_instance(self, instance_id: str | None = None) -> ManagedInstance:
        """Return instance by id, or the first/default instance (creating a default entry from
        root/basalt_config.json port or 8080 when registry is empty)."""
        with self._lock:
            entries = self._load_registry_locked()
            if instance_id is not None:
                safe = _safe_component(str(instance_id))
                for entry in entries:
                    if entry.get("instance_id") == safe and safe in self._instances:
                        return self._instances[safe]
                raise KeyError(f"Unknown instance: {instance_id}")

            if entries:
                by_id = {e.get("instance_id"): e for e in entries}
                chosen_id = "default" if "default" in by_id else next(iter(by_id))
                if chosen_id in self._instances:
                    return self._instances[chosen_id]

            root_cfg = _read_jsonc_dict(self.root / "basalt_config.json") if (self.root / "basalt_config.json").is_file() else {}
            server = root_cfg.get("server") or {}
            if not isinstance(server, dict):
                server = {}
            port = int(server.get("port") or 8080)
            host = str(server.get("host") or "127.0.0.1")
            web_port_raw = server.get("web-port")
            web_port = int(web_port_raw) if web_port_raw else None
            cfg_path = self.root / "basalt_config.json"
            info = InstanceInfo(
                instance_id="default",
                name="Default",
                root=str(self.root),
                host=host,
                port=port,
                web_port=web_port,
                config_path=str(cfg_path.resolve()),
            )
            self._instances["default"] = ManagedInstance(self, info)
            self._persist_instance(info)
            return self._instances["default"]

    def create_instance(
        self,
        name: str,
        profile: EnvironmentProfile | None = None,
        port: int | None = None,
        instance_id: str | None = None,
        config_path: Path | str | None = None,
    ) -> ManagedInstance:
        with self._lock:
            self._load_registry_locked()
            existing_ids = set(self._instances.keys())
            if instance_id and str(instance_id).strip():
                base_id = _safe_component(str(instance_id))
            else:
                slug = re.sub(r"[^A-Za-z0-9]+", "-", (name or "instance").lower()).strip("-") or "instance"
                base_id = _safe_component(slug)
            iid = base_id
            seq = 2
            while iid in existing_ids or (self.instances_dir / iid / "runtime.json").exists():
                iid = f"{base_id}-{seq}"
                seq += 1

            inst_dir = self.instances_dir / iid
            inst_dir.mkdir(parents=True, exist_ok=True)
            root = str(self.root)
            host = "127.0.0.1"
            web_port: int | None = None
            profile_id = ""
            inst_cfg = inst_dir / "basalt_config.json"

            if profile is not None:
                if profile.basalt_root and Path(profile.basalt_root).is_dir():
                    root = str(profile.basalt_root)
                profile_id = profile.id
                chosen_port = int(port or profile.port)
                host = str(profile.server.get("host") or "127.0.0.1")
                wp = profile.server.get("web-port")
                web_port = int(wp) if wp else None
                try:
                    if (profile.family_id or "").strip():
                        cfg = profiles.build_profile_launch_config(profile, root)
                    else:
                        cfg = profiles.build_config(profile, base_dir=root)
                except TypeError:
                    cfg = profiles.build_config(profile)
                cfg = copy.deepcopy(cfg) if isinstance(cfg, dict) else {"version": 2, "models": []}
                cfg.setdefault("server", {})["port"] = chosen_port
                _normalize_model_paths(cfg, Path(root))
                _atomic_write_json(inst_cfg, cfg)
            else:
                src = Path(config_path).resolve() if config_path is not None else (Path(root) / "basalt_config.json")
                if src.is_file():
                    raw_cfg = _read_jsonc_dict(src)
                    server = raw_cfg.get("server") if isinstance(raw_cfg.get("server"), dict) else {}
                    chosen_port = int(port or server.get("port") or 8080)
                    host = str(server.get("host") or "127.0.0.1")
                    wp = server.get("web-port")
                    web_port = int(wp) if wp else None
                    cfg = copy.deepcopy(raw_cfg)
                    cfg.setdefault("version", 2)
                    cfg.setdefault("server", {})["port"] = chosen_port
                    cfg.setdefault("models", [])
                    _normalize_model_paths(cfg, src.parent)
                    _atomic_write_json(inst_cfg, cfg)
                else:
                    chosen_port = int(port or 8080)
                    _atomic_write_json(
                        inst_cfg,
                        {"version": 2, "server": {"host": host, "port": chosen_port}, "models": []},
                    )

            info = InstanceInfo(
                instance_id=iid,
                name=name or iid,
                root=root,
                host=host,
                port=int(chosen_port),
                web_port=web_port,
                profile_id=profile_id,
                config_path=str(inst_cfg),
            )
            managed = ManagedInstance(self, info)
            self._instances[iid] = managed
            self._persist_instance(info)
            return managed

    def remove_instance(self, instance_id: str) -> ActionResult:
        with self._lock:
            try:
                inst = self.get_instance(instance_id)
            except (KeyError, ValueError):
                return ActionResult.failure(f"Unknown instance: {instance_id}")
            info = inst.info
            if info.pid:
                try:
                    p = psutil.Process(int(info.pid))
                    if _process_matches(p, info.create_time):
                        return ActionResult.failure("Cannot remove a running instance; stop it first.")
                except psutil.Error:
                    pass
            self._instances.pop(info.instance_id, None)
            for k in list(self._clients):
                if k[0] == info.instance_id:
                    try:
                        self._clients.pop(k).close()
                    except Exception:
                        pass
            entries = self._load_registry_entries_for_write()
            entries.pop(info.instance_id, None)
            # Drop from disk before saving registry so _save_registry_locked does not re-add it.
            inst_dir = (self.instances_dir / _safe_component(info.instance_id)).resolve()
            root_dir = self.instances_dir.resolve()
            if root_dir in inst_dir.parents and inst_dir != root_dir:
                shutil.rmtree(inst_dir, ignore_errors=True)
            try:
                if self.registry_path.is_file():
                    _atomic_write_json(self.registry_path, {"instances": list(entries.values())})
            except OSError as exc:
                return ActionResult.failure(f"Failed to update registry: {exc}")
            return ActionResult.success(message=f"Removed instance {instance_id}.")

    def start_instance(
        self,
        instance_id: str | None = None,
        profile: EnvironmentProfile | None = None,
        port: int | None = None,
        mock: bool = False,
        detach: bool = False,
        timeout: float = 180.0,
    ) -> ActionResult:
        try:
            if instance_id:
                try:
                    inst = self.get_instance(instance_id)
                except KeyError:
                    inst = self.create_instance(name=instance_id, instance_id=instance_id, port=port, profile=profile)
            else:
                inst = self.get_instance(None)
        except (ValueError, OSError) as exc:
            return ActionResult.failure(f"Cannot prepare instance: {exc}")

        if port is not None:
            inst.info.port = int(port)
            inst._port_override = int(port)
        if profile is not None and port is not None:
            inst.info.port = int(port)
        inst._save_state()
        res = inst.start(profile=profile, mock=mock, detach=detach, timeout=timeout)
        if res.ok:
            if isinstance(res.data, RuntimeSnapshot):
                pass
            else:
                try:
                    res.data = inst.refresh()
                except Exception:
                    res.data = inst._snapshot
        return res

    def stop_instance(self, instance_id: str | None = None, timeout: float = 30.0) -> ActionResult:
        try:
            inst = self.get_instance(instance_id)
        except KeyError:
            return ActionResult.failure(f"Unknown instance: {instance_id}")
        return inst.stop(timeout=timeout)

    def stop_all(self, timeout: float = 30.0) -> dict[str, ActionResult]:
        results: dict[str, ActionResult] = {}
        for info in self.list_instances():
            results[info.instance_id] = self.stop_instance(info.instance_id, timeout=timeout)
        return results

    def snapshot(self, instance_id: str | None = None) -> RuntimeSnapshot:
        return self.get_instance(instance_id).refresh()

    def discover_external(self) -> list[InstanceInfo]:
        """Probe configured/default Basalt ports for already-running Basalt servers not yet in
        the registry and register them as attached (owned=False) instances."""
        candidates: list[int] = []
        root_cfg_path = self.root / "basalt_config.json"
        if root_cfg_path.is_file():
            cfg = _read_jsonc_dict(root_cfg_path)
            server = cfg.get("server") or {}
            if isinstance(server, dict) and server.get("port"):
                try:
                    candidates.append(int(server["port"]))
                except (TypeError, ValueError):
                    pass
        candidates.append(8080)
        existing_infos = self.list_instances()
        for info in existing_infos:
            if info.port not in candidates:
                candidates.append(info.port)

        registered_ports = {i.port for i in existing_infos}
        existing_ids = {i.instance_id for i in existing_infos}
        discovered: list[InstanceInfo] = []

        for port in candidates:
            if port in registered_ports:
                continue
            h: dict[str, Any] = {}
            client: Any = None
            try:
                client = BasaltClient(host="127.0.0.1", port=port, timeout=0.4)
                res = client.health()
                if isinstance(res, dict):
                    h = res
            except Exception:
                h = {}
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
            if h.get("service") != "basalt":
                continue
            base_id = f"external-{port}"
            iid = base_id
            seq = 2
            while iid in existing_ids:
                iid = f"{base_id}-{seq}"
                seq += 1
            existing_ids.add(iid)
            registered_ports.add(port)
            proc, _ = find_basalt_listener("127.0.0.1", port)
            pid = proc.pid if proc is not None else None
            create_time = None
            if proc is not None:
                try:
                    create_time = proc.create_time()
                except psutil.Error:
                    pass
            inst_cfg_path = self.instances_dir / iid / "basalt_config.json"
            info = InstanceInfo(
                instance_id=iid,
                name=f"External (port {port})",
                root=str(self.root),
                host="127.0.0.1",
                port=port,
                pid=pid,
                create_time=create_time,
                owned=False,
                config_path=str(inst_cfg_path) if inst_cfg_path.is_file() else "",
                status=health_phase(h) or "running",
                message="Discovered running Basalt server.",
            )
            with self._lock:
                self._instances[iid] = ManagedInstance(self, info)
                self._persist_instance(info)
            discovered.append(InstanceInfo.from_dict(info.to_dict()))
        return discovered

    def attach_existing(self, instance_id: str | None = None) -> bool:
        try:
            inst = self.get_instance(instance_id)
        except (KeyError, ValueError):
            return False
        info = inst.info
        free, _ = probe_port(info.connect_host, info.port)
        if free:
            return False
        h: dict[str, Any] = {}
        try:
            res = inst.client(timeout=1.0).health()
            if isinstance(res, dict):
                h = res
        except Exception:
            h = {}
        if h.get("service") != "basalt":
            return False
        proc, _ = find_basalt_listener(info.connect_host, info.port)
        if proc is not None:
            info.pid = proc.pid
            try:
                info.create_time = proc.create_time()
            except psutil.Error:
                info.create_time = None
        info.owned = False
        info.status = health_phase(h) or "running"
        info.message = "Attached to an existing Basalt server."
        inst._save_state()
        return True
