"""JSONC parsing, atomic writes, and .prev.json backups. Implemented by Agent A2."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from basalt_launcher.types import ActionResult


def strip_json_comments(text: str) -> str:
    """Remove // and /* */ comments outside string literals, preserving line numbers.

    Comment characters are replaced with spaces (and newlines kept) so column/line
    positions of real tokens never shift. Raises ValueError on unterminated block comment.
    """
    raise NotImplementedError


def load_jsonc(path: Path | str) -> dict[str, Any]:
    """Read a JSON-with-comments file into a dict. Raises ConfigError on I/O or parse failure."""
    raise NotImplementedError


def prev_config_path(path: Path | str) -> Path:
    """Return Basalt's backup path convention: basalt_config.json -> basalt_config.prev.json."""
    raise NotImplementedError


def atomic_write_text(path: Path | str, text: str) -> None:
    """Write UTF-8 text to a temp file in the same directory and os.replace onto path."""
    raise NotImplementedError


def backup_file(path: Path | str, backup_path: Path | str | None = None) -> Path | None:
    """Copy an existing file to backup_path (default prev_config_path(path)).

    Returns the backup path written, or None when the source file does not exist.
    """
    raise NotImplementedError


def save_json_with_backup(path: Path | str, data: dict[str, Any], backup: bool = True) -> Path | None:
    """Serialize data as pretty JSON (indent=2, trailing newline), backing up existing file first.

    Returns backup path or None.
    """
    raise NotImplementedError


def restore_prev_config(path: Path | str) -> ActionResult:
    """Restore path from prev_config_path(path) via atomic write; validate presence first."""
    raise NotImplementedError
