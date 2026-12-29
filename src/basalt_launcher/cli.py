"""Non-interactive CLI and TUI entry point. Implemented by Agent A5.

Import collaborators at module level so tests can monkeypatch them on basalt_launcher.cli:
  InstanceSupervisor (process), BasaltClient (api), ProfileStore (profiles),
  build_config, validate_profile, run_doctor, run_config_check, run_gpu_plan (planner).
Lazy-import basalt_launcher.app.BasaltLauncherApp ONLY inside _run_tui so non-interactive
commands never import Textual and start fast.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from basalt_launcher import __version__, paths
from basalt_launcher.api import BasaltClient
from basalt_launcher.config_io import load_jsonc, save_json_with_backup
from basalt_launcher.doctor import run_config_check, run_doctor
from basalt_launcher.flags_catalog import FlagCatalog
from basalt_launcher.planner import run_gpu_plan
from basalt_launcher.process import InstanceSupervisor
from basalt_launcher.profiles import (
    ProfileStore,
    build_config,
    merge_profile_into_config,
    validate_profile,
)
from basalt_launcher.types import (
    ActionResult,
    ApiError,
    ConfigError,
    LauncherError,
)


def _jsonable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return _jsonable(dataclasses.asdict(obj))
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    return str(obj)


def _dump_json(payload: Any) -> None:
    print(json.dumps(_jsonable(payload), indent=2, default=str))


def _emit_error(message: str, json_mode: bool = False) -> None:
    if json_mode:
        print(json.dumps({"ok": False, "error": str(message)}))
    else:
        print(str(message), file=sys.stderr)


def _env_error(message: str, json_mode: bool = False) -> int:
    _emit_error(message, json_mode)
    return 2


def _safe_close(obj: Any) -> None:
    close = getattr(obj, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _prev_path(path: Path) -> Path:
    if path.suffix.lower() == ".json":
        return path.with_name(path.stem + ".prev.json")
    return Path(str(path) + ".prev.json")


def _resolve_root(args: argparse.Namespace) -> Path | None:
    return paths.resolve_basalt_root(getattr(args, "root", None))


def _make_supervisor(root: Path, args: argparse.Namespace) -> InstanceSupervisor:
    return InstanceSupervisor(root=root, api_key=getattr(args, "api_key", None))


def _lvl_norm(value: Any) -> str:
    s = str(value or "").strip().lower()
    if "err" in s:
        return "error"
    if "warn" in s:
        return "warn"
    return "info"


def _passes(entry: Any, level: str | None = None, src: str | None = None) -> bool:
    if isinstance(entry, dict):
        if src and str(entry.get("src") or "") != src:
            return False
        if level and _lvl_norm(entry.get("lvl")) != level:
            return False
        return True
    text = str(entry or "").lower()
    if src and f"[{src}]" not in text and src not in text:
        return False
    if level == "error" and "err" not in text:
        return False
    if level == "warn" and "warn" not in text:
        return False
    return True


def _format_log_entry(entry: Any) -> str:
    if not isinstance(entry, dict):
        return str(entry)
    t = entry.get("t") or 0
    try:
        ts = datetime.fromtimestamp(float(t)).strftime("%H:%M:%S") if float(t) > 0 else "--:--:--"
    except (OSError, OverflowError, ValueError):
        ts = "--:--:--"
    lvl = _lvl_norm(entry.get("lvl")).upper()
    src = entry.get("src") or "srv"
    msg = entry.get("msg") if entry.get("msg") is not None else ""
    return f"{ts} {lvl} [{src}] {msg}"


def _log_json_item(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return {"t": 0.0, "src": "local", "lvl": "info", "msg": str(entry), "id": None}
    return {
        "t": entry.get("t", 0),
        "src": entry.get("src", "srv"),
        "lvl": _lvl_norm(entry.get("lvl")),
        "msg": entry.get("msg", ""),
        "id": entry.get("id"),
    }


def _print_action_result(result: ActionResult, json_mode: bool) -> None:
    if json_mode:
        _dump_json({"ok": bool(result.ok), "message": result.message, "data": _jsonable(result.data)})
        return
    if result.message:
        print(result.message)
    data = result.data if isinstance(result.data, dict) else {}
    if not result.ok:
        log_file = data.get("log_file")
        if log_file:
            print(f"Startup log: {log_file}")
        tail = data.get("tail")
        if tail:
            if isinstance(tail, (list, tuple)):
                for line in tail[-15:]:
                    print(f"  {line}")
            else:
                print(str(tail))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", default=argparse.SUPPRESS, help="Basalt installation directory")
    common.add_argument(
        "--instance",
        dest="instance",
        default=argparse.SUPPRESS,
        help="Target instance id (defaults to default instance)",
    )
    common.add_argument("--port", type=int, default=argparse.SUPPRESS, help="Server port override")
    common.add_argument("--api-key", dest="api_key", default=argparse.SUPPRESS, help="API key")
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output machine-readable JSON",
    )

    parser = argparse.ArgumentParser(
        prog="basalt-launcher",
        description="Manage Basalt servers, profiles, models, logs, and hardware checks.",
        parents=[common],
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("tui", parents=[common], help="Open the full-screen terminal UI")

    p_status = sub.add_parser("status", parents=[common], help="Show instance status")
    p_status.add_argument(
        "--all-instances",
        action="store_true",
        help="Show status for all registered instances",
    )

    p_start = sub.add_parser("start", parents=[common], help="Start a Basalt server")
    p_start.add_argument("--profile", default=None, help="Environment profile id or name")
    p_start.add_argument("--detach", action="store_true", help="Do not wait for health readiness")
    p_start.add_argument("--mock-engine", action="store_true", help="Use Basalt mock engine")
    p_start.add_argument("--timeout", type=float, default=180.0, help="Startup timeout in seconds")

    p_stop = sub.add_parser("stop", parents=[common], help="Stop a Basalt server")
    p_stop.add_argument("--all", action="store_true", help="Stop all managed instances")
    p_stop.add_argument("--timeout", type=float, default=30.0, help="Stop timeout in seconds")

    p_restart = sub.add_parser("restart", parents=[common], help="Restart a Basalt server")
    p_restart.add_argument("--profile", default=None, help="Environment profile id or name")
    p_restart.add_argument("--mock-engine", action="store_true", help="Use Basalt mock engine")
    p_restart.add_argument("--timeout", type=float, default=180.0, help="Startup timeout in seconds")

    p_profile = sub.add_parser("profile", parents=[common], help="Manage environment profiles")
    ps = p_profile.add_subparsers(dest="profile_cmd", required=True)
    ps.add_parser("list", parents=[common], help="List profiles")
    p_pshow = ps.add_parser("show", parents=[common], help="Show a profile as JSON")
    p_pshow.add_argument("name", help="Profile id or name")
    p_pcreate = ps.add_parser("create", parents=[common], help="Create profile from config file")
    p_pcreate.add_argument("name", help="New profile name")
    p_pcreate.add_argument("--from-config", default=None, help="Source basalt_config.json path")
    p_pcreate.add_argument("--family", default=None, help="Scope profile to one model family id (merged on apply/start)")
    p_pval = ps.add_parser("validate", parents=[common], help="Validate a profile and its config")
    p_pval.add_argument("name", help="Profile id or name")
    p_papply = ps.add_parser("apply", parents=[common], help="Write profile into a config file")
    p_papply.add_argument("name", help="Profile id or name")
    p_papply.add_argument("--config", dest="config", default=None, help="Target config path")

    p_instance = sub.add_parser("instance", parents=[common], help="Manage supervised instances")
    ins = p_instance.add_subparsers(dest="instance_cmd", required=True)
    ins.add_parser("list", parents=[common], help="List registered instances")
    p_icreate = ins.add_parser("create", parents=[common], help="Create an instance entry")
    p_icreate.add_argument("name", help="Instance display name")
    p_icreate.add_argument("--profile", default=None, help="Environment profile id or name")
    p_icreate.add_argument("--id", dest="instance_id", default=None, help="Explicit instance id")
    p_istart = ins.add_parser("start", parents=[common], help="Start an instance")
    p_istart.add_argument("profile", nargs="?", default=None, help="Environment profile (optional)")
    p_istart.add_argument("--name", default=None, help="Instance name (optional)")
    p_istart.add_argument("--detach", action="store_true", help="Do not wait for health readiness")
    p_istart.add_argument("--mock-engine", action="store_true", help="Use Basalt mock engine")
    p_istart.add_argument("--timeout", type=float, default=180.0, help="Startup timeout in seconds")
    p_istop = ins.add_parser("stop", parents=[common], help="Stop an instance")
    p_istop.add_argument("instance_pos", nargs="?", default=None, metavar="INSTANCE")
    p_iremove = ins.add_parser("remove", parents=[common], help="Remove an instance from registry")
    p_iremove.add_argument("target", metavar="INSTANCE")

    p_models = sub.add_parser("models", parents=[common], help="Inspect and control loaded models")
    ms = p_models.add_subparsers(dest="models_cmd", required=True)
    ms.add_parser("ls", parents=[common], help="List models known to the server")
    for cmd_name in ("load", "unload"):
        mp = ms.add_parser(cmd_name, parents=[common], help=f"{cmd_name.capitalize()} a model")
        mp.add_argument("name")
    for cmd_name, htext in (
        ("sleep", "Put a model to sleep (all models if omitted)"),
        ("wake", "Wake a model (all models if omitted)"),
    ):
        mp = ms.add_parser(cmd_name, parents=[common], help=htext)
        mp.add_argument("name", nargs="?", default=None)
    p_plan = ms.add_parser(
        "plan",
        parents=[common],
        help=(
            "Dry-run GPU placement plan. Exit 0 when plan succeeded with verdict "
            "fits/ram (or empty); exit 1 on verdict no/error or planner failure."
        ),
    )
    p_plan.add_argument("model_path", metavar="MODEL_PATH")
    p_plan.add_argument("--gpu", default="0", help="GPU spec, e.g. 0 or 0,1 (default: 0)")
    p_plan.add_argument("--kv", default=None, help="KV cache type override")
    p_plan.add_argument("--context", type=int, default=None, help="Max context length override")
    p_plan.add_argument("--gpu-mode", dest="gpu_mode", default=None, help="GPU placement mode")
    p_plan.add_argument("--timeout", type=float, default=60.0, help="Planner timeout in seconds")

    p_logs = sub.add_parser("logs", parents=[common], help="Show or follow server logs")
    p_logs.add_argument("--lines", type=int, default=100, help="Number of trailing lines")
    p_logs.add_argument("-f", "--follow", action="store_true", help="Follow log output")
    p_logs.add_argument("--level", choices=["info", "warn", "error"], default=None)
    p_logs.add_argument("--src", choices=["srv", "eng", "local"], default=None)

    p_doctor = sub.add_parser("doctor", parents=[common], help="Run Basalt environment doctor")
    p_doctor.add_argument("--timeout", type=float, default=60.0)

    p_config = sub.add_parser("config", parents=[common], help="Configuration utilities")
    cs = p_config.add_subparsers(dest="config_cmd", required=True)
    p_ccheck = cs.add_parser("check", parents=[common], help="Validate a basalt_config.json")
    p_ccheck.add_argument("file", nargs="?", default=None, metavar="FILE")

    return parser


def _run_tui(args: argparse.Namespace) -> int:
    root = paths.resolve_basalt_root(getattr(args, "root", None), use_saved=True)
    if root is None:
        print(
            "Basalt installation directory not found. Pass --root PATH or set BASALT_ROOT.",
            file=sys.stderr,
        )
        return 2
    if not paths.basalt_executable(root).is_file():
        print(
            f"Basalt executable not found in {root} (expected {paths.basalt_executable(root)}).",
            file=sys.stderr,
        )
        return 2
    from basalt_launcher.app import BasaltLauncherApp

    app = BasaltLauncherApp(
        root=root,
        instance_id=getattr(args, "instance", None),
        api_key=getattr(args, "api_key", None),
    )
    try:
        app.run()
    except KeyboardInterrupt:
        pass
    return 0


def _snapshot_dict(snap: Any) -> dict[str, Any]:
    if isinstance(snap, dict):
        return dict(snap)
    if dataclasses.is_dataclass(snap) and not isinstance(snap, type):
        d = dataclasses.asdict(snap)
        api_url = getattr(snap, "api_url", None)
        web_url = getattr(snap, "web_url", None)
        host = getattr(snap, "host", "127.0.0.1")
        port = getattr(snap, "port", 8080)
        web_port = getattr(snap, "web_port", None) or port
        d["api_url"] = api_url or f"http://{host}:{port}"
        d["web_url"] = web_url or f"http://{host}:{web_port}"
        d["tok_s"] = getattr(snap, "tok_s", None)
        d["queued"] = getattr(snap, "queued", 0)
        return d
    return {"value": _jsonable(snap)}


def _print_snapshot_plain(d: dict[str, Any]) -> None:
    iid = d.get("instance_id", "default")
    status = d.get("status", "Unknown")
    phase = d.get("phase", "")
    line1 = f"Instance: {iid}"
    if d.get("profile_name"):
        line1 += f" (profile: {d['profile_name']})"
    print(line1)
    print(f"  Status:   {status}" + (f" / {phase}" if phase else ""))
    pid = d.get("pid")
    if pid is not None:
        kind = "owned" if d.get("owned") else "attached"
        print(f"  PID:      {pid} ({kind})")
    else:
        print(f"  PID:      - (port {d.get('port_state', 'unknown')})")
    loaded = d.get("loaded_models") or []
    models = d.get("models") or []
    tok_s = d.get("tok_s")
    tok_text = f"{tok_s:.2f}" if isinstance(tok_s, (int, float)) else "-"
    print(f"  Models:   {len(loaded)} loaded / {len(models)} configured, queued={d.get('queued', 0)}, tok/s={tok_text}")
    host = d.get("host", "127.0.0.1")
    port = d.get("port", 8080)
    api_url = d.get("api_url") or f"http://{host}:{port}"
    web_url = d.get("web_url") or api_url
    print(f"  API:      {str(api_url).rstrip('/')}/v1")
    print(f"  Web:      {str(web_url).rstrip('/')}/")
    if d.get("message"):
        print(f"  Message:  {d['message']}")


def _cmd_status(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    root = _resolve_root(args)
    if root is None:
        return _env_error("Basalt root not found. Pass --root PATH or set BASALT_ROOT.", json_mode)
    sup = _make_supervisor(root, args)
    try:
        if args.all_instances:
            infos = sup.list_instances()
            snaps = [_snapshot_dict(sup.snapshot(info.instance_id)) for info in infos]
            if json_mode:
                _dump_json({"instances": snaps})
            elif not snaps:
                print("No instances registered.")
            else:
                for idx, d in enumerate(snaps):
                    if idx:
                        print()
                    _print_snapshot_plain(d)
        else:
            d = _snapshot_dict(sup.snapshot(args.instance))
            if json_mode:
                _dump_json(d)
            else:
                _print_snapshot_plain(d)
        return 0
    finally:
        _safe_close(sup)


def _load_profile_or_error(
    profile_ref: str | None, json_mode: bool
) -> tuple[Any | None, int | None]:
    if not profile_ref:
        return None, None
    store = ProfileStore()
    prof = store.get(profile_ref)
    if prof is None:
        _emit_error(f"Profile not found: {profile_ref}", json_mode)
        return None, 2
    return prof, None


def _root_or_profile_root(args: argparse.Namespace, prof: Any | None) -> Path | None:
    root = _resolve_root(args)
    if root is None and prof is not None and getattr(prof, "basalt_root", ""):
        root = Path(prof.basalt_root)
    return root


def _cmd_start(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    prof, err = _load_profile_or_error(args.profile, json_mode)
    if err is not None:
        return err
    root = _root_or_profile_root(args, prof)
    if root is None:
        return _env_error("Basalt root not found. Pass --root PATH or set BASALT_ROOT.", json_mode)
    sup = _make_supervisor(root, args)
    try:
        r = sup.start_instance(
            instance_id=args.instance,
            profile=prof,
            port=args.port,
            mock=args.mock_engine,
            detach=args.detach,
            timeout=args.timeout,
        )
    finally:
        _safe_close(sup)
    _print_action_result(r, json_mode)
    return 0 if r.ok else 1


def _cmd_stop(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    root = _resolve_root(args)
    if root is None:
        return _env_error("Basalt root not found. Pass --root PATH or set BASALT_ROOT.", json_mode)
    sup = _make_supervisor(root, args)
    try:
        if args.all:
            res_map = sup.stop_all(timeout=args.timeout)
            ok = all(getattr(v, "ok", False) for v in res_map.values())
            if json_mode:
                _dump_json(
                    {
                        "ok": ok,
                        "results": {
                            k: {"ok": v.ok, "message": v.message, "data": _jsonable(v.data)}
                            for k, v in res_map.items()
                        },
                    }
                )
            else:
                for iid, v in res_map.items():
                    print(f"{iid}: {v.message or ('ok' if v.ok else 'failed')}")
            return 0 if ok else 1
        r = sup.stop_instance(args.instance)
    finally:
        _safe_close(sup)
    _print_action_result(r, json_mode)
    return 0 if r.ok else 1


def _cmd_restart(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    prof, err = _load_profile_or_error(args.profile, json_mode)
    if err is not None:
        return err
    root = _root_or_profile_root(args, prof)
    if root is None:
        return _env_error("Basalt root not found. Pass --root PATH or set BASALT_ROOT.", json_mode)
    sup = _make_supervisor(root, args)
    try:
        stop_r = sup.stop_instance(args.instance)
        if not stop_r.ok:
            _print_action_result(stop_r, json_mode)
            return 1
        r = sup.start_instance(
            instance_id=args.instance,
            profile=prof,
            port=args.port,
            mock=args.mock_engine,
            detach=False,
            timeout=args.timeout,
        )
    finally:
        _safe_close(sup)
    _print_action_result(r, json_mode)
    return 0 if r.ok else 1


def _profile_list(args: argparse.Namespace) -> int:
    profs = ProfileStore().list()
    if args.json:
        _dump_json([p.to_dict() for p in profs])
        return 0
    rows = [
        (
            p.id,
            p.name,
            str(len(p.models)),
            str(p.port),
            "yes" if p.builtin else "no",
        )
        for p in profs
    ]
    headers = ("ID", "NAME", "MODELS", "PORT", "BUILTIN")
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    print("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    for row in rows:
        print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return 0


def _profile_show(args: argparse.Namespace) -> int:
    prof = ProfileStore().get(args.name)
    if prof is None:
        return _env_error(f"Profile not found: {args.name}", args.json)
    _dump_json(prof.to_dict())
    return 0


def _profile_create(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    store = ProfileStore()
    if args.from_config:
        cfg_path = Path(args.from_config)
    else:
        root = _resolve_root(args)
        if root is None:
            return _env_error(
                "Basalt root not found; pass --from-config PATH or --root PATH.", json_mode
            )
        cfg_path = root / "basalt_config.json"
    family_id = str(getattr(args, "family", None) or "").strip() or None
    if family_id:
        from basalt_launcher.profiles import build_family_profile

        prof = build_family_profile(args.name, family_id, cfg_path)
    else:
        prof = store.profile_from_config(args.name, cfg_path)
    saved = store.save(prof)
    if json_mode:
        _dump_json({"ok": True, "id": prof.id, "path": str(saved)})
    else:
        print(f"Created profile {prof.id} ({prof.name}); saved to {saved}")
    return 0


def _check_errors_list(data: dict[str, Any] | None) -> list[str]:
    if not data:
        return []
    raw = data.get("errors") or data.get("problems") or []
    out: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            p = item.get("path") or item.get("key") or ""
            msg = item.get("message") or item.get("msg") or str(item)
            out.append(f"{p}: {msg}" if p else str(msg))
        else:
            out.append(str(item))
    return out


def _profile_validate(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    store = ProfileStore()
    prof = store.get(args.name)
    if prof is None:
        return _env_error(f"Profile not found: {args.name}", json_mode)
    root = _resolve_root(args)
    root_for_checks = root or (Path(prof.basalt_root) if prof.basalt_root else None)
    if root_for_checks is None:
        return _env_error("Basalt root required for profile validation.", json_mode)
    tmpdir = Path(tempfile.mkdtemp(prefix="basalt-prof-validate-"))
    try:
        try:
            flags = FlagCatalog(root_for_checks)
            errors = list(validate_profile(prof, flags) or [])
        except Exception as exc:
            _emit_error(f"Flag validation failed: {exc}", json_mode)
            return 2
        try:
            temp_cfg = store.write_environment_config(
                prof, dest_path=tmpdir / "basalt_config.json"
            )
            check = run_config_check(root_for_checks, temp_cfg)
        except Exception as exc:
            _emit_error(f"Config check failed to run: {exc}", json_mode)
            return 2
        if check is None or check.data is None:
            msg = (check.message if check else "") or "config check tool failed"
            if json_mode:
                _dump_json({"ok": False, "error": msg, "errors": errors, "check": None})
            else:
                print(f"Config check tool failed: {msg}", file=sys.stderr)
            return 2
        check_errs = _check_errors_list(check.data)
        ok = not errors and bool(check.ok)
        if json_mode:
            _dump_json(
                {
                    "ok": ok,
                    "errors": errors,
                    "config_errors": check_errs,
                    "check": _jsonable(check.data),
                }
            )
        else:
            if not errors and not check_errs:
                print(f"Profile '{prof.id}' is valid.")
            for e in errors:
                print(f"  ERROR: {e}")
            for e in check_errs:
                print(f"  CONFIG: {e}")
        return 0 if ok else 1
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _profile_apply(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    prof = ProfileStore().get(args.name)
    if prof is None:
        return _env_error(f"Profile not found: {args.name}", json_mode)
    if args.config:
        target = Path(args.config)
    else:
        root = _resolve_root(args)
        if root is None:
            return _env_error(
                "Basalt root not found; pass --config PATH or --root PATH.", json_mode
            )
        target = root / "basalt_config.json"
    if (prof.family_id or "").strip():
        from basalt_launcher.flags_catalog import FlagCatalog

        base_cfg = load_jsonc(target) if target.is_file() else {}
        flag_root = _resolve_root(args) or target.parent
        cat = None
        try:
            from basalt_launcher.model_family import ModelFamilyCatalog

            cat = ModelFamilyCatalog(flag_root)
        except Exception:
            cat = None
        cfg = merge_profile_into_config(
            prof,
            base_cfg if isinstance(base_cfg, dict) else {},
            config_dir=target.parent,
            flags=FlagCatalog(flag_root),
            catalog=cat,
        )
    else:
        cfg = build_config(prof)
    backup = save_json_with_backup(target, cfg)
    backup_path = Path(backup) if backup else _prev_path(target)
    if json_mode:
        _dump_json({"ok": True, "path": str(target), "backup": str(backup_path)})
    else:
        print(f"Wrote configuration: {target}")
        print(f"Backup of previous config: {backup_path}")
    return 0


def _cmd_profile(args: argparse.Namespace) -> int:
    mapping = {
        "list": _profile_list,
        "show": _profile_show,
        "create": _profile_create,
        "validate": _profile_validate,
        "apply": _profile_apply,
    }
    handler = mapping.get(args.profile_cmd)
    if handler is None:
        return 2
    return handler(args)


def _require_root(args: argparse.Namespace) -> tuple[Path | None, int | None]:
    root = _resolve_root(args)
    if root is None:
        return None, _env_error(
            "Basalt root not found. Pass --root PATH or set BASALT_ROOT.", bool(args.json)
        )
    return root, None


def _instance_table(infos: list[Any]) -> None:
    rows: list[tuple[str, ...]] = []
    for info in infos:
        d = info.to_dict() if hasattr(info, "to_dict") else dict(info)
        rows.append(
            (
                str(d.get("instance_id", "")),
                str(d.get("name", "")),
                str(d.get("port", "")),
                str(d.get("pid") or "-"),
                str(d.get("status", "")),
                str(d.get("root", "")),
            )
        )
    headers = ("ID", "NAME", "PORT", "PID", "STATUS", "ROOT")
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    print("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    for row in rows:
        print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))


def _cmd_instance(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    cmd = args.instance_cmd
    root, err = _require_root(args)
    if err is not None or root is None:
        return err if err is not None else 2
    sup = _make_supervisor(root, args)
    try:
        if cmd == "list":
            infos = sup.list_instances()
            if json_mode:
                _dump_json({"instances": [_jsonable(i.to_dict() if hasattr(i, "to_dict") else i) for i in infos]})
            else:
                _instance_table(infos)
            return 0
        if cmd == "create":
            prof, perr = _load_profile_or_error(args.profile, json_mode)
            if perr is not None:
                return perr
            inst = sup.create_instance(
                args.name,
                profile=prof,
                port=args.port,
                instance_id=args.instance_id,
            )
            iid = args.instance_id or ""
            port = args.port
            if hasattr(inst, "info"):
                info = inst.info
                iid = getattr(info, "instance_id", iid) or iid
                port = getattr(info, "port", port)
            elif hasattr(inst, "snapshot"):
                try:
                    snap = inst.snapshot()
                    iid = getattr(snap, "instance_id", iid) or iid
                    port = getattr(snap, "port", port)
                except Exception:
                    pass
            if not iid:
                iid = str(getattr(inst, "instance_id", "") or args.name)
            if json_mode:
                _dump_json({"ok": True, "instance_id": iid, "port": port})
            else:
                print(f"Created instance {iid} on port {port}")
            return 0
        if cmd == "start":
            prof, perr = _load_profile_or_error(args.profile, json_mode)
            if perr is not None:
                return perr
            r = sup.start_instance(
                instance_id=args.instance,
                profile=prof,
                port=args.port,
                mock=args.mock_engine,
                detach=args.detach,
                timeout=args.timeout,
            )
            _print_action_result(r, json_mode)
            return 0 if r.ok else 1
        if cmd == "stop":
            target = args.instance_pos or args.instance
            r = sup.stop_instance(target)
            _print_action_result(r, json_mode)
            return 0 if r.ok else 1
        if cmd == "remove":
            r = sup.remove_instance(args.target)
            _print_action_result(r, json_mode)
            return 0 if r.ok else 1
        return 2
    finally:
        _safe_close(sup)


def _get_managed_client(args: argparse.Namespace) -> tuple[Any, Any]:
    root = _resolve_root(args)
    if root is None:
        raise LauncherError("Basalt root not found. Pass --root PATH or set BASALT_ROOT.")
    sup = _make_supervisor(root, args)
    try:
        inst = sup.get_instance(args.instance)
        client = inst.client(timeout=2.0)
    except Exception:
        _safe_close(sup)
        raise
    return sup, client


def _print_model_rows(rows: list[dict[str, Any]]) -> None:
    for row in rows:
        mid = row.get("id") or row.get("name") or row.get("model") or "?"
        st = row.get("status")
        state = st.get("value", "") if isinstance(st, dict) else str(st or "")
        ctx = row.get("context_length")
        if ctx is None and isinstance(row.get("meta"), dict):
            ctx = row["meta"].get("n_ctx")
        parts = [str(mid)]
        if state:
            parts.append(f"state={state}")
        if ctx is not None:
            parts.append(f"ctx={ctx}")
        kv = row.get("kv")
        if isinstance(kv, dict) and kv:
            parts.append("kv=" + ",".join(f"{k}:{v}" for k, v in kv.items()))
        elif kv:
            parts.append(f"kv={kv}")
        if row.get("asleep"):
            parts.append("(asleep)")
        if row.get("parent"):
            parts.append(f"parent={row['parent']}")
        print("  ".join(parts))


def _cmd_models(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    cmd = args.models_cmd
    if cmd == "plan":
        root, err = _require_root(args)
        if err is not None or root is None:
            return err if err is not None else 2
        res = run_gpu_plan(
            args.model_path,
            root,
            gpu=args.gpu,
            kv=args.kv,
            max_context=args.context,
            gpu_mode=args.gpu_mode,
            timeout=args.timeout,
        )
        if json_mode:
            _dump_json(dataclasses.asdict(res) if dataclasses.is_dataclass(res) else _jsonable(res))
        else:
            print(f"Verdict: {res.verdict}")
            if res.why:
                print(f"Why: {res.why}")
            if res.error:
                print(f"Error: {res.error}")
            memory = res.memory or {}
            cards = memory.get("cards")
            if isinstance(cards, dict):
                card_items = list(cards.values())
            elif isinstance(cards, list):
                card_items = cards
            else:
                card_items = []
            for card in card_items:
                if not isinstance(card, dict):
                    continue
                label = card.get("name") or card.get("device") or card.get("index") or "gpu"
                used = card.get("used_mib", card.get("used"))
                total = card.get("total_mib", card.get("total"))
                unit = "MiB" if "used_mib" in card or "total_mib" in card else ""
                print(f"  GPU {label}: used={used}{unit} total={total}{unit}" if total is not None else f"  GPU {label}: {card}")
            lc = res.largest_context or memory.get("largest_context") or {}
            if isinstance(lc, dict):
                for kv_name, entry in lc.items():
                    if isinstance(entry, dict):
                        print(
                            f"  {kv_name}: starts={entry.get('starts', '-')} "
                            f"fits={entry.get('fits', '-')}"
                        )
                    else:
                        print(f"  {kv_name}: {entry}")
        return 0 if (res.ok and res.verdict in ("fits", "ram", "")) else 1

    sup = None
    client = None
    try:
        try:
            sup, client = _get_managed_client(args)
            if cmd == "ls":
                rows = client.models()
                if json_mode:
                    _dump_json(rows)
                else:
                    _print_model_rows(rows)
                return 0
            if cmd == "load":
                res = client.load_model(args.name)
            elif cmd == "unload":
                res = client.unload_model(args.name)
            elif cmd == "sleep":
                res = client.sleep(args.name)
            elif cmd == "wake":
                res = client.wake(args.name)
            else:
                return 2
            if json_mode:
                _dump_json({"ok": True, "result": _jsonable(res)})
            elif isinstance(res, dict) and res.get("status") is not None:
                print(str(res["status"]))
            else:
                print(json.dumps(_jsonable(res)))
            return 0
        except ApiError as exc:
            prefix = "Unsupported operation" if exc.status == 501 else "Model operation failed"
            _emit_error(f"{prefix}: {exc}", json_mode)
            return 1
        except LauncherError as exc:
            _emit_error(str(exc), json_mode)
            return 1
    finally:
        if client is not None:
            _safe_close(client)
        if sup is not None:
            _safe_close(sup)


def _print_logs_batch(
    entries: list[Any], args: argparse.Namespace, as_json_dicts: bool
) -> None:
    if args.json:
        items = [_log_json_item(e) if as_json_dicts else str(e) for e in entries]
        for item in items:
            print(json.dumps(item, default=str), flush=True)
    else:
        for e in entries:
            print(_format_log_entry(e) if as_json_dicts else str(e), flush=True)


def _follow_logs(client: Any, args: argparse.Namespace) -> int:
    cursor: int | None = None
    disconnected = False
    n = max(args.lines, 1)
    try:
        try:
            data = client.logs(limit=min(n, 500))
            lines = list(data.get("lines") or [])
            cursor = data.get("last")
            if cursor is None and lines:
                last_id = lines[-1].get("id") if isinstance(lines[-1], dict) else None
                if isinstance(last_id, int):
                    cursor = last_id
            filtered = [
                e for e in lines if _passes(e, args.level, args.src)
            ][-n:]
            _print_logs_batch(filtered, args, as_json_dicts=True)
        except ApiError as exc:
            disconnected = True
            print(f"Log stream disconnected: {exc}", file=sys.stderr, flush=True)

        while True:
            try:
                data = client.logs(after=cursor, limit=500)
                if disconnected:
                    print("Log stream reconnected.", file=sys.stderr, flush=True)
                    disconnected = False
                new_last = data.get("last")
                if new_last is not None:
                    cursor = new_last
                lines = list(data.get("lines") or [])
                if cursor is None and lines:
                    last_id = lines[-1].get("id") if isinstance(lines[-1], dict) else None
                    if isinstance(last_id, int):
                        cursor = last_id
                filtered = [
                    e for e in lines if _passes(e, args.level, args.src)
                ]
                if filtered:
                    _print_logs_batch(filtered, args, as_json_dicts=True)
                time.sleep(1.0)
            except ApiError as exc:
                if not disconnected:
                    print(f"Log stream disconnected: {exc}", file=sys.stderr, flush=True)
                    disconnected = True
                time.sleep(2.0)
    except KeyboardInterrupt:
        return 0


def _cmd_logs(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    root, err = _require_root(args)
    if err is not None or root is None:
        return err if err is not None else 2
    sup = _make_supervisor(root, args)
    client = None
    try:
        inst = sup.get_instance(args.instance)
        client = inst.client(timeout=2.0)
        if args.follow:
            return _follow_logs(client, args)

        n = max(args.lines, 0)
        try:
            data = client.logs(limit=min(max(args.lines, 1), 500))
            raw_entries = list(data.get("lines") or [])
            filtered = [
                e for e in raw_entries if _passes(e, args.level, args.src)
            ]
            final = filtered[-n:] if n > 0 else []
            if json_mode:
                _dump_json([_log_json_item(e) for e in final])
            else:
                for e in final:
                    print(_format_log_entry(e))
            return 0
        except ApiError:
            raw_lines = list(inst.read_startup_log_tail(max_lines=max(args.lines, 1)) or [])
            filtered_s = [line for line in raw_lines if _passes(line, args.level, args.src)]
            final_s = filtered_s[-n:] if n > 0 else []
            if json_mode:
                _dump_json(final_s)
            else:
                for line in final_s:
                    print(line)
            return 0
    finally:
        if client is not None:
            _safe_close(client)
        _safe_close(sup)


def _fmt_mib(val: Any) -> str:
    if isinstance(val, (int, float)):
        if val > 1024 * 1024:
            return f"{val / (1024 * 1024):.0f} MiB"
        return f"{val:.0f} MiB"
    return str(val) if val is not None else "-"


def _cmd_doctor(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    root, err = _require_root(args)
    if err is not None or root is None:
        return err if err is not None else 2
    r = run_doctor(root, config_path=None, timeout=args.timeout)
    if json_mode:
        payload = r.data if r.data is not None else {"ok": False, "error": r.message}
        _dump_json(payload)
    else:
        if r.data is None:
            print(f"Doctor failed to run: {r.message}", file=sys.stderr)
        else:
            hw = r.data.get("hardware") or r.data.get("system") or {}
            if isinstance(hw, dict) and hw:
                drv = hw.get("driver") or {}
                if isinstance(drv, dict):
                    drv_s = " ".join(str(x) for x in (drv.get("name"), drv.get("cuda")) if x)
                else:
                    drv_s = str(drv)
                if drv_s:
                    print(f"Driver/CUDA: {drv_s}")
                gpus = hw.get("gpus") or []
                for g in gpus:
                    if isinstance(g, dict):
                        vram = g.get("vram_mib") or g.get("memory_mib")
                        print(f"GPU {g.get('index', '?')}: {g.get('name', '')} {_fmt_mib(vram)}".rstrip())
                ram = hw.get("ram") or {}
                if isinstance(ram, dict) and ram:
                    print(
                        f"RAM: available {_fmt_mib(ram.get('available_mib', ram.get('available')))} "
                        f"/ total {_fmt_mib(ram.get('total_mib', ram.get('total')))}"
                    )
                disk = hw.get("disk") or {}
                if isinstance(disk, dict) and disk:
                    free_gib = disk.get("free_gib")
                    free_s = f"{free_gib} GiB" if free_gib is not None else str(disk.get("free", "-"))
                    print(f"Disk free: {free_s}")
            checks = r.data.get("checks") or []
            for c in checks:
                if not isinstance(c, dict):
                    print(str(c))
                    continue
                raw_st = str(c.get("status", "")).upper()
                if raw_st in ("OK", "PASS", "PASSED"):
                    tag = "OK"
                elif raw_st in ("WARN", "WARNING"):
                    tag = "WARN"
                else:
                    tag = "FAIL"
                name = c.get("name") or c.get("id") or ""
                msg = c.get("message") or ""
                print(f"[{tag}] {name}: {msg}".rstrip())
            summary = r.data.get("summary") or r.message
            if summary:
                print(str(summary))
    if r.ok and (r.data or {}).get("ok", True):
        return 0
    return 1 if r.data is not None else 2


def _cmd_config(args: argparse.Namespace) -> int:
    json_mode = bool(args.json)
    root, err = _require_root(args)
    if err is not None or root is None:
        return err if err is not None else 2
    cfg = args.file or str(Path(root) / "basalt_config.json")
    r = run_config_check(root, cfg)
    if json_mode:
        _dump_json(r.data if r.data is not None else {"ok": False, "error": r.message})
    else:
        if r.data is None:
            print(f"Config check failed to run: {r.message}", file=sys.stderr)
        elif r.ok:
            print("OK: configuration is valid.")
        else:
            errs = _check_errors_list(r.data)
            if errs:
                for line in errs:
                    print(line)
            elif r.message:
                print(r.message)
    if r.ok:
        return 0
    return 1 if r.data is not None else 2


def _dispatch(args: argparse.Namespace) -> int:
    cmd = args.command or "tui"
    if cmd == "tui":
        return _run_tui(args)
    if cmd == "status":
        return _cmd_status(args)
    if cmd == "start":
        return _cmd_start(args)
    if cmd == "stop":
        return _cmd_stop(args)
    if cmd == "restart":
        return _cmd_restart(args)
    if cmd == "profile":
        return _cmd_profile(args)
    if cmd == "instance":
        return _cmd_instance(args)
    if cmd == "models":
        return _cmd_models(args)
    if cmd == "logs":
        return _cmd_logs(args)
    if cmd == "doctor":
        return _cmd_doctor(args)
    if cmd == "config":
        return _cmd_config(args)
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point returning process exit code: 0 ok, 1 check/action failed, 2 usage/env error."""
    parser = build_parser()
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(raw_argv)
    args.root = getattr(args, "root", None)
    args.instance = getattr(args, "instance", None)
    args.port = getattr(args, "port", None)
    args.api_key = getattr(args, "api_key", None)
    args.json = bool(getattr(args, "json", False))

    json_mode = bool(args.json)
    try:
        return int(_dispatch(args))
    except ApiError as exc:
        _emit_error(f"API error: {exc}", json_mode)
        return 1
    except (ConfigError, LauncherError) as exc:
        _emit_error(str(exc), json_mode)
        return 1
    except KeyboardInterrupt:
        if args.command != "logs" or not getattr(args, "follow", False):
            print("", file=sys.stderr)
        return 130
    except OSError as exc:
        _emit_error(f"I/O error: {exc}", json_mode)
        return 1
