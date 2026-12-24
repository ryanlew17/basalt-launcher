"""JSONC parsing, atomic writes, and .prev.json backups. Implemented by Agent A2."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from basalt_launcher.types import ActionResult, ConfigError


def strip_json_comments(text: str) -> str:
    """Remove // and /* */ comments outside string literals, preserving line numbers.

    Comment characters are replaced with spaces (and newlines kept, CR inside
    comments dropped) so column/line positions of real tokens never shift.
    Raises ValueError on unterminated block comment.
    """
    out: list[str] = []
    n = len(text)
    i = 0
    in_string = False
    escaped = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                out.append(" ")
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.append(" ")
            out.append(" ")
            i += 2
            closed = False
            while i < n:
                c = text[i]
                if c == "*" and i + 1 < n and text[i + 1] == "/":
                    out.append(" ")
                    out.append(" ")
                    i += 2
                    closed = True
                    break
                if c == "\n":
                    out.append("\n")
                elif c != "\r":
                    out.append(" ")
                i += 1
            if not closed:
                raise ValueError("Unterminated block comment")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def load_jsonc(path: Path | str) -> dict[str, Any]:
    """Read a JSON-with-comments file into a dict. Raises ConfigError on I/O or parse failure."""
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8-sig")
        data = json.loads(strip_json_comments(raw))
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except ValueError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"{path}: {exc.strerror or exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a JSON object")
    return data


def prev_config_path(path: Path | str) -> Path:
    """Return Basalt's backup path convention: basalt_config.json -> basalt_config.prev.json."""
    p = Path(path)
    return p.with_name(p.stem + ".prev.json")


def atomic_write_text(path: Path | str, text: str) -> None:
    """Write UTF-8 text to a temp file in the same directory and os.replace onto path."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target.parent,
            prefix=target.name + ".",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_name = fh.name
            fh.write(text)
        os.replace(tmp_name, target)
    except Exception:
        if tmp_name is not None:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise


def backup_file(path: Path | str, backup_path: Path | str | None = None) -> Path | None:
    """Copy an existing file to backup_path (default prev_config_path(path)).

    Returns the backup path written, or None when the source file does not exist.
    """
    src = Path(path)
    if not src.is_file():
        return None
    dst = Path(backup_path) if backup_path is not None else prev_config_path(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return dst


def save_json_with_backup(path: Path | str, data: dict[str, Any], backup: bool = True) -> Path | None:
    """Serialize data as pretty JSON (indent=2, trailing newline), backing up existing file first.

    Returns backup path or None.
    """
    target = Path(path)
    bak: Path | None = None
    if backup and target.exists():
        bak = backup_file(target)
    text = json.dumps(data, indent=2, ensure_ascii=True) + "\n"
    atomic_write_text(target, text)
    return bak


def restore_prev_config(path: Path | str) -> ActionResult:
    """Restore path from prev_config_path(path) via atomic write; validate presence first."""
    target = Path(path)
    prev = prev_config_path(target)
    if not prev.is_file():
        return ActionResult.failure(message=f"Previous config not found: {prev}")
    try:
        load_jsonc(prev)
        text = prev.read_text(encoding="utf-8-sig")
    except (ConfigError, OSError) as exc:
        return ActionResult.failure(message=f"Cannot restore invalid backup {prev}: {exc}")
    try:
        atomic_write_text(target, text)
    except OSError as exc:
        return ActionResult.failure(message=f"Failed to write restored config {target}: {exc}")
    return ActionResult.success(
        data=str(target),
        message=f"Restored configuration from {prev.name}",
    )
