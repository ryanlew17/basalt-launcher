"""Pure log transformation helpers for the native console view.

No network, threads, or clock reads live here: all functions are deterministic.
"""

from __future__ import annotations

import re
from typing import Any

ANSI_PATTERN = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)
SERVER_PREFIX = "[server] "

_WEIGHTS_PROGRESS_RE = re.compile(r"weights\s+(\d+)\s+(\d+)", re.IGNORECASE)
_SHARE_PROGRESS_RE = re.compile(r"share\s+(?:ram|cuda\d+)\s+(\d+)\s+(\d+)", re.IGNORECASE)

_MIB = 1024 ** 2
_GIB = 1024 ** 3


def normalize_level(lvl: Any) -> str:
    s = str(lvl or "").strip().lower()
    if "err" in s:
        return "error"
    if "warn" in s:
        return "warn"
    return "info"


def normalize_src(src: Any) -> str:
    return "eng" if str(src or "").strip().lower() == "eng" else "srv"


def strip_ansi(text: Any) -> str:
    return ANSI_PATTERN.sub("", str(text or ""))


def apply_carriage_returns(text: Any) -> str:
    s = str(text or "")
    if "\r" not in s:
        return s
    out: list[str] = []
    for line in s.split("\n"):
        buf: list[str] = []
        for seg in line.split("\r"):
            if not seg:
                continue
            for i, ch in enumerate(seg):
                if i < len(buf):
                    buf[i] = ch
                else:
                    buf.append(ch)
        out.append("".join(buf).rstrip())
    return "\n".join(out)


def clean_message(msg: Any) -> str:
    s = strip_ansi(msg)
    s = apply_carriage_returns(s)
    if "\n" in s:
        s = s.replace("\n", " ")
    if s.startswith(SERVER_PREFIX):
        s = s[len(SERVER_PREFIX) :]
    return s.rstrip()


def parse_load_progress(msg: Any) -> tuple[int, int] | None:
    cleaned = clean_message(msg)
    m = _WEIGHTS_PROGRESS_RE.search(cleaned) or _SHARE_PROGRESS_RE.search(cleaned)
    if not m:
        return None
    done = int(m.group(1))
    total = int(m.group(2))
    if total <= 0 or done < 0:
        return None
    return (done, total)


def _human_parts(n: float) -> tuple[str, str]:
    if n >= _GIB:
        return f"{n / _GIB:.1f}", "GiB"
    return f"{n / _MIB:.1f}", "MiB"


def format_progress_line(done: int, total: int) -> str:
    pct = 0
    if total > 0:
        pct = int(round(max(0.0, float(done)) * 100.0 / float(total)))
    pct = max(0, min(100, pct))
    d_num, d_unit = _human_parts(max(0, done))
    t_num, t_unit = _human_parts(max(0, total))
    if d_unit == t_unit:
        amount = f"{d_num} / {t_num} {d_unit}"
    else:
        amount = f"{d_num} {d_unit} / {t_num} {t_unit}"
    return f"Load progress: {amount} ({pct}%)"


def normalize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    msg = clean_message(entry.get("msg", ""))
    raw_t = entry.get("t", 0) or 0
    try:
        t: float | int = float(raw_t)
    except (TypeError, ValueError):
        t = 0.0
    return {
        "id": entry.get("id"),
        "t": t,
        "src": normalize_src(entry.get("src")),
        "lvl": normalize_level(entry.get("lvl")),
        "msg": msg,
    }


def filter_native_console(
    entries: list[dict],
    include_engine_info: bool = False,
    dedupe_window_s: float = 3.0,
) -> list[dict]:
    out: list[dict] = []
    seen_ids: set[Any] = set()
    recent_msgs: dict[str, float] = {}
    in_err_block = False

    for raw in entries or []:
        if not isinstance(raw, dict) or raw.get("is_banner"):
            continue
        norm = normalize_entry(raw)
        msg = norm["msg"]
        t = norm["t"]
        src = norm["src"]
        lvl = norm["lvl"]

        if src == "eng":
            if lvl == "error":
                in_err_block = True
                keep = True
            elif in_err_block and msg.startswith((" ", "\t")) and msg.strip():
                keep = True
            else:
                in_err_block = False
                keep = bool(include_engine_info) or lvl == "warn"
        else:
            keep = True

        if not keep or not msg:
            continue

        eid = norm["id"]
        if eid is not None:
            if eid in seen_ids:
                continue
            seen_ids.add(eid)

        if t:
            last_t = recent_msgs.get(msg)
            if last_t is not None and abs(float(t) - float(last_t)) <= dedupe_window_s:
                continue
            recent_msgs[msg] = float(t)
        elif out and out[-1]["msg"] == msg:
            continue

        out.append(norm)
        if len(recent_msgs) > 4000:
            cutoff = float(t or 0.0) - max(dedupe_window_s, 1.0)
            recent_msgs = {k: v for k, v in recent_msgs.items() if v >= cutoff}

    return out
